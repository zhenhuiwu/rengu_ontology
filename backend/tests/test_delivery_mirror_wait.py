"""An external binding receipt and a published mirror baseline can arrive in different requests."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from app.core.errors import AppError
from app.modules.delivery import application_assets, mirror_wait, object_bindings, service
from app.modules.delivery.contracts import digest


FEED = "object/source_feed"
OTHER = "object/other"
LOCAL = "object/local"
COLLECTION = "collection/selected"
PAGE = "workshop/review"
ACTOR = SimpleNamespace(ontology_id=17, func={"object-types": "manage"})


def node(key, *depends_on):
    kind, code = key.split("/")
    return {"target": kind, "id": code, "draft": {"name": code}, "dependsOn": list(depends_on)}


def state(status="queued", run_id=9, processed=0, *, complete=False):
    return {"mode": "mirror", "status": status, "runId": run_id, "complete": complete, "processed": processed}


def receipt(target):
    return {"targetId": target, "dataBinding": state(), "dataBindingDigest": "approved-" + target}


@pytest.fixture
def install():
    nodes = {FEED: node(FEED), OTHER: node(OTHER), LOCAL: node(LOCAL),
             COLLECTION: node(COLLECTION, FEED, LOCAL), PAGE: node(PAGE, COLLECTION)}
    return SimpleNamespace(code="PKG-test", state="pending", name="测试", lock_version=2, error=None, mapping={},
        manifest={"format": application_assets.FORMAT, "nodes": nodes},
        receipts={FEED: receipt("feed-target"), OTHER: receipt("other-target"),
                  LOCAL: {"targetId": "local-target", "dataBinding": {"mode": "managed", "status": "ready"}},
                  COLLECTION: {"targetId": "collection-target"}})


@pytest.fixture
def probes(monkeypatch):
    stamp = AsyncMock(side_effect=lambda session, user, code: "approved-" + code)
    async def lookup(session, user, code, *, start=False):
        assert not start, "checking a saved receipt must not dispatch a mirror"
        return state("running", processed=11)
    status = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(mirror_wait, "stamp", stamp)
    monkeypatch.setattr(mirror_wait, "reused_binding_status", status)
    return stamp, status


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["queued", "running", "validating", "paused"])
async def test_transitive_dependency_waits_for_the_mapped_object_only(install, probes, status):
    stamp, lookup = probes
    lookup.side_effect = None
    lookup.return_value = state(status, processed=11)
    before = deepcopy(install.receipts)
    waiting, proofs = await mirror_wait.wait_for_mirrors(None, ACTOR, install, PAGE)
    assert waiting["key"] == FEED
    assert waiting["targetId"] == "feed-target"
    assert (waiting["status"], waiting["runId"], waiting["processed"]) == (status, 9, 11)
    assert waiting["label"] and not proofs
    assert install.receipts == before
    stamp.assert_awaited_once_with(None, ACTOR, "feed-target")
    assert lookup.await_count == 1 and lookup.await_args.args[2] == "feed-target"
    assert not lookup.await_args.kwargs.get("start")


@pytest.mark.asyncio
async def test_unrelated_step_and_legacy_completion_skip_metadata_reads(install, probes):
    assert await mirror_wait.wait_for_mirrors(None, ACTOR, install, LOCAL) == (None, {})
    install.manifest["format"] = "rengu.definition-package.v1"
    assert await mirror_wait.wait_for_mirrors(None, ACTOR, install, None) == (None, {})
    for probe in probes:
        probe.assert_not_awaited()


@pytest.mark.asyncio
async def test_final_check_requires_each_mirror_and_accepts_a_completed_repair(install, probes):
    stamp, lookup = probes
    lookup.side_effect = lambda session, user, code: state(
        "succeeded", 22 if code == "feed-target" else 8, processed=3, complete=True)
    waiting, proofs = await mirror_wait.wait_for_mirrors(None, ACTOR, install, None)
    assert waiting is None
    assert set(proofs) == {FEED, OTHER}
    assert proofs[FEED]["runId"] == 22 and proofs[OTHER]["runId"] == 8
    assert all(proof["complete"] for proof in proofs.values())
    assert sorted(c.args[-1] for c in stamp.await_args_list) == ["feed-target", "other-target"]
    assert sorted(c.args[2] for c in lookup.await_args_list) == ["feed-target", "other-target"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "cancelled", "restartRequired", "interrupted"])
async def test_terminal_mirror_preserves_original_step_and_reports_recovery(install, probes, status):
    _, lookup = probes
    lookup.side_effect = None
    lookup.return_value = state(status, run_id=32, processed=5)
    before = deepcopy(install.receipts)
    with pytest.raises(AppError) as failed:
        await mirror_wait.wait_for_mirrors(None, ACTOR, install, PAGE)
    assert failed.value.code == "PACKAGE_MIRROR_INCOMPLETE"
    assert failed.value.details["key"] == FEED and failed.value.details["runId"] == 32
    assert failed.value.details["status"] == status and failed.value.message
    assert install.receipts == before
    assert lookup.await_count == 1 and not lookup.await_args.kwargs.get("start")


@pytest.mark.asyncio
async def test_same_object_code_with_a_changed_binding_cannot_resume_the_install(install, probes):
    stamp, lookup = probes
    stamp.side_effect = None
    stamp.return_value = "different-contract"
    lookup.side_effect = None
    lookup.return_value = state("succeeded", complete=True)
    with pytest.raises(AppError) as failed:
        await mirror_wait.wait_for_mirrors(None, ACTOR, install, PAGE)
    assert failed.value.code == "PACKAGE_COMPLETED_TARGET_CHANGED"
    assert failed.value.details["key"] == FEED


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_status,run_status,cursor,paused,expected", [
    ("failed", "failed", {}, False, "failed"),
    ("cancelled", "cancelled", {}, False, "cancelled"),
    ("failed", "failed", {"restartRequired": True}, False, "restartRequired"),
    ("queued", None, {}, False, "interrupted"),
    ("queued", "running", {}, True, "paused"),
    ("succeeded", "succeeded", {"binlogCatchupPending": True}, False, "validating"),
])
async def test_existing_mirror_is_classified_without_dispatch_even_when_admitted(
        monkeypatch, saved_status, run_status, cursor, paused, expected):
    from app.db import dialects
    from app.modules.data import external_mirror

    refused = AsyncMock(side_effect=AssertionError("the stored run must not be dispatched again"))
    monkeypatch.setattr(external_mirror, "enqueue_delivery_mirror", refused)
    monkeypatch.setattr(external_mirror, "signature_matches", lambda *args: True)
    monkeypatch.setattr(dialects, "get_adapter", lambda session: SimpleNamespace(xact_lock=AsyncMock()))
    stored = SimpleNamespace(binding_signature="verified", cursor_value=cursor, status=saved_status,
                             complete=saved_status == "succeeded", active_run_id=13, processed=7)
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[SimpleNamespace(datasource_code="ds"), SimpleNamespace(type="postgres"),
                                      SimpleNamespace(code="feed-target"), paused]),
        execute=AsyncMock(return_value=SimpleNamespace(one_or_none=lambda: (stored, run_status))),
    )
    result = await object_bindings.reused_binding_status(session, ACTOR, "feed-target", start=True)
    assert result == {"mode": "mirror", "status": expected, "complete": False, "processed": 7, "runId": 13}
    refused.assert_not_awaited()


@pytest.mark.asyncio
async def test_last_object_step_stays_resumable_while_its_initial_scan_runs(install, probes, monkeypatch):
    install.receipts = {}
    install.manifest["nodes"] = {FEED: node(FEED)}
    saved = {"name": "目标对象"}
    install.mapping = {FEED: {"mode": "reuse", "targetId": "feed-target",
                             "baseDigest": digest(saved), "bindingDigest": "approved-feed-target"}}
    stamp, lookup = probes
    queue = AsyncMock(return_value=state())
    monkeypatch.setattr(object_bindings, "stamp", stamp)
    monkeypatch.setattr(object_bindings, "reused_binding_status", queue)
    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: [FEED])
    monkeypatch.setattr(service, "write_locks", AsyncMock())
    verify_receipts = AsyncMock()
    monkeypatch.setattr(service, "verify_install_receipts", verify_receipts)
    monkeypatch.setattr(service, "package_node", AsyncMock(return_value={"id": "feed-target",
                                                                       "draft": saved, "definitionVersion": "v3"}))
    @asynccontextmanager
    async def transaction():
        yield
    session = SimpleNamespace(begin_nested=transaction, flush=AsyncMock())

    created = await service.advance_install(session, ACTOR, install)
    assert created["state"] == "pending" and created["receipts"][FEED]["dataBinding"]["runId"] == 9
    verifications_at_save = verify_receipts.await_count
    original = deepcopy(install.receipts)
    pending = await service.advance_install(session, ACTOR, install)
    assert pending["state"] == "pending" and pending["waitingFor"]["key"] == FEED
    assert pending["error"] is None and install.receipts == original
    assert verify_receipts.await_count == verifications_at_save
    lookup.side_effect = None
    lookup.return_value = state("succeeded", run_id=22, complete=True, processed=7)
    complete = await service.advance_install(session, ACTOR, install)
    assert complete["state"] == "complete" and complete["error"] is None
    assert verify_receipts.await_count == verifications_at_save + 1
    final_receipt = complete["receipts"][FEED]
    assert final_receipt["dataBinding"] == original[FEED]["dataBinding"]
    assert final_receipt["mirrorReady"]["runId"] == 22 and final_receipt["mirrorReady"]["complete"]
    assert queue.await_args_list == [call(session, ACTOR, "feed-target", start=True)]
