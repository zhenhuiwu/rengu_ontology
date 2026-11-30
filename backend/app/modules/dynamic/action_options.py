"""Read-only action launch metadata; reuse execution checks without dispatching."""

from types import SimpleNamespace

from sqlalchemy import func, select

from app.common.auth import check_func, resolve_user
from app.common.object_identity import identity_rows, primary_column
from app.common.pagination import Page
from app.common.row_filter import apply_row_filter
from app.core.errors import AppError, NotFound
from app.modules.action.models import ActionType, TypeStatus
from app.modules.integration.action_edits import (
    CREATE_PLACEHOLDER_ID,
    declared_text,
    execution_definition,
    existing_row,
    external_webhook,
    is_create_only_action,
    mapping_json,
    object_binding,
    object_operation,
    relation_binding,
)
from app.modules.integration.execution import resolve_mcp_action_operation, submit_adapter
from app.modules.integration.models import ExtSystem


async def launch_definition(session, user, catalog, code, *, identity=None):
    check_func(user, "action-center", "manage")
    action = await session.scalar(select(ActionType).where(ActionType.code == code))
    if action is None:
        raise NotFound("动作类型不存在")
    run = SimpleNamespace(
        action_type_code=code,
        type_version=action.version,
        sys_code=action.system.code if action.system else None,
    )
    definition = await execution_definition(session, run)
    meta = catalog.action_meta(code) or {}
    if not meta.get("approvalConfigured"):
        raise AppError("动作未配置可用审批人", code="ACTION_APPROVAL_NOT_CONFIGURED", status_code=503)
    if not definition.get("targetKind"):
        raise AppError("动作没有明确的目标对象类型", code="ACTION_TARGET_UNAVAILABLE", status_code=503)
    obj, governed = await object_binding(session, definition["targetKind"])
    # Resolve every explicit operation binding, including both endpoints, before advertising availability.
    declared = await external_webhook(session, definition)
    for edit in definition["writeback"]["edits"]:
        if declared and declared_text(edit.get("field")):
            continue  # 外部 Webhook 声明效果：本地不执行，也不绑定本地对象
        mapping_json(edit.get("field"))
        if edit.get("op") in ("关联", "解绑"):
            await relation_binding(session, edit.get("obj"))
        elif edit.get("op") == "函数" and edit.get("obj") in ("*", None, ""):
            continue
        else:
            await object_binding(session, edit.get("obj"))
    from app.modules.action.execution_options import action_operation_objects

    affected_objects = await action_operation_objects(session, definition)
    for affected in affected_objects:
        await object_operation(session, user, affected, definition)
    if meta.get("approvalRequired"):
        try:
            approver = await resolve_user(session, meta["approverId"])
            check_func(approver, "action-center", "manage")
            if approver.ontology_role not in ("owner", "editor"):
                raise AppError("审批人仅有只读权限")
            for affected in affected_objects:
                await object_operation(session, approver, affected, definition)
            if identity is not None and not (is_create_only_action(definition) and identity in ("", CREATE_PLACEHOLDER_ID)):
                await existing_row(session, approver, obj, governed, identity, lock=False)
        except AppError:
            raise AppError(
                "审批人没有此本体目标动作的处理权限", code="ACTION_APPROVAL_NOT_CONFIGURED", status_code=503
            ) from None
    if run.sys_code:
        system = await session.scalar(select(ExtSystem).where(ExtSystem.code == run.sys_code))
        if system is None:
            raise AppError("外部系统不存在", code="ACTION_EXECUTOR_UNAVAILABLE", status_code=503)
        if system.endpoint.startswith('database://'):
            from app.modules.integration.source_database import execution_available
            await execution_available(session, user, system, definition)
        elif getattr(system, "protocol", "http_rest") == "mcp_client":
            await resolve_mcp_action_operation(session, system, definition)
        else:
            submit_adapter(system, definition)
    return definition, obj, governed


async def options(session, user, catalog):
    actions = list(
        await session.scalars(
            select(ActionType)
            .where(
                ActionType.retired_release_id.is_(None),
                ActionType.status.in_((TypeStatus.published, TypeStatus.changing)),
            )
            .order_by(ActionType.code)
        )
    )
    result = []
    for action in actions:
        reason, definition = None, None
        try:
            definition, _, _ = await launch_definition(session, user, catalog, action.code)
        except AppError as exc:
            reason = exc.message
        result.append(
            {
                "id": action.code,
                "name": action.name,
                "version": action.version,
                "kind": action.target_kind,
                "createOnly": bool(definition and is_create_only_action(definition)),
                "available": reason is None,
                "reason": reason,
                "params": [
                    {k: v for k, v in p.items() if not k.startswith("_")} for p in definition["params"]
                ]
                if definition
                else [],
                "approval": action.approval,
                "prefetchEnrichments": action.prefetch_enrichments_json or [],
            }
        )
    return result


async def targets(session, user, catalog, code, kw, page):
    _, obj, governed = await launch_definition(session, user, catalog, code)
    from sqlalchemy import String, cast
    from app.common.object_identity import property_column, row_identity_column, row_source, source_columns

    source = row_source(governed)
    mirrored = source is not governed.table
    pk = primary_column(obj, governed)
    identity = cast(source.c[pk.name] if mirrored else pk, String)
    title = next(
        (
            source.c[column.name] if mirrored else column
            for prop in obj.properties
            if prop.is_title and (column := property_column(prop, governed)) is not None and (not mirrored or column.name in source.c)
        ),
        None,
    )
    label = cast(title, String) if title is not None else identity
    identities = identity_rows(governed).subquery()
    id_col = row_identity_column(governed, source)
    statement = select(identity.label("identity"), label.label("label")).where(
        identity.is_not(None),
        identity != "",
        id_col.in_(select(identities.c.row_id).where(identities.c.identity == identity)),
    )
    columns = source_columns(governed, source) if mirrored else governed.columns
    statement = await apply_row_filter(statement, user, governed.object_type, columns, governed.links)
    if governed.projection is not None and governed.scope_column in source.c:
        statement = statement.where(source.c[governed.scope_column] == user.ontology_id)
    meta = catalog.action_meta(code) or {}
    if meta.get("approvalRequired"):
        approver = await resolve_user(session, meta["approverId"])
        statement = await apply_row_filter(statement, approver, governed.object_type, columns, governed.links)
    if kw and kw.strip():
        statement = statement.where(
            identity.contains(kw.strip(), autoescape=True)
            | label.contains(kw.strip(), autoescape=True)
        )
    total = int(await session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    p = page.clamp(total)
    rows = (await session.execute(statement.order_by(identity).offset(p.offset).limit(p.size))).all()
    return Page[dict].of(
        [
            {
                "id": value,
                "label": value
                if not (display := (str(label).strip() if label is not None else "")) or display == value
                else f"{display}（{value}）",
            }
            for value, label in rows
        ],
        total,
        page,
    )
