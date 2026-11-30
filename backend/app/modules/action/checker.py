"""Real, read-only action checks. Missing context and unsupported rules never pass."""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import or_, select

from app.common.auth import CurrentUser, row_filter
from app.common.context import ViewContext
from app.common.ontology import require_ontology_id
from app.common.row_filter import is_deny_all, to_sql
from app.common.sql_guard import governed_tables
from app.contracts.rules import lifecycle_transition_pairs
from app.core.errors import AppError, NotFound
from app.modules.action.condition_expr import Unavailable, evaluate
from app.modules.action.models import ActionType, TypeStatus
from app.modules.action.sections import action_def
from app.modules.admin.models import SysRole
from app.modules.admin.roles import RoleService
from app.modules.event.ingress_schema import valid_json
from app.modules.static.repo import StaticRepo, definition_draft_items
from app.modules.versioning.repo import ReleaseRepo


LIFECYCLE_PARAMETER = re.compile(r"必须是生命周期 v([1-9]\d{0,5}) 中的合法迁移")


def unavailable(message: str) -> AppError:
    return AppError(message, code="ACTION_DEFINITION_UNAVAILABLE", status_code=503)


async def definition(session, code: str, ctx: ViewContext, view: str, cr: str | None) -> dict:
    if ctx.ver:
        release = await ReleaseRepo(session).by_ver_or_404(ctx.ver)
        definitions = (release.snapshot or {}).get("actionTypes")
        if not isinstance(definitions, dict):
            raise unavailable("所选发布版没有动作定义，不能使用当前定义代替")
        value = definitions.get(code)
        if not isinstance(value, dict):
            raise NotFound("所选发布版没有该动作类型")
        if not isinstance(value.get("params"), list) or not isinstance(value.get("conds"), list):
            raise unavailable("所选发布版没有完整动作参数与条件")
        if any(not isinstance(row, dict) for row in [*value["params"], *value["conds"]]):
            raise unavailable("所选发布版的动作定义格式无效")
        result = {
            **value,
            "params": [dict(p) for p in value.get("params", [])],
            "conds": [dict(c) for c in value.get("conds", [])],
        }
    else:
        model = await session.scalar(
            select(ActionType).where(ActionType.code == code).execution_options(populate_existing=True)
        )
        if model is None or model.retired_release_id is not None:
            raise NotFound("动作类型不存在或已下线")
        result = action_def(model)
        for row, param in zip(result["params"], model.params, strict=True):
            row["_ast"] = param.rule_expr
        for row, cond in zip(result["conds"], model.conds, strict=True):
            row["_ast"] = cond.expr_ast
    if result.get("status") == TypeStatus.draft.value:
        raise AppError("草稿动作类型尚未发布", code="TYPE_IS_DRAFT", status_code=409)
    if result.get("status") not in (TypeStatus.published.value, TypeStatus.changing.value):
        raise unavailable("动作状态不可用于试算")
    if view == "draft":
        if ctx.ver or not cr:
            raise AppError(
                "草稿试算须指定当前变更单，不能混合历史版本", code="VALIDATION_FAILED", status_code=422
            )
        for item in await definition_draft_items(session, cr, "action", code):
            section, key, op, after = (item[k] for k in ("section", "key", "op", "after"))
            if section == "def":
                if op not in ("add", "update") or key not in {
                    "name",
                    "api",
                    "group",
                    "targetKind",
                    "owner",
                    "desc",
                    "runners",
                    "approval",
                }:
                    raise unavailable("动作草稿基本字段或操作无效")
                result[key] = after
                if key == "targetKind":
                    if after is None:
                        result["target"], result["targetApi"] = "", ""
                    elif isinstance(after, str) and len(after) <= 64:
                        target = await StaticRepo(session).object_type(after, refresh=True)
                        if target.status.value != "已发布":
                            raise unavailable("草稿关联对象尚未发布")
                        result["target"], result["targetApi"] = target.display_name, target.api_name
                    else:
                        raise unavailable("动作草稿关联对象无效")
                continue
            if section in ("edits", "effects"):
                entries = result["writeback"][section]
                identity = (
                    (lambda row: f"{row.get('op')}:{row.get('obj')}")
                    if section == "edits"
                    else (lambda row: row.get("target"))
                )
                matches = [i for i, row in enumerate(entries) if identity(row) == key]
                if len(matches) > 1 or op not in ("add", "update", "delete"):
                    raise unavailable("操作草稿键或操作无效")
                if op == "delete":
                    result["writeback"][section] = [row for row in entries if identity(row) != key]
                elif not isinstance(after, dict):
                    raise unavailable("操作草稿须为明确的结构化定义")
                elif matches:
                    entries[matches[0]] = {**entries[matches[0]], **after}
                else:
                    entries.append(after)
                continue
            if section not in ("params", "conds"):
                continue
            field = "api" if section == "params" else "name"
            matches = [i for i, row in enumerate(result[section]) if row.get(field) == key]
            if len(matches) > 1:
                raise unavailable("草稿目标键不唯一，不能确定试算定义")
            if op == "delete":
                result[section] = [row for row in result[section] if row.get(field) != key]
                continue
            if not isinstance(after, dict):
                raise unavailable("草稿行不是有效的结构化定义")
            previous = result[section][matches[0]] if matches else {}
            row = {**previous, **after}
            text_field = "rule" if section == "params" else "expr"
            if row.get(text_field) != previous.get(text_field):
                row["_ast"] = None
            if matches:
                result[section][matches[0]] = row
            else:
                result[section].append(row)
    elif view not in ("", "published"):
        raise AppError("view只能是published或draft", code="VALIDATION_FAILED", status_code=422)
    result["_releaseVer"] = ctx.ver
    return result


