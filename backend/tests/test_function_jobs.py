"""Task protocol and recovery regressions. These checks contact neither a database nor a receiver."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.functions import jobs, remote
from app.modules.functions.executor import invoke_snapshot

OUTPUT = {"type": "integer"}
INPUT = {"type": "object", "properties": {"value": {"type": "integer"}},
         "required": ["value"], "additionalProperties": False}


def response(**changes):
    return {"v": 1, "requestId": "FJ-one", "revision": "r1", "status": "running",
            "jobId": "remote-one", **changes}


def row(**changes):
    stamp = jobs.now()
    values = dict(code="FJ-one", function_code="FN-one", version="v1.0.0", actor="U-1",
                           api_key_id=None, data_purpose=None, origin={"kind": "api"}, kind="api",
                           state="running", submitted_at=stamp, started_at=stamp,
                           finished_at=None, deadline_at=stamp + timedelta(hours=1),
                           lease_until=None, claim_token=None, next_poll_at=stamp,
                           cancel_requested=False, remote_job_id=None, progress=None,
                           error_code=None, input_enc="encrypted", output_enc=None,
                           invocation=SimpleNamespace(code="FI-one"),
                           snapshot={"runtimeMode": "remote_job", "timeoutS": 10, "remote": {
                               "targetKey": "cpu", "revision": "r1", "inputSchema": INPUT,
                               "outputSchema": OUTPUT, "jobTimeoutS": 3600}})
    return SimpleNamespace(**{**values, **changes})


@pytest.mark.parametrize("changes", [
    {"v": True}, {"requestId": "FJ-other"}, {"revision": "r2"}, {"jobId": "../escape"},
    {"progress": True}, {"progress": float("nan")}, {"progress": 101},
    {"output": 1}, {"status": "succeeded"}, {"status": "succeeded", "output": "1"},
    {"status": "failed", "errorCode": "private exception text"}, {"statusUrl": "http://other"},
    {"status": "not_found", "jobId": None, "output": 1},
])
def test_invalid_control_receipts_are_never_evidence(changes):
    with pytest.raises(AppError) as error:
        remote.job_response(response(**changes), "FJ-one", "r1", OUTPUT, query=True)
    assert error.value.code == "FUNCTION_JOB_INVALID_RESPONSE"


def test_not_found_is_only_a_query_result():
    value = response(status="not_found", jobId=None)
    assert remote.job_response(value, "FJ-one", "r1", OUTPUT, query=True)["status"] == "not_found"
    with pytest.raises(AppError):
        remote.job_response(value, "FJ-one", "r1", OUTPUT)


def test_crashed_submit_is_only_queried(monkeypatch):
    item = row(state="submitting", lease_until=jobs.now() - timedelta(seconds=1))
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=item))
    monkeypatch.setattr(remote, "resolve", lambda *_: SimpleNamespace(mode="remote_job"))
    actor = AsyncMock(side_effect=AssertionError("An existing request does not create a new computation"))
    monkeypatch.setattr(jobs, "original_actor", actor)
    work = asyncio.run(jobs.claim(SimpleNamespace(info={"ontology_id": 7}), item.code))
    assert work["operation"] == "query"
    assert work["request_id"] == "FJ-one"
    assert work["payload"] is None
    assert not actor.called


def test_expired_claim_stops_when_frozen_target_is_unavailable(monkeypatch):
    item = row(state="submitting", claim_token="old-claim", lease_until=jobs.now() - timedelta(seconds=1))
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=item))

    def unavailable_target(*args):
        raise AppError("unavailable", code="FUNCTION_REMOTE_UNAVAILABLE", status_code=503)

    monkeypatch.setattr(remote, "resolve", unavailable_target)
    assert asyncio.run(jobs.claim(SimpleNamespace(info={"ontology_id": 7}), item.code)) is None
    assert item.state == "unknown"
    assert item.error_code == "FUNCTION_JOB_TARGET_CHANGED"
    assert item.next_poll_at is None
    assert item.claim_token is None
    assert item.lease_until is None


def test_query_of_never_dispatched_job_cannot_submit(monkeypatch):
    item = row(state="queued", submitted_at=None)
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=item))
    assert asyncio.run(jobs.claim(SimpleNamespace(info={"ontology_id": 7}), item.code, query_only=True)) is None
    assert item.submitted_at is None


def test_http_runs_after_commit_and_stale_claim_cannot_overwrite(monkeypatch):
    item = row(claim_token="new-claim", state="cancel_requested", cancel_requested=True)
    session = SimpleNamespace(commit=AsyncMock())
    active = False

    @asynccontextmanager
    async def sessions(_):
        nonlocal active
        active = True
        try:
            yield session
        finally:
            active = False

    async def http(*args, **kwargs):
        assert not active
        assert session.commit.await_count == 1
        return response(status="succeeded", output=9)

    work = {"token": "old-claim", "target": SimpleNamespace(), "request_id": "FJ-one",
            "revision": "r1", "timeout_s": 10, "operation": "query", "payload": None,
            "remote_job_id": None, "cancel": False}
    monkeypatch.setattr(jobs, "sessions", sessions)
    monkeypatch.setattr(jobs, "claim", AsyncMock(return_value=work))
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=item))
    monkeypatch.setattr(remote, "job_request", http)
    asyncio.run(jobs.dispatch(item.code, 7))
    assert item.state == "cancel_requested"
    assert item.claim_token == "new-claim"


def test_revocation_before_first_send_keeps_task_unsubmitted(monkeypatch):
    item = row(state="queued", submitted_at=None)
    monkeypatch.setattr(jobs, "locked", AsyncMock(return_value=item))
    monkeypatch.setattr(jobs, "original_actor", AsyncMock(side_effect=AppError("denied", code="FORBIDDEN", status_code=403)))
    assert asyncio.run(jobs.claim(SimpleNamespace(info={"ontology_id": 7}), item.code)) is None
    assert item.submitted_at is None
    assert item.next_poll_at is None
    assert item.error_code == "FUNCTION_JOB_ACCESS_CHANGED"


def test_verified_success_wins_cancel_race_and_late_receipt_cannot_overwrite(monkeypatch):
    monkeypatch.setattr(jobs, "encode", json.dumps)
    item = row(state="cancel_requested", cancel_requested=True)
    jobs.merge_response(item, response(status="succeeded", output=9))
    assert item.state == "succeeded"
    assert json.loads(item.output_enc) == 9
    assert item.cancel_requested
    jobs.merge_response(item, response(status="cancelled"))
    assert item.state == "succeeded"
    assert json.loads(item.output_enc) == 9


def test_not_found_preserves_unknown_and_stops_automatic_replay():
    item = row(state="submitting")
    jobs.merge_response(item, response(status="not_found", jobId=None))
    assert item.state == "unknown"
    assert item.next_poll_at is None
    assert item.submitted_at is not None


def test_canonical_idempotency_keeps_boolean_and_number_distinct():
    assert jobs.canonical({"value": True}) != jobs.canonical({"value": 1})
    assert jobs.canonical({"a": 1, "b": 2}) == jobs.canonical({"b": 2, "a": 1})
    assert jobs.scoped_key(7, "U-1", 1, "same") != jobs.scoped_key(7, "U-1", 2, "same")
    assert jobs.scoped_key(7, "U-1", 1, "same") != jobs.scoped_key(8, "U-1", 1, "same")


def test_metadata_listing_does_not_decrypt_output(monkeypatch):
    item = row(state="succeeded", output_enc="encrypted")
    monkeypatch.setattr(jobs, "result", lambda _: pytest.fail("metadata must not decrypt output"))
    public = jobs.public(item, include_result=False)
    assert public["result"] is None
    assert public["invocationId"] == "FI-one"


def test_unknown_task_cannot_be_resumed_as_a_new_submission(monkeypatch):
    item = row(state="unknown")
    monkeypatch.setattr(jobs, "get", AsyncMock(return_value=item))
    monkeypatch.setattr(jobs, "check_access", AsyncMock())
    with pytest.raises(AppError) as error:
        asyncio.run(jobs.resume(SimpleNamespace(), SimpleNamespace(), item))
    assert error.value.code == "FUNCTION_JOB_QUERY_ONLY"


def test_sync_kernel_rejects_jobs_before_creating_receipt():
    with pytest.raises(AppError) as error:
        asyncio.run(invoke_snapshot({"runtimeMode": "remote_job"}, {}, ontology_id=7,
                                    code="FN-one", version="v1.0.0"))
    assert error.value.code == "FUNCTION_ASYNC_REQUIRED"
