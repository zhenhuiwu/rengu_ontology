"""Version-bound query constraints and explicit edits, derived from guarded SELECTs, never rows."""

import hashlib
import json
import math
import re
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.common.sql_guard import assert_single_select
from app.core.errors import AppError


_ROW_REFERENCE = re.compile(
    r"第\s*[一二三四五六七八九十百\d]+\s*(?:个(?!月|季度|概念)|条|台|件|行|项)|"
    r"^\s*(?:它|这个|那个)(?:呢|怎么样|如何)?[？?。.!！\s]*$"
)


def count_follow_up(question):
    return bool(re.fullmatch(
        r"\s*(?:(?:那么|那|这一批|这批)\s*)?"
        r"(?:(?:还|总共|一共|共有|合计|总计)?有?(?:多少|几)(?:个|条|台|件)?|"
        r"(?:总数|数量)(?:是多少)?)(?:呢|呀|啊|吗)?[？?。.!！\s]*",
        question,
    ))


def is_follow_up(question):
    question = re.sub(r"^\s*(?:那么|那|这一批|这批)\s*", "", question)
    return bool(_ROW_REFERENCE.search(question)) or count_follow_up(question) or bool(
        re.search(
            r"其中|它们|这些|上述|刚才|上一(?:条|轮)|(?:上一次|上次|之前的)(?:查询|结果|问题)|"
            r"继续|仍然|改为|改成|换成|切换为|保持不变|(?:其他|其它|其余)(?:条件|要求)?(?:保持)?不变|(?:其他|其它|其余)条件|"
            r"^(?:只|仅)(?:要|看|取|保留|显示|展示|输出|返回)|"
            r"^(?:按|改按).{1,50}(?:升序|降序|从高到低|从低到高|倒序|排序)|"
            r"(?:门槛|条件|阈值).{0,8}改|按\s*\S.{0,50}(?:分组|汇总)|"
            r"^(?:再|也)(?:看|查|统计)|^(?:只|仅)(?:要|看|取|保留)?\s*前\s*\d+|"
            r"^(?:去年|前年|今年|上月|本月|上周|本周)(?:呢|的呢|怎么样)?[？?。.!！\s]*$|"
            r"^(?:取消|解除|去掉|移除|不要|不限制|不限定|不限).{1,40}$|"
            r".{1,30}(?:阈值|门槛|条件|筛选)(?:不限制|不限定|不限|取消限制)[。.!！\s]*$",
            question,
        )
    )


def session_context(ontology_id, owner_id, scope, caliber):
    return {"ontologyId": ontology_id, "ownerId": owner_id, "scope": scope, "caliber": caliber}


async def runtime_fingerprint(session, user):
    """Hash existing authorization and source contracts, excluding changing row data/watermarks."""
    from app.common.sql_guard import governed_tables
    from app.modules.governance.policy import access_definition
    from app.modules.qa.page_execution import fingerprint

    bindings = governed_tables(user.ontology_id, session)
    permission = await fingerprint(session, user) if bindings else None
    if bindings:
        bindings = governed_tables(user.ontology_id, session)
    value = {
        "schemaVersion": 2,
        "permission": permission if bindings else None,
        "roles": sorted(getattr(user, "roles", [])),
        "purpose": session.info.get("data_purpose"),
        "sourceContracts": source_signature(session, bindings),
        "composition": session.info.get("object_compositions", {}),
        "governance": await access_definition(session, user),
    }
    if not bindings or getattr(user, "api_scopes", None) is not None:
        value["principal"] = {name: getattr(user, name, None) for name in (
            "id", "ontology_id", "tenant_id", "func", "attrs", "is_ontology_admin", "is_service_account",
            "ontology_role", "ontology_ids", "service_account_id", "api_key_prefix", "api_scopes",
            "action_allowlist", "event_allowlist", "function_allowlist",
        )}
        value["zones"] = sorted(getattr(user, "zones", []))
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def source_signature(session, bindings):
    marker = session.info.get("governance_relations")
    cached = session.info.get("qa_source_signature")
    if marker is not None and cached is not None and cached[0] is marker:
        return cached[1]
    value = {
        name: {
            "object": binding.object_type,
            "sql": binding.source_sql,
            "storage": binding.storage_kind,
            "columns": {key: str(column.type) for key, column in binding.columns.items()},
            "projection": sorted(binding.projection) if binding.projection is not None else None,
            "scope": binding.scope_column,
            "identity": binding.row_identity,
        }
        for name, binding in bindings.items()
    }
    result = hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()
    if marker is not None:
        session.info["qa_source_signature"] = marker, result
    return result


def _matching_turn(turn, conversation, release, ontology_id, expected, runtime):
    return (
        not getattr(turn, "is_seed", True)
        and getattr(getattr(turn, "status", None), "value", getattr(turn, "status", None)) == "done"
        and getattr(turn, "session_id", None) == conversation.id
        and getattr(turn, "ontology_id", None) == ontology_id
        and getattr(turn, "release_id", None) == release.id
        and getattr(turn, "answered_ver", None) == release.ver
        and isinstance(getattr(turn, "sem_plan", None), dict)
        and turn.sem_plan.get("conversation") == expected
        and (runtime is None or turn.sem_plan.get("runtime") == runtime)
    )


def explicit_reset(question):
    return isinstance(question, str) and bool(re.search(
        r"(?:^|[，,。；;！？!?\n])\s*(?:(?:我们|我想|现在|接下来|请)\s*)*"
        r"(?:(?:换(?:个|一个)|新的?|另一个)(?:问题|话题)|重新开始|开始新(?:的)?(?:问题|话题))"
        r"(?=$|[\s，,。；;：:！？!?])",
        question.strip(),
    ))


def history_turns(conversation, release, ontology_id, owner_id, *, runtime=None, stop_at_reset=True, include_workbench=False):
    """Keep hard trust boundaries; task sources additionally stop at the committed task reset."""
    if (release is None or release.ontology_id != ontology_id or conversation.ontology_id != ontology_id
            or conversation.owner_id != owner_id):
        return
    expected = session_context(ontology_id, owner_id, conversation.scope, conversation.caliber)
    for turn in reversed(conversation.turns):
        workbench = (turn.sem_plan or {}).get("workbench") if isinstance(turn.sem_plan, dict) else None
        if (getattr(turn.kind, "value", turn.kind) == "system" and isinstance(workbench, dict)
                and workbench.get("schemaVersion") == 1 and isinstance(workbench.get("clientMessageId"), str)
                and turn.session_id == conversation.id and turn.ontology_id == ontology_id
                and not turn.is_seed and getattr(turn.status, "value", turn.status) == "done"):
            if include_workbench and _matching_turn(turn, conversation, release, ontology_id, expected, runtime):
                yield turn
            if stop_at_reset and turn.sem_plan.get("contextReset") is True:
                break
            continue
        if (getattr(turn.kind, "value", turn.kind) == "system"
                or not _matching_turn(turn, conversation, release, ontology_id, expected, runtime)):
            break
        yield turn
        if stop_at_reset and turn.sem_plan.get("contextReset") is True:
            break


def neutral_turn(turn):
    answer = (getattr(turn, "snapshot", None) or {}).get("answer") or {}
    return (getattr(turn.kind, "value", turn.kind) == "answer" and not getattr(turn, "sql_text", None)
            and answer.get("card") not in ("action", "rule", "clarify")
            and (answer.get("card") == "text" or isinstance(answer.get("definition"), dict)))


def previous_metric(conversation, release, ontology_id, owner_id, *, runtime=None):
    """Only a completed, context-bound metric execution can be a continuation source."""
    if runtime is None:
        return None
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=runtime):
        if neutral_turn(turn):
            continue
        execution = turn.sem_plan.get("metricExecution")
        if (getattr(turn.kind, "value", turn.kind) not in ("answer", "empty")
                or not isinstance(execution, dict) or execution.get("kind") != "metric-query-v1"
                or not isinstance(execution.get("body"), dict) or not isinstance(execution.get("manifestDigest"), str)):
            return None
        return {**execution, "sourceTurnId": turn.code}
    return None


def metric_manifest_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def metric_body(body):
    return {key: body.get(key, default) for key, default in (
        ("metrics", []), ("dimensions", []), ("filters", []), ("time", None), ("versions", None))}


