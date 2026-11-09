"""Worker registration and lifecycle checks. Left unrun during this implementation session."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.jobs.recovery import ReliableApp
from app.modules.dynamic import worker as rule_worker
from app.modules.qa import page_worker


@pytest.mark.parametrize("module,queue,task_name", [
    (rule_worker, "rules", "rule.sweep"),
    (page_worker, "qa_pages", "qa.page.sweep"),
])
def test_worker_registers_only_its_own_periodic_queue(monkeypatch, module, queue, task_name):
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(
        database_url="postgresql+asyncpg://localhost/worker_registration_test",
    ))
    connector_factory = module.procrastinate.PsycopgConnector
    connectors = []

    def connector(**kwargs):
        connectors.append(kwargs)
        return connector_factory(**kwargs)

    monkeypatch.setattr(module.procrastinate, "PsycopgConnector", connector)
    app = module.build_app()

    assert isinstance(app, ReliableApp)
    registered = {name for name in app.tasks if not name.split(":")[-1].startswith("procrastinate.")}
    assert registered == {task_name}
    assert app.tasks[task_name].queue == queue
    assert app.tasks[task_name].lock == task_name
    assert {
        (entry.task.queue, entry.task.name, entry.periodic_id, entry.cron)
        for entry in app.periodic_registry.periodic_tasks.values()
    } == {(queue, task_name, task_name, "* * * * *")}
    assert app.worker_defaults["queues"] == [queue]
    assert app.worker_defaults["concurrency"] == 1
    assert app.worker_defaults["shutdown_graceful_timeout"] == 5
    assert connectors == [{
        "conninfo": "postgresql://localhost/worker_registration_test", "min_size": 1, "max_size": 4,
    }]


@pytest.mark.parametrize("module", [rule_worker, page_worker])
@pytest.mark.parametrize("fails", [False, True])
async def test_main_uses_registered_worker_lifecycle_and_disposes(monkeypatch, module, fails):
    @asynccontextmanager
    async def opened():
        yield

    consume = AsyncMock(side_effect=RuntimeError("worker stopped") if fails else None)
    dispose = AsyncMock()
    sweep = AsyncMock(side_effect=AssertionError("business sweep bypassed queue ownership"))
    monkeypatch.setattr(module, "app", SimpleNamespace(open_async=opened, run_worker_async=consume))
    monkeypatch.setattr(module, "dispose_engine", dispose)
    if module is rule_worker:
        monkeypatch.setattr(module, "sweep", sweep)
    else:
        monkeypatch.setattr(module.page_schedule, "sweep", sweep)

    if fails:
        with pytest.raises(RuntimeError, match="worker stopped"):
            await module.main()
    else:
        await module.main()

    consume.assert_awaited_once_with()
    dispose.assert_awaited_once_with()
    sweep.assert_not_awaited()
