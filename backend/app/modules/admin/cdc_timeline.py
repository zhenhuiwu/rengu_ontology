"""Workspace CDC row applications and actual, owned verification reads."""

import json
from datetime import datetime

from sqlalchemy import String, and_, false, func, or_, select, text, true

from app.common.auth import is_ontology_owner, row_filter
from app.common.object_identity import identity_rows, row_identity_column, row_source, source_columns
from app.common.row_filter import is_deny_all, to_sql
from app.common.sql_guard import ensure_governed_tables, governed_tables
from app.modules.data.cdc_events import event_identity
from app.modules.data.models import Datasource, DsType, ExternalCdcChange as Change, ExternalCdcSubscription as Subscription, ExternalReadBinding
from app.modules.event.models import Event
from app.modules.governance.policy import plain_reference
from app.modules.static.models import ObjectType


async def visible_changes(session, user, identity):
    if is_ontology_owner(user):
        return Change.ontology_id == user.ontology_id
    await ensure_governed_tables(session)
    scopes = []
    for mapping in governed_tables(user.ontology_id, session).values():
        code = mapping.object_type
        if mapping.inherit or mapping.storage_kind != "mirror":
            continue
        expression = await row_filter(user, code)
        if is_deny_all(expression) or not await plain_reference(session, user, code):
            continue
        scope = Change.object_code == code
        if expression is not None:
            source = row_source(mapping)
            visible = select(row_identity_column(mapping, source)).where(
                to_sql(expression, source_columns(mapping, source), user.attrs, mapping.links))
            if mapping.scope_column in source.c:
                visible = visible.where(source.c[mapping.scope_column] == user.ontology_id)
            refs = identity_rows(mapping).subquery()
            scope = and_(scope, identity.in_(select(refs.c.identity).where(refs.c.row_id.in_(visible))))
        scopes.append(scope)
    return or_(false(), *scopes)


# A historical batch can supply an application time only when the archived checkpoint
# and capture identity match. DM journal numbers are identities, never high-water marks.
LEGACY_APPLICATIONS = text("""
    WITH wanted AS (
        SELECT * FROM jsonb_to_recordset(CAST(:facts AS jsonb)) AS w(
            id bigint, code text, instance text, pk text, binding text, generation text,
            cursor jsonb, event_key text)
    )
    SELECT w.id, h.source_metadata->'cdc'->>'lastAppliedAt' AS applied,
           h.source_metadata->>'mirrorRunId' AS run, h.source_metadata->'cdc'->>'appliedCount' AS count,
           NOT EXISTS (
               SELECT 1 FROM external_cdc_change other
               WHERE other.ontology_id=:oid AND other.object_code=w.code AND other.id<>w.id
               AND other.source_position @> w.cursor AND
                 (other.before_image->>w.pk=w.instance OR other.after_image->>w.pk=w.instance)
               AND split_part(other.event_key, ':', 1)=split_part(w.event_key, ':', 1)
               AND (NOT w.cursor ? 'file' OR
                    substring(other.event_key from ':([0-9]+)$')::numeric >
                    substring(w.event_key from ':([0-9]+)$')::numeric)
           ) AS visible_at_checkpoint
    FROM wanted w JOIN LATERAL (
        SELECT s.source_metadata FROM mirror_history_snapshot s
        WHERE s.ontology_id=:oid AND s.object_code=w.code AND s.binding_signature=w.binding
          AND s.source_metadata->'cdc'->>'generation'=w.generation
          AND (s.source_metadata->'cdc'->'binlogCursor' @> w.cursor
               OR (w.cursor ? 'eventId' AND
                   s.source_metadata->'cdc'->'lastObservedEventId'=w.cursor->'eventId'))
          AND s.source_metadata->'cdc'->>'lastAppliedAt' IS NOT NULL
        ORDER BY s.id LIMIT 1
    ) h ON TRUE
""")