def metric_context(previous, body, manifest):
    """Validate the complete model plan and its explicitly declared changes."""
    from app.modules.qa.semantic import query_body

    def invalid(message):
        raise AppError(message, code="QA_CONTEXT_INVALID", status_code=422)
    query_body({"metric": body})
    context = body.get("context")
    if context == {"mode": "new", "sourceTurnId": None}:
        return {k: v for k, v in body.items() if k != "context"}, None
    if not isinstance(context, dict) or set(context) != {"mode", "sourceTurnId", "changed", "removedFilters", "replacedFilters"} or context.get("mode") != "continue":
        invalid("指标查询须声明新任务，或声明续问来源及修改字段")
    if not previous or context["sourceTurnId"] != previous["sourceTurnId"]:
        invalid("指标续问来源不是当前可信的成功轮次")
    if metric_manifest_digest(manifest) != previous["manifestDigest"]:
        invalid("指标定义已变化，请重新明确完整查询")
    changed = context["changed"]
    fields = {"metrics", "dimensions", "filters", "time", "versions"}
    if not isinstance(changed, list) or any(not isinstance(k, str) or k not in fields for k in changed) or len(set(changed)) != len(changed):
        invalid("指标修改字段声明无效")
    defaults = {"metrics": [], "dimensions": [], "filters": [], "time": None, "versions": None}
    if any(k not in body for k in fields):
        invalid("指标续问必须提供完整指标、维度、过滤、时间和版本")
    removed, replaced = context["removedFilters"], context["replacedFilters"]
    if any(not isinstance(items, list) or any(not isinstance(item, str) or not item for item in items)
           or len(set(items)) != len(items) for items in (removed, replaced)) or set(removed) & set(replaced):
        invalid("筛选取消和替换必须声明唯一维度")
    old_filters = previous["body"].get("filters") or []
    new_filters = body["filters"]
    old_dims = {item["dimension"] for item in old_filters}
    new_dims = {item["dimension"] for item in new_filters}
    if ((set(removed) | set(replaced)) - old_dims or set(removed) & new_dims or set(replaced) - new_dims
            or ((removed or replaced) and "filters" not in changed)):
        invalid("筛选取消或替换声明与完整筛选不一致")
    encoded_filters = {json.dumps(item, sort_keys=True, ensure_ascii=False) for item in new_filters}
    if any(json.dumps(item, sort_keys=True, ensure_ascii=False) not in encoded_filters
           and item["dimension"] not in set(removed) | set(replaced) for item in old_filters):
        invalid("未明确取消或替换的筛选必须保留")
    for key in fields - set(changed):
        if json.dumps(body[key], sort_keys=True, ensure_ascii=False) != json.dumps(previous["body"].get(key, defaults[key]), sort_keys=True, ensure_ascii=False):
            invalid("未声明修改的指标条件必须与来源一致")
    return {k: v for k, v in body.items() if k != "context" and v is not None}, previous["sourceTurnId"]


def pending_clarification(conversation, release, ontology_id, owner_id, *, runtime=None):
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=runtime):
        if neutral_turn(turn):
            continue
        pending = turn.sem_plan.get("pending")
        answer = (getattr(turn, "snapshot", None) or {}).get("answer") or {}
        if (getattr(turn.kind, "value", turn.kind) != "answer" or turn.sql_text
                or answer.get("card") != "clarify" or (answer.get("clarify") or {}).get("context") == "action"
                or not isinstance(pending, dict) or pending.get("kind") != "query-clarification-v1"
                or not isinstance(pending.get("question"), str) or len(pending["question"]) > 1000):
            return None
        return pending
    return None


def clarification_question(question, pending):
    """Only an explicit continuation or a displayed choice resumes the pending user question."""
    if not pending or explicit_reset(question) or re.search(
        r"动作|确认卡|执行|提交|更新|设置|设为", question
    ):
        return question
    choices = pending.get("options") or []
    selected = any(question.strip(" ，,。？?！!") == choice for choice in choices)
    if not selected and pending.get("sourceTurnId") and (count_follow_up(question) or re.search(
        r"改成|改为|换成|调整为|切换为|取消|解除|去掉|移除|不要|不限制|不限定|不限|"
        r"^(?:只|仅)(?:要|看|取|保留|显示|展示|输出|返回)|^(?:只|仅)\s*前\s*\d+|"
        r"^(?:按|改按).{1,50}(?:升序|降序|从高到低|从低到高|倒序|排序|分组|汇总)", question
    )):
        return question
    if not selected and (not is_follow_up(question) or re.search(r"^(?:再|也)(?:看|查|统计)", question)):
        return question
    merged = pending["question"] + "；本轮补充：" + question
    return merged if len(merged) <= 1000 else question


def previous_query(conversation, release, ontology_id, owner_id, *, runtime=None):
    if (
        release is None
        or release.ontology_id != ontology_id
        or conversation.ontology_id != ontology_id
        or conversation.owner_id != owner_id
    ):
        return None
    expected = session_context(ontology_id, owner_id, conversation.scope, conversation.caliber)
    pending = pending_clarification(conversation, release, ontology_id, owner_id, runtime=runtime)
    source = pending.get("sourceTurnId") if pending else None
    if pending and not source:
        return None
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=runtime):
        if neutral_turn(turn):
            continue
        if source and getattr(turn, "code", None) != source:
            prior_pending = turn.sem_plan.get("pending") or {}
            answer = (getattr(turn, "snapshot", None) or {}).get("answer") or {}
            if (answer.get("card") == "clarify" and not getattr(turn, "sql_text", None)
                    and (answer.get("clarify") or {}).get("context") != "action"
                    and prior_pending.get("kind") == "query-clarification-v1"
                    and prior_pending.get("sourceTurnId") == source):
                continue
            return None
        kind = getattr(turn.kind, "value", turn.kind)
        if kind == "system":
            return None
        if kind not in ("answer", "empty") or not turn.sql_text:
            return None
        if not isinstance(turn.sem_plan, dict):
            return None
        proof = turn.sem_plan.get("execution")
        recorded = turn.sem_plan.get("conversation")
        if (
            not _matching_turn(turn, conversation, release, ontology_id, expected, runtime)
            or not isinstance(proof, dict)
            or proof.get("kind") != "guarded-sql-v1"
            or proof.get("sql") != turn.sql_text
            or proof.get("releaseId") != release.id
            or proof.get("releaseVer") != release.ver
            or proof.get("scope") != conversation.scope
            or recorded != expected
            or not isinstance(turn.question, str)
            or len(turn.question) > 500
            or len(turn.sql_text) > 12000
        ):
            return None
        try:
            tree = assert_single_select(turn.sql_text)
            if not tree.find(exp.Table):
                return None
        except AppError:
            return None
        saved = turn.sem_plan.get("constraints")
        sql = turn.sql_text
        if tree.find(exp.CurrentDate, exp.CurrentTimestamp):
            from zoneinfo import ZoneInfo

            from app.core.config import get_settings

            anchor = getattr(turn, "asked_at", None)
            if anchor is None or anchor.tzinfo is None:
                return None
            freeze_clock(tree, anchor.astimezone(ZoneInfo(get_settings().display_tz)))
            sql = tree.sql(dialect="postgres")
        return {
            "question": turn.question,
            "sql": sql,
            "source": {
                "turnId": getattr(turn, "code", None),
                "releaseId": release.id,
                "releaseVer": release.ver,
            },
            "time": saved.get("time") if isinstance(saved, dict) else None,
            "nativeSqlSemantics": deepcopy(turn.sem_plan.get("nativeSqlSemantics")),
        }
    return None


def _and_terms(node):
    if isinstance(node, exp.Paren):
        return _and_terms(node.this)
    if isinstance(node, exp.And):
        return [*_and_terms(node.this), *_and_terms(node.expression)]
    return [node]


def _select(tree):
    if not isinstance(tree, exp.Select) or tree.find(exp.Subquery, exp.CTE, exp.Union):
        raise AppError(
            "上一查询包含子查询或集合运算，请明确本轮完整筛选条件",
            code="QA_CONTEXT_UNSUPPORTED",
            status_code=422,
        )
    return tree


def _aliases(tree):
    return {
        alias: source.name
        for scope in traverse_scope(tree)
        for alias, (_, source) in scope.selected_sources.items()
        if isinstance(source, exp.Table)
    }


def _output_projection(tree, name):
    outputs = [item for item in tree.expressions if isinstance(item, exp.Alias)]
    selected = [item for item in outputs if item.alias == name]
    if len(selected) != 1:
        return None

    def postgres_name(item):
        alias = item.args["alias"]
        return alias.name if alias.args.get("quoted") else alias.name.lower()

    actual = postgres_name(selected[0])
    return selected[0] if sum(postgres_name(item) == actual for item in outputs) == 1 else None


def _canonical(node, aliases, outputs=()):
    node = node.copy()
    tables = set(aliases.values())
    for column in node.find_all(exp.Column):
        if not column.table and column.name in outputs:
            continue
        table = (
            aliases.get(column.table, column.table)
            if column.table
            else next(iter(tables))
            if len(tables) == 1
            else None
        )
        if not table:
            raise AppError(
                "历史筛选属性所属对象不唯一，请明确本轮完整条件",
                code="QA_CONTEXT_UNSUPPORTED",
                status_code=422,
            )
        column.set("table", exp.to_identifier(table))
    return node


def _calculation_shape(tree):
    aliases = _aliases(tree)

    def canonical(node):
        if node is None:
            return None
        node = _canonical(node, aliases)
        for identifier in node.find_all(exp.Identifier):
            if not identifier.args.get("quoted"):
                identifier.set("this", identifier.name.lower())
            identifier.set("quoted", True)
        return node.sql(dialect="postgres", comments=False)

    return {
        "select": [canonical(item.this if isinstance(item, exp.Alias) else item) for item in tree.expressions],
        **{key: [canonical(item) for item in value] if isinstance(value, list) else canonical(value)
           for key in ("group", "having", "distinct", "windows", "qualify", "offset")
           for value in [tree.args.get(key)]},
    }


