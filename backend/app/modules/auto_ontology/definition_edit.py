"""Reviewable patches over server-read definitions, saved through the existing writers."""

import hashlib
import json
from copy import deepcopy

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.common.auth import CurrentUserDep, check_func
from app.common.context import ViewContext
from app.core.errors import AppError, NotFound, VersionConflict
from app.db.session import SessionDep
from app.modules.auto_ontology.assistant_contracts import FIELDS, PAGES, FunctionEditIn, Target, clean_draft, clean_json

router = APIRouter()
KINDS = {"relation": "link", "dictionary": "dimension"}


class EditBaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    targetId: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")

    @field_validator("targetId")
    @classmethod
    def valid_identifier(cls, value):
        return FunctionEditIn.valid_identifier(value)


class EditApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    edit: FunctionEditIn
    patch: dict = Field(min_length=1, max_length=32)


def rule_values(definition):
    trigger, stage = definition.get("trigger") or {}, definition.get("autoStage") or {}
    return {
        "name": definition.get("name", ""),
        "desc": definition.get("desc", ""),
        "level": definition.get("level", "中"),
        "objKind": definition.get("objKind", ""),
        "triggerKind": trigger.get("kind", ""),
        "eventType": trigger.get("eventId", ""),
        "condition": definition.get("expr", ""),
        "actionType": stage.get("actionTypeId", ""),
        "executionMode": stage.get("executionMode", "confirm"),
        **{key: deepcopy(definition.get(key)) for key in ("conds", "logic", "trigger", "autoStage", "dedupe", "cooldown", "output")},
    }


async def read_definition(session, user, target, target_id, *, ctx=None):
    from app.modules.static.service import StaticService

    svc = StaticService(session, ctx or ViewContext(), user)
    if target in {"object", "relation", "metric", "dimension", "dictionary", "knowledge"}:
        method = {
            "object": svc.object_detail,
            "relation": svc.link_detail,
            "metric": svc.metric_detail,
            "dimension": svc.dim_detail,
            "dictionary": svc.dim_detail,
            "knowledge": svc.knowledge_detail,
        }[target]
        raw = await method(target_id, full=True) if target in {"dimension", "dictionary"} else await method(target_id)
        value = {**raw, **raw.get("brief", {}), **raw.get("meta", {})}
        if target == "object":
            value["properties"] = raw.get("props", [])
            value["conflict"] = str(value.get("conflict", "")).partition("（")[0]
        if target == "metric":
            from app.modules.static.metric_versions import meta_def

            value.update(meta_def(raw.get("def")))
            from app.modules.static.models import Metric

            value["dims"] = await session.scalar(select(Metric.dims).where(Metric.code == target_id, Metric.ontology_id == user.ontology_id)) or []
            value.update({key: (raw.get("execDef") or {}).get(key, None if key in {"defaultRange", "relationPlan"} else "") for key in ("timeField", "defaultFilter", "defaultRange", "relationPlan")})
        if target == "dictionary" and value.get("kind") != "码表":
            raise NotFound("该定义不是字典")
        if target in {"dimension", "dictionary"}:
            value["levels"] = [{key: child for key, child in row.items() if key in {"name", "api", "source", "note"}} for row in value.get("levels", [])]
            for field in ("values", "mappings"):
                allowed, _ = ROW_FIELDS[field]
                value[field] = [{key: child for key, child in row.items() if key in allowed or key == "key"} for row in value.get(field, []) if field != "values" or not row.get("until")]
    elif target == "action":
        from app.modules.action.service import ActionTypeService

        value = await ActionTypeService(session).one(ViewContext(), target_id)
        value.update({key: value.get("writeback", {}).get(key, []) for key in ("edits", "effects")})
        value["config"] = {key: value.get(key) for key in ("sysId", "endpoint", "idemKey", "httpMapping", "httpEndpointId")}
        from app.modules.action.policy import version_policies
        from app.modules.action.models import ActionType

        action = await session.scalar(select(ActionType).where(ActionType.code == target_id, ActionType.ontology_id == user.ontology_id))
        value["policy"] = (await version_policies(session, [(action.id, action.version)])).get(action.id)
    elif target == "event":
        from app.modules.event.service import EventTypeService

        value = await EventTypeService(session).one(ViewContext(), target_id)
        value["subs"] = value.get("subscribers", [])
    elif ctx and ctx.ver:
        from app.modules.versioning.repo import ReleaseRepo

        release = await ReleaseRepo(session).by_ver_or_404(ctx.ver)
        definition = (release.snapshot.get("rules") or {}).get(target_id)
        if definition is None:
            raise NotFound("规则在该版本不存在")
        value = rule_values(definition)
    else:
        from app.modules.dynamic.rules_service import RuleService

        svc = RuleService(session, user)
        rule = await svc.get(target_id)
        if rule.version is None:
            raise NotFound("规则尚无已保存版本")
        value = rule_values(svc._def(rule, await svc._actions()))
    if value.get("status") in {"草稿", "已下线", "已删除"}:
        raise NotFound("请选择已有的有效定义")
    for key, kind in FIELDS[target].items():
        if kind in {"str", "code"} and value.get(key) is None:
            value[key] = ""
    return {
        key: deepcopy(
            value.get(key, [] if FIELDS[target][key] in {"properties", "levels", "strings", "rows"}
                      else None if FIELDS[target][key] in {"relationPlan", "object", "duration"} else "")
        )
        for key in FIELDS[target]
    }


