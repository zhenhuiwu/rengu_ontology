"""Project typed in-flight effects on top of a viewer's authorized binding."""

from collections import defaultdict
from datetime import timedelta

from sqlalchemy import DateTime, String, and_, case, cast, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import Enum as SQLAlchemyEnum

from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError
from app.modules.dynamic.models import ActionRun, ActionStatus, ReconcileResult
from app.modules.governance.catalog import filter_catalog
from app.modules.integration.models import CallKind, CallResult, ReconcileTask, WritebackCall
from app.modules.static.explorer import scalar_filter


async def retained_fields(session, object_type):
    from app.modules.integration.execution import CLAIMED

    ontology_id = require_ontology_id(session)
    purpose = session.info.get("data_purpose")
    cache = session.info.setdefault("pending_writeback_fields", {})
    key = ontology_id, purpose, object_type
    if key in cache:
        return cache[key]
    now = clock.now()
    active = and_(WritebackCall.result == CallResult.unknown, WritebackCall.msg == CLAIMED,
                  ActionRun.status == ActionStatus.unknown, ReconcileTask.manual.is_not(True))
    confirmed = and_(WritebackCall.result == CallResult.succeeded,
        ActionRun.review_snapshot["localEffects"]["state"].as_string().is_distinct_from("failed"), or_(
        ActionRun.status == ActionStatus.succeeded,
        and_(ActionRun.status == ActionStatus.reconciled, ActionRun.reconcile_result == ReconcileResult.succeeded),
    ))
    values = await session.scalars(select(WritebackCall.pending_overlay)
        .join(ActionRun, ActionRun.id == WritebackCall.action_run_id)
        .outerjoin(ReconcileTask, ReconcileTask.action_run_id == ActionRun.id)
        .where(WritebackCall.ontology_id == ontology_id, ActionRun.ontology_id == ontology_id,
               ActionRun.data_purpose.is_not_distinct_from(purpose), ActionRun.deleted_at.is_(None),
               ActionRun.is_seed.is_(False), WritebackCall.kind == CallKind.write, WritebackCall.attempt >= 1,
               WritebackCall.at >= now - timedelta(minutes=2), or_(active, confirmed), WritebackCall.pending_overlay.is_not(None),
               cast(WritebackCall.pending_overlay, JSONB).contains([{"objectType": object_type}]))
        .order_by(WritebackCall.at.desc(), WritebackCall.id.desc()))
    latest = {}
    for batch in values:
        for item in batch:
            if item["objectType"] != object_type:
                continue
            base = item.get("baseFields", {})
            for field, value in item["fields"].items():
                if field in base:
                    latest.setdefault((item["objectId"], field), (base[field], value))
    cache[key] = latest
    return latest


def typed_value(column, value, key):
    if value is None:
        return None
    if isinstance(column.type, String) and not isinstance(column.type, SQLAlchemyEnum):
        if isinstance(value, str) and "\x00" not in value and (not column.type.length or len(value) <= column.type.length):
            return value
    value = scalar_filter(column, value, key)
    if isinstance(column.type, DateTime) and not column.type.timezone:
        return value.replace(tzinfo=None)
    return value


async def apply(session, viewer, binding):
    if getattr(binding.source, "storage_kind", None) == "history" or getattr(binding.source, "is_elasticsearch", False):
        return
    values = await retained_fields(session, binding.code)
    if not values:
        return
    fields = {field for _, field in values if field in binding.cols and not binding.cols[field].compare(binding.id_col)
              and not binding.props[field].is_sensitive and binding.props[field].visibility != "hidden"
              and not binding.props[field].transform}
    primary = next(key for key, col in binding.cols.items() if col.compare(binding.id_col))
    catalog = await filter_catalog(session, viewer, {"objects": [
        {"id": binding.code, "properties": [{"api": field} for field in [primary, *sorted(fields)]]},
    ]})
    visible = {item["api"] for obj in catalog["objects"] for item in obj["properties"]
               if item.get("governanceMask", "none") == "none"}
    if primary not in visible:
        return
    whens = defaultdict(list)
    for (object_id, field), (base, proposed) in values.items():
        if field not in fields or field not in visible:
            continue
        col = binding.cols[field]
        try:
            pk = binding.id_value(object_id)
            old, new = typed_value(col, base, field), typed_value(col, proposed, field)
        except AppError:
            continue
        if old != new:
            condition = and_(binding.id_col == pk, col.is_(None) if old is None else col == old)
            whens[field].append((condition, literal(new, type_=col.type)))
    if not whens:
        return
    binding.authoritative_cols = binding.cols
    binding.cols = {**binding.cols}
    for index, (field, branches) in enumerate(whens.items()):
        original = binding.authoritative_cols[field]
        annotations = {"authorized_pending_overlay_column": original}
        binding.cols[field] = case(*branches, else_=original)._annotate(annotations)
        label = f"__pending_overlay_{index}"
        while label in binding.cols:
            label += "_"
        pending = or_(*(condition for condition, _ in branches))
        binding.pending_cols[field] = case((pending, 1), else_=0)._annotate(annotations).label(label)
