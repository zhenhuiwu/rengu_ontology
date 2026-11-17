"""SQL visibility for runtime records referring to real governed object codes."""

from sqlalchemy import and_, cast, false, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

from app.common.auth import row_filter, owns_current_workspace
from app.common.object_identity import identity_rows, row_identity_column, row_source, source_columns
from app.common.row_filter import apply_row_filter
from app.common.sql_guard import ensure_governed_tables, governed_tables


async def scoped_instances(session, statement, user, kind_column, identity_column):
    # Read-side visibility only. Internal idempotency/dedupe queries deliberately bypass this helper.
    from app.modules.governance.dynamic_guard import scope
    statement = await scope(session, user, statement, getattr(kind_column, "class_", None))
    deleted = getattr(getattr(kind_column, "class_", None), "deleted_at", None)
    if deleted is not None:
        statement = statement.where(deleted.is_(None))
    if owns_current_workspace(session, user):
        return statement
    await ensure_governed_tables(session)
    from app.modules.dynamic.rules_models import RuleHit

    if getattr(kind_column, "class_", None) is RuleHit:
        statement = statement.where(await rule_hit_sources(session, user))
    clauses = []
    for mapping in governed_tables(user.ontology_id, session).values():
        if mapping.inherit or mapping.row_identity not in mapping.table.c:
            continue
        if getattr(mapping, "storage_kind", None) == "elasticsearch":
            from app.modules.governance.policy import plain_reference
            # Runtime receipts retain their target even after the native document is removed.
            if await row_filter(user, mapping.object_type) is None and await plain_reference(session, user, mapping.object_type):
                clauses.append(kind_column == mapping.object_type)
            continue
        source = row_source(mapping)
        visible = await apply_row_filter(
            select(row_identity_column(mapping, source)), user, mapping.object_type, source_columns(mapping, source), mapping.links
        )
        if mapping.scope_column in source.c:
            visible = visible.where(source.c[mapping.scope_column] == user.ontology_id)
        identities = identity_rows(mapping).subquery()
        clauses.append(
            and_(
                kind_column == mapping.object_type,
                identity_column.in_(select(identities.c.identity).where(identities.c.row_id.in_(visible))),
            )
        )
    return statement.where(or_(*clauses) if clauses else false())


async def rule_hit_sources(session, user):
    """Source v1 has no contribution-row proof, so scoped historical aggregates stay hidden."""
    from app.core.errors import Forbidden
    from app.modules.dynamic.rules_models import RuleHit
    from app.modules.governance.policy import enforce
    from app.modules.governance.query_guard import property_resources
    from app.modules.static.lineage import identity
    if owns_current_workspace(session, user):
        from sqlalchemy import true
        return true()

    allowed = []
    codes = {mapping.object_type for mapping in governed_tables(user.ontology_id, session).values()
             if not mapping.inherit}
    properties = await property_resources(session)
    for code in sorted(codes):
        if await row_filter(user, code) is not None:
            continue
        fields = set().union(*(resources for (object_code, _), resources in properties.items() if object_code == code))
        if not fields:
            continue
        try:
            await enforce(session, user, [identity("object", code), *sorted(fields)], "read", unmasked=True)
        except Forbidden:
            continue
        allowed.append(code)
    if not allowed:
        return false()
    proof = cast(RuleHit.source_read, JSONB)
    # Lax traversal treats malformed child containers as nodes which fail the shape predicate.
    nodes = func.jsonb_path_query(proof, cast(literal("lax $.**.dataSources[*]"), JSONPATH)).table_valued("value").render_derived()
    source = cast(nodes.c.value, JSONB)
    valid = and_(func.jsonb_typeof(source) == "object",
                 func.jsonb_typeof(source["objectType"]) == "string",
                 source["objectType"].as_string().in_(allowed),
                 or_(source["dataSources"].is_(None), func.jsonb_typeof(source["dataSources"]) == "array"))
    invalid = select(literal(1)).select_from(nodes).where(func.coalesce(valid, False).is_(False)).exists()
    present = select(literal(1)).select_from(nodes).exists()
    return and_(func.jsonb_typeof(proof) == "object",
                func.jsonb_typeof(proof["schemaVersion"]) == "number",
                proof["schemaVersion"].as_string() == "1",
                func.jsonb_typeof(proof["dataSources"]) == "array", present, ~invalid)


async def visible_references(session, user, references):
    """Check page references in bounded batches using the same row/unique-code predicate."""
    await ensure_governed_tables(session)
    grouped = {}
    for kind, code in references:
        grouped.setdefault(kind, set()).add(code)
    visible = set()
    mappings = {
        g.object_type: g for g in governed_tables(user.ontology_id, session).values() if not g.inherit
    }
    for kind, codes in grouped.items():
        from app.modules.governance.policy import plain_reference
        if not await plain_reference(session, user, kind):
            continue
        mapping = mappings.get(kind)
        if mapping is None or mapping.row_identity not in mapping.table.c:
            continue
        if getattr(mapping, "storage_kind", None) == "elasticsearch":
            if await row_filter(user, kind) is None:
                visible.update((kind, code) for code in codes)
            continue
        values = sorted(codes)
        for start in range(0, len(values), 1000):
            identities = identity_rows(mapping).subquery()
            source = row_source(mapping)
            rows = await apply_row_filter(
                select(row_identity_column(mapping, source)), user, kind, source_columns(mapping, source), mapping.links
            )
            if mapping.scope_column in source.c:
                rows = rows.where(source.c[mapping.scope_column] == user.ontology_id)
            statement = select(identities.c.identity).where(
                identities.c.identity.in_(values[start : start + 1000]), identities.c.row_id.in_(rows)
            )
            if reserve := session.info.get("task_reserve_read"):
                await reserve()
            visible.update((kind, value) for value in await session.scalars(statement))
    return visible