# Visit only the saved acceptance tree. The same step may also contain plan hypotheses,
# older sustained samples, effect predictions and event payloads, all outside that tree.
VERIFICATION_READS = text("""
    WITH RECURSIVE wanted AS (
        SELECT * FROM jsonb_to_recordset(CAST(:facts AS jsonb)) AS w(
            id bigint, code text, instance text, binding text, generation text, cursor jsonb,
            applied timestamptz, run text, count text)
    ), checkpoints AS (
        SELECT t.code AS task, s.id AS step, s.started_at, s.finished_at,
               CASE WHEN s.operation='goal_observe' THEN s.result->'goal' ELSE s.result END AS root
        FROM qa_task t JOIN qa_task_step s ON s.task_id=t.id AND s.ontology_id=t.ontology_id
        WHERE t.ontology_id=:oid AND t.owner_code=:owner AND s.state='completed'
          AND t.data_purpose IS NOT DISTINCT FROM CAST(:purpose AS text)
          AND s.finished_at >= (SELECT min(applied) FROM wanted)
          AND (s.operation IN ('goal_verify','goal_observe') OR (s.operation='goal_tool'
               AND s.params->>'tool'='inspect_state' AND s.result->'hypothesis'='false'::jsonb))
    ), nodes(task, step, started_at, finished_at, status, node) AS (
        SELECT task, step, started_at, finished_at, root->>'status', root FROM checkpoints
        UNION ALL
        SELECT n.task, n.step, n.started_at, n.finished_at, n.status, c
        FROM nodes n CROSS JOIN LATERAL jsonb_array_elements(n.node->'children') c
    ), leaves AS (
        SELECT task,step,status,started_at,finished_at,node->>'kind' AS kind,node->'evidence' AS proof
        FROM nodes WHERE node->>'kind' IN ('object','condition')
    ), observations AS (
        SELECT task,step,status,started_at,finished_at,proof,(proof->'rows'->0)->>(proof->>'primaryKey') AS instance
        FROM leaves WHERE kind='object' AND jsonb_array_length(proof->'rows')=1
        UNION ALL
        SELECT task,step,status,started_at,finished_at,fact,fact->>'objectId'
        FROM leaves CROSS JOIN LATERAL jsonb_each(proof->'facts') AS facts(name,fact)
        WHERE kind='condition' AND fact->>'status'='observed' AND fact ? 'field'
    ), matched AS (
        SELECT w.id, o.task, o.step, o.status, max((o.proof->>'observedAt')::timestamptz) AS observed
        FROM observations o JOIN wanted w ON o.proof->>'objectType'=w.code AND o.instance=w.instance
        CROSS JOIN LATERAL jsonb_array_elements(o.proof->'sources') src
        WHERE src->>'objectType'=w.code AND src->>'bindingSignature'=w.binding
          AND src->'cdc'->>'generation'=w.generation
          AND (w.run IS NULL OR src->>'mirrorRunId'=w.run)
          AND (w.count IS NULL OR src->'cdc'->>'appliedCount'=w.count)
          AND (src->'cdc'->'binlogCursor' @> w.cursor OR
               (w.cursor ? 'eventId' AND src->'cdc'->'lastObservedEventId'=w.cursor->'eventId') OR
               (w.run IS NOT NULL AND w.count IS NOT NULL AND w.cursor ? 'file'
                AND src->'cdc'->'binlogCursor'->>'file'=w.cursor->>'file'
                AND jsonb_typeof(src->'cdc'->'binlogCursor'->'position')='number'
                AND src->'cdc'->'binlogCursor'->'position' >= w.cursor->'position'))
          AND src->>'mirrorCompleteness'='full' AND src->>'historyAsOf' IS NULL
          AND coalesce(src->>'readMode','')<>'history' AND o.started_at IS NOT NULL
          AND (o.proof->>'observedAt')::timestamptz BETWEEN greatest(w.applied,o.started_at) AND o.finished_at
        GROUP BY w.id,o.task,o.step,o.status
    ), first_reads AS (
        SELECT DISTINCT ON (id,task) id,task,step,status,observed FROM matched
        ORDER BY id,task,observed,step
    )
    SELECT * FROM first_reads ORDER BY observed,step
""")


def duration_ms(start, end):
    return round((end - start).total_seconds() * 1000) if start and end and end >= start else None