def constraints(sql, *, time_columns=(), time_provenance=None):
    tree = _select(assert_single_select(sql))
    aliases = _aliases(tree)
    where = tree.args.get("where")
    limit = tree.args.get("limit")
    # FETCH stores count separately from LIMIT; an omitted FETCH count means one row.
    limit_count = limit.args.get("count") if isinstance(limit, exp.Fetch) else limit.expression if limit is not None else None
    if limit is not None and limit_count is None and not isinstance(limit, exp.Fetch):
        raise AppError("查询行数限制不完整，请明确本轮前N要求", code="QA_CONTEXT_UNSUPPORTED", status_code=422)
    filters = []
    field_aliases = {}
    for projection in tree.expressions:
        if isinstance(projection, exp.Alias) and isinstance(projection.this, exp.Column):
            column = _canonical(projection.this, aliases)
            field_aliases.setdefault(f"{column.table}.{column.name}", []).append(projection.alias)
    for item in _and_terms(where.this) if where else []:
        canonical = _canonical(item, aliases)
        columns = sorted({f"{c.table}.{c.name}" for c in canonical.find_all(exp.Column)})
        filters.append({"sql": canonical.sql(dialect="postgres"), "columns": columns})
    return {
        "kind": "query-constraints-v2",
        "objects": sorted(set(aliases.values())),
        "filters": filters,
        "fieldAliases": field_aliases,
        "shape": {
            "select": [_canonical(item, aliases).sql(dialect="postgres") for item in tree.expressions],
            "group": tree.args.get("group").sql(dialect="postgres") if tree.args.get("group") else None,
            "having": tree.args.get("having").sql(dialect="postgres") if tree.args.get("having") else None,
            "order": tree.args.get("order").sql(dialect="postgres") if tree.args.get("order") else None,
            "limit": limit_count.this if limit_count is not None else "1" if isinstance(limit, exp.Fetch) else None,
        },
        "time": {
            "columns": sorted(
                {c for item in filters for c in item["columns"] if c.rsplit(".", 1)[-1] in time_columns}
            ),
            "provenance": time_provenance or {"kind": "guarded-select"},
        },
    }


def saved_constraints(sql, *, time_columns=(), time_provenance=None):
    try:
        return constraints(sql, time_columns=time_columns, time_provenance=time_provenance)
    except AppError as exc:
        return {"kind": "unsupported-query-shape", "reason": exc.code}


def freeze_clock(tree, at):
    """Persist the same application time anchor used for this SELECT; later turns cannot roll it."""
    for node in list(tree.find_all(exp.CurrentDate, exp.CurrentTimestamp)):
        value = at.date().isoformat() if isinstance(node, exp.CurrentDate) else at.isoformat()
        node.replace(
            exp.cast(
                exp.Literal.string(value), "DATE" if isinstance(node, exp.CurrentDate) else "TIMESTAMPTZ"
            )
        )


def _word_pattern(word):
    escaped = re.escape(word)
    if re.fullmatch(r"[\w.-]+", word, re.ASCII):
        return r"(?<![A-Za-z0-9_])" + escaped + r"(?![A-Za-z0-9_])"
    return escaped


def _mentions(question, word):
    if not isinstance(word, str) or len(word.strip()) < 2:
        return False
    return bool(re.search(_word_pattern(word), question, re.I))


def _field_question(question, field, fields):
    """Prefer a longer declared property label over its substring on another field."""
    masked = list(question)
    key = field["table"], field["column"]
    for other in fields:
        if (other["table"], other["column"]) == key:
            continue
        for word in other["words"]:
            if not isinstance(word, str) or len(word) < 2:
                continue
            if not any(
                isinstance(own, str) and 2 <= len(own) < len(word) and _mentions(word, own)
                for own in field["words"]
            ):
                continue
            for match in re.finditer(_word_pattern(word), question, re.I):
                masked[match.start() : match.end()] = " " * (match.end() - match.start())
    return "".join(masked)


def _comparison(op):
    if op in ("不低于", "不小于", "不少于", "至少", "大于等于", ">="):
        return "gte"
    if op in ("不高于", "不大于", "至多", "小于等于", "<="):
        return "lte"
    if op in ("大于", "高于", "超过", ">"):
        return "gt"
    if op in ("小于", "低于", "<"):
        return "lt"
    return "ne" if op in ("不等于", "!=") else "eq"


def _numeric_predicate(node):
    operators = {exp.EQ: "eq", exp.NEQ: "ne", exp.GT: "gt", exp.GTE: "gte", exp.LT: "lt", exp.LTE: "lte"}
    op = operators.get(type(node))
    if op is None:
        return None
    column, literal = node.this, node.expression
    if isinstance(literal, exp.Column):
        column, literal = literal, column
        op = {"gt": "lt", "gte": "lte", "lt": "gt", "lte": "gte"}.get(op, op)
    if not isinstance(column, exp.Column) or not column.table:
        return None
    sign = -1 if isinstance(literal, exp.Neg) else 1
    literal = literal.this if sign == -1 else literal
    if not isinstance(literal, exp.Literal) or literal.is_string:
        return None
    try:
        value = Decimal(literal.this) * sign
    except InvalidOperation:
        return None
    return (f"{column.table}.{column.name}", op, value) if value.is_finite() else None


def _predicate_values(node):
    """Comparable scalar constraints; only equality disjunctions have a values representation."""
    if isinstance(node, exp.Paren):
        return _predicate_values(node.this)
    if isinstance(node, (exp.And, exp.Or)):
        left, right = _predicate_values(node.this), _predicate_values(node.expression)
        if left is None or right is None:
            return None
        if isinstance(node, exp.Or):
            if len(left) != 1 or left.keys() != right.keys() or next(iter(left))[1] != "eq":
                return None
            key = next(iter(left))
            return {key: left[key] | right[key]}
        merged = dict(left)
        for key, values in right.items():
            merged[key] = merged[key] & values if key in merged and key[1] == "eq" else merged.get(key, frozenset()) | values
        return merged
    if isinstance(node, exp.Not):
        operand = node.this
        while isinstance(operand, exp.Paren):
            operand = operand.this
        if isinstance(operand, (exp.And, exp.Or)):
            return None  # Combined value sets retain WHERE matches, not SQL's full three-valued logic.
        inner = _predicate_values(operand)
        if inner is None or len(inner) != 1:
            return None
        (field, op), values = next(iter(inner.items()))
        inverse = {"eq": "ne", "ne": "eq", "gt": "lte", "gte": "lt", "lt": "gte", "lte": "gt"}
        return {(field, inverse[op]): values}
    if numeric := _numeric_predicate(node):
        field, op, value = numeric
        return {(field, op): frozenset({("number", value)})}

    def literal(value):
        if isinstance(value, exp.Literal):
            if value.is_string:
                return "string", value.this
            try:
                number = Decimal(value.this)
                return ("number", number) if number.is_finite() else None
            except InvalidOperation:
                return None
        if isinstance(value, exp.Neg):
            inner = literal(value.this)
            return ("number", -inner[1]) if inner is not None and inner[0] == "number" else None
        if isinstance(value, exp.Boolean):
            return "boolean", value.this
        return None

    operators = {exp.EQ: "eq", exp.NEQ: "ne", exp.GT: "gt", exp.GTE: "gte", exp.LT: "lt", exp.LTE: "lte"}
    op = operators.get(type(node))
    column, value_node = node.this, node.expression
    if op is not None and isinstance(value_node, exp.Column):
        column, value_node = value_node, column
        op = {"gt": "lt", "gte": "lte", "lt": "gt", "lte": "gte"}.get(op, op)
    if isinstance(node, exp.Between):
        return _predicate_values(exp.and_(exp.GTE(this=column.copy(), expression=node.args["low"].copy()),
                                         exp.LTE(this=column.copy(), expression=node.args["high"].copy())))
    if not isinstance(column, exp.Column) or not column.table:
        return None
    field = f"{column.table}.{column.name}"
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        return {(field, "ne" if node.args.get("negate") else "eq"): frozenset({("null", None)})}
    if isinstance(node, exp.In):
        values = [literal(value) for value in node.expressions]
        if node.args.get("query") or not values or None in values:
            return None  # IN (..., NULL) does not mean an explicit IS NULL alternative.
        return {(field, "ne" if node.args.get("negate") else "eq"): frozenset(values)}
    value = literal(value_node) if op is not None else None
    return {(field, op): frozenset({value})} if value is not None else None