def structured_params(value: Any) -> dict:
    if value is None:
        return {}
    try:
        if isinstance(value, str):
            if len(value.encode("utf-8")) > 65_536:
                raise ValueError()
            value = json.loads(value)
        if not isinstance(value, dict):
            raise ValueError()
        valid_json(value)
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 65_536:
            raise ValueError()
        return value
    except (ValueError, TypeError, RecursionError):
        raise Unavailable("参数必须是有界JSON对象；不能把参数摘要当作实际值") from None


def param_valid(type_: str, value: Any) -> bool:
    if type_ in ("字符串", "文本", "枚举") or type_.startswith("对象引用 ·"):
        return isinstance(value, str)
    if type_ in ("枚举列表",) or type_.startswith("对象引用列表 ·"):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if type_ == "整数":
        return type(value) is int
    if type_ in ("金额", "百分比", "小数", "数值"):
        return type(value) in (int, float)
    if type_ == "布尔":
        return type(value) is bool
    if type_ in ("日期", "日期时间") and isinstance(value, str):
        try:
            (date.fromisoformat if type_ == "日期" else datetime.fromisoformat)(value)
            return True
        except ValueError:
            return False
    raise Unavailable("参数类型尚不支持校验")


def param_aliases(param: dict) -> set[str]:
    names = {param["api"], param["name"]}
    # Existing generic conditions use 原因 for the published 修正原因/reason parameter.
    if param["api"] == "reason" and param["name"] == "修正原因":
        names.add("原因")
    return names


def literal_enum_choices(rule: Any) -> list[str] | None:
    if not isinstance(rule, str) or len(rule) > 4096:
        return None
    choices = re.split(r"\s+/\s+", rule.strip())
    if 2 <= len(choices) <= 32 and all(re.fullmatch(r"[\w-]{1,128}", value) for value in choices):
        return choices
    return None


def _flatten_prefetch_refs(pre_fetch: dict[str, Any] | None) -> dict[tuple[str, str], Any]:
    """Flatten nested `preFetch` dict into `("preFetch", "<alias>.<field>")` refs for `condition_expr.evaluate`."""
    if not isinstance(pre_fetch, dict) or not pre_fetch:
        return {}
    out: dict[tuple[str, str], Any] = {}
    count = 0

    def _walk(prefix: str, value: Any, depth: int) -> None:
        nonlocal count
        if depth > 6 or count >= 256:
            return
        if isinstance(value, Enum):
            value = value.value
        if isinstance(value, dict):
            for k, v in value.items():
                if not isinstance(k, str) or not k:
                    continue
                path = f"{prefix}.{k}" if prefix else k
                _walk(path, v, depth + 1)
        elif value is None or isinstance(value, (str, int, float, bool, Decimal)):
            if prefix:
                out[("preFetch", prefix)] = value
                out[("预取", prefix)] = value
                count += 1
        elif isinstance(value, list) and len(value) <= 64 and all(
            item is None or isinstance(item, (str, int, float, bool)) for item in value
        ):
            if prefix:
                out[("preFetch", prefix)] = value
                out[("预取", prefix)] = value
                count += 1

    _walk("", pre_fetch, 0)
    return out


