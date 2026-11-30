"""Shared lifecycle enforcement and append-only history for controlled writes and CDC facts."""

import hashlib
import re
from datetime import date, datetime
from enum import Enum

from sqlalchemy import select

from app.common.object_identity import property_column
from app.common.ontology import require_ontology_id
from app.core import clock
from app.modules.dynamic.lifecycle_contract import contract, evaluate_lifecycle, invalid, same_value
from app.modules.dynamic.rules_models import Lifecycle, LifecycleChange, LifecycleTransition, LifecycleVersion


def property_api(obj, field):
    props = {p.api_name: p for p in obj.properties}
    if field not in props:
        bracket = re.search(r"[（(]\s*([^（）()]+?)\s*[）)]\s*$", field or "")
        api = bracket[1] if bracket else (field or "").removeprefix(f"{obj.code}.")
        matches = [p.api_name for p in obj.properties if p.api_name == api or p.display_name == field]
        if len(matches) != 1:
            raise invalid("生命周期状态字段没有唯一的公开属性", "LIFECYCLE_FIELD_UNAVAILABLE")
        field = matches[0]
    return field


def plain(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


async def lifecycle_plan(session, obj):
    lc = await session.scalar(
        select(Lifecycle)
        .where(
            Lifecycle.object_type_id == obj.id,
            Lifecycle.version.is_not(None),
        )
        .with_for_update(read=True)
    )
    if lc is None:
        return None
    from app.modules.dynamic.sections import lifecycle_def

    plan = await lifecycle_def(session, lc)
    plan["field"] = property_api(obj, lc.field)
    plan["lifecycleId"] = lc.id
    version = await session.scalar(
        select(LifecycleVersion).where(
            LifecycleVersion.lifecycle_id == lc.id, LifecycleVersion.version == lc.version
        )
    )
    if version is None or not plan["states"]:
        raise invalid("当前生命周期固定版本不可用", "LIFECYCLE_VERSION_UNAVAILABLE")
    ids = dict(
        (
            await session.execute(
                select(LifecycleTransition.tr_code, LifecycleTransition.id).where(
                    LifecycleTransition.version_id == version.id
                )
            )
        ).all()
    )
    for transition in plan["transitions"]:
        transition["dbId"] = ids[transition["id"]]
    return plan


async def append_change(
    session,
    plan,
    code,
    before,
    after,
    transition,
    *,
    identity,
    by,
    user_id=None,
    label=None,
    alert_id=None,
    at=None,
):
    old, new = before.get(plan["field"], "") if before is not None else "", after[plan["field"]]
    key = (
        "lifecycle:"
        + hashlib.sha256(
            f"{require_ontology_id(session)}\0{identity}\0{code}\0{plan['field']}".encode()
        ).hexdigest()[:54]
    )
    previous = await session.scalar(select(LifecycleChange).where(LifecycleChange.code == key))
    if previous is not None:
        if (previous.from_state, previous.to_state, previous.lifecycle_id) != (old, new, plan["lifecycleId"]):
            raise invalid("同一写入的生命周期历史与实际变化冲突", "IDEMPOTENCY_CONFLICT")
        return
    session.add(
        LifecycleChange(
            code=key,
            lifecycle_id=plan["lifecycleId"],
            at=at or clock.now(),
            obj_id=str(code)[:64],
            obj_label=(label or str(code))[:200],
            from_state=old,
            to_state=new,
            transition_id=transition.get("dbId") if transition else None,
            by=by[:200],
            alert_id=alert_id,
            created_by=user_id,
            is_seed=False,
        )
    )


async def retain_action_change(
    session, user, run, obj, governed, code, row, values, *, apply=True, create=False
):
    apply = apply and session.info.get("scenario_capture") is None
    await _retain_action_change(session, user, run, obj, governed, code, row, values, apply=apply, create=create)
    if apply:
        from app.modules.semantics.service import invalidate
        columns = {p.api_name: c for p in obj.properties if (c := property_column(p, governed)) is not None}
        before = {api: plain(row[c.name]) for api, c in columns.items() if c.name in row} if not create else None
        changes = {api: plain(values[c.name]) for api, c in columns.items() if c.name in values}
        after = {**(before or {}), **changes}
        fields = None if create else [api for api, value in changes.items()
                                     if api not in before or type(before[api]) is not type(value) or before[api] != value]
        await invalidate(session, obj.code, code, fields, before=before, after=after)


async def _retain_action_change(
    session, user, run, obj, governed, code, row, values, *, apply=True, create=False
):
    """Validate every touched state field; add authorized effects before the caller's transaction writes."""
    plan = await lifecycle_plan(session, obj)
    if plan is None:
        return
    columns = {p.api_name: c for p in obj.properties if (c := property_column(p, governed)) is not None}
    field = plan["field"]
    if field not in columns:
        raise invalid("生命周期状态字段缺少受控映射", "LIFECYCLE_FIELD_UNAVAILABLE")
    if columns[field].name not in values:
        if create:
            raise invalid("新建对象须显式配置生命周期初始状态", "LIFECYCLE_INITIAL_STATE_REQUIRED")
        return
    before = {api: plain(row[c.name]) for api, c in columns.items() if c.name in row} if not create else None
    after = {api: plain(values[c.name]) for api, c in columns.items() if c.name in values}
    if before is not None and before.get(field) == after[field]:
        return
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity as resource_identity

    transitions = [
        t
        for t in plan["transitions"]
        if before is not None
        and t["from"] == before.get(field)
        and t["to"] == after[field]
        and t["trigger"] == "动作"
        and t.get("actionId") == getattr(run, "action_type_code", None)
    ]
    reads = {field}
    for transition in transitions:
        from app.modules.dynamic.lifecycle_contract import guard_fields
        guard = contract(transition.get("guard"), "guard")
        if isinstance(guard, dict):
            from app.modules.semantics.contracts import resolve
            ref = guard["condition"]
            plan.setdefault("conditionDefinitions", {})[f"{ref['id']}:{ref['version']}"] = await resolve(
                session, ref["id"], ref["version"], obj.code, user=user)
        reads.update(guard_fields(guard, plan.get("conditionDefinitions")))
    await enforce(
        session, user, [resource_identity("property", obj.code, api) for api in reads], "read", unmasked=True
    )
    transition, effects = evaluate_lifecycle(
        plan,
        before,
        after,
        params=getattr(run, "params", None) or {},
        action_code=getattr(run, "action_type_code", None),
    )
    from app.modules.integration.action_edits import column_value, writable_columns

    writable = writable_columns(obj, governed, allow_user_edit_mirror=True)
    props = {p.api_name: p for p in obj.properties}
    for api, value in effects.items():
        prop, column = props.get(api), columns.get(api)
        if (
            prop is None
            or column is None
            or column.name not in writable
            or prop.is_pk
            or prop.is_sensitive
            or prop.visibility == "hidden"
            or prop.transform
        ):
            raise invalid("生命周期结果属性不在安全可写授权中")
        await enforce(session, user, [resource_identity("property", obj.code, api)], "execute", unmasked=True)
        values[column.name] = column_value(governed.table.c[column.name], value)
    if apply and not create:
        await append_change(
            session,
            plan,
            code,
            before,
            after,
            transition,
            identity=f"action:{run.code}:{obj.code}",
            by=f"动作 {run.code}" + (" · 初始状态" if create else ""),
            user_id=user.id,
            label=getattr(run, "obj_label", None),
            alert_id=getattr(run, "alert_id", None),
        )


async def retain_observed_change(session, obj, code, before, after, *, event_id, by="CDC", at=None):
    """External facts always advance; record invalid migrations without executing their effects."""
    from app.core.errors import AppError
    from app.modules.admin.repo import insert_audit

    async def audit(reason):
        await insert_audit(
            session,
            actor=by,
            action=f"外部生命周期事实不可表示/核验：{reason}",
            target=f"{obj.code}:{code}"[:200],
            ip="",
        )

    if not isinstance(code, str) or not 0 < len(code) <= 64:
        await audit("LIFECYCLE_OBJECT_ID_UNAVAILABLE")
        return

    try:
        plan = await lifecycle_plan(session, obj)
    except AppError as exc:
        await audit(exc.code)
        return
    if plan is None or plan["field"] not in after or before is None or plan["field"] not in before:
        return
    field = plan["field"]
    if before[field] == after[field]:
        return
    transition, reason, unverified = None, "", False
    try:
        for candidate in plan["transitions"]:
            if candidate["from"] != before[field] or candidate["to"] != after[field]:
                continue
            guard = contract(candidate.get("guard"), "guard")
            if isinstance(guard, dict):
                from app.modules.semantics.contracts import resolve
                ref = guard["condition"]
                plan.setdefault("conditionDefinitions", {})[f"{ref['id']}:{ref['version']}"] = await resolve(
                    session, ref["id"], ref["version"], obj.code)
        transition, effects = evaluate_lifecycle(plan, before, after, observed=True)
        if any(api not in after or not same_value(after[api], value) for api, value in effects.items()):
            transition, reason = None, "结果未满足"
    except Exception as exc:
        if not isinstance(exc, AppError):
            raise
        reason = exc.code
        unverified = reason not in {"LIFECYCLE_TRANSITION_DENIED", "LIFECYCLE_GUARD_FAILED"}
    if not all(isinstance(v, str) and 0 < len(v) <= 64 for v in (before[field], after[field])):
        await audit("LIFECYCLE_STATE_UNAVAILABLE")
        return
    await append_change(
        session,
        plan,
        code,
        before,
        after,
        transition,
        identity=f"observed:{obj.code}:{event_id}",
        by=by + ((f" · 未核验 {reason}" if unverified else f" · 违规 {reason}") if reason else ""),
        at=at,
    )
