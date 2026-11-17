"""Compare aggregate quality checks with existing semantics and large committed fixtures."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import literal, select, text

from app.common.auth import resolve_user
from app.core.errors import AppError
from app.modules.qa import quality_sql_checks, task_checks, task_service, task_tools
from tests.qa_task_check_support import RELATION, SOURCE_TABLE, TARGET_TABLE, bootstrap_task_checks


@pytest.fixture
async def data(engine):
    assert engine.url.database.startswith("rengu_test") and engine.url.host in ("127.0.0.1", "localhost")
    await bootstrap_task_checks(engine)

    @asynccontextmanager
    async def replace(source, target):
        backup = {}
        async with engine.begin() as conn:
            await conn.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
            for table, rows in ((SOURCE_TABLE, source), (TARGET_TABLE, target)):
                backup[table] = (
                    (
                        await conn.execute(
                            text(
                                f"SELECT object_key AS id,relation_key AS key FROM {table} "
                                "WHERE ontology_id=1"
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                await conn.execute(text(f"DELETE FROM {table} WHERE ontology_id=1"))
                if rows:
                    await conn.execute(
                        text(f"INSERT INTO {table}(ontology_id,object_key,relation_key) VALUES(1,:id,:key)"),
                        [{"id": pk, "key": key} for pk, key in rows],
                    )
        try:
            yield
        finally:
            async with engine.begin() as conn:
                await conn.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
                for table, rows in backup.items():
                    await conn.execute(text(f"DELETE FROM {table} WHERE ontology_id=1"))
                    if rows:
                        await conn.execute(
                            text(
                                f"INSERT INTO {table}(ontology_id,object_key,relation_key) VALUES(1,:id,:key)"
                            ),
                            [dict(row) for row in rows],
                        )

    return replace


def findings(result):
    return {
        (f["code"], f["message"]): (f["count"], f["severity"], set(f["sampleIds"]))
        for f in result["findings"]
    }


@pytest.mark.parametrize(
    "source,target",
    [
        ([], []),
        (
            [("same", "key"), ("other", "missing"), ("null", None), (None, "key"), ("same", "key")],
            [("t1", "key"), ("t2", "key"), ("t1", "another"), (None, None)],
        ),
        (
            [("A", " Key "), ("a", "key"), ("space", "\u3000\u00a0\t"), ("invisible", "\u200b"), ("", "key")],
            [("t1", " Key "), ("t2", "\t"), ("\u3000", "key"), ("t3", "Key")],
        ),
    ],
)
async def test_aggregate_matches_existing_null_blank_duplicate_and_identity_semantics(data, source, target):
    async with data(source, target), task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        contract = await task_checks.inspection_contract(session, user, RELATION)
        old = await task_checks.inspect_relation(session, user, contract, "relation", AsyncMock())
        budget = AsyncMock()
        result = await quality_sql_checks.inspect_relation(session, user, contract, budget)
        assert result["summary"] == old["summary"]
        assert findings(result) == findings(old)
        assert budget.await_count == 2 and result["executionMode"] == "database_aggregate"
        assert len(result["sourceRead"]["dataSources"]) == 2


async def test_large_relation_returns_complete_counts_and_only_twenty_examples(data):
    source = [(f"source-{n:05}", f"key-{n % 3000:05}") for n in range(6000)]
    target = [(f"target-{n:05}", f"key-{n:05}") for n in range(2500)]
    async with data(source, target), task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        contract = await task_checks.inspection_contract(session, user, RELATION)
        with pytest.raises(AppError) as old:
            await task_checks.inspect_relation(session, user, contract, "relation", AsyncMock())
        assert old.value.code == "QA_TASK_ROW_LIMIT"
        result = await task_tools.inspect_relation(
            session, user, {"relationId": RELATION}, AsyncMock(), aggregate=True
        )
        assert result["summary"]["checkedRows"] == 8500
        assert result["summary"]["orphans"] == 1000
        assert result["complete"] is True
        orphan = next(f for f in result["findings"] if f["code"] == "RELATION_ORPHAN")
        assert len(orphan["sampleIds"]) == 20
        assert "rows" not in result and "source" in result and "target" in result


async def test_changed_contract_is_rejected_before_aggregate_reads(data):
    async with data([("p", "key")], [("t", "key")]), task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        contract = await task_checks.inspection_contract(session, user, RELATION)
        contract["fingerprint"] = "obsolete"
        budget = AsyncMock()
        with pytest.raises(AppError) as error:
            await quality_sql_checks.inspect_relation(session, user, contract, budget)
        assert error.value.code == "QA_TASK_CONTRACT_CHANGED"
        budget.assert_not_awaited()


def test_sql_blank_characters_match_python_definition():
    expected = {chr(n) for n in range(0x3100) if chr(n).isspace()}
    assert set(quality_sql_checks.WHITESPACE) == expected


@pytest.mark.parametrize(
    "value,declared,valid", [(7, "integer", True), ("7", "integer", False), (7, "string", False)]
)
async def test_aggregate_rejects_implicit_type_conversion(engine, value, declared, valid):
    table = select(literal(value).label("pk"), literal(value).label("key")).subquery()
    bound = SimpleNamespace(props={"id": SimpleNamespace(data_type=declared)})
    spec = {"primaryKey": "id", "relationKey": "id"}
    async with engine.connect() as reader:
        if valid:
            assert (await quality_sql_checks.statistics(reader, table, bound, spec))["rows"] == 1
        else:
            with pytest.raises(AppError) as error:
                await quality_sql_checks.statistics(reader, table, bound, spec)
            assert error.value.code == "QA_TASK_KEY_TYPE_INVALID"
