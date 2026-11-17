"""Read-only rule evaluation against governed current rows or retained event payloads."""

import ast
import hashlib
import hmac
import io
import json
import os
import re
import tokenize
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum

from sqlalchemy import func, select

from app.common.ontology import require_ontology_id
from app.common.row_filter import apply_row_filter
from app.common.sql_guard import governed_tables
from app.core.clock import now
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.schema import _fmt_dt_seconds, display_time
from app.modules.action.condition_expr import Unavailable, evaluate
from app.modules.event.models import Event, EventType
from app.modules.event.payload_schema import field_paths, payload_value
from app.modules.static.models import ObjectStatus, ObjectType
from app.modules.functions.invocations import batch_invocations


def anchor_error(message):
    return AppError(message, code="RULE_RUN_EXPIRED", status_code=409)


def anchor_scope(user, definition, body):
    return json.dumps(
        [user.ontology_id, user.id, user.row_filters, user.attrs, definition, body.mode, body.range],
        sort_keys=True,
        default=str,
    )


def sign_anchor(payload, scope):
    # Separate this signing domain from datasource encryption; reloads/workers share the protected key.
    configured = get_settings().rule_replay_signing_key
    raw = (
        configured.get_secret_value().strip()
        if configured
        else os.environ.get("RENGU_DS_SECRET_KEY", "").strip()
    )
    if not raw:
        raise AppError(
            "未配置规则试跑签名密钥，无法固定分页",
            code="RULE_ANCHOR_KEY_UNAVAILABLE",
            status_code=503,
        )
    key = hmac.new(
        raw.split(",")[0].strip().encode(), b"rengu:rules:replay-anchor:v1", hashlib.sha256
    ).digest()
    return hmac.new(key, f"{scope}|{payload}".encode(), hashlib.sha256).hexdigest()


def read_anchor(token, scope, current):
    if not token:
        return current.astimezone(UTC).replace(microsecond=0), None
    try:
        stamp, digest, signature = token.split(".")
        payload = f"{stamp}.{digest}"
        if not hmac.compare_digest(signature, sign_anchor(payload, scope)):
            raise ValueError
        at = datetime.fromtimestamp(int(stamp), UTC)
        if not timedelta(0) <= current - at <= timedelta(minutes=10):
            raise ValueError
        return at, digest
    except (ValueError, OverflowError, OSError):
        raise anchor_error("试跑已过期、身份/权限或定义已变化，请重新开始试跑") from None


def unavailable(message):
    return AppError(message, code="RULE_EVALUATION_UNAVAILABLE", status_code=422)


