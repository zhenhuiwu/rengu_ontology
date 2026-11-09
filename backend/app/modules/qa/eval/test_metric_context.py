"""Focused contract regressions for trusted metric continuation; run with the QA suite."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.qa.query_context import metric_body, metric_context, metric_manifest_digest, previous_metric


def test_metric_continuation_retains_complete_contract_and_rejects_silent_edits():
    manifest = {"metrics": [{"name": "count", "version": "v1"}]}
    body = metric_body({"metrics": ["count"], "filters": [{"dimension": "site", "op": "=", "value": 1}]})
    previous = {"sourceTurnId": "T1", "body": body, "manifestDigest": metric_manifest_digest(manifest)}
    request = {**deepcopy(body), "context": {"mode": "continue", "sourceTurnId": "T1", "changed": [], "removedFilters": [], "replacedFilters": []}}
    assert metric_context(previous, request, manifest) == ({k: v for k, v in body.items() if v is not None}, "T1")
    request["filters"] = []
    with pytest.raises(AppError):
        metric_context(previous, request, manifest)
    request["context"]["changed"] = ["filters"]
    with pytest.raises(AppError):
        metric_context(previous, request, manifest)
    request["context"]["removedFilters"] = ["site"]
    assert metric_context(previous, request, manifest)[1] == "T1"
    request = {**deepcopy(body), "context": {"mode": "continue", "sourceTurnId": "other", "changed": [], "removedFilters": [], "replacedFilters": []}}
    with pytest.raises(AppError):
        metric_context(previous, request, manifest)
    request["context"]["sourceTurnId"] = "T1"
    with pytest.raises(AppError):
        metric_context(previous, request, {"metrics": [{"name": "count", "version": "v2"}]})
    assert metric_context(previous, {"metrics": ["other"], "context": {"mode": "new", "sourceTurnId": None}}, manifest)[1] is None


def test_metric_source_requires_matching_completed_session_and_runtime():
    release = SimpleNamespace(id=1, ver="v1", ontology_id=10)
    conversation = SimpleNamespace(id=2, ontology_id=10, owner_id=3, scope=None, caliber=None)
    turn = SimpleNamespace(code="T1", is_seed=False, status="done", session_id=2, ontology_id=10,
        release_id=1, answered_ver="v1", kind="answer", sql_text=None, snapshot={"answer": {"card": "table"}},
        sem_plan={"conversation": {"ontologyId": 10, "ownerId": 3, "scope": None, "caliber": None},
                  "runtime": "fingerprint", "metricExecution": {"kind": "metric-query-v1", "body": metric_body({"metrics": ["count"]}), "manifestDigest": "digest"}})
    conversation.turns = [turn]
    assert previous_metric(conversation, release, 10, 3, runtime="fingerprint")["sourceTurnId"] == "T1"
    assert previous_metric(conversation, release, 10, 3, runtime="changed") is None
    assert previous_metric(conversation, release, 10, 4, runtime="fingerprint") is None
    turn.status = "failed"
    assert previous_metric(conversation, release, 10, 3, runtime="fingerprint") is None