QUERY_CONTEXT_GUIDE = r'''
【查询理解技能】你负责理解原问题的意图、否定、原因、指代、新话题和本轮明确变更；后端不会按关键词猜语义。本技能查询JSON格式优先于上述SQL代码块输出规则。
查询数据时同一次输出一个JSON，不另输出SQL块：
{"query":{"sql":"SELECT ...","context":{"mode":"new","sourceTurnId":null,"replace":[],"remove":[],"values":[],"shapeChanged":false,"orderChanged":false,"order":[],"group":[],"limit":null,"limitChanged":false,"time":null}}}
所有context字段必须完整，不能混入action/chat/definition等第二种意图。其他意图仍使用各自格式。
用户同时要求查询和动作时先澄清分开处理，不能静默遗漏另一项。
用户明确要求运行当前已发布规则（包括按该规则检查并生成告警）时用{"ruleRun":{"id":"当前rule_runs提供的真实id"}}；后端生成运行确认卡，不要求用户使用“确认卡”术语；不得猜编码。“不要运行、只解释”应definition/chat，不生成运行卡。规则卡只建议，用户确认前不执行。
query_fields是当前允许选择的真实fieldId、canonical表列及type；字段只能逐字选择fieldId，不能猜名字、别名或编码。
previous_query只是可用的可信查询来源，不代表本轮一定延续。完整新问题/明确换话题用mode=new、sourceTurnId=null。
延续用mode=continue且sourceTurnId必须等于previous_query.source.turnId；只声明本轮明确改变的部分，其他要求保留。
replace是替换该字段旧筛选；remove是取消该字段筛选，两者不重叠。
replace中的字段必须用values或time表达本轮最终全部约束，二选一；使用time的字段不得再出现在values。其他字段在values中给出最终全部比较，不是只提交新增的那个比较；后端会整体移除该字段旧筛选。用户未要求取消的区间上下界、排除项都要一并保留，其他字段仍继承。
最小例子（fieldId仅示意，实际须来自query_fields）：旧score>=20且score<=80且score!=50，本轮“下限改为30，其他不变”，则replace=["device.score"]，values=[{"field":"device.score","op":"gte","value":30},{"field":"device.score","op":"lte","value":80},{"field":"device.score","op":"ne","value":50}]，不能只给gte30而丢掉上界或排除项。
values每项只含{field,op,value}，field必须在replace内，op仅eq/ne/gt/gte/lt/lte；value按字段类型给JSON原生值。
不为、!=、<>、除了…以外的含义由你判断为ne，不能因提到某个值就默认eq。原因/背景里的值不是要求，不放入values。
同字段多个eq表示IN的或关系，多个ne表示NOT IN；不同字段和不同比较符按AND。不支持的复杂布尔关系应澄清，不能删条件或扩大范围。
类型合法的AND条件可以形成空集，例如score>=50且score<=45；IN(20,30)并排除20则在逻辑上仍允许30，不能因等值列表与排除项有交集就拒绝。完整保留这些谓词交给只读查询，不由字段校验判断是否有数据。用户明确接受空结果后，按已确认条件查询并报告实际空结果，不能反复澄清、放宽或删除条件；time时间窗本身仍必须start早于end。
shapeChanged在改变展示列、计算表达式、聚合、分组粒度、日期分桶时区或日期表达式、窗口时必须为true；即使物理group字段和输出列名未变，从UTC日改为Asia/Shanghai日也是计算形状改变。纯显示别名或表别名变化不算计算形状改变。group列出新分组字段（无分组为空），生成SQL须准确落实这些要求。continue且shapeChanged=false时SQL必须保持可信上一查询的完整计算形状，不能省略原投影、聚合或分组；SQL与该声明不一致会要求内部修复，不能依赖后端覆盖本轮已生成的新计算语义。
orderChanged=false且order=[]表示继承；true且order=[]表示清排序。每项排序二选一：{field:真实fieldId,desc:布尔,nullsFirst:可选布尔}或{output:当前query.sql中明确SELECT输出别名,desc:布尔,nullsFirst:可选布尔}，不能同时含field/output，不允许任意表达式。按用户要求顺序列出全部主次排序；例如SQL中COUNT(*) AS "文档数"，先文档数降序、再分组字段降序且空值最后，应order=[{output:"文档数",desc:true},{field:真实分组fieldId,desc:true,nullsFirst:false}]，不能漏掉文档数主排序。output仅用于排序，不是可筛选或导航字段。用户明确空值在前/最后时必须填写nullsFirst=true/false并在SQL一致表达；省略则保留本轮SQL同排序表达式同方向的空值位置，没有对应SQL排序时按PostgreSQL默认（降序空值在前、升序空值最后）。聚合使旧排序无意义时显式清除。
limitChanged=false且limit=null表示继承；true且limit=null表示取消前N；true且limit为1..200整数表示设置前N。
time仅用于本轮明确设置时间窗：{field,start,end}，字段必须在replace内且是时间字段，ISO起止为左闭右开；不变时null。时间窗已经表达上下界，不能在values中重复gte/lt。
日期时间必须带明确时区偏移；按用户指定时区，无指定时才用时间锚点时区，不能省略偏移。整日可用YYYY-MM-DD。例如北京时间16点至17点，replace=["device.observed_at"]、values=[]、time={"field":"device.observed_at","start":"2026-11-06T16:00:00+08:00","end":"2026-11-06T17:00:00+08:00"}，SQL也使用同一绝对起止（fieldId和日期仅示意，须来自当前目录与用户要求）。取消时间筛选用remove。缺少明确对象、字段、比较或可靠指代时输出clarify。
pending_clarification是尚未完成的问题，结合原始本轮输入理解补充或替换，不能当作已执行查询。历史回答不证明当前数据。
没有可靠单个对象引用时，“第二个/它”须澄清，不能猜历史结果行。数据事实必须由本轮SQL/指标查询得到，回顾历史用chat。
SQL仍必须是当前公开表列的单条只读SELECT；查询计划不授予权限，也不能推断动作目标或参数。
'''


CLARIFICATION_GUIDE = r'''
【澄清上下文技能】澄清也是一次意图决定，必须同轮声明问题属于哪个任务及准确来源，不能只回文字而丢掉任务。本格式替代上文仅term/question/options的简化示例，不能省略context。
只输出{"clarify":{"term":"待确认项","question":"面向用户的问题","options":["选项"],"context":{"scope":"none","sourceTurnId":null,"sourceCardHash":null}}}。
clarify四个字段与context三个字段必须完整。scope仅action/query/none，不能混用来源，也不能猜编号/hash。
如果澄清当前未执行动作建议的参数/目标，scope=action，sourceTurnId和sourceCardHash必须逐字来自previous_action。
参数类型不符可以澄清，不要改成新action；后续用户给出修正值且未变更动作/设备时仍用actionRevision引用同一建议。
澄清上一查询的延续时scope=query，sourceTurnId逐字来自previous_query.source.turnId，sourceCardHash必须null。
若是新的查询而不延续旧来源，scope=query但sourceTurnId=null；没有对应任务来源或是一般澄清时scope=none且两个来源都null。
没有可信previous_action时不得用scope=action借用查询或历史卡片；已有可见来源不代表当前问题一定继承，必须根据原问题判断。
来源字段仅供系统延续与校验，不要让用户填写JSON、sourceTurnId或hash，也不代表执行授权。
'''


def model_clarification(value, *, previous_query=None, previous_action=None):
    """Bind only an explicitly declared clarification to one currently trusted task."""
    def invalid():
        raise AppError("澄清必须声明完整且一致的任务范围与可信来源", code="QA_CLARIFICATION_CONTEXT", status_code=422)

    if not isinstance(value, dict) or set(value) != {"term", "question", "options", "context"}:
        invalid()
    if (not isinstance(value["term"], str) or not value["term"].strip() or len(value["term"]) > 100
            or not isinstance(value["question"], str) or not value["question"].strip() or len(value["question"]) > 2000
            or not isinstance(value["options"], list) or len(value["options"]) > 6
            or any(not isinstance(item, str) or not item.strip() or len(item) > 300 for item in value["options"])):
        invalid()
    context = value["context"]
    if not isinstance(context, dict) or set(context) != {"scope", "sourceTurnId", "sourceCardHash"}:
        invalid()
    scope, source, card_hash = context["scope"], context["sourceTurnId"], context["sourceCardHash"]
    if scope == "action":
        if (not previous_action or not isinstance(source, str) or not isinstance(card_hash, str)
                or source != previous_action.get("sourceTurnId") or card_hash != previous_action.get("sourceCardHash")):
            invalid()
        bound = {"sourceTurnId": source, "sourceCardHash": card_hash, "decision": "clarification-required"}
    elif scope == "query":
        if card_hash is not None or source is not None and (
            not isinstance(source, str) or not previous_query or source != (previous_query.get("source") or {}).get("turnId")
        ):
            invalid()
        bound = previous_query["source"] if source is not None else None
    elif scope == "none":
        if source is not None or card_hash is not None:
            invalid()
        bound = None
    else:
        invalid()
    return {key: value[key] for key in ("term", "question", "options")}, scope, bound


