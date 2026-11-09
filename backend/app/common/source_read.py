"""Safe source observations collected only inside an explicit execution scope."""

import re
from contextlib import contextmanager


SOURCE_FIELDS = (
    "objectType", "mode", "readMode", "sourceType", "kind", "mainKind", "status",
    "datasourceId", "index", "table", "bindingVersion", "bindingSignature",
    "compositionVersion", "dataVersion", "scanId", "mirrorRunId", "mirrorCompleteness",
    "deletionsAligned", "baselinePending", "readAt", "queriedAt", "dataUpdatedAt",
    "dataCheckedAt", "dataPublishedAt", "eventId", "occurredAt",
    "readSnapshotId", "snapshotStartedAt",
    "historySnapshotId", "historyAsOf", "historyObservedAt",
)
CDC_FIELDS = (
    "mode", "phase", "captureMode", "enabled", "generation", "schemaVersion",
    "lastSourceEventAt", "lastObservedAt", "lastAppliedAt", "heartbeatAt", "pendingCount",
    "pendingAckCount", "restartRequired", "sourcePositionObservedAt", "lastObservedEventId",
    "appliedCount",
)
TIME_FIELDS = frozenset((
    "readAt", "queriedAt", "dataUpdatedAt", "dataCheckedAt", "dataPublishedAt", "occurredAt",
    "lastSourceEventAt", "lastObservedAt", "lastAppliedAt", "heartbeatAt", "sourcePositionObservedAt",
    "snapshotStartedAt",
    "historyAsOf", "historyObservedAt",
))


def _fields(value, keys):
    from app.core.schema import display_time

    if not isinstance(value, dict):
        return {}
    result = {}
    for key in keys:
        item = value.get(key)
        if type(item) in (bool, int, float):
            result[key] = item
        elif isinstance(item, str) and len(item) <= 256 and not re.search(
            r"https?://|rg_(?:live|test)_|bearer\s|password=|secret=", item, re.I
        ):
            result[key] = display_time(item, "timestamp") if key in TIME_FIELDS else item
    return result


def source_metadata(value, depth=0):
    """Keep proof fields, excluding payloads, connection details and PIT tokens."""
    if not isinstance(value, dict) or depth > 5:
        return {}
    result = _fields(value, SOURCE_FIELDS)
    cdc = _fields(value.get("cdc"), CDC_FIELDS)
    for key in ("binlogCursor", "observedSourcePosition"):
        position = {}
        if isinstance(value.get("cdc"), dict):
            position = _fields(value["cdc"].get(key), ("file", "position"))
        if position:
            cdc[key] = position
    if cdc:
        result["cdc"] = cdc
    children = value.get("dataSources")
    if isinstance(children, list):
        result["dataSources"] = [child for item in children[:128] if (child := source_metadata(item, depth + 1))]
    return result


def persisted_sources(value):
    """Read both retained QA shapes and the explicit sourceRead contract, without lookup."""
    if not isinstance(value, dict):
        return []
    result = []
    containers = []
    for key in ("sourceRead", "source_read"):
        if isinstance(value.get(key), dict):
            containers.append(value[key])
    if not containers:
        containers = [value]
        if isinstance(value.get("answer"), dict):
            containers.append(value["answer"])
    for container in containers:
        sources = container.get("dataSources")
        if not isinstance(sources, list):
            continue
        for source in sources[:128]:
            item = source_metadata(source)
            if item and item not in result:
                result.append(item)
    return result


def sanitize_snapshot(value):
    sources = persisted_sources(value)
    if not sources:
        return None
    from app.modules.data.external_mirror import read_consistency

    consistency = read_consistency(sources)
    pending = list(sources)
    while pending:
        source = pending.pop()
        if source.get("mode") in {"current-object", "event-payload"}:
            consistency = {"mode": "recorded_observations", "localIsolation": "not_recorded",
                           "crossSourceSnapshot": False}
            break
        pending.extend(source.get("dataSources") or [])
    return {"schemaVersion": 1, "dataSources": sources, "consistency": consistency}


@contextmanager
def capture(session):
    previous = session.info.get("source_read_capture")
    sources = []
    session.info["source_read_capture"] = sources
    try:
        yield
    finally:
        if previous is None:
            session.info.pop("source_read_capture", None)
        else:
            session.info["source_read_capture"] = previous
            for source in sources:
                if source not in previous:
                    previous.append(source)


def _observation(source, read_at=None):
    result = source_metadata(source)
    read_at = read_at or result.get("readAt")
    if read_at:
        result["readAt"] = read_at
    if "dataSources" in result:
        result["dataSources"] = [_observation(child, read_at) for child in result["dataSources"]]
    return result


def record(session, sources):
    """Call after successful execution, with only that statement's actual sources."""
    observed = [item for source in sources if (item := _observation(source))]
    session.info["last_guarded_sources"] = observed
    collected = session.info.get("source_read_capture")
    if collected is not None:
        for source in observed:
            if source not in collected:
                collected.append(source)


def statement_sources(session, statement):
    from sqlalchemy.sql.selectable import TableClause

    from app.common.ontology import require_ontology_id
    from app.common.sql_guard import governed_tables
    from app.modules.governance.query_guard import unique_nodes

    nodes = list(unique_nodes(statement))
    names = {node.name for node in nodes if isinstance(node, TableClause)}
    text_queries = {node.text for node in nodes if isinstance(getattr(node, "text", None), str)}
    return [dict(mapping.source_metadata or {
        "objectType": mapping.object_type, "table": mapping.name, "sourceType": "PostgreSQL", "readMode": "sql",
    }) for name, mapping in governed_tables(require_ontology_id(session), session).items()
        if name in names or mapping.source_sql and mapping.source_sql in text_queries]


def snapshot(session):
    sources = session.info.get("source_read_capture")
    return sanitize_snapshot({"dataSources": sources}) if sources is not None else None
