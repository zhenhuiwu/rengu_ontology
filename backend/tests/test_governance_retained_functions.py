"""Unexecuted regressions for retained values, independent control and plaintext grants."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import Forbidden
from app.common.auth import CurrentUser
from app.modules.functions import executor, jobs
from app.modules.governance import policy, retained_functions


def test_retained_version_and_watermark_must_both_match():
    watermark = datetime(2026, 11, 7, tzinfo=UTC)
    later = watermark + timedelta(seconds=1)
    snapshot = {"runtimeMode": "remote_job", "remote": {"revision": "r1"}}
    matches = retained_functions.source_matches
    assert matches(later, watermark, "v1", "v1", snapshot=snapshot, current_snapshot=snapshot)
    assert not matches(watermark, watermark, "v1", "v1")
    assert not matches(later, None, "v1", "v1")
    assert not matches(later, watermark, "v1", "v2")
    assert not matches(later, watermark, "v1", "v1", snapshot=snapshot, current_snapshot={})


async def test_retained_plan_keeps_the_exact_action_version(monkeypatch):
    watermark = datetime(2026, 11, 7, tzinfo=UTC)
    ctx = {"watermark": watermark, "allowed": {"action": {"ACT-one": "v1"}}}
    monkeypatch.setattr(retained_functions, "context", AsyncMock(return_value=ctx))
    enforce = AsyncMock()
    monkeypatch.setattr(retained_functions, "enforce", enforce)
    step = SimpleNamespace(kind="action", target="ACT-one", version="v1", compensation=None)
    plan = SimpleNamespace(steps=[step])
    await retained_functions.authorize_plan_record(object(), object(), plan, watermark + timedelta(seconds=1))
    assert enforce.await_count == 1
    step.version = "v2"
    with pytest.raises(Forbidden):
        await retained_functions.authorize_plan_record(object(), object(), plan, watermark + timedelta(seconds=1))


async def test_invoke_requests_plaintext_permission(monkeypatch):
    enforce = AsyncMock()
    monkeypatch.setattr(policy, "enforce", enforce)
    await executor.authorize(object(), object(), "FN-one")
    assert enforce.await_args.args[3] == "invoke"
    assert enforce.await_args.kwargs == {"unmasked": True}


@pytest.mark.parametrize("state", ["running", "succeeded"])
async def test_denied_retained_job_keeps_control_metadata_without_decryption(monkeypatch, state):
    row = SimpleNamespace(
        function_code="FN-one", version="v1", created_at=None, code="FJ-one", state=state,
        snapshot={"remote": {"targetKey": "compute", "revision": "r1"}},
        invocation=SimpleNamespace(code="FI-one"), cancel_requested=False, submitted_at=object(),
        remote_job_id="remote-one", progress=10, error_code=None, started_at=None, finished_at=None,
        deadline_at=None,
    )
    denied = AsyncMock(side_effect=Forbidden("retained denied", code="GOVERNANCE_DYNAMIC_DENIED"))
    monkeypatch.setattr(retained_functions, "authorize_function_record", denied)
    monkeypatch.setattr(jobs, "result", lambda _: pytest.fail("hidden result must never decrypt"))
    monkeypatch.setattr(jobs, "_fmt_dt_seconds", lambda value: value)
    await jobs.retained_access(object(), object(), row)
    public = jobs.public(row)
    assert public["id"] == "FJ-one" and public["status"] == state
    assert public["allowedOperations"] == (["query", "cancel"] if state == "running" else [])
    assert public["result"] is None and public["resultUnavailable"]
    with pytest.raises(Forbidden):
        await jobs.retained_access(object(), object(), row, strict=True)


async def test_revoked_plaintext_keeps_get_and_cancel_available(monkeypatch):
    stamp = datetime(2026, 11, 7, tzinfo=UTC)
    user = CurrentUser(id="U-one", name="reader", ontology_id=7, ontology_role="editor",
                       func={"functions": "view"}, api_scopes=("functions:invoke",),
                       function_allowlist=("FN-one",))
    row = SimpleNamespace(
        actor=user.id, function_code="FN-one", version="v1", created_at=stamp, code="FJ-one",
        state="running", snapshot={"remote": {"targetKey": "compute", "revision": "r1"}},
        invocation=SimpleNamespace(code="FI-one"), cancel_requested=False, submitted_at=stamp,
        remote_job_id="remote-one", progress=10, error_code=None, started_at=stamp,
        finished_at=None, deadline_at=stamp + timedelta(hours=1), next_poll_at=stamp,
    )
    session = SimpleNamespace(scalar=AsyncMock(return_value=row), flush=AsyncMock())
    invoke = AsyncMock(return_value={"allowed": True, "mask": "null"})
    plaintext = AsyncMock(side_effect=Forbidden("plaintext revoked", code="GOVERNANCE_DENIED"))
    read = AsyncMock(side_effect=Forbidden("read revoked", code="GOVERNANCE_DENIED"))
    monkeypatch.setattr(policy, "enforce", invoke)
    monkeypatch.setattr(jobs, "authorize", plaintext)
    monkeypatch.setattr(retained_functions, "authorize_function_record", read)
    monkeypatch.setattr(jobs, "result", lambda _: pytest.fail("revoked results cannot decrypt"))
    assert await jobs.get(session, user, row.code) is row
    assert await jobs.request_cancel(session, user, row) is row
    public = jobs.public(row)
    assert public["status"] == "cancel_requested" and public["resultUnavailable"]
    assert public["allowedOperations"] == ["query", "cancel"] and public["result"] is None
    assert all(call.args[3] == "invoke" and not call.kwargs.get("unmasked") for call in invoke.await_args_list)
    plaintext.assert_not_awaited()
    with pytest.raises(Forbidden):
        await jobs.check_access(session, user, row.function_code, consume_input=True)
    plaintext.assert_awaited_once()


async def test_remote_execution_rechecks_external_permission_before_call(monkeypatch):
    session = SimpleNamespace(info={})
    user = object()
    enforce = AsyncMock(side_effect=[None, Forbidden("external denied", code="GOVERNANCE_DENIED")])
    execute = AsyncMock()
    monkeypatch.setattr(policy, "enforce", enforce)
    monkeypatch.setattr(executor, "_invoke_snapshot", execute)
    from app.modules.functions import invocations

    monkeypatch.setattr(invocations, "begin", AsyncMock(return_value="FI-one"))
    monkeypatch.setattr(invocations, "finish", AsyncMock())
    with pytest.raises(Forbidden):
        await executor.invoke_snapshot({"runtimeMode": "remote_http"}, {}, ontology_id=7,
                                       code="FN-one", version="v1", session=session, user=user)
    assert [call.args[3] for call in enforce.await_args_list] == ["invoke", "external"]
    execute.assert_not_awaited()