def model_context(previous, value, *, fields, time_columns, now, sql=None):
    """Validate AI-declared edits against current canonical fields; never interpret user wording."""
    def invalid(message):
        raise AppError(message, code="QA_CONTEXT_INVALID", status_code=422)

    keys = {"mode", "sourceTurnId", "replace", "remove", "values", "shapeChanged", "orderChanged",
            "order", "group", "limit", "limitChanged", "time"}
    if not isinstance(value, dict) or set(value) != keys:
        invalid("查询context字段不完整或包含未知字段，请按查询技能格式重新提供")
    if value["mode"] not in ("new", "continue"):
        invalid("查询mode只能为new或continue")
    for key in ("shapeChanged", "orderChanged", "limitChanged"):
        if type(value[key]) is not bool:
            invalid(f"{key}必须为JSON布尔值")
    registry = {field["fieldId"]: field for field in fields if field.get("fieldId")}
    continuing = value["mode"] == "continue"
    if continuing:
        if (not previous or not isinstance((previous.get("source") or {}).get("turnId"), str)
                or value["sourceTurnId"] != previous["source"]["turnId"]):
            invalid("查询来源不是当前可信上一查询，请重新明确问题")
        state = constraints(previous["sql"], time_columns=time_columns,
                            time_provenance=(previous.get("time") or {}).get("provenance"))
        allowed = {key for key, field in registry.items() if field["table"] in state["objects"]}
    else:
        if value["sourceTurnId"] is not None:
            invalid("新问题不能指定历史查询来源")
        state, allowed = None, set(registry)

    def field_id(item):
        if not isinstance(item, str) or item not in allowed:
            invalid("查询变更必须引用当前可见且属于本次对象的canonical字段")
        return f"{registry[item]['table']}.{registry[item]['column']}"

    def field_list(key):
        items = value[key]
        if not isinstance(items, list) or len(items) > 100 or any(not isinstance(i, str) for i in items):
            invalid(f"{key}必须为有界字段数组")
        if len(items) != len(set(items)):
            invalid(f"{key}包含重复字段")
        return [field_id(item) for item in items]

    removed, replaced, grouped = field_list("remove"), field_list("replace"), field_list("group")
    if set(removed) & set(replaced):
        invalid("同一字段不能同时取消和替换筛选")
    if grouped and not value["shapeChanged"]:
        invalid("改变分组必须声明shapeChanged")

    def typed(item, literal, *, window=False):
        family = registry[item]["type"]
        if literal is None:
            return None
        if family == "boolean" and type(literal) is bool:
            return literal
        if family == "integer" and type(literal) is int:
            if not registry[item].get("min", -(2 ** 63)) <= literal <= registry[item].get("max", 2 ** 63 - 1):
                invalid("整数超出当前字段类型范围")
            return literal
        if family == "number" and type(literal) in (int, float):
            try:
                if math.isfinite(literal):
                    return literal
            except OverflowError:
                pass
            invalid("数值必须为有限JSON数字")
        if family == "string" and isinstance(literal, str) and len(literal) <= 2000:
            enum = registry[item].get("enum")
            if enum and literal not in enum:
                invalid("枚举值不属于当前字段定义")
            return literal
        if family in ("date", "datetime") and isinstance(literal, str):
            try:
                if family == "date" or window and len(literal) == 10:
                    parsed = date.fromisoformat(literal)
                    if parsed.isoformat() != literal:
                        raise ValueError()
                    return datetime.combine(parsed, datetime.min.time(), now.tzinfo).astimezone(timezone.utc)
                parsed = datetime.fromisoformat(literal)
                if parsed.tzinfo is None:
                    raise ValueError()
                return parsed.astimezone(timezone.utc)
            except (ValueError, OverflowError):
                invalid("时间值必须为明确的ISO日期或含时区日期时间")
        invalid("字段比较值与当前类型不符，不能把数字、布尔或时间猜成字符串")

    entries = value["values"]
    if not isinstance(entries, list) or len(entries) > 100:
        invalid("values必须为有界比较数组")
    values, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"field", "op", "value"}:
            invalid("每项比较只能包含field、op、value")
        item, op, literal = entry["field"], entry["op"], entry["value"]
        canonical = field_id(item)
        if canonical not in replaced or op not in ("eq", "ne", "gt", "gte", "lt", "lte"):
            invalid("比较必须属于replace字段且使用允许的op")
        typed(item, literal)
        if op not in ("eq", "ne") and (literal is None or registry[item]["type"] not in ("integer", "number", "date", "datetime")):
            invalid("大小比较仅适用于非空数值或时间")
        token = canonical, op, literal
        if token in seen or op not in ("eq", "ne") and any(k[0] == canonical and k[1] == op for k in seen):
            invalid("同一字段比较重复或不能唯一解释")
        seen.add(token)
        values.append({"field": canonical, "op": op, "value": literal})
    order = value["order"]
    if not isinstance(order, list) or len(order) > 100:
        invalid("order必须为有界排序数组")
    output_tree = None
    if any(isinstance(entry, dict) and "output" in entry for entry in order):
        if not isinstance(sql, str) or not sql.strip():
            invalid("输出排序必须提供当前query.sql以校验SELECT别名")
        output_tree = _select(assert_single_select(sql))
    ordering = []
    for entry in order:
        if (not isinstance(entry, dict) or "desc" not in entry or len(set(entry) & {"field", "output"}) != 1
                or set(entry) - {"field", "output", "desc", "nullsFirst"} or type(entry["desc"]) is not bool
                or "nullsFirst" in entry and type(entry["nullsFirst"]) is not bool):
            invalid("排序必须二选一包含field或output及布尔desc，nullsFirst若提供必须为布尔")
        kind = "field" if "field" in entry else "output"
        if kind == "output":
            if not isinstance(entry[kind], str) or _output_projection(output_tree, entry[kind]) is None:
                invalid("排序output必须唯一对应当前query.sql的明确SELECT别名")
            canonical = entry[kind]
        else:
            canonical = field_id(entry[kind])
        if any(item.get(kind) == canonical for item in ordering):
            invalid("排序包含重复字段")
        ordering.append({kind: canonical, "desc": entry["desc"],
                         **({"nullsFirst": entry["nullsFirst"]} if "nullsFirst" in entry else {})})
    if ordering and not value["orderChanged"]:
        invalid("设置排序必须声明orderChanged")
    limit = value["limit"]
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 200 or not value["limitChanged"]):
        invalid("limit必须为声明变更的1至200整数，取消时为null")
    window = value["time"]
    if window is not None:
        if not isinstance(window, dict) or set(window) != {"field", "start", "end"}:
            invalid("时间窗必须完整包含field、start、end")
        item = window["field"]
        canonical = field_id(item)
        if registry[item]["column"] not in time_columns or registry[item]["type"] not in ("date", "datetime") or canonical not in replaced:
            invalid("时间窗必须引用本轮replace中的当前时间字段")
        if any(entry["field"] == canonical for entry in values):
            invalid("同一时间字段不能同时设置时间窗和其他比较")
        start, end = typed(item, window["start"], window=True), typed(item, window["end"], window=True)
        if start is None or end is None or start >= end:
            invalid("时间窗起止不合法，必须起始早于结束")
        window = {**window, "field": canonical}
    supplied = {entry["field"] for entry in values} | ({window["field"]} if window else set())
    if set(replaced) != supplied:
        invalid("replace每个字段必须给出明确比较值或时间窗")
    changed_time = bool(window or any(registry[item]["column"] in time_columns for key in ("remove", "replace") for item in value[key]))
    delta = {"remove": removed, "replace": replaced, "values": values, "unresolvedNumeric": [],
             "group": grouped, "limit": limit, "limitChanged": value["limitChanged"], "time": window,
             "timeChanged": changed_time, "order": ordering, "orderChanged": value["orderChanged"],
             "shapeChanged": value["shapeChanged"]}
    provenance = ((previous or {}).get("time") or {}).get("provenance") or {}
    trace = {"kind": "ai-query-context-v1", "planner": "ai-query-v1", "decision": "continued" if continuing else "new-question",
             "source": previous.get("source") if continuing else None, "delta": delta,
             "time": {"kind": "current-request" if changed_time else "inherited-absolute-window" if continuing else "all-visible-data",
                      "anchor": now.isoformat() if changed_time else provenance.get("anchor"),
                      "sourceTurnId": None if changed_time or not continuing else provenance.get("sourceTurnId") or previous["source"]["turnId"]}}
    return {**(previous if continuing else {}), "mode": value["mode"], "constraints": state, "delta": delta}, trace