class DatabaseSubmissionChecker:
    def __init__(self, session, user: CurrentUser):
        self.session, self.user = session, user

    async def lifecycle_parameter_spec(self, action: dict, version: int) -> tuple[str, frozenset[tuple[str, str]]]:
        kind, api = action.get("targetKind"), action.get("targetApi")
        if not isinstance(kind, str) or not isinstance(api, str):
            raise Unavailable("生命周期校验缺少动作明确绑定的对象类型/API")
        repo = ReleaseRepo(self.session)
        release = (
            await repo.by_ver(action["_releaseVer"]) if action.get("_releaseVer") else await repo.latest()
        )
        snapshot = release.snapshot if release is not None else None
        if not isinstance(snapshot, dict):
            raise Unavailable("生命周期校验缺少绑定的真实发布快照")
        objects, actions = snapshot.get("objectTypes"), snapshot.get("actionTypes")
        obj = objects.get(kind) if isinstance(objects, dict) else None
        bound = actions.get(action.get("id")) if isinstance(actions, dict) else None
        if not isinstance(obj, dict) or obj.get("api") != api:
            raise Unavailable("绑定发布版对象API与动作目标不一致，不能借用其他对象生命周期")
        if not isinstance(bound, dict) or bound.get("version") != action.get("version"):
            raise Unavailable("绑定发布版缺少同版本动作定义，不能借用其他发布版生命周期")
        try:
            pairs = lifecycle_transition_pairs(snapshot, object_kind=kind, version=version)
        except AppError as exc:
            raise Unavailable(exc.message) from None
        field = snapshot["lifecycles"][kind].get("field")
        properties = snapshot.get("properties")
        properties = properties.get(kind) if isinstance(properties, dict) else None
        if not isinstance(field, str) or not field or not isinstance(properties, dict):
            raise Unavailable("绑定发布版缺少生命周期状态字段或属性定义")
        if field not in properties:
            # Older snapshots stored the display label with its property API in brackets.
            bracket = re.search(r"[（(]\s*([^（）()]+?)\s*[）)]\s*$", field)
            api_field = bracket[1] if bracket else field.removeprefix(f"{kind}.")
            matches = [key for key, prop in properties.items() if isinstance(prop, dict)
                       and (key == api_field or prop.get("name") == field)]
            if len(matches) != 1:
                raise Unavailable("生命周期状态字段没有唯一的绑定发布版属性")
            field = matches[0]
        if not isinstance(properties[field], dict) or properties[field].get("api") != field:
            raise Unavailable("生命周期状态字段没有完整的绑定发布版属性")
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity

        try:
            await enforce(self.session, self.user, [identity("property", kind, field)], "read", unmasked=True)
        except AppError as exc:
            raise Unavailable(exc.message) from None
        return field, pairs

    async def lifecycle_parameter(self, action: dict, param: dict, version: int, refs: dict) -> str | None:
        field, pairs = await self.lifecycle_parameter_spec(action, version)
        current, target = refs.get(("上下文对象API", field)), refs.get(("参数", param["api"]))
        if not isinstance(current, str) or not isinstance(target, str):
            raise Unavailable("生命周期校验缺少有权读取的真实当前状态或有效目标状态")
        if (current, target) not in pairs:
            return f"迁移未匹配：{current} → {target} 不在绑定发布版生命周期 v{version} 的允许迁移集合"
        return None

    async def source_role_condition(self, text: str, bundles: list) -> tuple[bool, str] | None:
        # Only an explicit finite role/source set; a human request supplies no trusted rule source.
        match = re.fullmatch(r"当前用户\.角色\s*(?:∈|in)\s*\{([^{}]{1,4096})\}", text.strip())
        if not match:
            return None
        labels = [value.strip() for value in re.split(r"[,，]", match[1])]
        if not 1 <= len(labels) <= 32 or not all(re.fullmatch(r"[\w -]{1,64}", value) for value in labels):
            return None
        sources = [value for value in labels if re.fullmatch(r"规则\s+[\w-]{1,64}", value)]
        from app.common.auth import owns_current_workspace
        if set(labels) - set(sources) and owns_current_workspace(self.session, self.user):
            return True, ""
        if not sources:
            return None
        humans = set(labels) - set(sources)
        rows = (
            (
                await self.session.execute(
                    select(SysRole.id, SysRole.code, SysRole.name).where(
                        or_(SysRole.code.in_(humans), SysRole.name.in_(humans))
                    )
                )
            ).all()
            if humans
            else []
        )
        if any(row.id in {bundle.role.id for bundle in bundles} for row in rows):
            return True, ""
        registered = {value for row in rows for value in (row.code, row.name)}
        missing = sorted(humans - registered)
        reasons = ["当前用户未匹配所声明的正式角色"] if rows else []
        if missing:
            reasons.append("尚未登记的角色：" + "、".join(missing))
        reasons.append("本次并非" + "、".join(sources) + "触发")
        return False, "条件未匹配：" + "；".join(reasons)

    async def context_references(
        self,
        definition: dict,
        context: dict,
        bundles: list,
        *,
        pre_fetch: dict[str, Any] | None = None,
    ) -> dict:
        refs: dict[tuple[str, str], Any] = {
            ("当前用户", "编号"): self.user.id,
            ("当前用户", "角色"): sorted({value for b in bundles for value in (b.role.code, b.role.name)}),
        }
        effective_pre_fetch = (
            pre_fetch
            if pre_fetch is not None
            else (
                context.get("preFetch")
                if isinstance(context.get("preFetch"), dict)
                else (context.get("pre_fetch") if isinstance(context.get("pre_fetch"), dict) else None)
            )
        )
        if effective_pre_fetch:
            refs.update(_flatten_prefetch_refs(effective_pre_fetch))
        # Alert facts are available only for an actual, uniquely identified current assignee.
        # Alert scopes have no governed mapping yet; only explicit unrestricted view contributes.
        alert_id = context.get("alertId")
        if alert_id and self.user.func.get("alerts") in ("view", "manage"):
            from app.common.auth import owns_current_workspace
            granted = owns_current_workspace(self.session, self.user) or any(
                any(p.get("objType") == "告警" and p.get("view") is True for p in b.role.objs)
                and not b.role.default_deny
                and not any(s.obj_type == "告警" for s in b.scopes)
                for b in bundles
            )
            if granted and isinstance(alert_id, str) and len(alert_id) <= 64:
                try:
                    valid_json(alert_id)
                except ValueError:
                    pass
                else:
                    from app.modules.dynamic.catalog import get_catalog
                    from app.modules.dynamic.repo import AlertRepo

                    alert = await AlertRepo(self.session).get_by_code(alert_id)
                    if alert is not None:
                        person = (await get_catalog(self.session, self.user)).person(alert.assignee)
                        if person and person["id"] == self.user.id:
                            refs[("告警", "处理人")] = self.user.id
                            refs[("告警", "状态")] = alert.status.value
                            refs[("告警", "编号")] = alert.code
        kind, code = context.get("objKind"), context.get("objId")
        if (
            not isinstance(kind, str)
            or not isinstance(code, str)
            or not kind
            or not code
            or len(kind) > 64
            or len(code) > 64
            or kind != definition.get("targetKind")
        ):
            return refs
        try:
            valid_json([kind, code])
        except ValueError:
            return refs
        from app.common.sql_guard import ensure_governed_tables

        await ensure_governed_tables(self.session)
        governed = governed_tables(require_ontology_id(self.session), self.session)
        g = next(
            (
                g
                for g in governed.values()
                if g.object_type == kind and not g.inherit
            ),
            None,
        )
        if g is None:
            return refs
        try:
            obj = await StaticRepo(self.session).object_type(kind, refresh=True)
        except NotFound:
            return refs
        if obj.status.value != "已发布":
            return refs
        # Use the same stable object/organization scope compiled during identity resolution.
        expr = await row_filter(self.user, kind)
        if is_deny_all(expr):
            return refs
        from app.common.object_identity import identity_rows, property_column, row_identity_column, row_source, source_columns

        source = row_source(g)
        columns = {
            p.api_name: source.c[column.name]
            for p in obj.properties
            if (column := property_column(p, g)) is not None and column.name in source.c
        }
        props = [p for p in obj.properties if p.api_name in columns]
        # Only declared, real non-sensitive bindings; no arbitrary table/field from an expression.
        if not props:
            return refs
        identities = identity_rows(g).subquery()
        stmt = select(*(columns[p.api_name].label(p.api_name) for p in props)).where(
            row_identity_column(g, source).in_(select(identities.c.row_id).where(identities.c.identity == code))
        )
        if g.projection is not None:
            stmt = stmt.where(source.c[g.scope_column] == require_ontology_id(self.session))
        if expr is not None:
            stmt = stmt.where(to_sql(expr, source_columns(g, source), self.user.attrs, g.links))
        if reserve := self.session.info.get("task_reserve_read"):
            await reserve()
        rows = (await self.session.execute(stmt.limit(2))).mappings().all()
        if len(rows) != 1:
            return refs
        from app.modules.dynamic.rules_models import Lifecycle
        from app.modules.dynamic.lifecycle_runtime import property_api

        lifecycle = await self.session.scalar(select(Lifecycle).where(
            Lifecycle.object_type_id == obj.id, Lifecycle.version.is_not(None)))
        state_field = property_api(obj, lifecycle.field) if lifecycle else None
        for prop in props:
            value = rows[0][prop.api_name]
            if isinstance(value, Enum):
                value = value.value
            if value is None or isinstance(value, str | int | float | bool | Decimal):
                refs[("上下文对象API", prop.api_name)] = value
                fields = {prop.display_name, prop.api_name}
                if state_field and prop.api_name != state_field:
                    fields.discard("状态")
                if prop.api_name == state_field:
                    fields.add("状态")
                for name in (obj.display_name, obj.api_name, obj.code, "上下文对象", "target", "object"):
                    for field in fields:
                        refs[(name, field)] = value
        return refs

    async def run(
        self,
        action: dict,
        context: dict[str, Any],
        *,
        completed_http_run=None,
        pre_fetch: dict[str, Any] | None = None,
    ) -> dict:
        from copy import deepcopy
        from app.modules.semantics.contracts import expression, reference, resolve
        action = deepcopy(action)
        for condition in action.get("conds", []) if isinstance(action.get("conds"), list) else []:
            if not isinstance(condition, dict):
                raise unavailable("动作提交条件格式无效")
            try:
                ref = reference(condition.get("expr"))
                if ref:
                    node = await resolve(self.session, *ref, action.get("targetKind"), user=self.user)
                    condition["expr"] = expression(node, "上下文对象API")
                    condition["_semantics"] = 2
            except AppError as error:
                return {"passed": False, "checked": len(action.get("conds", [])),
                        "failed": [{"name": condition.get("name", "业务条件"), "fail": error.message}]}
        failed: list[dict[str, str]] = []
        conds, params_def = action.get("conds"), action.get("params")
        if not isinstance(conds, list) or not isinstance(params_def, list):
            raise unavailable("动作定义缺少结构化参数或条件")
        try:
            params = structured_params(context.get("params"))
            from app.modules.integration.action_edits import resolved_params

            params = await resolved_params(self.session, self.user, action, params)
        except AppError as exc:
            return {
                "passed": False,
                "checked": len(conds),
                "failed": [{"name": "参数计算", "fail": exc.message}],
            }
        except Unavailable as exc:
            return {"passed": False, "checked": len(conds), "failed": [{"name": "参数", "fail": str(exc)}]}
        completed_http = None
        if completed_http_run is not None:
            from app.modules.integration.http_lifecycle import verified_completion
            try:
                completed_http = verified_completion(completed_http_run, action, context, params)
            except AppError as exc:
                return {"passed": False, "checked": len(conds), "failed": [{"name": "生命周期回执", "fail": exc.message}]}
        if self.user.is_service_account:  # 服务账号不是 sys_user：用密钥鉴权解析出的绑定角色
            roles = list(await self.session.scalars(select(SysRole).where(SysRole.code.in_(self.user.roles))))
            bundles = await RoleService(self.session).bundles(roles)
        else:
            bundles, _ = await RoleService(self.session).effective_access(self.user.id)
        from app.modules.ontology.models import OntologyRoleBinding

        bound_role_ids = set(
            await self.session.scalars(
                select(OntologyRoleBinding.role_id).where(
                    OntologyRoleBinding.ontology_id == require_ontology_id(self.session)
                )
            )
        )
        bundles = [bundle for bundle in bundles if bundle.role.id in bound_role_ids]
        # Only a declared alert-reference parameter can supply missing alert context.
        if not context.get("alertId"):
            alert_params = [
                p.get("api") for p in params_def if isinstance(p, dict) and p.get("type") == "对象引用 · 告警"
            ]
            values = {params[key] for key in alert_params if isinstance(params.get(key), str)}
            if len(values) == 1:
                context = {**context, "alertId": values.pop()}
        refs = await self.context_references(action, context, bundles, pre_fetch=pre_fetch)
        from app.modules.integration.action_edits import explicit_target_params, external_webhook

        # 外部 Webhook 动作：无法机器校验的自然语言规则/条件转为确认人人工核对，不阻断暂存；
        # 可机器判定为不通过的仍阻断。其他动作保持“不可校验即失败”。
        human: list[dict[str, str]] | None = [] if await external_webhook(self.session, action) else None
        cross_targets = explicit_target_params(action)
        name_counts: dict[str, int] = {}
        for p in params_def:
            if (
                not isinstance(p, dict)
                or not isinstance(p.get("api"), str)
                or not isinstance(p.get("type"), str)
                or not isinstance(p.get("name"), str)
                or type(p.get("required", False)) is not bool
            ):
                raise unavailable("动作参数定义无效")
            for name in param_aliases(p):
                name_counts[name] = name_counts.get(name, 0) + 1
        if set(params) - {p["api"] for p in params_def}:
            failed.append({"name": "参数", "fail": "包含未声明参数"})
        for p in params_def:
            api, name = p["api"], p.get("name") or p["api"]
            value = params.get(api)
            if value is None or value == "":
                if p.get("required"):
                    failed.append({"name": name, "fail": "缺少必填参数"})
                continue
            try:
                if not param_valid(p["type"], value):
                    raise Unavailable("参数类型不符合已登记定义")
                if p["type"].startswith(("对象引用 · ", "对象引用列表 · ")):
                    label = p["type"].split(" · ", 1)[1]
                    if label == "告警":
                        if not isinstance(value, str) or refs.get(("告警", "编号")) != value:
                            raise Unavailable("告警引用不存在、不唯一或无当前处理权限")
                    else:
                        from app.modules.integration.action_edits import existing_row, object_binding

                        try:
                            obj, governed = await object_binding(self.session, label)
                            for identity in value if isinstance(value, list) else [value]:
                                await existing_row(
                                    self.session, self.user, obj, governed, identity, lock=False
                                )
                        except AppError as exc:
                            raise Unavailable(exc.message) from None
                if (
                    action.get("targetKind")
                    and p["api"] not in cross_targets
                    and p["type"].startswith("对象引用 · ")
                    and p["type"].split(" · ", 1)[1]
                    in {action.get("target"), action.get("targetApi"), action.get("targetKind")}
                    and (context.get("objKind") != action["targetKind"] or value != context.get("objId"))
                ):
                    raise Unavailable("同目标类型的对象引用必须与动作目标对象一致，不能用其他对象参数提交")
                for alias in param_aliases(p):
                    if name_counts[alias] == 1:
                        refs[("参数", alias)] = value
            except Unavailable as exc:
                failed.append({"name": name, "fail": str(exc)})
        for p in params_def:
            rule = p.get("rule")
            if params.get(p["api"]) in (None, ""):
                continue
            if rule in (None, "", "—") and p.get("_ast") is None:
                continue
            name = p.get("name") or p["api"]
            lifecycle = (
                LIFECYCLE_PARAMETER.fullmatch(rule)
                if isinstance(rule, str) else None
            )
            try:
                if p.get("_ast") is not None:
                    raise Unavailable("参数AST格式尚未定义，不能按通过处理")
                choices = literal_enum_choices(rule) if p["type"] in ("枚举", "枚举列表") else None
                if choices is not None:
                    value = params[p["api"]]
                    if any(v not in choices for v in (value if isinstance(value, list) else [value])):
                        failed.append(
                            {"name": name, "fail": "参数值不在已声明枚举集合：" + " / ".join(choices)}
                        )
                    continue
                if lifecycle:
                    target = ((action.get("httpMapping") or {}).get("lifecycle") or {}).get("to")
                    if completed_http is not None and target == {"param": p["api"]}:
                        reason = None if int(lifecycle[1]) == completed_http["lifecycleVersion"] else "参数规则与原成功合同版本不一致"
                    else:
                        reason = await self.lifecycle_parameter(action, p, int(lifecycle[1]), refs)
                    if reason:
                        failed.append({"name": name, "fail": reason})
                    continue
                if not evaluate(rule, refs):
                    failed.append({"name": name, "fail": "参数校验未通过"})
            except Unavailable as exc:
                if human is None or lifecycle:
                    failed.append({"name": name, "fail": "参数规则不可校验：" + str(exc)})
                else:
                    human.append({"name": name, "rule": str(rule or ""), "reason": str(exc)})
        for cond in conds:
            if (
                not isinstance(cond, dict)
                or not isinstance(cond.get("name"), str)
                or cond.get("kind") not in ("参数", "当前用户", "上下文对象", "预取上下文", "外部预取")
            ):
                raise unavailable("提交条件定义无效")
            try:
                if cond.get("_ast") is not None:
                    raise Unavailable("条件AST格式尚未定义，不能按通过处理")
                source_roles = await self.source_role_condition(cond.get("expr") or "", bundles)
                if source_roles is not None:
                    passed, reason = source_roles
                    if not passed:
                        failed.append({"name": cond["name"], "fail": reason})
                    continue
                passed = (evaluate(cond.get("expr") or "", refs, semantics=2)
                          if cond.get("_semantics") == 2 else evaluate(cond.get("expr") or "", refs))
                if not passed:
                    message = cond.get("fail")
                    failed.append(
                        {
                            "name": cond["name"],
                            "fail": message if isinstance(message, str) and message else "条件未通过",
                        }
                    )
            except Unavailable as exc:
                if human is None or cond.get("_semantics") == 2:
                    failed.append({"name": cond["name"], "fail": "条件不可校验：" + str(exc)})
                else:
                    human.append(
                        {"name": cond["name"], "rule": str(cond.get("expr") or ""), "reason": str(exc)}
                    )
        if not failed and (action.get("writeback") or action.get("sysId")):
            from types import SimpleNamespace

            from app.modules.integration.action_edits import business_edits
            from app.modules.integration.action_effects import preflight_effects
            from app.modules.integration.source_database import preflight_lifecycle

            run = SimpleNamespace(
                code=context.get("actionRunId", "DRY-RUN"),
                ontology_id=require_ontology_id(self.session),
                obj_kind=context.get("objKind"),
                obj_id=context.get("objId"),
                params=params,
                params_text=None,
                type_version=action.get("version"),
                action_type_code=action.get("id"),
            )
            try:
                await preflight_lifecycle(self.session, self.user, run, action)
                from app.modules.integration.http_lifecycle import prepare as prepare_http_lifecycle
                if completed_http is None:
                    await prepare_http_lifecycle(self.session, self.user, run, action)
                if action.get("writeback"):
                    await business_edits(self.session, self.user, run, action)
                    await preflight_effects(self.session, self.user, run, action)
            except AppError as exc:
                label = "生命周期条件" if exc.code.startswith("LIFECYCLE_") else "操作与副作用映射"
                failed.append({"name": label, "fail": exc.message})
        result = {"passed": not failed, "checked": len(conds), "failed": failed}
        if human:
            result["humanChecks"] = human
        return result

    async def check(
        self,
        action_type_code: str,
        context: dict[str, Any],
        *,
        pre_fetch: dict[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity
        await enforce(self.session, self.user, [identity("action", action_type_code)], "execute")
        action = await definition(self.session, action_type_code, ViewContext(), "published", None)
        result = await self.run(action, context, pre_fetch=pre_fetch)
        self.human_checks = result.get("humanChecks", [])
        return result["failed"]