async def definition_edit_base(session, user, target, edit):
    check_func(user, PAGES[target], "manage")
    if target == "function":
        from app.modules.auto_ontology.assistant import function_edit_base

        return await function_edit_base(session, user, edit)
    from app.modules.static.cr_write import HOLDING
    from app.modules.static.models import ChangeRequest, CrTarget
    from app.modules.versioning.repo import ReleaseRepo

    kind = KINDS.get(target, target)
    holder = await session.scalar(
        select(ChangeRequest.code)
        .join(CrTarget, CrTarget.cr_id == ChangeRequest.id)
        .where(
            ChangeRequest.ontology_id == user.ontology_id,
            CrTarget.target_kind == kind,
            CrTarget.target_id == edit.target_id,
            ChangeRequest.status.in_(HOLDING),
        )
        .limit(1)
    )
    if holder:
        raise AppError(
            "该定义已有未完成编辑，请先处理原草稿再使用助手修改", code="TARGET_IN_OTHER_CR", status_code=409
        )
    release = await ReleaseRepo(session).latest()
    if release is None:
        raise AppError("当前本体尚无可固定的保存版本", code="DEFINITION_VERSION_UNAVAILABLE", status_code=409)
    base = await read_definition(session, user, target, edit.target_id)
    clean_json(base)
    digest = hashlib.sha256(
        json.dumps(
            [user.ontology_id, target, edit.target_id, base],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    context = {
        "targetId": edit.target_id,
        "version": release.ver,
        "lockVersion": release.id,
        "baseDigest": digest,
    }
    if (
        (edit.lock_version is not None and edit.lock_version != release.id)
        or (edit.version is not None and edit.version != release.ver)
        or (edit.base_digest is not None and edit.base_digest != digest)
    ):
        raise VersionConflict(details=context)
    return base, context


ROW_FIELDS = {
    "params": ({"name", "api", "type", "required", "def", "rule"}, "api"),
    "conds": ({"kind", "name", "expr", "fail"}, "name"),
    "edits": ({"op", "obj", "field"}, None),
    "effects": ({"kind", "target", "when", "note"}, "target"),
    "payload": ({"name", "api", "type", "required", "desc", "sample", "schema"}, "api"),
    "subs": ({"kind", "name", "ruleId", "filter", "then", "status"}, "name"),
    "values": ({"code", "name", "parent", "note", "level", "synonyms", "status"}, "key"),
    "mappings": ({"phrase", "targets", "match", "source", "resolve"}, "key"),
}


def row_sections(section, before, patch):
    allowed, identity = ROW_FIELDS[section]
    def key(row):
        return row.get(identity) if identity else f"{row.get('op', '')}:{row.get('obj', '')}"
    previous = {key(row): row for row in before or []}
    rows, seen = [], set()
    for item in patch:
        if not isinstance(item, dict) or set(item) - allowed - {"key", "_delete"}:
            raise ValueError("明细包含不支持的字段")
        row_key = key(item)
        if not isinstance(row_key, str) or not row_key or row_key in seen or type(item.get("_delete", False)) is not bool:
            raise ValueError("明细须包含唯一定位键")
        seen.add(row_key)
        old = previous.get(row_key)
        if item.get("_delete"):
            if old is None:
                raise ValueError("要删除的明细不存在")
            rows.append({"key": row_key, "op": "delete", "before": old})
            continue
        after = {**{k: v for k, v in (old or {}).items() if k in allowed}, **{k: v for k, v in item.items() if k in allowed}}
        if old is None or any(after.get(k) != old.get(k) for k in after):
            rows.append({"key": row_key, "op": "update" if old else "add", "before": old, "after": after})
    return {"section": section, "rows": rows} if rows else None


def replacement_patch(target, current: dict, desired: dict) -> dict:
    """Translate reviewed whole-field replacement to the normal incremental contract.

    Omitted top-level fields stay untouched. Clear a field explicitly with its
    supported empty value. Row arrays and qa objects have replacement semantics.
    """
    if target not in FIELDS or not isinstance(desired, dict) or set(desired) - FIELDS[target].keys():
        raise AppError("定义替换字段无效", code="DEFINITION_REPLACEMENT_INVALID", status_code=422)
    clean_json(desired)
    result = {}
    for field, value in desired.items():
        before = current.get(field)
        if before == value:
            continue
        row_contract = field == "properties" and target == "object" or field in ROW_FIELDS and target in {"action", "event", "dimension", "dictionary"}
        if row_contract:
            if not isinstance(value, list):
                raise AppError("明细替换须显式提供数组，清空使用空数组", code="DEFINITION_REPLACEMENT_INVALID", status_code=422)
            identity = "api" if field == "properties" else ROW_FIELDS[field][1]
            def key(row):
                if not isinstance(row, dict):
                    raise AppError("明细替换须为对象数组", code="DEFINITION_REPLACEMENT_INVALID", status_code=422)
                return row.get(identity) if identity else f"{row.get('op', '')}:{row.get('obj', '')}"
            previous = {key(row): row for row in before or []}
            replacements, seen = [], set()
            for row in value:
                row_key = key(row)
                if not isinstance(row_key, str) or not row_key or row_key in seen or row.get("_delete"):
                    raise AppError("完整明细须包含唯一稳定键，删除请从数组移除该行", code="DEFINITION_REPLACEMENT_INVALID", status_code=422)
                seen.add(row_key)
                after = deepcopy(row)
                old = previous.get(row_key, {})
                if field == "properties":
                    for flag in ("pk", "title", "dim", "sensitive"):
                        if old.get(flag) and flag not in after:
                            after[flag] = False
                missing = set(old) - after.keys()
                if missing:
                    raise AppError("明细字段不能通过省略删除，请显式填写清空值", code="DEFINITION_REPLACEMENT_INVALID", status_code=422, details={"field": field, "key": row_key, "missing": sorted(missing)})
                replacements.append(after)
            for row_key in sorted(previous.keys() - seen):
                locator = {identity: row_key} if identity else {column: previous[row_key][column] for column in ("op", "obj")}
                replacements.append({**locator, "_delete": True})
            result[field] = replacements
        elif field == "inputDescriptions" and target == "function":
            try:
                value = clean_draft(target, {field: value})[field]
            except (ValueError, TypeError) as error:
                raise AppError("参数说明替换须为名称唯一的说明行数组", code="DEFINITION_REPLACEMENT_INVALID", status_code=422) from error
            names = {row["name"] for row in value}
            result[field] = [*value, *({"name": row["name"], "desc": ""} for row in before or [] if row["name"] not in names)]
        elif field == "qa" and target in {"dimension", "dictionary"}:
            if not isinstance(value, dict):
                raise AppError("问数配置替换须为对象，清空使用空对象", code="DEFINITION_REPLACEMENT_INVALID", status_code=422)
            result[field] = {**value, **{key: None for key in (before or {}).keys() - value.keys()}}
        elif field == "config" and target == "action" and isinstance(value, dict):
            result[field] = {"sysId": None, "endpoint": "—", "idemKey": "", "httpMapping": None, "httpEndpointId": None, **value}
        elif field == "policy" and target == "action" and isinstance(value, dict):
            result[field] = {"callers": None, "limits": None, "overflow": "stage", **value}
        elif field in {"trigger", "autoStage"} and target == "rule" and isinstance(value, dict):
            # The rule writer preserves omitted nested keys. Require an explicit
            # empty value where the caller wants to remove existing configuration.
            missing = (before or {}).keys() - value.keys() - {"runAsUserId"}
            if missing:
                raise AppError("规则嵌套配置删除须显式提供清空值", code="DEFINITION_REPLACEMENT_INVALID", status_code=422, details={"field": field, "missing": sorted(missing)})
            result[field] = value
        else:
            result[field] = value
    try:
        return clean_draft(target, result)
    except (ValueError, TypeError) as error:
        raise AppError("所选定义替换不符合原保存合同，请显式填写支持的清空值", code="DEFINITION_REPLACEMENT_INVALID", status_code=422) from error


def edit_sections(target, base, patch):
    patch = clean_draft(target, patch)
    for key in ("api",):
        if base and key in patch and patch[key] != base.get(key):
            raise AppError(
                "已有定义的 API 编码不可通过助手修改", code="DEFINITION_EDIT_INVALID", status_code=422
            )
    patch = {key: value for key, value in patch.items() if value != base.get(key)}
    rows = [
        {
            "key": key,
            "op": "delete" if target == "metric" and key in {"timeField", "defaultFilter", "relationPlan", "defaultRange"} and not value else "update",
            "before": base.get(key),
            "after": value,
        }
        for key, value in patch.items()
        if key != "properties" and not (key in ROW_FIELDS and target in {"action", "event", "dimension", "dictionary"}) and key not in {"config", "policy", "qa"}
    ]
    sections = [{"section": "content" if target == "knowledge" else "def", "rows": rows}] if rows else []
    for key, value in patch.items():
        if key in ROW_FIELDS and target in {"action", "event", "dimension", "dictionary"}:
            section = row_sections(key, base.get(key, []), value)
            if section:
                sections.append(section)
        elif key in {"config", "policy"} and target == "action":
            after = None if value is None else {**(base.get(key) or {}), **value}
            sections.append({"section": key, "rows": [{"key": "cfg" if key == "config" else "policy", "op": "delete" if value is None else "update", "before": base.get(key), "after": after}]})
        elif key == "qa" and target in {"dimension", "dictionary"}:
            if value is None:
                raise ValueError("问数配置须为JSON对象")
            sections.append({"section": "qa", "rows": [{"key": k, "op": "delete" if v is None else "update", "before": (base.get("qa") or {}).get(k), "after": v} for k, v in value.items()]})
    if target == "object" and "properties" in patch:
        previous = {p["api"]: p for p in base.get("properties", [])}
        props, seen = [], set()
        for prop in patch["properties"]:
            api = prop.get("api")
            if not api or api in seen or "required" in prop:
                raise AppError(
                    "属性须包含唯一 api；必填性不属于现有属性保存合同",
                    code="DEFINITION_EDIT_INVALID",
                    status_code=422,
                )
            seen.add(api)
            if "type" in prop:
                from app.modules.static.writeback import P_TYPES, _prop_type

                try:
                    _prop_type(prop["type"], api)
                except AppError:
                    message = f"属性 {api} 的类型 {prop['type']} 不在原保存合同中，请选择 {'、'.join(sorted(P_TYPES))}"
                    raise AppError(message, code="DEFINITION_EDIT_INVALID", status_code=422, details={"issues": [{"field": f"properties.{api}.type", "message": message}]}) from None
            before = previous.get(api)
            if prop.get("_delete"):
                if before is None:
                    raise ValueError("要删除的属性不存在")
                props.append({"key": api, "op": "delete", "before": before})
                continue
            after = {**(before or {}), **{key: value for key, value in prop.items() if key != "_delete"}}
            if before is None:
                is_hidden = after.get("visibility") == "hidden"
                is_sensitive = bool(after.get("sensitive"))
                is_long = after.get("type") in ("long_text", "长文本")
                if not is_hidden and not is_sensitive and not is_long:
                    after.setdefault("filterable", True)
                    after.setdefault("sortable", True)
                    after.setdefault("listed", True)
                    if after.get("type") in ("string", "str", "text", "enum", "文本", "枚举") or after.get("pk") or after.get("title"):
                        after.setdefault("searchable", True)
            if before != after:
                props.append(
                    {"key": api, "op": "update" if before else "add", "before": before, "after": after}
                )
        if props:
            sections.append({"section": "properties", "rows": props})
    return sections


@router.post("/assistant:edit-base")
async def edit_base(body: EditBaseIn, session: SessionDep, user: CurrentUserDep):
    # version-only is resolved on the server; the client never supplies the original definition.
    if body.target == "function":
        from app.modules.functions.service import current_select
        from app.modules.functions.models import Function

        row = (
            await session.execute(
                current_select().where(
                    Function.code == body.targetId, Function.ontology_id == user.ontology_id
                )
            )
        ).one_or_none()
        if row is None or not row[2]:
            raise NotFound("函数不存在或尚无版本")
        edit = FunctionEditIn(targetId=body.targetId, version=row[2])
    else:
        from app.modules.versioning.repo import ReleaseRepo

        release = await ReleaseRepo(session).latest()
        if release is None:
            raise NotFound("当前本体尚无保存版本")
        edit = FunctionEditIn(targetId=body.targetId, version=release.ver)
    base, context = await definition_edit_base(session, user, body.target, edit)
    return {
        "target": body.target,
        "name": base.get("title") or base.get("name") or body.targetId,
        "base": base,
        **context,
    }


@router.post("/assistant:apply")
async def apply_edit(body: EditApplyIn, session: SessionDep, user: CurrentUserDep):
    if body.edit.lock_version is None or body.edit.version is None or body.target != "function" and body.edit.base_digest is None:
        raise AppError("缺少完整原定义版本，请重新读取", code="DEFINITION_EDIT_INVALID", status_code=422)
    check_func(user, PAGES[body.target], "manage")
    check_func(user, "releases", "manage")
    await definition_write_locks(session, body.target, body.edit.target_id)
    base, _ = await definition_edit_base(session, user, body.target, body.edit)
    if body.target == "function":
        from app.modules.functions.schemas import SaveIn
        from app.modules.functions.service import save

        patch = clean_draft("function", body.patch)
        if "name" in patch and patch["name"] != base["name"]:
            raise AppError("已有函数名不可修改", code="DEFINITION_EDIT_INVALID", status_code=422)
        value = {**base, **patch}
        value.pop("name", None)
        # Re-inferred signatures may remove parameters whose descriptions were untouched.
        value["inputDescriptions"] = patch.get("inputDescriptions", [])
        return await save(session, user, SaveIn.model_validate({**value, "lockVersion": body.edit.lock_version}), body.edit.target_id)
    try:
        sections = edit_sections(body.target, base, body.patch)
    except (ValueError, TypeError):
        raise AppError("修改字段或类型不符合当前定义合同", code="DEFINITION_EDIT_INVALID", status_code=422) from None
    if not sections:
        raise AppError("所选字段没有变化", code="DEFINITION_EDIT_INVALID", status_code=422)
    if body.target == "rule":
        return await apply_rule_patch(session, user, body.edit, base, clean_draft("rule", body.patch))
    from app.modules.static.router import apply_model_change
    from app.modules.static.schemas import ApplyModelIn

    return await apply_model_change(
        ApplyModelIn.model_validate(
            {
                "target": {
                    "kind": KINDS.get(body.target, body.target),
                    "id": body.edit.target_id,
                    "name": base.get("name"),
                },
                "sections": sections,
                "lockVersion": body.edit.lock_version,
                "title": "AI 辅助修改定义",
            }
        ),
        session,
        user,
    )


async def apply_rule_patch(session, user, edit, base, patch):
    from app.modules.dynamic.rules_router import apply_rule
    from app.modules.dynamic.rules_schemas import RuleApplyIn
    from app.modules.dynamic.rules_service import RuleService
    from app.modules.static.cr_write import CrWriteService
    from app.modules.static.schemas import TargetIn

    svc = RuleService(session, user)
    rule = await svc.get(edit.target_id)
    definition = svc._def(rule, await svc._actions())
    trigger, stage = deepcopy(definition["trigger"]), deepcopy(definition["autoStage"])
    trigger.update(patch.get("trigger") or {})
    stage.update(patch.get("autoStage") or {})
    if "triggerKind" in patch:
        trigger["kind"] = patch["triggerKind"]
    if "eventType" in patch:
        trigger["eventId"] = patch["eventType"]
    if "actionType" in patch:
        stage["actionTypeId"] = patch["actionType"]
    if "executionMode" in patch:
        stage["executionMode"] = patch["executionMode"]
    values = {"autoStage": stage, **{key: patch[key] for key in ("name", "desc", "level", "objKind", "conds", "logic", "dedupe", "cooldown", "output") if key in patch}}
    if "condition" in patch:
        values["expr"] = patch["condition"]
    if {"triggerKind", "eventType", "trigger"} & patch.keys():
        values["trigger"] = trigger
    code, _ = await CrWriteService(session).open_draft_for_save(
        user, TargetIn(kind="rule", id=edit.target_id, name=base["name"]), "AI 辅助修改规则"
    )
    await svc.open_draft(edit.target_id, code)
    return await apply_rule(
        svc,
        session,
        user,
        edit.target_id,
        RuleApplyIn.model_validate({**values, "cr": code, "releaseLockVersion": edit.lock_version}),
    )


async def load_definition_draft(session, user, target: str, target_id: str):
    """Public definition-only adapter shared by plans and model delivery tools."""
    snapshot = await edit_base(EditBaseIn(target=target, targetId=target_id), session, user)
    return {"draft": snapshot["base"], "edit": {key: snapshot[key] for key in ("targetId", "baseDigest", "version", "lockVersion") if key in snapshot}}


async def definition_write_locks(session, target, target_id=None):
    from app.db.dialects import get_adapter
    from app.modules.static.cr_write import CR_CODE_LOCK
    from app.modules.static.publish import PUBLISH_LOCK

    adapter = get_adapter(session)
    if target == "function":
        await adapter.xact_lock(session, "functions.definition")
    if target == "rule":
        await adapter.xact_lock(session, "dynamic.rule.code")
    await adapter.xact_lock(session, CR_CODE_LOCK)
    if target_id:
        await adapter.xact_lock(session, f"static.cr.target.{KINDS.get(target, target)}:{target_id}")
    await adapter.xact_lock(session, PUBLISH_LOCK)


async def apply_definition_draft(session, user, target: str, target_id: str | None, draft: dict, selected_fields: list[str], edit: dict | None = None):
    """Use the normal validated writers, leaving commit ownership to the caller."""
    from app.modules.auto_ontology.build_plans import apply_new
    from app.modules.auto_ontology.assistant_contracts import clean_json
    from app.modules.versioning.repo import ReleaseRepo

    if target not in FIELDS or not selected_fields or len(selected_fields) != len(set(selected_fields)) or set(selected_fields) - draft.keys():
        raise AppError("请选择有效定义差异", code="DEFINITION_EDIT_INVALID", status_code=422)
    check_func(user, PAGES[target], "manage")
    check_func(user, "releases", "manage")
    clean_json(draft)
    patch = clean_draft(target, {key: draft[key] for key in selected_fields})
    await definition_write_locks(session, target, target_id)
    if target_id:
        if edit is None or edit.get("targetId") != target_id:
            raise AppError("缺少可信原定义版本", code="DEFINITION_EDIT_INVALID", status_code=422)
        result = await apply_edit(EditApplyIn.model_validate({"target": target, "edit": edit, "patch": patch}), session, user)
    else:
        release = await ReleaseRepo(session).latest()
        result = await apply_new({"target": target}, {"releaseLockVersion": release.id if release else 0}, patch, session, user)
    return {**result, "targetId": result.get("targetId") or result.get("id") or target_id}