def continuation(previous, question, *, objects, fields, time_columns, value_hits=(), actions=(), now):
    """Legacy regression helper; production uses the model's validated structured context."""
    if previous is None or (not is_follow_up(question) and not previous.get("resuming")):
        return None, {"decision": "new-question"}
    if explicit_reset(question) or re.search(
        r"(?:切换|更换|修改|改成|改为).{0,4}(?:范围|口径)|"
        r"(?:范围|口径).{0,4}(?:切换|更换|修改|改成|改为|换成)",
        question,
    ):
        return None, {"decision": "explicit-reset"}
    if _ROW_REFERENCE.search(question):
        raise AppError(
            "会话没有可验证的单个对象或结果行引用，请明确对象编号，不能仅用它或第几个指代",
            code="QA_CONTEXT_AMBIGUOUS",
            status_code=422,
        )
    action_named = any(
        _mentions(question, a.get("name")) or _mentions(question, a.get("id")) for a in actions
    )
    action_grammar = re.search(r"动作|确认卡|(?:执行|提交|更新|设置|设为)", question)
    if action_named or action_grammar:
        return None, {"decision": "action-context-isolated"}
    provenance = (previous.get("time") or {}).get("provenance") or {
        "kind": "guarded-select",
        "sourceTurnId": (previous.get("source") or {}).get("turnId"),
    }
    state = constraints(previous["sql"], time_columns=time_columns, time_provenance=provenance)
    named = {obj["table"] for obj in objects if any(_mentions(question, word) for word in obj["words"])}
    if named - set(state["objects"]):
        return None, {"decision": "object-switch", "objects": sorted(named)}
    relevant = [
        {
            **field,
            "words": list(
                dict.fromkeys(
                    [*field["words"], *state["fieldAliases"].get(f"{field['table']}.{field['column']}", [])]
                )
            ),
        }
        for field in fields
        if field["table"] in state["objects"]
    ]
    shape_text = "，".join(
        clause
        for clause in re.split(r"[，,。；;]", question)
        if not re.search(r"保持不变|不变|照旧|不动", clause)
    )
    remove, replace, replacements, groups, ordering = set(), set(), [], [], []
    numeric_spans, cancellation_spans = set(), set()
    from app.modules.qa.metric_defaults import all_time_requested, time_window_expressed

    time_changed = all_time_requested(question) or time_window_expressed(question)
    previous_time = {
        c for item in state["filters"] for c in item["columns"] if c.rsplit(".", 1)[-1] in time_columns
    }
    for field in relevant:
        key = f"{field['table']}.{field['column']}"
        field_question = _field_question(question, field, relevant)
        field_shape = _field_question(shape_text, field, relevant)
        words = [word for word in field["words"] if _mentions(field_question, word)]
        for word in words:
            escaped = _word_pattern(word)
            for cancelled in re.finditer(
                r"(?:取消|解除|去掉|移除|不要|不限制|不限定|不限)(?:对)?\s*"
                + escaped
                + r"(?:的)?(?:筛选|条件|限制)?",
                field_question,
                re.I,
            ):
                remove.add(key)
                cancellation_spans.add(cancelled.span())
            for cancelled in re.finditer(
                escaped + r"(?:的)?(?:筛选|条件|阈值|门槛)?(?:不限制|不限定|不限|取消限制)",
                field_question,
                re.I,
            ):
                remove.add(key)
                cancellation_spans.add(cancelled.span())
            if re.search(r"按\s*" + escaped + r"(?:来)?(?:分组|汇总)", field_shape, re.I):
                groups.append(key)
            order = re.search(
                escaped + r"(?:的)?\s*(?:从高到低|从大到小|降序|倒序|从低到高|从小到大|升序)",
                field_shape, re.I,
            )
            if order:
                ordering.append({"field": key, "desc": bool(re.search(r"从高到低|从大到小|降序|倒序", order[0]))})
            numeric_matches = list(
                re.finditer(
                    escaped + r"(?:的)?(?:门槛|阈值|条件)?\s*(?:改为|改成|换成|调整为|设为)?\s*"
                    r"(不低于|不小于|不少于|至少|大于等于|>=|不高于|不大于|至多|小于等于|<=|"
                    r"大于|高于|超过|>|小于|低于|<|不等于|!=|等于|为|=)?\s*(-?\d+(?:\.\d+)?)",
                    field_question,
                    re.I,
                )
            )
            if len(numeric_matches) > 1:
                raise AppError(
                    "同一属性出现多次比较，请开始新问题并明确完整筛选条件",
                    code="QA_CONTEXT_AMBIGUOUS",
                    status_code=422,
                )
            numeric = numeric_matches[0] if numeric_matches else None
            if numeric:
                tail = question[numeric.end() :]
                if re.match(
                    r"\s*(?:(?:到|至|~|～)\s*-?\d|(?:且|并且|和|或)\s*(?:不低于|不高于|不大于|不小于|大于|小于|>=|<=|>|<))",
                    tail,
                ):
                    raise AppError(
                        "本轮包含区间或复合比较，请开始新问题并明确完整筛选条件",
                        code="QA_CONTEXT_AMBIGUOUS",
                        status_code=422,
                    )
                op, value = numeric.groups()
                numeric_spans.add(numeric.span(2))
                replace.add(key)
                replacements.append(
                    {
                        "field": key,
                        "op": _comparison(op),
                        "value": float(value) if "." in value else int(value),
                    }
                )
            elif re.search(
                escaped + r"[^\n，,。；;]{0,12}(?:改为|改成|换成|不等于|等于|不低于|大于|小于|>=|<=|=)",
                field_question,
                re.I,
            ):
                replace.add(key)
    ordering = list({item["field"]: item for item in ordering}.values())
    modified = remove | replace | set(groups) | {item["field"] for item in ordering}
    for field in relevant:
        for word in field["words"]:
            if not _mentions(question, word):
                continue
            targets = {
                f"{other['table']}.{other['column']}"
                for other in relevant
                if any(
                    isinstance(label, str) and label.casefold() == word.casefold() for label in other["words"]
                )
            }
            if len(targets & modified) > 1:
                raise AppError(
                    "本轮属性别名对应多个字段，请使用唯一属性API或明确对象与属性",
                    code="QA_CONTEXT_AMBIGUOUS",
                    status_code=422,
                )
    for cancellation in re.finditer(
        r"(?:取消|解除|去掉|移除|不要|不限制|不限定|不限)[^，,。；;]+|"
        r"[^，,。；;]+(?:不限制|不限定|不限|取消限制)",
        question,
    ):
        if all_time_requested(cancellation[0]):
            continue
        matched = any(
            cancellation.start() <= start and end <= cancellation.end()
            and re.fullmatch(
                r"\s*(?:的)?(?:筛选|条件|限制|阈值|门槛)*(?:了|吧|即可|就好|就行)?[？?！!\s]*",
                question[end : cancellation.end()],
            )
            for start, end in cancellation_spans
        )
        if not matched and re.fullmatch(
            r"(?:(?:取消|解除|去掉|移除|不要|不限制|不限定|不限)(?:数值)?(?:阈值|门槛)|"
            r"(?:数值)?(?:阈值|门槛)(?:不限制|不限定|不限|取消限制))",
            cancellation[0].strip(),
        ):
            from sqlglot import parse_one

            candidates = {
                item[0]
                for term in state["filters"]
                if (item := _numeric_predicate(parse_one(term["sql"], read="postgres"))) is not None
            }
            if len(candidates) == 1:
                remove.update(candidates)
                matched = True
        if not matched or re.search(r"和|与|及|、", cancellation[0]):
            raise AppError(
                "本轮取消的条件未能对应到唯一属性，请分别明确要解除的筛选",
                code="QA_CONTEXT_AMBIGUOUS",
                status_code=422,
            )
    threshold = re.search(
        r"(?:门槛|阈值)(?:改为|改成|调整为)?\s*(不低于|不小于|不少于|至少|大于等于|>=|"
        r"不高于|不大于|至多|小于等于|<=|大于|高于|超过|>|小于|低于|<|不等于|!=|等于|为|=)?\s*"
        r"(-?\d+(?:\.\d+)?)",
        question,
    )
    if threshold and not replacements:
        from sqlglot import parse_one

        if re.match(r"\s*(?:到|至|~|～)\s*-?\d", question[threshold.end() :]):
            raise AppError(
                "本轮门槛包含区间，请开始新问题并明确完整筛选条件",
                code="QA_CONTEXT_AMBIGUOUS",
                status_code=422,
            )

        candidates = [
            item
            for item in state["filters"]
            if len(item["columns"]) == 1
            and item["columns"][0].rsplit(".", 1)[-1] not in time_columns
            and any(
                not value.is_string for value in parse_one(item["sql"], read="postgres").find_all(exp.Literal)
            )
        ]
        if len(candidates) != 1:
            raise AppError(
                "存在多个可修改的数值条件，请明确要调整哪个属性", code="QA_CONTEXT_AMBIGUOUS", status_code=422
            )
        op, value = threshold.groups()
        numeric_spans.add(threshold.span(2))
        key = candidates[0]["columns"][0]
        replace.add(key)
        replacements.append(
            {"field": key, "op": _comparison(op), "value": float(value) if "." in value else int(value)}
        )
    unresolved_numeric = []
    for match in re.finditer(
        r"(?P<op>不低于|不小于|不少于|至少|大于等于|>=|不高于|不大于|至多|小于等于|<=|"
        r"不等于|!=|大于|高于|超过|>|小于|低于|<|等于|为|=)\s*(?P<value>-?\d+(?:\.\d+)?)",
        question,
    ):
        if match.span("value") not in numeric_spans:
            text = match["value"]
            unresolved_numeric.append(
                {"op": _comparison(match["op"]), "value": float(text) if "." in text else int(text)}
            )
    if (
        re.search(r"(?:改成|改为|调整为|换成)[^\n，,。；;]*\d", question)
        and not replacements
        and not unresolved_numeric
        and not time_changed
        and not re.search(r"(?:只|仅)(?:要|看|取|保留)?\s*前\s*[1-9]\d{0,2}", question)
    ):
        raise AppError(
            "本轮数值变更无法明确对应筛选，请说明属性、比较方式和目标值",
            code="QA_CONTEXT_AMBIGUOUS",
            status_code=422,
        )
    # Resolve uniqueness inside the proven query objects, before unrelated view hits can discard an edit.
    scoped_hits = {}
    for hit in value_hits:
        if hit.col.table in state["objects"]:
            scoped_hits.setdefault(hit.phrase, {})[
                (hit.col.table, hit.col.column, hit.value, getattr(hit, "seg", 0))
            ] = hit
    for candidates in scoped_hits.values():
        if len(candidates) != 1 or any(key[3] for key in candidates):
            raise AppError(
                "本轮取值对应多个属性或层级片段，请明确本轮完整筛选条件",
                code="QA_CONTEXT_AMBIGUOUS",
                status_code=422,
            )
        hit = next(iter(candidates.values()))
        key = f"{hit.col.table}.{hit.col.column}"
        replace.add(key)
        excluded = re.search(
            r"(?:不是|不等于|排除|不要|不含|不包括|非)\s*[\"'“]?" + re.escape(hit.phrase), question, re.I
        )
        replacements.append({"field": key, "op": "ne" if excluded else "eq", "value": hit.value})
    if remove.intersection(value["field"] for value in replacements):
        raise AppError(
            "本轮同时解除属性筛选并指定该属性条件，请明确是取消筛选还是排除具体条件",
            code="QA_CONTEXT_AMBIGUOUS",
            status_code=422,
        )
    # shortcut: only same-field positive choices represent OR; other Boolean edits need a full question.
    if re.search(r"或|\bor\b", question, re.I) and (
        unresolved_numeric
        or len({value["field"] for value in replacements}) > 1
        or len(replacements) > 1 and any(value["op"] != "eq" for value in replacements)
    ):
        raise AppError(
            "本轮包含或条件，请开始新问题并明确完整筛选条件以保留条件之间的关系",
            code="QA_CONTEXT_AMBIGUOUS",
            status_code=422,
        )
    if time_changed:
        replace.update(previous_time)
        if all_time_requested(question):
            remove.update(previous_time)
    year = re.fullmatch(r"\s*(?:(?:那么|那|这一批|这批)\s*)?(去年|前年|今年)(?:呢|的呢|怎么样)?[？?。.!！\s]*", question)
    time_range = None
    if year:
        candidates = previous_time or {
            f"{f['table']}.{f['column']}" for f in relevant if f["column"] in time_columns
        }
        if len(candidates) != 1:
            raise AppError(
                "无法确定沿用哪个时间字段，请明确时间口径", code="QA_CONTEXT_AMBIGUOUS", status_code=422
            )
        field = next(iter(candidates))
        start = now.year - {"去年": 1, "前年": 2, "今年": 0}[year[1]]
        replace.add(field)
        time_range = {"field": field, "start": f"{start}-01-01", "end": f"{start + 1}-01-01"}
    limit = re.search(r"(?:只|仅)(?:要|看|取|保留)?\s*前\s*([1-9]\d{0,2})", question)
    projection_changed = bool(
        re.search(r"(?:只|仅)(?:要|看|取|保留)", shape_text)
        and any(_mentions(shape_text, word)
                for field in relevant if f"{field['table']}.{field['column']}" not in remove | replace
                for word in field["words"])
    )
    delta = {
        "remove": sorted(remove),
        "replace": sorted(replace - remove),
        "values": replacements,
        "unresolvedNumeric": unresolved_numeric,
        "group": sorted(set(groups)),
        "limit": min(int(limit[1]), 200) if limit else None,
        "time": time_range,
        "timeChanged": time_changed,
        "order": ordering,
        "orderChanged": bool(ordering or re.search(r"升序|降序|从高到低|从低到高|倒序|排序", shape_text)),
        "shapeChanged": bool(
            groups or projection_changed or count_follow_up(question) or re.search(
                r"^(?:再|也)(?:看|查|统计)|"
                r"展示|显示|列出|输出|返回|分组|汇总|多少|有几|数量|总数", shape_text
            )
        ),
    }
    trace = {
        "kind": "query-context-v2",
        "decision": "continued",
        "source": previous.get("source"),
        "delta": delta,
        "time": {
            "kind": "current-request" if time_changed else "inherited-absolute-window",
            "anchor": now.isoformat() if time_changed else provenance.get("anchor"),
            "sourceTurnId": None
            if time_changed
            else provenance.get("sourceTurnId") or (previous.get("source") or {}).get("turnId"),
        },
    }
    return {**previous, "constraints": state, "delta": delta}, trace


