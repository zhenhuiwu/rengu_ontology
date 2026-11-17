"""Small definition-only catalog for explicit execution mappings."""

from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.action.models import TypeStatus
from app.modules.event.models import EventType
from app.modules.functions.models import FnVersion, Function
from app.modules.integration.action_edits import object_binding, relation_binding, writable_columns
from app.modules.integration.adapters import get_adapter
from app.modules.integration.models import ExtSystem
from app.modules.static.models import LinkType, ObjectStatus, ObjectType


async def action_operation_objects(session, definition, *, cache=None):
    """Objects on which this explicit published action may be granted; grants remain separate."""
    async def resolve(kind, identity):
        key = None
        if cache is not None and isinstance(identity, str):
            key = (
                id(session), require_ontology_id(session), session.sync_session.get_transaction(),
                id(session.info.get("governance_user")), kind, identity,
            )
            if key in cache:
                return cache[key]
        if kind == "event":
            value = await session.scalar(select(EventType).where(
                EventType.code == identity, EventType.status == TypeStatus.published,
                EventType.retired_release_id.is_(None),
            ))
        else:
            try:
                value = await (relation_binding(session, identity) if kind == "relation"
                               else object_binding(session, identity))
            except AppError:
                value = None
        if key is not None:
            cache[key] = value
        return value

    found = {}
    identities = [definition.get("targetKind")]
    for edit in definition.get("writeback", {}).get("edits", []):
        if edit.get("op") in ("关联", "解绑"):
            relation = await resolve("relation", edit.get("obj"))
            if relation is not None:
                _, src, _, dst, _, _ = relation
                found[src.code], found[dst.code] = src, dst
        elif edit.get("obj") and edit.get("obj") != "*":
            identities.append(edit.get("obj"))
    for effect in definition.get("writeback", {}).get("effects", []):
        if effect.get("kind") == "事件":
            event = await resolve("event", effect.get("target"))
            if event is not None:
                identities.append(event.obj_kind)
    for identity in identities:
        if not identity:
            continue
        binding = await resolve("object", identity)
        if binding is not None:
            obj, _ = binding
            found[obj.code] = obj
    return list(found.values())


async def execution_options(session):
    from app.modules.functions.service import version_order

    objects, relations, targets = [], [], []
    for identity in await session.scalars(
        select(ObjectType.code)
        .where(ObjectType.status == ObjectStatus.published)
        .order_by(ObjectType.code)
        .limit(200)
    ):
        try:
            obj, governed = await object_binding(session, identity)
        except AppError:
            continue
        from app.modules.integration.action_edits import is_user_editable_mirror
        user_mirror = is_user_editable_mirror(obj, governed)
        writable = writable_columns(obj, governed, allow_user_edit_mirror=True)
        if not writable:
            continue
        declared_cols = {getattr(c, "name", None) for c in governed.columns.values()}
        objects.append(
            {
                "id": obj.code,
                "name": obj.display_name,
                "api": obj.api_name,
                "properties": [
                    {"api": p.api_name, "name": p.display_name, "type": p.data_type, "pk": bool(p.is_pk or p.api_name == obj.pk_property)}
                    for p in obj.properties
                    if not p.is_sensitive
                    and p.visibility != "hidden"
                    and not p.transform
                    and (
                        bool(p.is_pk or p.api_name == obj.pk_property)
                        or (
                            (p.source_column if user_mirror else (p.backing_column or p.source_column)) in writable
                            and (user_mirror or (p.backing_column or p.source_column) in declared_cols)
                        )
                    )
                ],
            }
        )
    for identity in await session.scalars(select(LinkType.code).order_by(LinkType.code).limit(200)):
        try:
            link, src, _, dst, _, _ = await relation_binding(session, identity)
            relations.append({"id": link.code, "name": link.display_name, "from": src.code, "to": dst.code})
        except AppError:
            continue
    current_version_id = (
        select(FnVersion.id)
        .where(FnVersion.function_id == Function.id)
        .order_by(*version_order())
        .correlate(Function)
        .limit(1)
        .scalar_subquery()
    )
    is_current = (FnVersion.id == current_version_id).label("is_current")
    versions = (
        await session.execute(
            select(Function, FnVersion, is_current)
            .join(FnVersion, FnVersion.function_id == Function.id)
            .where(Function.status == "published")
            .order_by(is_current.desc(), Function.code, FnVersion.id.desc())
            .limit(200)
        )
    ).all()
    functions = [
        {
            "id": fn.code,
            "name": fn.title,
            "version": version.ver,
            "current": current,
            "inputs": version.snapshot.get("inputs", []),
        }
        for fn, version, current in versions
    ]
    events = list(
        await session.scalars(
            select(EventType)
            .where(EventType.status == TypeStatus.published, EventType.retired_release_id.is_(None))
            .order_by(EventType.code)
            .limit(200)
        )
    )
    for system in await session.scalars(select(ExtSystem).order_by(ExtSystem.code).limit(200)):
        try:
            adapter = get_adapter(system, "effect")
        except AppError:
            continue
        targets.extend(
            {
                "id": f"{system.code}:{key}",
                "name": f"{system.name} · {key}",
                "actions": adapter.config.actions,
            }
            for key in adapter.config.effect_paths
        )
    return {
        "objects": objects,
        "relations": relations,
        "functions": functions,
        "events": [
            {
                "id": e.code,
                "name": e.name,
                "version": e.version,
                "objectKind": e.obj_kind,
                "payload": [
                    {"api": p.api, "name": p.name, "type": p.type, "required": p.required} for p in e.payload
                ],
            }
            for e in events
        ],
        "targets": targets,
    }
