"""Regression sources only. Run with user authorization and the documented user-flow acceptance."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.errors import Conflict, Forbidden
from app.modules.auto_ontology import build_jobs as jobs, build_plans as plans


def records():
    steps = plans.PlanIn.model_validate({"title": "办公维修", "steps": [
        {"key": "asset", "target": "object", "patch": {"api": "OfficeAsset", "name": "办公设备"}},
        {"key": "fault", "target": "condition", "dependsOn": ["asset"], "patch": {
            "name": "需要维修", "objectType": "${asset}",
            "expression": {"kind": "field", "field": "status", "value": "fault"}}},
    ]}).steps
    plan = SimpleNamespace(id=1, code="BUILD-original", state="pending", title="办公维修", lock_version=1,
                           steps=[{**step.model_dump(), "state": "pending"} for step in steps])
    snapshot = jobs.contract(plan)
    job = SimpleNamespace(id=2, code="BUILDJOB-original", plan_id=1, created_by="U-original", tenant_id=None,
        data_purpose=None, state="queued", epoch=1, lock_version=1, submitted_version=1, expected_plan_version=1,
        contract_digest=plans.digest(snapshot), snapshot=snapshot, completed_steps=0, current_step=None,
        attempts=0, error=None, lease_token=None, lease_until=None, next_run_at=jobs.now(), started_at=None,
        finished_at=None, request_key="original")
    session = SimpleNamespace(info={"build_jobs_ready": True}, scalar=AsyncMock(), flush=AsyncMock(),
                              add=Mock(), execute=AsyncMock())
    return session, plan, job


def test_frozen_contract_excludes_mutable_reviews_and_preserves_original_versions():
    _, plan, _ = records()
    plan.steps[0]["origin"] = {"version": "v2", "lockVersion": 3, "baseDigest": "original", "base": {"name": "原名"}}
    original = jobs.contract(plan)
    plan.steps[0].update(state="applied", review={"digest": "review"}, receipt={"targetId": "OfficeAsset"})
    assert jobs.contract(plan) == original
    assert "base" not in original[0]["origin"]
    plan.steps[0]["patch"]["name"] = "修订名称"
    assert plans.digest(jobs.contract(plan)) != plans.digest(original)


async def test_worker_reclaims_original_job_and_keeps_committed_receipts(monkeypatch):
    session, plan, job = records()
    job.state, job.lease_token, job.lease_until = "running", "old-process", jobs.now() - timedelta(seconds=1)
    plan.steps[0].update(state="applied", receipt={"targetId": "OfficeAsset", "ver": "v2"})
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=(plan, job)))
    monkeypatch.setattr(jobs, "cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(jobs, "actor", AsyncMock())
    saved = deepcopy(plan.steps[0])
    token = await jobs.claim(session, job.code)
    assert token and token != "old-process" and job.current_step == "fault"
    assert job.code == "BUILDJOB-original" and plan.steps[0] == saved
    assert await jobs.claim(session, job.code) is None  # A second live consumer cannot re-claim.


async def test_current_permission_is_rechecked_before_next_definition(monkeypatch):
    session, plan, job = records()
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=(plan, job)))
    monkeypatch.setattr(jobs, "cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(jobs, "actor", AsyncMock(side_effect=Forbidden()))
    assert await jobs.claim(session, job.code) is None
    assert job.state == "blocked" and job.error["code"] == "NO_PERMISSION"
    assert not any(step["state"] == "applied" for step in plan.steps)


async def test_cancel_signal_is_pending_until_worker_acknowledges(monkeypatch):
    session, plan, job = records()
    monkeypatch.setattr(jobs, "owned", AsyncMock(return_value=job))
    monkeypatch.setattr(jobs, "cancelled", AsyncMock(return_value=True))
    user = SimpleNamespace(id=job.created_by, ontology_id=9, func={"object-types": "manage", "rules": "manage"})
    session.info["ontology_id"] = 9
    value = await jobs.cancel(job.code, jobs.CancelIn(epoch=1), session, user)
    assert value["state"] == "cancel_requested" and job.state == "queued"
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=(plan, job)))
    assert await jobs.claim(session, job.code) is None
    assert job.state == "cancelled" and job.finished_at
    with pytest.raises(Conflict):
        await jobs.cancel(job.code, jobs.CancelIn(epoch=2), session, user)


async def test_step_progress_reuses_original_writer_and_waits_between_transactions(monkeypatch):
    session, plan, job = records()
    job.state, job.current_step, job.lease_token = "running", "asset", "lease"
    job.lease_until = jobs.now() + timedelta(seconds=120)
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=(plan, job)))
    monkeypatch.setattr(jobs, "cancelled", AsyncMock(return_value=False))
    actor = object()
    monkeypatch.setattr(jobs, "actor", AsyncMock(return_value=actor))

    async def write(code, body, actual_session, user):
        assert code == plan.code and actual_session is session and user is actor and body.lockVersion == 1
        plan.steps[0].update(state="applied", receipt={"targetId": "OfficeAsset", "ver": "v2"})
        plan.lock_version = 3
        return plans.public(plan)

    writer = AsyncMock(side_effect=write)
    monkeypatch.setattr(plans, "apply_plan", writer)
    await jobs.advance(session, job.code, "lease")
    writer.assert_awaited_once()
    assert job.state == "queued" and job.completed_steps == 1 and job.expected_plan_version == 3
    assert job.lease_token is None and plan.steps[1]["state"] == "pending"
    await jobs.advance(session, job.code, "lease")  # An old callback cannot replay that write.
    writer.assert_awaited_once()


async def test_idempotent_submission_returns_old_job_before_checking_new_plan_version(monkeypatch):
    session, plan, job = records()
    plan.lock_version = 5
    session.scalar.return_value = job
    monkeypatch.setattr(jobs, "author", lambda _: None)
    monkeypatch.setattr(plans, "get_plan", AsyncMock(return_value=plan))
    monkeypatch.setattr(jobs, "plan_out", AsyncMock(return_value={"job": {"id": job.code}}))
    result = await jobs.submit(plan.code, plans.VersionIn(lockVersion=1), session,
                               SimpleNamespace(id=job.created_by, ontology_id=9, tenant_id=None), key="stable")
    assert result["job"]["id"] == job.code
    session.add.assert_not_called()
    with pytest.raises(Conflict):
        await jobs.submit(plan.code, plans.VersionIn(lockVersion=2), session,
                          SimpleNamespace(id=job.created_by, ontology_id=9, tenant_id=None), key="stable")


async def test_active_plan_is_frozen_except_for_own_worker(monkeypatch):
    session, plan, job = records()
    monkeypatch.setattr(jobs, "active", AsyncMock(return_value=job))
    with pytest.raises(Conflict):
        await jobs.ensure_idle(session, plan)
    session.info["build_job_id"] = job.id
    await jobs.ensure_idle(session, plan)


async def test_resume_keeps_job_identity_and_original_receipts(monkeypatch):
    session, plan, job = records()
    job.state = "cancelled"
    plan.steps[0].update(state="applied", receipt={"targetId": "OfficeAsset", "ver": "v2"})
    saved = deepcopy(plan.steps[0])
    monkeypatch.setattr(jobs, "author", lambda _: None)
    monkeypatch.setattr(jobs, "owned", AsyncMock(return_value=job))
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=(plan, job)))
    monkeypatch.setattr(plans, "get_plan", AsyncMock(return_value=plan))
    monkeypatch.setattr(jobs, "active", AsyncMock(return_value=None))
    monkeypatch.setattr(jobs, "cancelled", AsyncMock(return_value=False))
    value = await jobs.resume(job.code, jobs.ResumeIn(version=1), session, object())
    assert value["id"] == "BUILDJOB-original" and value["epoch"] == 2 and value["state"] == "queued"
    assert plan.steps[0] == saved
    plan.steps[1]["patch"]["name"] = "修订后的条件"
    job.state = "failed"
    with pytest.raises(Conflict):
        await jobs.resume(job.code, jobs.ResumeIn(version=1), session, object())


def test_transient_failure_retries_original_job_with_a_bounded_budget():
    session, _, job = records()
    for _ in range(5):
        jobs.fail(session, job, TimeoutError(), retryable=True)
        assert job.state == "queued" and job.next_run_at > jobs.now()
    jobs.fail(session, job, TimeoutError(), retryable=True)
    assert job.state == "failed" and job.code == "BUILDJOB-original"


def test_pool_checkout_timeout_is_not_a_step_retry():
    from app.modules.auto_ontology import worker

    class PoolTimeout(Exception):
        pass

    PoolTimeout.__name__ = "TimeoutError"
    PoolTimeout.__module__ = "sqlalchemy.exc"
    assert worker.pool_timeout(PoolTimeout()) is True
    assert worker.transient(PoolTimeout()) is False
    assert worker.transient(TimeoutError("step window")) is True
    assert worker.pool_timeout(TimeoutError("QueuePool limit")) is False


async def test_pool_timeout_does_not_fail_or_spend_a_retry(monkeypatch):
    from contextlib import asynccontextmanager
    from app.modules.auto_ontology import worker

    class PoolTimeout(Exception):
        pass

    PoolTimeout.__name__ = "TimeoutError"
    PoolTimeout.__module__ = "sqlalchemy.exc"
    _, _, job = records()
    job.state, job.lease_token, job.attempts = "running", "original-lease", 1
    opened = []

    @asynccontextmanager
    async def session_scope():
        session = SimpleNamespace(commit=AsyncMock())
        opened.append(session)
        yield session

    async def wait_for_pool(session, code, token):
        raise PoolTimeout()

    monkeypatch.setattr(worker, "scoped_sessions", lambda *args, **kwargs: session_scope)
    monkeypatch.setattr(jobs, "claim", AsyncMock(return_value="original-lease"))
    monkeypatch.setattr(jobs, "advance", AsyncMock(side_effect=wait_for_pool))
    failure = Mock()
    monkeypatch.setattr(jobs, "fail", failure)
    await worker.process(job.code, 9)
    failure.assert_not_called()
    assert job.attempts == 1 and job.state == "running" and len(opened) == 2


async def test_lost_commit_acknowledgement_does_not_overwrite_a_completed_checkpoint(monkeypatch):
    from contextlib import asynccontextmanager
    from app.modules.auto_ontology import worker

    _, plan, job = records()
    job.state, job.lease_token = "running", "original-lease"
    opened = []

    @asynccontextmanager
    async def session_scope():
        session = SimpleNamespace(commit=AsyncMock())
        opened.append(session)
        yield session

    monkeypatch.setattr(worker, "scoped_sessions", lambda *args, **kwargs: session_scope)
    monkeypatch.setattr(jobs, "claim", AsyncMock(return_value="original-lease"))
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=(plan, job)))
    monkeypatch.setattr(jobs, "advance", AsyncMock())

    async def advance_then_lose_ack(session, code, token):
        job.state, job.lease_token = "completed", None
        session.commit.side_effect = ConnectionError("commit acknowledgement lost")

    jobs.advance.side_effect = advance_then_lose_ack
    failure = Mock()
    monkeypatch.setattr(jobs, "fail", failure)
    await worker.process(job.code, 9)
    failure.assert_not_called()
    jobs.advance.assert_awaited_once()
    assert job.state == "completed" and len(opened) == 3
