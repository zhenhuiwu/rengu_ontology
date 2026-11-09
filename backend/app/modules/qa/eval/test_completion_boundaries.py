"""Completion regressions kept for the next authorized backend test run."""

from types import SimpleNamespace

import pytest

from app.modules.qa.eval import job
from app.modules.qa.eval.scoring import score
from app.modules.qa.models import RunStatus


def test_date_bound_requires_midnight_and_single_turn_cannot_pass_a_scenario():
    plan = {"schemaVersion": 2, "metric": "sales", "metricApi": "sales_api",
            "timeRange": {"start": "2026-11-01"}, "filters": []}
    query = {"metrics": [{"name": "sales_api"}], "dimensions": [], "filters": [],
             "time": {"start": "2026-11-01 00:00:00"}}
    snap = {"answer": {"card": "table", "metricQuery": query}}
    assert score(plan, snap, None).status == "pass"
    query["time"]["start"] = "2026-11-01 12:00:00"
    assert score(plan, snap, None).code == "TIME_RANGE_MISMATCH"
    query["time"]["start"] = "2026-11-01T00:00:00Z"
    assert score(plan, snap, None).code == "TIME_RANGE_MISMATCH"
    assert score({**plan, "scenario": ["continue"]}, snap, None).code == "MULTITURN_NOT_EXECUTED"
    response = {"allowClarify": {"term": "地区", "options": ["华东", "华南"]}, "scenario": ["华东"]}
    assert job.evaluate(SimpleNamespace(expect=response), "answer", {}, {}, sql=None).status == "unknown"


@pytest.mark.parametrize("completed", [False, True])
async def test_cancellation_wins_at_question_publication_and_final_completion(monkeypatch, completed):
    from app.modules.qa.eval import quality

    frozen = {"id": "EQ-cancel", "question": "sales", "expectedPlan": {"metric": "sales"}}
    results = {frozen["id"]: {"status": "pass"}} if completed else {}
    context = {"questions": [frozen], "evaluationResults": results, "evaluationEngineVersion": job.EVALUATION_ENGINE_VERSION,
               "definitionDigest": "d", "modelDigest": "m", "permissionDigest": "p"}
    run = SimpleNamespace(status=RunStatus.running, execution_context=context)
    row = SimpleNamespace(code=frozen["id"])

    class Session:
        refreshes = 0

        async def scalars(self, statement):
            return SimpleNamespace(all=lambda: [row])

        async def refresh(self, target, *, with_for_update=False):
            assert target is run and with_for_update
            self.refreshes += 1
            if self.refreshes == 1:
                return
            target.status = RunStatus.failed
            target.execution_context = {**target.execution_context, "cancelled": True}

        async def flush(self):
            pass

    async def directory(session):
        return {}, []

    async def environment(session, user):
        return {key: context[key] for key in job.ENVIRONMENT_KEYS}

    monkeypatch.setattr(job.catalog, "directory", directory)
    monkeypatch.setattr(quality, "environment_snapshot", environment)
    await job.execute(Session(), None, None, None, run, None)
    assert run.status == RunStatus.failed and run.execution_context["cancelled"]
    assert run.execution_context["evaluationResults"] == results


@pytest.mark.parametrize("status", [RunStatus.failed, RunStatus.done])
async def test_background_claim_reloads_locked_terminal_before_mutating_run(status):
    run = SimpleNamespace(status=status, worker_id=None, execution_context={"cancelled": status == RunStatus.failed})
    context = dict(run.execution_context)

    class Session:
        info = {"ontology_id": 17}

        async def scalar(self, statement):
            assert statement._for_update_arg is not None
            assert statement.get_execution_options()["populate_existing"]
            assert any(getattr(term.left, "key", None) == "ontology_id" and term.right.value == 17
                       for term in statement._where_criteria)
            return run

        async def commit(self):
            raise AssertionError("A terminal run cannot be claimed")

    await job._execute_background(Session(), "ER-terminal", None, None, None)
    assert run.status == status and run.worker_id is None and run.execution_context == context