async def timeline(session, user, page, object_type=None):
    oid = user.ontology_id
    position = Change.source_position
    application = position["application"]
    # Resolve historical captures too. A reused MySQL server UUID alone cannot disambiguate generations.
    legacy_capture = text("""
        SELECT min(c->>'primaryKey') AS pk, min(c->>'generation') AS generation,
               min(c->>'bindingSignature') AS binding
        FROM (SELECT external_cdc_subscription.capture AS c
              UNION ALL SELECT r->'capture' FROM jsonb_array_elements(
                  external_cdc_subscription.cursor_value->'retiredCaptures') r) captures
        WHERE NOT external_cdc_change.source_position ? 'application'
          AND (external_cdc_change.source_position->>'generation'=c->>'generation'
               OR split_part(external_cdc_change.event_key, ':', 1)=c->>'serverUuid')
        HAVING count(DISTINCT (c->>'generation',c->>'primaryKey',c->>'bindingSignature'))=1
    """).columns(pk=String, generation=String, binding=String).lateral("historical_capture")
    pk = legacy_capture.c.pk
    identity = func.coalesce(application["objectId"].as_string(),
                             Change.after_image.op("->>")(pk), Change.before_image.op("->>")(pk))
    query = select(Change.id, Change.object_code, Change.operation, Change.event_key, Change.captured_at,
                   position, identity.label("instance"), legacy_capture.c.generation, pk, legacy_capture.c.binding
    ).select_from(Change).outerjoin(
        Subscription, and_(Subscription.ontology_id == Change.ontology_id, Subscription.object_code == Change.object_code)
    ).outerjoin(legacy_capture, true()).where(Change.ontology_id == oid, await visible_changes(session, user, identity))
    type_counts = dict((await session.execute(
        query.with_only_columns(Change.object_code, func.count()).group_by(Change.object_code)
    )).tuples().all())
    total = type_counts.get(object_type, 0) if object_type else sum(type_counts.values())
    if object_type:
        query = query.where(Change.object_code == object_type)
    page = page.clamp(total)
    rows = (await session.execute(query.order_by(Change.id.desc()).limit(page.size).offset(page.offset))).mappings()
    items, checkpoints, legacy, applied = {}, {}, [], {}
    for row in rows:
        key, code, pos = row["id"], row["object_code"], row["source_position"]
        fact_position = {k: pos[k] for k in ("file", "position", "generation", "eventId") if k in pos}
        receipt = pos.get("application") or {}
        items[key] = {"id": key, "objectType": code, "objectId": row["instance"], "eventKey": row["event_key"],
                      "eventId": None, "operation": row["operation"], "sourceAt": row["captured_at"],
                      "position": fact_position, "reads": []}
        proof = {"id": key, "code": code, "instance": row["instance"],
                 "generation": receipt.get("generation"), "binding": receipt.get("bindingSignature"),
                 "cursor": receipt.get("cursor"), "run": receipt.get("mirrorRunId"), "count": receipt.get("appliedCount")}
        if receipt:
            applied[key] = datetime.fromisoformat(receipt["at"])
            if receipt.get("visibleAtCheckpoint", receipt.get("singleChange")):
                checkpoints[key] = proof
        elif row["generation"] and row["binding"]:
            cursor = {k: pos[k] for k in ("file", "position")} if "file" in pos else {"eventId": pos.get("eventId")}
            legacy.append({**proof, "generation": row["generation"], "binding": row["binding"],
                           "cursor": cursor, "pk": row["pk"], "event_key": row["event_key"]})
    current_sources = {}
    if items and user.func.get("connections") in ("view", "manage"):
        # Link to the live binding explicitly. Old changes can predate a source replacement.
        source_rows = await session.execute(
            select(ExternalReadBinding.object_code, Datasource.code, Datasource.name, Datasource.type)
            .select_from(ExternalReadBinding)
            .join(Datasource, and_(Datasource.ontology_id == oid, Datasource.code == ExternalReadBinding.datasource_code))
            .join(ObjectType, and_(ObjectType.ontology_id == oid, ObjectType.code == ExternalReadBinding.object_code,
                                   or_(ObjectType.datasource_name == Datasource.name, ObjectType.datasource_name == Datasource.code)))
            .where(ExternalReadBinding.ontology_id == oid,
                   ExternalReadBinding.object_code.in_({item["objectType"] for item in items.values()})))
        can_manage_sync = (user.ontology_role in ("owner", "editor") and user.func.get("connections") == "manage"
                           and user.func.get("object-types") == "manage")
        current_sources = {obj: {"id": ds, "name": name, "canViewSync": can_manage_sync and kind in (DsType.mysql, DsType.dm8)}
                           for obj, ds, name, kind in source_rows}
    if legacy:
        by_id = {p["id"]: p for p in legacy}
        for row in (await session.execute(LEGACY_APPLICATIONS, {"oid": oid, "facts": json.dumps(legacy)})).mappings():
            applied[row["id"]] = datetime.fromisoformat(row["applied"])
            if row["visible_at_checkpoint"]:
                checkpoints[row["id"]] = {**by_id[row["id"]], "run": row["run"], "count": row["count"]}

    if items and user.func.get("event-types") in ("view", "manage"):
        event_ids = {event_identity(oid, i["objectType"], i["eventKey"]): i for i in items.values()}
        events = select(Event.code, Event.obj_kind, Event.object_id).where(
            Event.ontology_id == oid, Event.code.in_(event_ids), Event.is_test.is_(False),
            Event.source.in_(("dm-trigger", "mysql-binlog")), Event.envelope_hash.is_not(None))
        if not is_ontology_owner(user):
            from app.modules.event.exceptions import visible_events
            events = events.where(await visible_events(session, user))
        for event, kind, instance in await session.execute(events):
            item = event_ids[event]
            if item["objectType"] == kind and item["objectId"] in (None, instance):
                item.update(eventId=event, objectId=instance)

    if checkpoints and user.ontology_role in ("owner", "editor") and user.func.get("qa-workbench") in ("view", "manage"):
        facts = [{**proof, "applied": applied[key].isoformat()} for key, proof in checkpoints.items()
                 if proof["instance"] is not None and proof["generation"] and proof["binding"] and proof["cursor"]]
        reads = await session.execute(VERIFICATION_READS, {"oid": oid, "owner": user.id, "purpose": session.info.get("data_purpose"),
                                                           "facts": json.dumps(facts)})
        for row in reads.mappings():
            items[row["id"]]["reads"].append({"taskId": row["task"], "observedAt": row["observed"], "status": row["status"]})
    for key, item in items.items():
        first = item["reads"][0]["observedAt"] if item["reads"] else None
        item.update(currentSource=current_sources.get(item["objectType"]), appliedAt=applied.get(key), sourceToApplyMs=duration_ms(item["sourceAt"], applied.get(key)),
                    applyToReadMs=duration_ms(applied.get(key), first), sourceToReadMs=duration_ms(item["sourceAt"], first))
    return {"total": total, "page": page.page, "size": page.size, "items": list(items.values()), "objectTypes": sorted(type_counts)}