def date_number(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise Unavailable("来源日期格式不合法") from None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise Unavailable("日期时间缺少时区，不能进行跨来源日期比较")
        return value.timestamp()
    if isinstance(value, date):
        return value.toordinal()
    raise Unavailable("日期规则只能读取日期或日期时间属性")


def parse_expression(text):
    try:
        if not text or len(text.encode("utf-8")) > 4096:
            raise ValueError
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
        parts = []
        for token in tokens:
            if token.type == tokenize.COMMENT:
                raise ValueError
            value = token.string
            if token.type == tokenize.NAME:
                value = {"AND": "and", "OR": "or", "NOT": "not", "IN": "in", "且": "and", "或": "or"}.get(
                    value, value
                )
                if not parts or parts[-1][1] != ".":
                    value = {"true": "True", "false": "False"}.get(value, value)
            elif value == "=":
                value = "=="
            parts.append((token.type, value))
        tree = ast.parse(tokenize.untokenize(parts), mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 256:
            raise ValueError
        return tree
    except (ValueError, SyntaxError, tokenize.TokenError, UnicodeError, RecursionError):
        raise unavailable(
            "规则表达式没有可执行的有限条件；指标时间窗、历史值和跨对象函数尚未绑定执行口径"
        ) from None


def threshold(text):
    text = text.strip().replace("−", "-")
    numeric = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(%|小时|分钟|天|元)?", text)
    if numeric:
        value = float(numeric[1])
        return (value / 100 if numeric[2] == "%" else value), numeric[2]
    return text, None


def selected_expression(base, definition):
    """Apply saved threshold edits only when their correspondence is unambiguous."""
    tree = parse_expression(definition.get("expr", ""))
    old, new = base.get("conds", []), definition.get("conds", [])
    if old == new or base.get("expr") != definition.get("expr"):
        return tree
    comparisons = [n for n in ast.walk(tree) if isinstance(n, ast.Compare)]
    comparisons.sort(key=lambda n: (n.lineno, n.col_offset))
    if len(old) != len(new) or len(comparisons) != len(old):
        raise unavailable("草稿条件与表达式无法逐项对应，不能猜测修改后的执行含义")
    operators = {ast.Eq: "=", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "≤", ast.Gt: ">", ast.GtE: "≥"}
    for before, after, node in zip(old, new, comparisons, strict=True):
        if before == after:
            continue
        if {k: v for k, v in before.items() if k != "value"} != {
            k: v for k, v in after.items() if k != "value"
        }:
            raise unavailable("草稿修改了条件结构，尚无明确可执行表达式")
        try:
            literal = ast.literal_eval(node.comparators[0])
        except (ValueError, TypeError):
            raise unavailable("草稿阈值没有可替换的标量表达式") from None
        original, unit = threshold(before["value"])
        replacement, new_unit = threshold(after["value"])
        from app.modules.functions.output_paths import access, comparison_value
        if access(node.left) is not None:
            original = comparison_value(before["value"], original)
            replacement = comparison_value(after["value"], replacement)
        if (
            len(node.ops) != 1
            or operators.get(type(node.ops[0])) != before.get("op")
            or literal != original
            or unit != new_unit
        ):
            raise unavailable("草稿阈值与原表达式不一致，不能猜测执行含义")
        node.comparators[0] = ast.Constant(replacement)
    return tree


class Expression(ast.NodeTransformer):
    def __init__(self, tree, obj, gov, event_fields=None, functions=None, relations=None, event_payload_fields=None):
        self.condition_semantics = getattr(tree, "condition_semantics", 1)
        self.obj, self.gov, self.event_fields = obj, gov, event_fields
        self.event_payload_fields = event_payload_fields
        self.function_specs, self.function_calls = functions or {}, {}
        from app.modules.functions.executor import InvocationBudget
        self.has_remote_functions = any(spec[0].get("runtimeMode") == "remote_http"
                                        for spec in self.function_specs.values())
        self.function_budget = InvocationBudget(remote_calls=self.has_remote_functions)
        self.relation_specs, self.relation_calls = relations or {}, {}
        self.columns, self.references, self.times, self.dates = {}, {}, {}, {}
        self.labels, self.column_labels = {}, {}
        self.source = ast.unparse(self.visit(tree))
        # Validate even an empty dataset; unavailable syntax must never become a successful zero.
        try:
            if self.condition_semantics == 2:
                evaluate(self.source, {key: 0 for key in self.references}, semantics=2)
            else:
                evaluate(self.source, {key: 0 for key in self.references})
        except Unavailable as exc:
            # Type-dependent comparisons are evaluated with actual values below.
            tolerated = {"表达式无法在受限条件解释器中执行"}
            if self.condition_semantics == 2:
                tolerated.update(("组合条件缺少可核验事实", "缺少可验证属性事实"))
            if str(exc) not in tolerated:
                raise unavailable(str(exc)) from None

    def column(self, node):
        if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
            raise unavailable("只支持明确的对象属性引用")
        if node.value.id not in {self.obj.code, self.obj.api_name, self.obj.display_name}:
            raise unavailable("历史对象状态、指标口径或跨对象上下文尚不可用")
        name = re.sub(r"(?<!^)(?=[A-Z])", "_", node.attr).lower()
        props = [
            p for p in self.obj.properties if node.attr in (p.api_name, p.display_name) or name == p.api_name
        ]
        if len(props) != 1:
            raise unavailable(f"属性「{node.attr}」未唯一绑定")
        prop = props[0]
        column = prop.source_column if self.gov.source_sql or getattr(self.gov, "storage_kind", None) == "elasticsearch" else prop.backing_column or prop.source_column
        if (
            prop.is_sensitive
            or prop.visibility == "hidden"
            or prop.transform
            or not column
            or column not in self.gov.table.c
            or (self.gov.projection is not None and column not in self.gov.projection)
        ):
            raise unavailable(f"属性「{node.attr}」不可读取或尚未映射真实列")
        self.columns[column] = self.gov.table.c[column]
        self.column_labels[column] = prop.display_name
        return column

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name) and node.func.id == "date_value":
            if len(node.args) != 1 or node.keywords:
                raise unavailable("date_value 需要一个明确日期属性")
            column = self.column(node.args[0])
            from app.modules.interfaces.service import canonical_type
            prop = next((p for p in self.obj.properties if p.api_name == node.args[0].attr), None)
            if prop is None or canonical_type(prop.data_type) not in ("date", "datetime"):
                raise unavailable("date_value 仅支持已声明的日期属性")
            key = ("日期", f"值{len(self.dates)}")
            self.dates[key] = column
            self.references[key], self.labels[key] = None, self.column_labels[column]
            return ast.Attribute(ast.Name(key[0], ast.Load()), key[1], ast.Load())
        if isinstance(node.func, ast.Name) and node.func.id == "related":
            spec = self.relation_specs.get(ast.dump(node))
            if spec is None:
                raise unavailable("关联读取缺少已发布关系或权限绑定")
            column, _, label = spec
            self.columns[column] = self.gov.table.c[column]
            key = ("关联", f"值{len(self.relation_calls)}")
            self.relation_calls[key] = spec
            self.references[key], self.labels[key] = None, label
            return ast.Attribute(ast.Name(key[0], ast.Load()), key[1], ast.Load())
        if isinstance(node.func, ast.Name) and node.func.id == "rule_fn":
            return self.function_reference(node, node)
        if (
            self.event_fields is not None
            or not isinstance(node.func, ast.Name)
            or node.func.id not in ("hours_since", "minutes_since")
            or len(node.args) != 1
            or node.keywords
        ):
            raise unavailable("该规则函数尚未绑定真实执行口径（不支持指标、prev、wow、跨对象查询）")
        column = self.column(node.args[0])
        key = ("计算", f"时长{len(self.times)}")
        self.times[key] = (column, 3600 if node.func.id == "hours_since" else 60)
        self.references[key] = None
        self.labels[key] = (
            f"距{self.column_labels[column]}（{'小时' if node.func.id == 'hours_since' else '分钟'}）"
        )
        return ast.Attribute(ast.Name(key[0], ast.Load()), key[1], ast.Load())

    def visit_Subscript(self, node):  # noqa: N802
        from app.modules.functions.output_paths import access
        parsed = access(node)
        if parsed is None:
            raise unavailable("下标仅用于固定函数合同的标量返回路径")
        return self.function_reference(node, parsed[0])

    def function_reference(self, selection, call):
        spec = self.function_specs.get(ast.dump(selection))
        if spec is None:
            raise unavailable("固定函数版本或返回路径没有安全绑定")
        inputs = []
        for arg in call.args[2:]:
            if isinstance(arg, ast.Constant):
                inputs.append(("literal", arg.value))
            else:
                ref = self.visit(arg)
                if not isinstance(ref, ast.Attribute) or not isinstance(ref.value, ast.Name):
                    raise unavailable("函数输入字段无效")
                inputs.append(("reference", (ref.value.id, ref.attr)))
        key = ("函数", f"值{len(self.function_calls)}")
        self.function_calls[key] = (spec, inputs)
        suffix = ".".join(spec[0].get("_outputPath", []))
        self.references[key], self.labels[key] = None, f"函数 {call.args[0].value} {call.args[1].value} {suffix}".strip()
        return ast.Attribute(ast.Name(key[0], ast.Load()), key[1], ast.Load())

    def visit_Attribute(self, node):
        if self.event_fields is not None:
            root, parts = node, []
            while isinstance(root, ast.Attribute):
                parts.insert(0, root.attr)
                root = root.value
            path = ".".join(parts)
            if (
                not isinstance(root, ast.Name)
                or root.id not in ("event", "事件")
                or path not in self.event_fields
            ):
                raise unavailable("历史回放只支持已声明的事件载荷字段；缺少历史对象/生命周期上下文")
            key = (root.id, path)
            self.references[key] = path
            self.labels[key] = self.event_fields[path]
            return ast.Attribute(root, path, ast.Load())
        else:
            column = self.column(node)
            key = (node.value.id, node.attr)
            self.references[key] = column
            self.labels[key] = self.column_labels[column]
        return node

    async def run(self, row, at):
        refs = {}
        for key, column in self.references.items():
            if key in self.function_calls or key in self.relation_calls:
                continue
            if key in self.dates:
                column = self.dates[key]
                refs[key] = date_number(row.get(f"__object__.{column}" if self.event_fields is not None else column))
                continue
            if key in self.times:
                column, seconds = self.times[key]
                value = row.get(column)
                if value is not None and (not isinstance(value, datetime) or value.tzinfo is None):
                    raise Unavailable("时间字段缺少时区，不能推算时长")
                refs[key] = (at - value).total_seconds() / seconds if value is not None else None
                continue
            value = row.get(column)
            if self.event_fields is not None:
                try:
                    value = row[column] if column.startswith("__object__.") else payload_value(row, column, self.event_payload_fields)
                except KeyError:
                    raise Unavailable(f"原始载荷缺少字段 {column}") from None
            refs[key] = (
                value.value
                if isinstance(value, Enum)
                else float(value)
                if isinstance(value, Decimal) and self.condition_semantics == 1
                else value
            )
        for key, (column, values, _) in self.relation_calls.items():
            source = row.get(f"__object__.{column}") if self.event_fields is not None else row.get(column)
            if source not in values:
                raise Unavailable("关联对象不存在、不可见或尚未绑定")
            refs[key] = values[source]
        from app.modules.functions.executor import invoke_snapshot
        for key, ((snapshot, names), inputs) in self.function_calls.items():
            values = {name: (refs[value] if kind == "reference" else value) for name, (kind, value) in zip(names, inputs, strict=True)}
            try:
                async def calculate(snap=snapshot, args=values):
                    from app.common.source_read import snapshot as read_source_snapshot
                    fn_session = snap.get("_session")
                    origin = dict(fn_session.info.get("function_origin") or {}) if fn_session is not None else {}
                    if fn_session is not None and any(kind == "reference" for kind, _ in inputs):
                        source_read = read_source_snapshot(fn_session)
                        if source_read:
                            origin["sourceRead"] = source_read
                    return await invoke_snapshot(snap, args, ontology_id=snap["_ontologyId"],
                                                 code=snap["_functionCode"], version=snap["_functionVersion"],
                                                 session=fn_session, user=snap.get("_user"), origin=origin or None)
                from app.modules.functions.output_paths import project
                output = await self.function_budget.run(calculate)
                refs[key] = project(output, snapshot, snapshot.get("_outputPath", []))
            except AppError as exc:
                if exc.code in {"FUNCTION_RULE_LIMIT", "FUNCTION_INVOCATION_LOG_UNAVAILABLE"}:
                    raise
                raise Unavailable(f"固定函数执行失败：{exc.message}") from None
        matched = evaluate(self.source, refs, semantics=2) if self.condition_semantics == 2 else evaluate(self.source, refs)

        def display(value):
            return (
                f"{value:.2f}".rstrip("0").rstrip(".")
                if isinstance(value, float)
                else "空"
                if value is None
                else str(value)[:120]
            )

        displayed = dict(refs)
        for key, column in self.dates.items():
            raw = row.get(f"__object__.{column}" if self.event_fields is not None else column)
            displayed[key] = display_time(raw, "timestamp")
        values = " · ".join(f"{self.labels[key]}：{display(value)}" for key, value in displayed.items())
        return matched, values


async def native_rule_rows(session, user, obj, governed, columns, *, identity=None, title=None, identities=None):
    """Read bounded rule inputs through the governed native adapter and its field/row policy."""
    from sqlalchemy.dialects import postgresql
    from app.common.object_identity import primary_column
    from app.common.sql_guard import run_guarded

    primary = primary_column(obj, governed)
    if primary.name != "_id" or governed.row_identity != "_id":
        raise unavailable("Elasticsearch 规则需要明确的公开_id主键映射")
    if identity is not None and (not isinstance(identity, str) or not identity or len(identity) > 64 or "\x00" in identity):
        raise unavailable("规则目标须为真实对象编号")
    names = set(columns)
    if title:
        names.add(title)
    if names & {"__identity", "__row_id", "_identity_unique"}:
        raise unavailable("规则输入属性与内部结果字段冲突，请调整对象映射")
    selected = [governed.table.c[name] for name in sorted(names)]
    statement = select(*selected, primary.label("__row_id"), primary.label("__identity"))
    if identity is not None:
        statement = statement.where(primary == identity)
    if identities is not None:
        statement = statement.where(primary.in_(identities))
    statement = statement.limit(2 if identity is not None else 10001)
    dialect = postgresql.dialect()
    dialect._backslash_escapes = False
    sql = str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    rows = [dict(row) for row in (await run_guarded(None, sql, user, session=session)).mappings().all()]
    if identity is not None and len(rows) != 1:
        raise unavailable("规则目标不存在、不唯一或超出当前用户授权范围")
    for row in rows:
        code = row.get("__identity")
        if not isinstance(code, str) or not code or len(code) > 64 or "\x00" in code:
            raise unavailable("Elasticsearch 对象编号必须是非空、无NUL且不超过64字的文本，当前编号无法保存为规则命中身份")
        row["_identity_unique"] = True  # An index document's _id is its unique native identity.
    return rows


@batch_invocations
async def evaluate_target(session, user, definition, identity, *, event=None, snapshot=None, at=None):
    """Read one authorized business identity; never create hits, alerts or actions."""
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity as resource_identity
    await enforce(session, user, [resource_identity("rule", definition.get("id"))], "execute", unmasked=True)
    from app.modules.delivery.collections import contains
    if not await contains(session, user, (definition.get("trigger") or {}).get("collection"), definition["objKind"], identity):
        return False
    if event is not None:
        from app.modules.governance.dynamic_guard import event_payload
        await event_payload(session, user, event)
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.integration.action_edits import existing_row

    obj = await session.scalar(select(ObjectType).where(ObjectType.code == definition["objKind"], ObjectType.status == ObjectStatus.published))
    await ensure_governed_tables(session)
    matches = [g for g in governed_tables(require_ontology_id(session), session).values() if obj and g.object_type == obj.code and g.inherit is None]
    if len(matches) != 1:
        raise unavailable("规则目标没有唯一的受控对象映射")
    gov = matches[0]
    native = getattr(gov, "storage_kind", None) == "elasticsearch"
    row = None if native else dict(await existing_row(session, user, obj, gov, identity, lock=False))
    tree, at = parse_expression(definition.get("expr", "")), at or now()
    if event is None:
        from app.modules.dynamic.metric_rules import bind_metrics
        expression = await bind_metrics(session, user, tree, obj, gov, at, (definition.get("trigger") or {}).get("timezone", get_settings().display_tz), object_identity=identity, source_row=row)
        if native:
            row = (await native_rule_rows(session, user, obj, gov, expression.columns, identity=identity))[0]
        row["__identity"] = identity
        return (await expression.run(row, at))[0]
    from app.modules.dynamic.event_rule_runtime import bind_event_expression
    from app.modules.event.schemas import FieldOut
    fields = [FieldOut.model_validate(field) for field in event.definition_snapshot.get("payload", [])]
    expression = await bind_event_expression(
        session, user, tree, field_paths(fields), snapshot or {}, event.definition_snapshot, obj, gov,
        event.occurred_at, (definition.get("trigger") or {}).get("timezone", get_settings().display_tz),
        object_identity=identity, source_row=row,
    )
    if native:
        row = (await native_rule_rows(session, user, obj, gov, expression.columns, identity=identity))[0]
    inputs = {**event.payload, **{f"__object__.{column}": row[column] for column in expression.columns}}
    return (await expression.run(inputs, event.occurred_at))[0]


@batch_invocations
async def run_rule(session, user, base, definition, body, *, internal=False, object_ids=None, event_ids=None):
    from app.common.source_read import capture, snapshot

    with capture(session):
        result = await _run_rule(session, user, base, definition, body, internal=internal, object_ids=object_ids, event_ids=event_ids)
        source_read = snapshot(session)
    if source_read:
        result["sourceRead"] = source_read
        for match in result.get("_matches", []):
            match["sourceRead"] = source_read
    return result


async def _run_rule(session, user, base, definition, body, *, internal=False, object_ids=None, event_ids=None):
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity as resource_identity
    await enforce(session, user, [resource_identity("rule", definition.get("id"))], "execute", unmasked=True)
    obj = await session.scalar(
        select(ObjectType).where(
            ObjectType.code == definition["objKind"], ObjectType.status == ObjectStatus.published
        )
    )
    from app.common.sql_guard import ensure_governed_tables

    await ensure_governed_tables(session)
    gov = next(
        (
            g
            for g in governed_tables(require_ontology_id(session), session).values()
            if obj and g.object_type == obj.code and g.inherit is None
        ),
        None,
    )
    if obj is None or gov is None or gov.row_identity not in gov.table.c:
        raise unavailable("规则对象尚未唯一映射可按权限读取的受控业务表")
    from sqlalchemy import String, cast
    from app.common.object_identity import primary_column, property_column, row_identity_column, row_source, source_columns
    table = row_source(gov)
    row_id = row_identity_column(gov, table)
    identity = cast(table.c[primary_column(obj, gov).name], String)
    scope_columns = source_columns(gov, table)
    scope = anchor_scope(user, definition, body)
    at, expected_digest = read_anchor(body.anchor, scope, now())
    trigger = definition.get("trigger") or {}
    collection_ids = None
    if trigger.get("collection") is not None:
        from app.modules.delivery.collections import identities
        _, collection_ids = await identities(session, user, trigger["collection"], obj.code)
    if object_ids is not None:
        collection_ids = [value for value in object_ids if collection_ids is None or value in collection_ids]
    tree = selected_expression(base, definition)
    event_filter = None
    expression = None
    event_budget = None
    if body.mode == "snapshot":
        if trigger.get("kind") != "定时":
            raise unavailable("事件规则需要原始事件载荷，请选择历史事件回放")
        from app.modules.dynamic.metric_rules import bind_metrics

        expression = await bind_metrics(
            session, user, tree, obj, gov, at, trigger.get("timezone", get_settings().display_tz)
        )
        title = next(
            (
                column.name
                for p in obj.properties
                if p.is_title
                and not p.is_sensitive
                and p.visibility != "hidden"
                and (column := property_column(p, gov)) is not None
            ),
            None,
        )
        if getattr(gov, "storage_kind", None) == "elasticsearch":
            rows = await native_rule_rows(session, user, obj, gov, expression.columns, title=title, identities=collection_ids)
        else:
            columns = {name: table.c[column.name] for name, column in expression.columns.items()}
            columns.update({"__row_id": row_id.label("__row_id"), "__identity": identity.label("__identity")})
            unique_codes = select(identity).group_by(identity).having(func.count() == 1)
            if gov.projection is not None:
                unique_codes = unique_codes.where(table.c[gov.scope_column] == user.ontology_id)
            columns["_identity_unique"] = identity.in_(unique_codes).label("_identity_unique")
            if title:
                columns[title] = table.c[title]
            statement = await apply_row_filter(
                select(*columns.values()).order_by(row_id), user, obj.code, scope_columns, gov.links
            )
            if gov.projection is not None:
                statement = statement.where(table.c[gov.scope_column] == user.ontology_id)
            if collection_ids is not None:
                statement = statement.where(identity.in_(collection_ids))
            rows = (await session.execute(statement.limit(10001))).mappings().all()
            from app.common.source_read import record
            record(session, [{"sourceType": gov.storage_kind, **(getattr(gov, "source_metadata", None) or {}),
                              "objectType": obj.code, "mode": "current-object", "readAt": _fmt_dt_seconds(now())}])
            rows = [dict(row) for row in rows]
        for row in rows:
            for column, values, _label in expression.bindings.values():
                row[column] = values.get(row["__identity"])
        candidates = [
            (row["__row_id"], row["__identity"], str(row[title]) if title else row["__identity"], at, row) for row in rows
        ]
        note = "按当前可见对象数据计算条件；不重建历史状态、不模拟调度，不计算新增/减少命中或冷却去重。"
    else:
        if trigger.get("kind") != "事件":
            raise unavailable("定时规则缺少历史对象快照，无法还原过去；可选择当前数据推演")
        event_type = await session.scalar(
            select(EventType).where(
                EventType.code == trigger.get("eventId"), EventType.retired_release_id.is_(None)
            )
        )
        if event_type is None or event_type.status.value == "草稿":
            raise unavailable("订阅事件类型不存在或尚未发布")
        fields = field_paths(event_type.payload)
        from app.modules.governance.dynamic_guard import event_fields
        await event_fields(session, user, event_type.code, event_type.payload)
        from app.modules.dynamic.event_rule_runtime import bind_event_expression
        from app.modules.versioning.repo import ReleaseRepo

        release = await ReleaseRepo(session).latest()
        filter_text = trigger.get("filter")
        event_filter = None
        if filter_text and filter_text != "全部":
            # Legacy bare event names are scoped only to fields declared by this event type.
            filter_tree = parse_expression(filter_text.replace("∈", " in ").replace("∉", " not in "))

            class BindFields(ast.NodeTransformer):
                def visit_Name(self, node):
                    return (
                        ast.Attribute(ast.Name("event", ast.Load()), node.id, ast.Load())
                        if node.id in fields
                        else node
                    )

            event_filter = Expression(BindFields().visit(filter_tree), obj, gov, fields, event_payload_fields=event_type.payload)
        from app.common.object_identity import identity_rows, row_identity_column, row_source, source_columns
        visible = None
        if getattr(gov, "storage_kind", None) == "elasticsearch":
            from app.common.auth import row_filter
            from app.modules.governance.policy import plain_reference
            if await row_filter(user, obj.code) is not None or not await plain_reference(session, user, obj.code):
                raise unavailable("Elasticsearch 历史事件回放需要对象全部行和明文引用权限，受限行范围暂不可回放")
        else:
            source = row_source(gov)
            references = identity_rows(gov).subquery()
            authorized_ids = await apply_row_filter(
                select(row_identity_column(gov, source)), user, obj.code, source_columns(gov, source), gov.links
            )
            if gov.projection is not None and gov.scope_column in source.c:
                authorized_ids = authorized_ids.where(source.c[gov.scope_column] == user.ontology_id)
            visible = select(references.c.identity).where(references.c.row_id.in_(authorized_ids))
        statement = (
            select(Event)
            .where(
                Event.event_type_id == event_type.id,
                Event.obj_kind == obj.code,
                Event.occurred_at >= at - timedelta(days=7 if body.range == "7d" else 30),
                Event.occurred_at <= at,
                Event.is_test.is_(False),
            )
            .order_by(Event.occurred_at, Event.id)
        )
        if visible is not None:
            statement = statement.where(Event.object_id.in_(visible))
        if event_ids is not None:
            statement = statement.where(Event.code.in_(event_ids))
        if collection_ids is not None:
            statement = statement.where(Event.object_id.in_(collection_ids))
        from app.modules.governance.dynamic_guard import scope as governance_scope
        statement = await governance_scope(session, user, statement, Event)
        rows = list(await session.scalars(statement.limit(10001)))
        events = {event.id: event for event in rows}
        candidates = [
            (event.id, event.object_id, event.obj_label or event.object_id, event.occurred_at, event.payload)
            for event in rows
        ]
        note = (
            "以所选规则重算保留的真实事件事实；指标按每条事件发生时间和规则时区选择已完成时间桶，"
            "指标、对象属性和关联读取使用当前授权来源，不是事件发生时的历史源快照。"
            "未保留载荷、定义或缺失字段列为无法求值，不模拟历史冷却去重。"
        )
    if len(candidates) > 10000:
        raise unavailable("可见样本超过单次 10000 条上限，请缩小时间或对象权限范围；本次未返回部分结果")
    digest = hashlib.sha256(
        json.dumps(
            [
                (identity, code, label, sample_at, dict(row) if isinstance(row, Mapping) else row)
                for identity, code, label, sample_at, row in candidates
            ],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    if body.mode == "snapshot" and expected_digest and not hmac.compare_digest(expected_digest, digest):
        raise anchor_error("试跑的数据已发生变化，请重新开始试跑；未返回混合分页结果")
    if body.mode == "events" and candidates:
        from app.modules.dynamic.rule_functions import bind_rule_functions
        from app.modules.functions.executor import InvocationBudget
        functions = await bind_rule_functions(session, user, tree)
        remote = any(spec[0].get("runtimeMode") == "remote_http" for spec in functions.values())
        event_budget = InvocationBudget(remote_calls=remote or bool(event_filter and event_filter.has_remote_functions))
        call_count = sum(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "rule_fn"
                         for node in ast.walk(tree))
        event_budget.require_capacity(len(candidates) * (call_count + (len(event_filter.function_calls) if event_filter else 0)))
        if event_filter is not None:
            event_filter.function_budget = event_budget
    matched = unknown = evaluated = filtered = 0
    samples = []
    matches = []
    for candidate_expression in (expression, event_filter):
        if candidate_expression is not None and candidate_expression.has_remote_functions:
            candidate_expression.function_budget.require_capacity(
                len(candidates) * len(candidate_expression.function_calls)
            )
    if expression is not None and event_filter is not None and (expression.has_remote_functions or event_filter.has_remote_functions):
        budget = (expression.function_budget if expression.has_remote_functions
                  else event_filter.function_budget)
        budget.require_capacity(
            len(candidates) * (len(expression.function_calls) + len(event_filter.function_calls))
        )
        expression.function_budget = event_filter.function_budget = budget
    for identity, code, label, sample_at, row in candidates:
        try:
            if row is None:
                raise Unavailable("未保留原始事件载荷，不能从摘要还原")
            if not isinstance(row, Mapping):
                raise Unavailable("原始载荷不是可读取的字段对象")
            if body.mode == "snapshot" and not row.get("_identity_unique"):
                raise Unavailable("业务编号对应多个对象记录，无法唯一定位")
            if body.mode == "events":
                from app.modules.integration.action_edits import existing_row
                from app.modules.governance.dynamic_guard import event_payload
                event = events[identity]
                event_definition = event.definition_snapshot
                if not isinstance(event_definition, dict) or not isinstance(event_definition.get("payload"), list):
                    raise Unavailable("未保留原始事件定义，不能借用当前事件载荷合同")
                if event_definition.get("objKind") != obj.code or event_definition.get("id") != event_type.code:
                    raise Unavailable("原始事件定义没有一致的规则对象身份")
                await event_payload(session, user, event)
                if event_filter and not (await event_filter.run(row, sample_at))[0]:
                    filtered += 1
                    continue
                expression = await bind_event_expression(
                    session, user, tree, fields, release.snapshot if release else {}, event_definition, obj, gov,
                    sample_at, trigger.get("timezone", get_settings().display_tz), object_identity=code,
                )
                expression.function_budget = event_budget
                if expression.columns:
                    source_row = ((await native_rule_rows(session, user, obj, gov, expression.columns, identity=code))[0]
                                  if getattr(gov, "storage_kind", None) == "elasticsearch"
                                  else await existing_row(session, user, obj, gov, code, lock=False))
                    row = {**row, **{f"__object__.{column}": source_row[column] for column in expression.columns}}
                from app.common.source_read import record
                record(session, [{"objectType": obj.code, "mode": "event-payload", "eventId": event.code,
                                  "occurredAt": _fmt_dt_seconds(sample_at), "readAt": _fmt_dt_seconds(now())}])
            hit, values = await expression.run(row, sample_at)
            evaluated += 1
            matched += int(hit)
            if not hit:
                continue
            matches.append({"objId": code, "objLabel": label, "value": values})
            diff = "条件满足（未执行动作）"
        except (Unavailable, AppError) as exc:
            if isinstance(exc, AppError) and exc.code in {"FUNCTION_RULE_LIMIT", "FUNCTION_INVOCATION_LOG_UNAVAILABLE"}:
                raise
            unknown += 1
            values, diff = "—", f"无法求值：{exc}"
        samples.append(
            {
                "key": f"{body.mode}:{identity}",
                "at": _fmt_dt_seconds(sample_at),
                "objKind": obj.code,
                "objId": code,
                "objLabel": label,
                "dims": [],
                "value": values,
                "diff": diff,
            }
        )
    start = (body.page - 1) * body.size
    if body.mode == "events":
        digest = hashlib.sha256(json.dumps([digest, evaluated, unknown, filtered, samples],
                                          sort_keys=True, default=str).encode()).hexdigest()
        if expected_digest and not hmac.compare_digest(expected_digest, digest):
            raise anchor_error("试跑的事件或当前来源计算结果已变化，请重新开始试跑；未返回混合分页结果")
    payload = f"{int(at.timestamp())}.{digest}"
    anchor = None if internal else f"{payload}.{sign_anchor(payload, scope)}"
    return {
        "mode": body.mode,
        "anchor": anchor,
        "ranAt": _fmt_dt_seconds(at),
        "ruleVersion": definition.get("version"),
        "candidates": len(candidates),
        "evaluated": evaluated,
        "unknown": unknown,
        "filtered": filtered,
        "would": matched,
        "actual": None,
        "added": None,
        "removed": None,
        "deduped": None,
        "dedupeReason": "缺少可靠历史基线，未模拟去重",
        "notice": note,
        **({"metricDataMode": "current", "metricAnchor": "event.occurred_at"} if body.mode == "events" else {}),
        "samples": samples[start : start + body.size],
        "total": len(samples),
        "page": body.page,
        "size": body.size,
        **({"_matches": matches} if internal else {}),
    }
