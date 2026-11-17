"""Task schema diagnostics use system catalogs only; no database or worker is started."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common.auth import CurrentUser, get_current_user
from app.core.errors import install_error_handlers
from app.db.session import get_session
from app.modules.qa import task_router
from app.modules.qa.task_models import QaTask, QaTaskStep

URL = "/api/qa/v1/tasks"


@pytest.fixture
async def task_api():
    columns = {
        (model.__tablename__, column.name)
        for model in (QaTask, QaTaskStep)
        for column in model.__table__.columns
    }
    session = SimpleNamespace(
        execute=AsyncMock(return_value=columns),
        scalar=AsyncMock(side_effect=RuntimeError("Missing task storage must never be queried")),
        scalars=AsyncMock(side_effect=RuntimeError("Missing task storage must never be queried")),
    )
    state = SimpleNamespace(
        session=session,
        columns=columns,
        user=CurrentUser(
            id="human", name="Human", ontology_id=1, ontology_role="editor", func={"qa-workbench": "view"}
        ),
    )
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(task_router.router, prefix="/api/qa/v1")

    async def db():
        yield session

    app.dependency_overrides[get_session] = db
    app.dependency_overrides[get_current_user] = lambda: state.user
    state.app = app
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        headers={"X-Ontology-Id": "1"},
    ) as client:
        state.client = client
        yield state


@pytest.mark.parametrize("missing", ["both_tables", "step_table", "context", "operation"])
async def test_missing_task_schema_returns_503_before_task_storage(task_api, missing):
    if missing == "both_tables":
        columns = set()
    elif missing == "step_table":
        columns = {column for column in task_api.columns if column[0] != "qa_task_step"}
    else:
        columns = {column for column in task_api.columns if column[1] != missing}
    task_api.session.execute.return_value = columns
    result = await task_api.client.get(URL)
    assert result.status_code == 503
    assert result.json()["code"] == "QA_TASK_SCHEMA_NOT_READY"
    assert "0068-0070" in result.json()["message"]
    task_api.session.scalar.assert_not_awaited()
    task_api.session.scalars.assert_not_awaited()
    statement = str(task_api.session.execute.await_args.args[0])
    assert "FROM pg_catalog.pg_class" in statement and "pg_catalog.pg_attribute" in statement


@pytest.mark.parametrize(
    "operation",
    [
        "create",
        "list",
        "detail",
        "input",
        "resume",
        "cancel",
        "message",
        "revise",
        "pause",
        "confirm-action",
        "action-status",
    ],
)
async def test_all_task_entries_share_schema_diagnostic(task_api, operation):
    task_api.session.execute.return_value = set()
    path = URL if operation in ("create", "list") else URL + "/QT-test"
    if operation in ("list", "detail"):
        response = await task_api.client.get(path)
    else:
        body = {"expectedVersion": 1}
        if operation == "create":
            body = {"goal": "检查完整性", "readMode": "current"}
        else:
            path += ":" + operation
            if operation == "input":
                body.update(questionId="question", relationId="L-test")
            elif operation == "message":
                body.update(clientMessageId="message", text="补充说明")
            elif operation == "revise":
                body.update(clientMessageId="revision", goal="修订目标")
            elif operation == "confirm-action":
                body.update(proposalId="proposal", digest="digest")
        response = await task_api.client.post(path, json=body, headers={"Idempotency-Key": "request"})
    assert response.status_code == 503 and response.json()["code"] == "QA_TASK_SCHEMA_NOT_READY"
    task_api.session.execute.assert_awaited_once()
    task_api.session.scalar.assert_not_awaited()
    task_api.session.scalars.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"ontology_role": "viewer"},
        {"is_service_account": True},
        {"api_scopes": ("meta:read",)},
        {"func": {}},
    ],
)
async def test_task_authorization_precedes_schema_diagnostic(task_api, changes):
    task_api.user = replace(task_api.user, **changes)
    result = await task_api.client.get(URL)
    assert result.status_code == 403
    task_api.session.execute.assert_not_awaited()
    task_api.session.scalar.assert_not_awaited()


async def test_complete_task_columns_allow_existing_list_behavior(task_api):
    task_api.session.scalar.side_effect = None
    task_api.session.scalar.return_value = 0
    task_api.session.scalars.side_effect = None
    task_api.session.scalars.return_value = []
    result = await task_api.client.get(URL)
    assert result.status_code == 200
    assert result.json() == {"items": [], "total": 0, "page": 1, "size": 10}


async def test_missing_schema_without_guard_reaches_original_storage_500(task_api):
    task_api.session.execute.return_value = set()
    task_api.app.dependency_overrides[task_router.task_schema_ready] = lambda: None
    result = await task_api.client.get(URL)
    assert result.status_code == 500
    task_api.session.scalar.assert_awaited_once()


async def test_catalog_connection_errors_are_not_misreported_as_missing_migration(task_api):
    error = RuntimeError("System catalog connection failed")
    task_api.session.execute.side_effect = error
    with pytest.raises(RuntimeError) as caught:
        await task_router.task_schema_ready(task_api.session, task_api.user)
    assert caught.value is error