@pytest.mark.parametrize("status", [RunStatus.failed, RunStatus.done])
async def test_failure_cleanup_locks_and_preserves_existing_terminal_receipt(status):
    run = SimpleNamespace(status=status, worker_id="worker", note="original receipt")

    class Session:
        info = {"ontology_id": 17}
        rolled_back = False

        async def rollback(self):
            self.rolled_back = True

        async def scalar(self, statement):
            assert self.rolled_back and statement._for_update_arg is not None
            assert statement.get_execution_options()["populate_existing"]
            return run

        async def commit(self):
            raise AssertionError("A terminal receipt cannot be replaced by failure cleanup")

    await job._mark_failed(Session(), "ER-terminal", "worker", "shutdown")
    assert run.status == status and run.note == "original receipt"


@pytest.mark.parametrize("initial", [RunStatus.queued, RunStatus.running])
@pytest.mark.parametrize("settled", [RunStatus.failed, RunStatus.done])
async def test_execute_entry_reloads_terminal_before_initializing_progress(initial, settled):
    context = {"cancelled": settled == RunStatus.failed, "retained": "original"}
    run = SimpleNamespace(status=initial, execution_context={})

    class Session:
        async def refresh(self, target, *, with_for_update=False):
            assert target is run and with_for_update
            target.status, target.execution_context = settled, dict(context)

        async def flush(self):
            raise AssertionError("A settled run cannot initialize progress")

    await job.execute(Session(), None, None, None, run, None)
    assert run.status == settled and run.execution_context == context


async def test_initial_progress_checkpoint_releases_run_lock_before_scenario(monkeypatch):
    from app.modules.qa.eval import quality
    from app.modules.qa.eval.scoring import Evaluation

    expected = {"schemaVersion": 2, "metric": "sales"}
    frozen = {"id": "EQ-lock", "question": "sales", "expectedPlan": expected}
    context = {"questions": [frozen], "definitionDigest": "d", "modelDigest": "m", "permissionDigest": "p",
               "evaluationEngineVersion": job.EVALUATION_ENGINE_VERSION}
    run = SimpleNamespace(status=RunStatus.running, execution_context=context, passed=0)
    row = SimpleNamespace(code=frozen["id"], expect=expected, meta={})

    class Session:
        locked = False
        commits = 0

        async def refresh(self, target, *, with_for_update=False):
            if target is run:
                assert with_for_update
                self.locked = True

        async def scalars(self, statement):
            return SimpleNamespace(all=lambda: [row])

        async def flush(self):
            pass

        async def commit(self):
            assert self.locked
            self.locked = False
            self.commits += 1

    session = Session()

    async def directory(session):
        return {}, []

    async def scenario(session, *args, **kwargs):
        assert not session.locked and session.commits == 1
        return Evaluation("pass", "SCENARIO_MATCH", "passed")

    async def environment(session, user):
        return {key: context[key] for key in job.ENVIRONMENT_KEYS}

    monkeypatch.setattr(job.catalog, "directory", directory)
    monkeypatch.setattr(job.catalog, "metric_of", lambda *args: {"name": "sales"})
    monkeypatch.setattr(job, "execute_scenario", scenario)
    monkeypatch.setattr(quality, "environment_snapshot", environment)
    await job.execute(session, None, None, None, run, None, checkpoint=session.commit)
    assert session.commits == 2 and run.status == RunStatus.done and run.passed == 1


async def test_cancel_before_new_scenario_session_preserves_cancelled_context(monkeypatch):
    from app.modules.qa import service

    context = {"cancelled": True, "scenarioProgress": {"EQ-old": {"turns": [{"turnId": "T-old"}]}}}
    run = SimpleNamespace(status=RunStatus.running, execution_context={})

    class Session:
        rolled_back = False

        async def refresh(self, target, *, with_for_update=False):
            assert target is run and with_for_update
            target.status, target.execution_context = RunStatus.failed, context

        async def rollback(self):
            self.rolled_back = True

        def add(self, value):
            raise AssertionError("A cancelled run cannot publish a new scenario session")

    async def effective_user(*args):
        return 1, None

    monkeypatch.setattr(service, "effective_user", effective_user)
    session = Session()
    result = await job.execute_scenario(session, None, None, None, run,
        {"id": "EQ-new", "question": "sales", "expectedPlan": {}}, {})
    assert result.code == "EVALUATION_CANCELLED" and session.rolled_back
    assert run.execution_context == context
