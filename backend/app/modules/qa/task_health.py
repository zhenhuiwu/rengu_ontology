"""Task consumers advertise exact queue/scope leases using the existing process registry."""

from sqlalchemy import and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.core.schema import _fmt_dt_seconds
from app.jobs.observability import LIVE_SECONDS, is_live, now
from app.modules.admin.operations_models import OpsProcess
from app.modules.ontology.models import OntologyWorkspace
from app.modules.qa.task_models import QaTask


def queue_tag(ontology_id, queue, read_only=False):
    return f"qa-task/{'read/' if read_only else ''}{queue}/{ontology_id or '*'}"


def legacy_office_tasks():
    config = QaTask.context["goalRuntime"]
    return or_(
        QaTask.context["officeGoal"].as_string().is_not(None),
        config["legacyOffice"].as_boolean().is_(True),
        and_(config["legacyOffice"].as_boolean().is_(None),
             config["officeTargets"].as_string().is_not(None),
             cast(config["officeTargets"], JSONB) != cast({}, JSONB)),
    )


async def runtime_status(session, user, *, context_key="goalRuntime", queue="business"):
    from datetime import timedelta

    stamp = now()
    queues = (queue, "all")
    tags = [queue_tag(oid, item) for oid in (user.ontology_id, None) for item in queues]
    matching = select(OpsProcess).where(
        OpsProcess.kind.in_(("worker", "api")),
        or_(*(cast(OpsProcess.queues, JSONB).contains([tag]) for tag in tags)),
    )
    latest = await session.scalar(matching.order_by(OpsProcess.heartbeat_at.desc()).limit(1))
    live = await session.scalar(
        matching.where(
            OpsProcess.stopped_at.is_(None),
            OpsProcess.heartbeat_at.between(stamp - timedelta(seconds=LIVE_SECONDS), stamp),
        ).limit(1)
    )
    online = live is not None and is_live(live, stamp)
    paused = bool(
        await session.scalar(
            select(OntologyWorkspace.workers_paused).where(OntologyWorkspace.id == user.ontology_id)
        )
    )
    counts = await session.execute(
        select(QaTask.state, func.count())
        .where(QaTask.owner_code == user.id,
               legacy_office_tasks() if context_key == "officeGoal" else QaTask.context[context_key].as_string().is_not(None))
        .group_by(QaTask.state)
    )
    return {
        "online": online,
        "ready": online and not paused,
        "paused": paused,
        "lastHeartbeatAt": _fmt_dt_seconds(latest.heartbeat_at) if latest else None,
        "heartbeatTimeoutSeconds": LIVE_SECONDS,
        "tasks": dict(counts.all()),
    }


async def office_status(session, user, *, context_key="officeGoal", queue="office", domain=None):
    return await runtime_status(session, user, context_key=context_key, queue=queue)