def apply_continuation(tree, previous):
    """Apply retained predicates after generation; ambiguous rewrites fail instead of widening results."""
    if previous is None:
        return []
    from sqlglot import parse_one

    if previous.get("mode") == "new" and not any(previous["delta"][key] for key in (
        "remove", "replace", "values", "group", "orderChanged", "shapeChanged", "limitChanged", "time"
    )):
        return []
    _select(tree)
    if previous.get("mode") == "new":
        sql = tree.sql(dialect="postgres")
        previous = {**previous, "sql": sql, "constraints": constraints(sql)}
    aliases, state, delta = _aliases(tree), previous["constraints"], previous["delta"]
    reverse = {}
    for alias, table in aliases.items():
        reverse.setdefault(table, []).append(alias)
    if set(state["objects"]) != set(reverse) or any(len(names) != 1 for names in reverse.values()):
        raise AppError(
            "延续查询改变了对象或存在重复对象别名，请明确本轮完整条件",
            code="QA_CONTEXT_AMBIGUOUS",
            status_code=422,
        )
    referenced = set(previous["delta"]["remove"]) | set(previous["delta"]["replace"]) | set(previous["delta"]["group"])
    referenced |= {item["field"] for item in previous["delta"].get("order", []) if "field" in item}
    if any(field.rsplit(".", 1)[0] not in reverse for field in referenced):
        raise AppError("查询计划字段不属于本次SQL对象", code="QA_CONTEXT_INVALID", status_code=422)

    def remap(sql):
        node = sql.copy() if isinstance(sql, exp.Expression) else parse_one(sql, read="postgres")
        for col in node.find_all(exp.Column):
            if not col.table:
                continue
            if col.table not in reverse:
                raise AppError("历史属性无法对应当前查询对象", code="QA_CONTEXT_AMBIGUOUS", status_code=422)
            col.set("table", exp.to_identifier(reverse[col.table][0]))
        return node

    removed, changed = set(delta["remove"]), set(delta["replace"])
    current = tree.args.get("where")
    if delta.get("unresolvedNumeric"):
        prior_numeric = {
            item["columns"][0]
            for item in state["filters"]
            if len(item["columns"]) == 1
            and _numeric_predicate(parse_one(item["sql"], read="postgres")) is not None
        }
        generated = (
            [_numeric_predicate(_canonical(term, aliases)) for term in _and_terms(current.this)]
            if current
            else []
        )
        for request in delta["unresolvedNumeric"]:
            if request.get("field"):
                continue
            declared = {value["field"] for value in delta["values"]}
            candidates = {
                field
                for item in generated
                if item is not None
                for field, op, value in [item]
                if field in prior_numeric - declared
                and op == request["op"]
                and value == Decimal(str(request["value"]))
            }
            if len(candidates) != 1:
                raise AppError(
                    "本轮明确数值条件无法唯一对应到新查询，请明确属性和比较值",
                    code="QA_CONTEXT_AMBIGUOUS",
                    status_code=422,
                )
            field = next(iter(candidates))
            request["field"] = field
            changed.add(field)
            delta["replace"] = sorted(changed)
            delta["values"].append({"field": field, "op": request["op"], "value": request["value"]})
    retained = [item for item in state["filters"] if not set(item["columns"]) & (removed | changed)]
    for item in state["filters"]:
        overlap = set(item["columns"]) & (removed | changed)
        if overlap and set(item["columns"]) - (removed | changed):
            raise AppError(
                "变更命中跨字段复合筛选，请明确本轮完整条件", code="QA_CONTEXT_AMBIGUOUS", status_code=422
            )
    retained_fields = {c for item in retained for c in item["columns"]}
    old_changed = {item["sql"] for item in state["filters"] if set(item["columns"]) & changed}
    terms = []
    for term in _and_terms(current.this) if current else []:
        canonical = _canonical(term, aliases)
        columns = {f"{c.table}.{c.name}" for c in canonical.find_all(exp.Column)}
        if canonical.find(exp.Or) and len(columns) > 1 and columns & (removed | changed | retained_fields):
            raise AppError(
                "本轮包含跨属性或条件，请明确完整筛选条件以避免错误继承",
                code="QA_CONTEXT_AMBIGUOUS",
                status_code=422,
            )
        if columns & (removed | retained_fields) or canonical.sql(dialect="postgres") in old_changed:
            continue
        terms.append(term)
    terms.extend(remap(item["sql"]) for item in retained)
    grouped_values = {}
    operations = {"eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "gte": exp.GTE, "lt": exp.LT, "lte": exp.LTE}
    for value in delta["values"]:
        if value["field"] not in removed:
            bucket = grouped_values.setdefault((value["field"], value["op"]), [])
            if value["value"] not in bucket:
                bucket.append(value["value"])
    value_fields = {field for field, _ in grouped_values}
    replacements = []
    for (field, op), values in grouped_values.items():
        table, name = field.rsplit(".", 1)
        column = exp.column(name, table=reverse[table][0])
        literals = [exp.convert(value) for value in values if value is not None]
        if None in values:
            null = exp.Is(this=column.copy(), expression=exp.Null())
            node = exp.Not(this=null) if op == "ne" else null
            if literals:
                other = exp.In(this=column.copy(), expressions=literals)
                node = exp.and_(node, exp.Not(this=other)) if op == "ne" else exp.or_(node, other)
            replacements.append(node)
            continue
        if len(literals) > 1 and op in ("eq", "ne"):
            node = exp.In(this=column, expressions=literals)
            replacements.append(exp.Not(this=node) if op == "ne" else node)
        else:
            replacements.append(operations[op](this=column, expression=literals[0]))
    if replacements and previous.get("mode") in ("new", "continue"):
        supplied = [_canonical(term, aliases) for term in _and_terms(current.this) if value_fields.intersection(
            f"{c.table}.{c.name}" for c in _canonical(term, aliases).find_all(exp.Column)
        )] if current else []
        if supplied:
            actual = _predicate_values(exp.and_(*supplied))
            declared = _predicate_values(_canonical(exp.and_(*replacements), aliases))
            if actual is None or declared is None or any(
                key not in declared or not values <= declared[key] or key[1] == "eq" and values != declared[key]
                for key, values in actual.items()
            ):
                raise AppError("SQL筛选与完整values不一致或包含无法安全覆盖的复杂条件；请同时修复SQL和values，保留OR、IN及未取消的约束，不能静默改成AND或删除筛选", code="QA_CONTEXT_INVALID", status_code=422)
    terms = [term for term in terms if not value_fields.intersection(
        f"{c.table}.{c.name}" for c in _canonical(term, aliases).find_all(exp.Column)
    )]
    terms.extend(replacements)
    if delta["time"]:
        window = delta["time"]
        table, name = window["field"].rsplit(".", 1)
        column = exp.column(name, table=reverse[table][0])
        terms = [
            term
            for term in terms
            if window["field"]
            not in {f"{c.table}.{c.name}" for c in _canonical(term, aliases).find_all(exp.Column)}
        ]
        terms.extend(
            [
                exp.GTE(this=column.copy(), expression=exp.Literal.string(window["start"])),
                exp.LT(this=column.copy(), expression=exp.Literal.string(window["end"])),
            ]
        )
    tree.set("where", exp.Where(this=exp.and_(*terms)) if terms else None)
    present = {
        f"{c.table}.{c.name}" for term in terms for c in _canonical(term, aliases).find_all(exp.Column)
    }
    if changed - present:
        raise AppError(
            "本轮改写的条件未能对应到新筛选，请明确比较方式和目标值",
            code="QA_CONTEXT_AMBIGUOUS",
            status_code=422,
        )
    if delta["group"]:
        group = tree.args.get("group")
        actual = (
            {f"{c.table}.{c.name}" for c in _canonical(group, aliases).find_all(exp.Column)}
            if group is not None
            else set()
        )
        if set(delta["group"]) - actual:
            raise AppError(
                "查询未按本轮明确属性分组，请明确分组与汇总指标", code="QA_CONTEXT_AMBIGUOUS", status_code=422
            )
    original = assert_single_select(previous["sql"])
    old_aliases = _aliases(original)

    def join_contract(select, mapping):
        result = []
        for join in select.args.get("joins") or []:
            canonical = _canonical(join, mapping)
            for table in canonical.find_all(exp.Table):
                table.set("alias", None)
            result.append(canonical.sql(dialect="postgres"))
        return result

    old_joins, new_joins = join_contract(original, old_aliases), join_contract(tree, aliases)
    if old_joins != new_joins:
        raise AppError("延续查询改变了关联条件，请明确本轮完整问题", code="QA_CONTEXT_AMBIGUOUS", status_code=422)
    generated_order = tree.args.get("order")
    generated_outputs = {item.alias: item.this for item in tree.expressions if isinstance(item, exp.Alias)}
    if not delta["shapeChanged"]:
        if previous.get("mode") == "continue" and _calculation_shape(tree) != _calculation_shape(original):
            raise AppError("SQL计算形状与shapeChanged=false不一致；日期分桶时区、粒度、计算表达式、聚合或分组有变化时须声明shapeChanged=true，并保留本轮要求", code="QA_CONTEXT_INVALID", status_code=422)
        if previous.get("mode") != "continue":
            tree.set("expressions", [remap(sql) for sql in state["shape"]["select"]])
        for key in ("group", "having", "distinct", "offset", "windows"):
            value = original.args.get(key)
            tree.set(
                key,
                [remap(_canonical(item, old_aliases, original.named_selects)) for item in value]
                if isinstance(value, list)
                else remap(_canonical(value, old_aliases, original.named_selects)) if value is not None else None,
            )
    elif original.args.get("having") is not None:
        # HAVING is a filter too; changing its aggregate/group needs a fresh explicit question.
        having = tree.args.get("having")
        if (having is None or _canonical(having, aliases).sql(dialect="postgres")
                != _canonical(original.args["having"], old_aliases).sql(dialect="postgres")):
            raise AppError("分组汇总条件无法可靠延续，请明确本轮完整分组与筛选", code="QA_CONTEXT_AMBIGUOUS", status_code=422)
    if delta.get("order"):
        def order_identity(expression):
            expression = _canonical(expression, aliases)
            for identifier in expression.find_all(exp.Identifier):
                identifier.set("quoted", True)
            return expression.sql(dialect="postgres")

        generated_nulls = []
        for ordered in generated_order.expressions if generated_order is not None else []:
            expression = ordered.this
            if isinstance(expression, exp.Column) and not expression.table and expression.name in generated_outputs:
                expression = generated_outputs[expression.name]
            generated_nulls.append((order_identity(expression),
                                    bool(ordered.args.get("desc")), ordered.args.get("nulls_first")))
        ordering = []
        for item in delta["order"]:
            if "output" in item:
                selected = _output_projection(tree, item["output"])
                if selected is None:
                    raise AppError("排序输出不在本次实际SELECT投影内，请保持展示别名或明确修改展示", code="QA_CONTEXT_INVALID", status_code=422)
                target = exp.Column(this=selected.args["alias"].copy())
                expression = selected.this
            else:
                target = exp.column(item["field"].rsplit(".", 1)[1], table=reverse[item["field"].rsplit(".", 1)[0]][0])
                expression = target
            identity = order_identity(expression)
            matches = [nulls for sql, descending, nulls in generated_nulls if sql == identity and descending == item["desc"]]
            nulls_first = item.get("nullsFirst", matches[0] if len(matches) == 1 and type(matches[0]) is bool else item["desc"])
            ordering.append(exp.Ordered(this=target, desc=item["desc"], nulls_first=nulls_first))
        tree.set("order", exp.Order(expressions=ordering))
    elif not delta.get("orderChanged") and (
        not delta["shapeChanged"]
        or (
            (tree.args.get("group").sql() if tree.args.get("group") else None)
            == (original.args.get("group").sql() if original.args.get("group") else None)
            and bool(tree.find(exp.AggFunc)) == bool(original.find(exp.AggFunc))
        )
    ):
        order = original.args.get("order")
        if order is not None:
            order = order.copy()
            outputs = {item.alias: item.this for item in original.expressions if isinstance(item, exp.Alias)}
            for column in list(order.find_all(exp.Column)):
                if not column.table and column.name in outputs:
                    column.replace(outputs[column.name].copy())
        tree.set("order", remap(_canonical(order, old_aliases)) if order is not None else None)
    elif delta.get("orderChanged") and not delta.get("order"):
        if previous.get("mode") in ("new", "continue"):
            tree.set("order", None)
        else:
            raise AppError("本轮排序无法唯一对应到属性，请明确属性和升降序", code="QA_CONTEXT_AMBIGUOUS", status_code=422)
    if delta["limit"] is not None:
        tree.limit(delta["limit"], copy=False)
    elif delta.get("limitChanged"):
        tree.set("limit", None)
    else:
        tree.set("limit", original.args.get("limit").copy() if original.args.get("limit") else None)
    return ["已按同会话结构约束延续筛选，并应用本轮明确变更"] if previous.get("mode") != "new" else []


def retained_enum_codes(previous):
    from sqlglot import parse_one

    changed = set(previous["delta"]["remove"]) | set(previous["delta"]["replace"])
    return {
        literal.this
        for item in previous["constraints"]["filters"]
        if not changed.intersection(item["columns"])
        for literal in parse_one(item["sql"], read="postgres").find_all(exp.Literal)
        if literal.is_string
    }
