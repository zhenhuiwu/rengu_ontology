"""Unrun contracts for the explicit queue administration entry point."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

from app.jobs.operations_setup import OPERATIONS_GRANTS, prepare_queue_operations


async def test_setup_only_uses_ddl_and_runtime_permissions():
    statements = []

    async def execute(statement):
        statements.append(statement)

    @asynccontextmanager
    async def connection():
        yield SimpleNamespace(execute=execute, transaction=transaction)

    @asynccontextmanager
    async def transaction():
        yield

    await prepare_queue_operations(SimpleNamespace(pool=SimpleNamespace(connection=connection)))
    assert statements[-1] == OPERATIONS_GRANTS
    assert "GRANT SELECT, UPDATE ON public.procrastinate_jobs" in OPERATIONS_GRANTS
    assert "procrastinate_finish_job_v1" in OPERATIONS_GRANTS
    assert "CREATE INDEX IF NOT EXISTS" in OPERATIONS_GRANTS
    assert "DELETE FROM" not in OPERATIONS_GRANTS and "INSERT INTO" not in OPERATIONS_GRANTS
