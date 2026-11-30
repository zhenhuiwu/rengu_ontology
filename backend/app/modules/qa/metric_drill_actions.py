"""Execute user-selected, freshly verified metric contributors through durable action batches."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request

from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep, check_writable
from app.core.errors import AppError, Forbidden
from app.db.session import SessionDep
from app.modules.governance.policy import enforce
from app.modules.governance.query_guard import bind_request_context
from app.modules.qa.service import effective_viewer
from app.modules.qa.workshop_actions import BatchIn, Identifier, fingerprint, run_batch, scope_batch
from app.modules.qa.workshop_config import load_catalog
from app.modules.static.lineage import identity
from app.modules.static.metric_drill import DrilldownIn, verify_contributors
from app.modules.static.metric_execution_contract import resolve_metric_revision

router = APIRouter(dependencies=[Depends(require_func("metrics", "view"))])


class MetricBatchIn(BatchIn):
    drill: DrilldownIn


async def read_metric(session, user, code, *, version=None, release=None):
    definition = await resolve_metric_revision(session, user, code, version, release)
    await enforce(session, user, [identity("metric", definition["id"])], "read", unmasked=True)
    return definition


@router.get("/metrics/{metric_id}/drilldown/actions", dependencies=[Depends(require_func("action-center", "view"))])
async def drill_actions(metric_id: Identifier, request: Request, session: SessionDep, user: CurrentUserDep,
                        ctx: ViewContextDep, objectType: Identifier):
    _, _, viewer = await effective_viewer(session, user, ctx)
    bind_request_context(session, viewer, request)
    check_func(viewer, "action-center", "view")
    await read_metric(session, viewer, metric_id, release=ctx.ver)
    catalog = await load_catalog(session, viewer, launch=not ctx.read_only, target_type=objectType)
    return {
        "object": next((item for item in catalog["objects"] if item["id"] == objectType), None),
        "objects": catalog["objects"],
        "actions": [{**action, "canExecute": action["canExecute"] and not ctx.read_only}
                    for action in catalog["actions"]],
    }


@router.get("/metrics/{metric_id}/drilldown/action-batches/{request_id}",
            dependencies=[Depends(require_func("action-center", "view"))])
async def drill_receipt(metric_id: Identifier, request_id: UUID, request: Request, session: SessionDep,
                        user: CurrentUserDep, ctx: ViewContextDep):
    _, _, viewer = await effective_viewer(session, user, ctx)
    bind_request_context(session, viewer, request)
    metric = await read_metric(session, viewer, metric_id)
    return await scope_batch(session, viewer, f"metric:{metric['id']}", request_id)


@router.post("/metrics/{metric_id}/drilldown/actions/{action_id}:execute",
             dependencies=[Depends(require_func("action-center", "manage"))])
async def drill_execute(metric_id: Identifier, action_id: Identifier, body: MetricBatchIn, request: Request,
                        background: BackgroundTasks, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                        idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    check_writable(ctx.ver, ctx.preview_as)
    bind_request_context(session, user, request)
    drill = body.drill
    if drill.execution_id or drill.query.as_of:
        raise Forbidden("历史指标贡献对象仅供回溯查看")
    metric = await read_metric(session, user, metric_id, version=drill.query.metric_version,
                               release=drill.query.release_version)
    drill = drill.model_copy(update={"query": drill.query.model_copy(update={"metric_version": metric["version"]})})
    scope = f"metric:{metric['id']}"
    origin = {"metricId": metric["id"], "metricVersion": metric["version"], "component": drill.component,
              "queryDigest": fingerprint(drill.model_dump(mode="json", by_alias=True, exclude={"page", "size"}))}

    async def prepare_targets(tx, viewer, object_ids):
        return await verify_contributors(tx, viewer, metric["id"], drill, object_ids)

    async def authorize_target(tx, viewer, oid, prepared):
        object_type, ids = prepared
        check_func(viewer, "metrics", "view")
        await enforce(tx, viewer, [identity("metric", metric["id"])], "read", unmasked=True)
        if object_type != body.object_type or oid not in ids:
            raise AppError("该对象已不属于当前指标分组，或当前身份无法读取",
                           code="METRIC_CONTRIBUTOR_CHANGED", status_code=409)

    async def read_receipts(tx, viewer):
        await read_metric(tx, viewer, metric["id"])
        return await scope_batch(tx, viewer, scope, body.batch_request_id)

    return await run_batch(session, user, scope, action_id, body, request, background, idempotency_key,
                           authorize_target=authorize_target, read_receipts=read_receipts, metric_origin=origin,
                           prepare_targets=prepare_targets)
