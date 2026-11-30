"""Ordinary and stale successes cannot unlock a different release candidate."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.core.errors import Conflict
from app.modules.qa.eval.baseline_contracts import ReleaseReview
from app.modules.versioning import business_gate as gate
from app.modules.versioning.precheck import precheck_out


@pytest.mark.asyncio
async def test_gate_rejects_missing_failed_and_incompatible_receipts(monkeypatch):
    cfg = {"code": "procurement", "version": 2, "definitionDigest": "v2", "purpose": "delivery", "token": "pin"}
    session = SimpleNamespace(info={"ontology_id": 5, "data_purpose": "delivery"}, scalar=AsyncMock(return_value=None))
    user = SimpleNamespace(id="editor")
    candidate = {"headId": 20}
    monkeypatch.setattr(gate, "settings", AsyncMock(return_value=cfg))
    monkeypatch.setattr(gate, "environment", AsyncMock(return_value={"permissionDigest": "current"}))
    current = await gate.stamp(session, user, cfg, candidate)
    assert not (await gate.status(session, user, candidate))["passed"]
    for state, stamp, definition, expected in (
        ("passed", None, "v2", False),
        ("passed", {**current, "candidate": {"headId": 19}}, "v2", False),
        ("passed", {**current, "environment": {"permissionDigest": "old"}}, "v2", False),
        ("passed", current, "v1", False), ("missing", current, "v2", False),
        ("failed", current, "v2", False), ("passed", current, "v2", True),
    ):
        row = SimpleNamespace(code="BR-returned", receipt={"status": state, "releaseGate": stamp,
                              "definitionDigest": definition, "cases": []})
        session.scalar.return_value = row
        result = await gate.status(session, user, candidate)
        assert result["passed"] is expected
        assert precheck_out([], {"passed": True}, result)["blocked"] is not expected
        if not expected:
            with pytest.raises(Conflict):
                gate.enforce(result)
    session.info["data_purpose"] = None
    assert not (await gate.status(session, user, candidate))["passed"]
    monkeypatch.setattr(gate, "settings", AsyncMock(return_value=None))
    assert (await gate.status(session, user, candidate))["passed"]


def test_branch_gate_needs_the_reviewed_conflict_choices_and_digest():
    with pytest.raises(ValidationError):
        ReleaseReview(lockVersion=1, branchId="draft")
    with pytest.raises(ValidationError):
        ReleaseReview(lockVersion=1, choices={"object/O": {"name": "ours"}})
    branch = ReleaseReview(lockVersion=2, branchId="draft", reviewDigest="a"*64,
                           choices={"object/O": {"name": "theirs"}})
    assert branch.choices["object/O"]["name"] == "theirs"
