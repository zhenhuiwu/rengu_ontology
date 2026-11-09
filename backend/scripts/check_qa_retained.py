"""Offline regression definitions for saved QA disclosure. Run only when explicitly authorized."""

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.common import sql_guard
from app.core.errors import Forbidden
from app.modules.qa import page_execution, retained


async def checks():
    stamp = datetime(2026, 11, 7, tzinfo=UTC)
    conversation = SimpleNamespace(owner_id=3, ontology_id=8)
    session = SimpleNamespace(info={"ontology_id": 8, "data_purpose": "p"},
                              get=AsyncMock(return_value=conversation))
    user = SimpleNamespace(id="U", ontology_id=8, func={})
    release = SimpleNamespace(id=2, ver="v2")
    execution = {"kind": "guarded-sql-v1", "sql": "SELECT secret FROM t",
                 "releaseId": 2, "releaseVer": "v2"}
    turn = SimpleNamespace(
        code="T", session_id=4, ontology_id=8, is_seed=False, kind="answer", status="done",
        sql_text=execution["sql"], sem_plan={"runtime": "current", "execution": execution,
                                         "conversation": {"ontologyId": 8, "ownerId": 3}},
        release_id=2, answered_ver="v2", created_at=stamp, asked_at=stamp,
        question="用户原话", snapshot={"answer": {"text": "PRIVATE"}},
    )
    definition = {"resources": [{"resource": "secret"}]}
    with (
        patch.object(retained, "load_definition", AsyncMock(return_value=definition)) as definition_mock,
        patch.object(retained, "policy_graph", AsyncMock(return_value={"metadataWatermark": stamp - timedelta(seconds=1)})),
        patch.object(retained, "ReleaseRepo") as releases,
        patch.object(retained, "ensure_governed_tables", AsyncMock()),
        patch.object(retained, "runtime_fingerprint", AsyncMock(return_value="current")),
        patch.object(retained, "governed_tables", return_value={"t": SimpleNamespace(object_type="O")}),
        patch("app.modules.qa.object_source.can_export_object", AsyncMock(return_value=True)),
        patch.object(retained, "normalize_read_identifiers"),
        patch.object(retained, "enforce", AsyncMock()) as enforce,
        patch.object(page_execution, "public_columns"),
        patch.object(retained, "check_sql", AsyncMock()) as check_sql,
    ):
        releases.return_value.latest = AsyncMock(return_value=release)
        await retained.authorize_turn(session, user, turn, operation="export")
        assert check_sql.await_args.kwargs["output_operation"] == "export"
        check_sql.side_effect = Forbidden("export revoked")
        try:
            await retained.authorize_turn(session, user, turn, operation="export")
        except Forbidden:
            pass
        else:
            raise AssertionError("Revoked export returned saved values")
        check_sql.side_effect = None
        turn.sem_plan["runtime"] = "old"
        hidden = await retained.project_turn(session, user, turn)
        assert hidden["kind"] == "denied" and hidden["question"] == "用户原话"
        assert "answer" not in hidden and "PRIVATE" not in str(hidden)
        turn.sem_plan["runtime"] = "current"
        turn.created_at = stamp - timedelta(seconds=1)
        assert (await retained.project_turn(session, user, turn))["kind"] == "denied"
        turn.created_at = stamp
        turn.sql_text = None
        assert (await retained.project_turn(session, user, turn))["kind"] == "denied"
        await retained.authorize_turn(session, user, turn, operation="lineage")
        turn.snapshot = {"answer": {"card": "action", "action": {"type": "A"}}}
        await retained.authorize_turn(session, user, turn)
        assert enforce.await_args.kwargs["unmasked"] is True
        definition_mock.return_value = {"resources": []}
        await retained.authorize_turn(session, user, turn)
        reads = releases.return_value.latest.await_count
        await retained.authorize_turn(session, user, turn)
        assert releases.return_value.latest.await_count == reads
        session.info["data_purpose"] = "another-purpose"
        await retained.authorize_turn(session, user, turn)
        assert releases.return_value.latest.await_count == reads + 1
        assert session.info["qa_retained_state"][0] == (8, "U", "another-purpose")
        other_user = SimpleNamespace(id="OTHER", ontology_id=8, func={})
        await retained.authorize_turn(session, other_user, turn)
        assert releases.return_value.latest.await_count == reads + 2
        assert session.info["qa_retained_state"][0] == (8, "OTHER", "another-purpose")
        releases.return_value.latest.return_value = None
        turn.release_id, turn.answered_ver = None, None
        session = SimpleNamespace(info={"ontology_id": 8, "data_purpose": "p"},
                                  get=AsyncMock(return_value=conversation))
        await retained.authorize_turn(session, user, turn)
        assert releases.return_value.latest.await_count == reads + 3

    with (
        patch("app.modules.governance.policy.load_definition", AsyncMock(return_value=definition)) as policy,
        patch("app.modules.governance.policy.policy_roles", AsyncMock(return_value={"role"})) as roles,
        patch("app.modules.governance.policy.policy_graph", AsyncMock(return_value={"metadataWatermark": stamp})),
        patch.object(page_execution, "governed_tables", return_value={"t": object()}),
        patch.object(page_execution, "row_filters_for", AsyncMock(return_value={})),
    ):
        original = await page_execution.fingerprint(session, user)
        session.info["data_purpose"] = "other"
        assert await page_execution.fingerprint(session, user) != original
        session.info["data_purpose"] = "p"
        roles.return_value = {"other-role"}
        assert await page_execution.fingerprint(session, user) != original
        roles.return_value = {"role"}
        policy.return_value = {**definition, "grants": []}
        assert await page_execution.fingerprint(session, user) != original

    with (
        patch("app.modules.governance.policy.load_definition", AsyncMock(return_value={"resources": []})),
        patch("app.modules.governance.policy.policy_graph", AsyncMock(return_value={"metadataWatermark": None})),
        patch.object(page_execution, "governed_tables", return_value={}),
        patch.object(page_execution, "row_filters_for", AsyncMock(side_effect=sql_guard.SqlRejected("unbound"))) as row_filters,
    ):
        unbound = await page_execution.fingerprint(session, user)
        assert len(unbound) == 64
        row_filters.assert_not_awaited()

    connection = SimpleNamespace(execute=AsyncMock())
    with (
        patch.object(sql_guard, "ensure_governed_tables", AsyncMock()),
        patch.object(sql_guard, "load_governed_tables", AsyncMock()),
        patch.object(sql_guard, "governed_tables", return_value={}),
        patch.object(sql_guard, "unrestricted_tables", return_value=frozenset()),
        patch("app.modules.data.object_composition.scope_compositions", AsyncMock()),
    ):
        try:
            await sql_guard.run_guarded(connection, "SELECT secret FROM t", user, session=session)
        except sql_guard.SqlRejected:
            pass
        else:
            raise AssertionError("Business SQL executed without a governed binding")
        connection.execute.assert_not_awaited()

    source = (Path(__file__).resolve().parents[1] / "app/modules/qa/service.py").read_text(encoding="utf-8")
    detail = next(node for node in ast.parse(source).body if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_detail")
    failure = next(node for node in ast.walk(detail) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Name) and node.func.id == "FailCaseOut")
    actual = next(keyword.value for keyword in failure.keywords if keyword.arg == "actual")
    assert isinstance(actual, ast.Constant) and actual.value == "历史实际结果缺少可核验的授权与来源证明，已隐藏"


if __name__ == "__main__":
    asyncio.run(checks())
