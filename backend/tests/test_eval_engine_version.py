"""Engine-version regressions reserved for an authorized backend test run."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core import clock
from app.core.errors import AppError
from app.modules.qa.eval import job, quality, router
from app.modules.qa.eval.contracts import digest
from app.modules.qa.models import RunStatus


async def test_environment_and_prepared_run_freeze_current_engine_version(monkeypatch):
    from app.common import auth, sql_guard
    from app.db import dialects
    from app.modules.admin import model_settings
    from app.modules.qa import query_context
    from app.modules.versioning.repo import ReleaseRepo

    user = SimpleNamespace(id="U-eval", tenant_id=None, roles=[], func={}, row_filters={}, attrs={},
                           ontology_role="owner")
    caller_scope = {"governance_user": object(), "composition_viewer": object()}
    session = SimpleNamespace(info={"ontology_id": 17, **caller_scope}, scalars=AsyncMock(
        return_value=SimpleNamespace(all=lambda: [])))
    model = SimpleNamespace(value=SimpleNamespace(model_dump=Mock(return_value={})),
                            source="test", key_source="test", lock_version=1)
    monkeypatch.setattr(auth, "resolve_user", AsyncMock(return_value=user))
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(model_settings, "load_model_runtime", AsyncMock(return_value=model))
    async def fingerprint(target, principal):
        assert principal is user
        assert all(target.info[key] is user for key in caller_scope)
        return "permission"

    monkeypatch.setattr(query_context, "runtime_fingerprint", fingerprint)
    monkeypatch.setattr(quality, "definition_snapshot", AsyncMock(return_value={}))
    monkeypatch.setattr(dialects, "get_adapter", lambda _session: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(ReleaseRepo, "latest", AsyncMock(return_value=None))

    current = await quality.environment_snapshot(session, user)
    assert current["evaluationEngineVersion"] == quality.EVALUATION_ENGINE_VERSION
    assert all(session.info[key] is value for key, value in caller_scope.items())
    run = SimpleNamespace(execution_context={"userId": user.id})
    await quality.prepare_run(session, user, run)
    assert run.execution_context["evaluationEngineVersion"] == current["evaluationEngineVersion"]
    assert all(key in run.execution_context for key in quality.ENVIRONMENT_KEYS)


@pytest.mark.parametrize("version", [None, 1, quality.EVALUATION_ENGINE_VERSION])
async def test_release_gate_requires_current_engine_even_when_other_snapshots_match(monkeypatch, version):
    from app.common import auth

    question = SimpleNamespace(code="EQ-version", question="reviewed", expect={})
    frozen = [{"id": question.code, "question": question.question, "expectedPlan": question.expect,
               "expectedDigest": digest(question.expect)}]
    current = {"definitionDigest": "definitions", "modelDigest": "model", "permissionDigest": "permission",
               "evaluationEngineVersion": quality.EVALUATION_ENGINE_VERSION}
    context = {**current, "userId": "U-eval", "questionSetDigest": digest(frozen),
               "finishedAt": clock.now().isoformat(), "evaluationSummary": {"unknown": 0, "unrun": 0},
               "evaluationResults": {question.code: {"status": "pass"}}}
    if version is None:
        context.pop("evaluationEngineVersion")
    else:
        context["evaluationEngineVersion"] = version
    run = SimpleNamespace(code="ER-version", execution_context=context, total=1, passed=1, status=RunStatus.done)
    session = SimpleNamespace(info={"ontology_id": 17}, scalars=AsyncMock(side_effect=[
        SimpleNamespace(all=lambda: [question]), SimpleNamespace(all=lambda: [run])]))
    gate = SimpleNamespace(enabled=True, config={"questionIds": [question.code], "userId": "U-eval"})
    monkeypatch.setattr(quality, "gate_row", AsyncMock(return_value=gate))
    monkeypatch.setattr(auth, "resolve_user", AsyncMock(return_value=SimpleNamespace(id="U-eval")))
    monkeypatch.setattr(quality, "environment_snapshot", AsyncMock(return_value=current))

    result = await quality.check_release_quality(session)
    assert result["passed"] is (version == quality.EVALUATION_ENGINE_VERSION)
    assert result["code"] == ("QA_EVAL_GATE_PASSED" if result["passed"] else "QA_EVAL_GATE_STALE")
    if not result["passed"]:
        assert "引擎版本" in result["message"]


@pytest.mark.parametrize("receipt_for_candidate", [False, True])
async def test_merge_gate_accepts_only_the_reviewed_candidate(monkeypatch, receipt_for_candidate):
    from app.common import auth

    candidate = {"branchId": "BR-test", "reviewDigest": "review", "headId": 4}
    question = SimpleNamespace(code="EQ-core", question="reviewed", expect={})
    frozen = [{"id": question.code, "question": question.question, "expectedPlan": {}, "expectedDigest": digest({})}]
    environment = dict.fromkeys(quality.ENVIRONMENT_KEYS, "frozen")
    run = SimpleNamespace(code="ER-core", status=RunStatus.done, total=1, passed=1, execution_context={
        **environment, "userId": "U-core", "questionIds": [question.code], "questionSetDigest": digest(frozen),
        "releaseCandidate": candidate if receipt_for_candidate else None,
        "candidateDefinitionDigest": "staged-definitions" if receipt_for_candidate else None,
        "finishedAt": clock.now().isoformat(), "evaluationResults": {question.code: {"status": "pass"}},
    })
    session = SimpleNamespace(info={"ontology_id": 17}, scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [question])))
    monkeypatch.setattr(quality, "gate_row", AsyncMock(return_value=SimpleNamespace(
        enabled=True, config={"userId": "U-core", "questionIds": [question.code]},
    )))
    monkeypatch.setattr(auth, "resolve_user", AsyncMock())
    monkeypatch.setattr(quality, "environment_snapshot", AsyncMock(return_value=environment))
    monkeypatch.setattr(quality, "candidates", AsyncMock(return_value=[run]))

    assert (await quality.check_release_quality(session, candidate=candidate, required=True))["passed"] is receipt_for_candidate
    assert (await quality.check_release_quality(session, required=True))["passed"] is not receipt_for_candidate


@pytest.mark.parametrize("version", [None, 1])
@pytest.mark.parametrize("completed", [False, True])
async def test_old_engine_cannot_execute_or_complete_from_retained_results(monkeypatch, version, completed):
    frozen = {"id": "EQ-version", "question": "reviewed", "expectedPlan": {}}
    context = {"questions": [frozen], "evaluationResults": {frozen["id"]: {"status": "pass"}} if completed else {}}
    if version is not None:
        context["evaluationEngineVersion"] = version
    run = SimpleNamespace(status=RunStatus.running, execution_context=context)
    session = SimpleNamespace(refresh=AsyncMock(), flush=AsyncMock(), scalars=AsyncMock())
    directory = AsyncMock()
    monkeypatch.setattr(job.catalog, "directory", directory)

    with pytest.raises(AppError) as error:
        await job.execute(session, None, None, None, run, None)
    assert error.value.code == "QA_EVAL_SNAPSHOT_CHANGED"
    assert run.execution_context == context and run.status == RunStatus.running
    session.scalars.assert_not_awaited()
    directory.assert_not_awaited()


@pytest.mark.parametrize("context", [None, {}, {"userId": "U-eval", "trigger": "daily"}])
async def test_fresh_unprepared_run_prepares_before_engine_validation(monkeypatch, context):
    run = SimpleNamespace(status=RunStatus.running, execution_context=context, passed=0)
    session = SimpleNamespace(refresh=AsyncMock(), flush=AsyncMock(),
                              scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])))

    async def prepare(session, user, target, group):
        assert target is run and target.execution_context == context
        target.execution_context = {**(context or {}), "questions": [],
                                    "evaluationEngineVersion": quality.EVALUATION_ENGINE_VERSION}

    prepare_call = AsyncMock(side_effect=prepare)
    monkeypatch.setattr(job, "prepare_run", prepare_call)
    monkeypatch.setattr(job.catalog, "directory", AsyncMock(return_value=({}, [])))
    await job.execute(session, None, None, None, run, None)
    prepare_call.assert_awaited_once_with(session, None, run, None)
    assert run.status == RunStatus.done
    assert run.execution_context["evaluationEngineVersion"] == quality.EVALUATION_ENGINE_VERSION


@pytest.mark.parametrize("context,passed", [({"questions": []}, 0), ({"evaluationResults": {}}, 0),
                                          ({"scenarioProgress": {}}, 0), ({}, 1)])
async def test_old_prepared_context_or_completed_count_cannot_be_rebaselined(monkeypatch, context, passed):
    run = SimpleNamespace(status=RunStatus.running, execution_context=context, passed=passed)
    session = SimpleNamespace(refresh=AsyncMock(), flush=AsyncMock())
    prepare = AsyncMock()
    monkeypatch.setattr(job, "prepare_run", prepare)
    with pytest.raises(AppError) as error:
        await job.execute(session, None, None, None, run, None)
    assert error.value.code == "QA_EVAL_SNAPSHOT_CHANGED"
    prepare.assert_not_awaited()
    assert run.execution_context == context and run.passed == passed


async def test_scenario_rechecks_engine_before_executing_next_turn(monkeypatch):
    from app.modules.qa import service

    current = {"definitionDigest": "definitions", "modelDigest": "model", "permissionDigest": "permission",
               "evaluationEngineVersion": quality.EVALUATION_ENGINE_VERSION}
    context = {**current, "evaluationEngineVersion": 1,
               "scenarioProgress": {"EQ-version": {"sessionId": "E-version", "turns": []}}}
    run = SimpleNamespace(status=RunStatus.running, execution_context=context)
    session = SimpleNamespace(refresh=AsyncMock(), scalar=AsyncMock())
    monkeypatch.setattr(service, "effective_user", AsyncMock(return_value=(1, None)))
    monkeypatch.setattr(quality, "environment_snapshot", AsyncMock(return_value=current))

    with pytest.raises(AppError) as error:
        await job.execute_scenario(session, None, None, None, run,
            {"id": "EQ-version", "question": "reviewed", "expectedPlan": {}}, {})
    assert error.value.code == "QA_EVAL_SNAPSHOT_CHANGED"
    session.scalar.assert_not_awaited()
    assert run.execution_context == context


@pytest.mark.parametrize("version", [None, 1])
async def test_resume_rejects_old_engine_before_enqueue(monkeypatch, version):
    from app.db import dialects
    from app.modules.qa.eval import queue

    current = {"definitionDigest": "definitions", "modelDigest": "model", "permissionDigest": "permission",
               "evaluationEngineVersion": quality.EVALUATION_ENGINE_VERSION}
    context = {**current, "dataPurpose": None}
    if version is None:
        context.pop("evaluationEngineVersion")
    else:
        context["evaluationEngineVersion"] = version
    run = SimpleNamespace(status=RunStatus.failed, queue_job_id=None, execution_context=context)
    session = SimpleNamespace(info={"ontology_id": 17})
    enqueue = AsyncMock()
    monkeypatch.setattr(router, "require_idle", AsyncMock())
    monkeypatch.setattr(router, "owned_run", AsyncMock(return_value=run))
    monkeypatch.setattr(dialects, "get_adapter", lambda _session: SimpleNamespace(try_xact_lock=AsyncMock(return_value=True)))
    monkeypatch.setattr(quality, "environment_snapshot", AsyncMock(return_value=current))
    monkeypatch.setattr(queue, "defer", enqueue)

    with pytest.raises(AppError) as error:
        await router.resume_run("ER-version", session, SimpleNamespace(id="U-eval"))
    assert error.value.code == "QA_EVAL_SNAPSHOT_CHANGED"
    assert run.status == RunStatus.failed and run.execution_context == context
    enqueue.assert_not_awaited()


async def test_run_detail_discloses_frozen_engine_version(monkeypatch):
    run = SimpleNamespace(execution_context={"evaluationEngineVersion": quality.EVALUATION_ENGINE_VERSION},
                          queue_job_id=19, ontology_id=17)
    monkeypatch.setattr(router, "owned_run", AsyncMock(return_value=run))
    result = await router.run_turns("ER-version", SimpleNamespace(), SimpleNamespace(id="U-eval"))
    assert result["snapshot"]["evaluationEngineVersion"] == quality.EVALUATION_ENGINE_VERSION
