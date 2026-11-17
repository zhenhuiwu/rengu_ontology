"""Bounded relation-check contracts, plus real committed PostgreSQL source reads."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import column, delete, event, select

from app.common import source_read
from app.common.auth import resolve_user
from app.core.errors import AppError
from app.modules.qa import task_checks as checks
from app.modules.static.models import LinkType, ObjectType
from tests.qa_task_check_support import RELATION, SOURCE, TARGET, bootstrap_task_checks


def contract():
    return {
        "schemaVersion": 1,
        "readMode": "current",
        "ontologyId": 1,
        "releaseId": 1,
        "releaseVersion": "v2026.11.1",
        "fingerprint": "fixed-contract",
        "relation": {"id": "L-Test", "cardinality": "N : 1", "nullable": False},
        **{
            role: {"objectType": name, "primaryKey": "id", "relationKey": "key", "fields": ["id", "key"]}
            for role, name in (("source", "Source"), ("target", "Target"))
        },
    }


@pytest.fixture
def scenario(monkeypatch):
    definition = contract()
    session = SimpleNamespace(info={"ontology_id": 1})
    data = {"Source": [{"id": "p1", "key": "e1"}], "Target": [{"id": "e1", "key": "e1"}]}
    metadata, scopes = {}, []
    monkeypatch.setattr(checks, "inspection_contract", AsyncMock(side_effect=lambda *_: deepcopy(definition)))

    async def read(current_session, user, spec, reserve, limit):
        await reserve()
        scopes.append(id(current_session.info["local_read_stack"]))
        code = spec["objectType"]
        source_read.record(
            session,
            [
                {
                    "objectType": code,
                    "table": code.lower(),
                    "sourceType": "PostgreSQL",
                    "readAt": "2026-11-10 12:00:00",
                    **metadata.get(code, {}),
                }
            ],
        )
        return deepcopy(data[code])

    monkeypatch.setattr(checks, "_read_object", read)
    return session, definition, data, metadata, scopes


async def test_relation_rereads_both_sides_in_one_scope_instead_of_using_old_checkpoint(scenario):
    session, definition, data, _, scopes = scenario
    budget = AsyncMock()
    first = await checks.inspect_relation(session, object(), definition, "source", budget)
    assert first["summary"]["status"] == "passed" and budget.await_count == 1
    data["Source"].append({"id": "new-orphan", "key": "missing"})
    result = await checks.inspect_relation(session, object(), definition, "relation", budget)
    assert budget.await_count == 3 and scopes[-1] == scopes[-2]
    assert result["summary"]["orphans"] == 1 and result["summary"]["sourceRows"] == 2
    assert next(item for item in result["findings"] if item["code"] == "RELATION_ORPHAN")["sampleIds"] == [
        "new-orphan"
    ]
    assert {source["objectType"] for source in result["sources"]} == {"Source", "Target"}


@pytest.mark.parametrize("nullable", [False, True])
async def test_blank_keys_are_not_matches_and_requiredness_comes_from_contract(scenario, nullable):
    session, definition, data, _, _ = scenario
    definition["relation"]["nullable"] = nullable
    data["Source"] = [{"id": "p1", "key": "  "}, {"id": None, "key": None}, {"id": "", "key": "e1"}]
    data["Target"] = [{"id": "t1", "key": "  "}, {"id": "t2", "key": "e1"}, {"id": "t2", "key": "e1"}]
    result = await checks.inspect_relation(session, object(), definition, "relation", AsyncMock())
    summary = result["summary"]
    assert summary["foreignKeyNulls"] == summary["foreignKeyBlanks"] == 1 and summary["orphans"] == 0
    assert summary["sourcePrimaryKeyNulls"] == summary["sourcePrimaryKeyBlanks"] == 1
    assert summary["targetPrimaryKeyDuplicateRows"] == summary["targetKeyDuplicateRows"] == 2
    blank = next(row for row in result["findings"] if row["code"] == "FOREIGN_KEY_BLANK")
    assert blank["severity"] == ("info" if nullable else "error")


async def test_samples_are_bounded_and_cdc_reconnecting_never_claims_realtime_freshness(scenario):
    session, definition, data, metadata, _ = scenario
    data["Source"] = [{"id": f"p-{i}", "key": "missing"} for i in range(30)]
    metadata["Source"] = {
        "mirrorCompleteness": "full",
        "deletionsAligned": True,
        "baselinePending": False,
        "bindingSignature": "a" * 64,
        "dataVersion": 12270,
        "cdc": {"phase": "reconnecting"},
        "password": "never-return",
    }
    result = await checks.inspect_relation(session, object(), definition, "relation", AsyncMock())
    assert result["summary"]["orphans"] == 30
    assert len(next(row for row in result["findings"] if row["code"] == "RELATION_ORPHAN")["sampleIds"]) == 20
    assert result["warnings"][0]["code"] == "REALTIME_FRESHNESS_UNKNOWN"
    assert result["sourceRead"]["dataSources"][0]["dataVersion"] == 12270
    assert "never-return" not in str(result) and "password" not in str(result)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [{"objectType": "Source", "table": "source"}],
        [{"objectType": "Source", "readAt": "2026-11-10 12:00:00"}],
    ],
)
def test_missing_real_read_evidence_is_not_a_success(bad):
    with pytest.raises(AppError) as error:
        checks._read_evidence(bad, {"Source"})
    assert error.value.code == "QA_TASK_SOURCE_EVIDENCE_UNAVAILABLE"


def test_composite_read_evidence_requires_observed_child_source():
    source = {
        "objectType": "Source",
        "readAt": "2026-11-10 12:00:00",
        "dataSources": [
            {"objectType": "Child", "table": "child", "readAt": "2026-11-10 12:00:00"},
        ],
    }
    checks._read_evidence([source], {"Source"})
    source["dataSources"][0].pop("readAt")
    with pytest.raises(AppError):
        checks._read_evidence([source], {"Source"})


def test_mirror_evidence_uses_observed_binding_and_data_version_without_inventing_a_table():
    source = {
        "objectType": "Source",
        "readAt": "2026-11-10 12:00:00",
        "bindingSignature": "a" * 64,
        "dataVersion": 12270,
        "mirrorCompleteness": "full",
        "deletionsAligned": True,
        "baselinePending": False,
    }
    checks._read_evidence([source], {"Source"})
    source.pop("readAt")
    with pytest.raises(AppError):
        checks._read_evidence([source], {"Source"})


@pytest.mark.parametrize(
    "changes", [{"mirrorCompleteness": "partial"}, {"deletionsAligned": False}, {"baselinePending": True}]
)
def test_partial_mirror_cannot_form_completeness_conclusion(changes):
    with pytest.raises(AppError) as error:
        checks._complete(
            [
                {
                    "mirrorCompleteness": "full",
                    "deletionsAligned": True,
                    "baselinePending": False,
                    "bindingSignature": "a" * 64,
                    "dataVersion": 12270,
                    **changes,
                }
            ]
        )
    assert error.value.code == "QA_TASK_SOURCE_INCOMPLETE"


@pytest.mark.parametrize("missing", ["baselinePending", "dataVersion", "bindingSignature"])
def test_complete_mirror_needs_explicit_baseline_and_version_evidence(missing):
    source = {
        "mirrorCompleteness": "full",
        "deletionsAligned": True,
        "baselinePending": False,
        "bindingSignature": "a" * 64,
        "dataVersion": 12270,
    }
    checks._complete([source])
    source.pop(missing)
    with pytest.raises(AppError) as error:
        checks._complete([source])
    assert error.value.code == "QA_TASK_SOURCE_INCOMPLETE"


@pytest.mark.parametrize(
    "changes",
    [
        {"baselinePending": None},
        {"baselinePending": 0},
        {"dataVersion": 0},
        {"dataVersion": True},
        {"bindingSignature": "  "},
    ],
)
def test_unknown_mirror_baseline_or_version_is_not_inferred(changes):
    with pytest.raises(AppError) as error:
        checks._complete(
            [
                {
                    "mirrorCompleteness": "full",
                    "deletionsAligned": True,
                    "baselinePending": False,
                    "bindingSignature": "a" * 64,
                    "dataVersion": 12270,
                    **changes,
                }
            ]
        )
    assert error.value.code == "QA_TASK_SOURCE_INCOMPLETE"


def test_local_sql_evidence_does_not_require_mirror_specific_fields():
    source = {"objectType": "Source", "table": "local_source", "readAt": "2026-11-10 12:00:00"}
    checks._complete([source])
    checks._read_evidence([source], {"Source"})


async def test_contract_change_stops_before_any_budget_or_read(scenario):
    session, definition, _, _, _ = scenario
    old = {**definition, "fingerprint": "old"}
    budget = AsyncMock()
    with pytest.raises(AppError) as error:
        await checks.inspect_relation(session, object(), old, "relation", budget)
    assert error.value.code == "QA_TASK_CONTRACT_CHANGED"
    budget.assert_not_awaited()


async def test_real_value_type_is_not_coerced_and_unrequested_columns_are_not_selected(monkeypatch):
    statements = []
    result = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                SimpleNamespace(scalar_one=lambda: 1),
                SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [{"id": "7", "key": "e1"}])),
            ]
        )
    )

    @asynccontextmanager
    async def read(session):
        async def execute(statement):
            statements.append(statement)
            return await result.execute(statement)

        yield SimpleNamespace(execute=execute)

    bound = SimpleNamespace(
        source=None,
        id_col=column("id"),
        cols={name: column(name) for name in ("id", "key")},
        props={"id": SimpleNamespace(data_type="integer"), "key": SimpleNamespace(data_type="string")},
        stmt=AsyncMock(return_value=select(column("id"), column("key"), column("unrequested"))),
        read=read,
    )
    monkeypatch.setattr(checks, "_bound", AsyncMock(return_value=bound))
    with pytest.raises(AppError) as error:
        await checks._read_object(object(), object(), contract()["source"], AsyncMock(), 200)
    assert error.value.code == "QA_TASK_KEY_TYPE_INVALID"
    assert all("unrequested" not in str(statement) for statement in statements)


async def test_relation_filter_permission_is_required_before_read_budget(monkeypatch):
    bound = SimpleNamespace(out=["id", "key"])
    monkeypatch.setattr(checks, "_bind", AsyncMock(return_value=(None, bound)))
    monkeypatch.setattr(checks, "_governance_access", AsyncMock())

    async def permission(session, user, resources, operation, **options):
        assert options["unmasked"] is True
        if operation == "filter":
            raise AppError("关联字段用途未授权", code="GOVERNANCE_DENIED", status_code=403)
        return {}

    monkeypatch.setattr(checks, "enforce", permission)
    budget = AsyncMock()
    with pytest.raises(AppError) as error:
        await checks._read_object(object(), object(), contract()["source"], budget, 200)
    assert error.value.code == "GOVERNANCE_DENIED"
    budget.assert_not_awaited()


@pytest.mark.parametrize(
    "extra", [{"asOf": None}, {"as_of": "2026-11-01T00:00:00Z"}, {"readMode": "history"}]
)
async def test_current_only_checks_reject_every_history_parameter(extra):
    with pytest.raises(AppError) as error:
        await checks.inspect_relation(object(), object(), {**contract(), **extra}, "source", AsyncMock())
    assert error.value.code == "QA_TASK_READ_MODE_INVALID"


@pytest.fixture(scope="session")
async def committed_checks(engine):
    return await bootstrap_task_checks(engine)


async def test_real_postgres_checks_use_governed_sources_and_keep_successful_evidence(
    committed_checks, session
):
    from app.db.session import get_qa_readonly_engine

    user = await resolve_user(session, "U010001")
    definition = await checks.inspection_contract(session, user, RELATION)
    reads = []

    def observed(connection, cursor, statement, parameters, context, executemany):
        if "qa_task_check_" in statement and "SELECT" in statement and "pg_" not in statement:
            reads.append(statement)

    async def reserve():
        reads.append("reserved")

    budget = AsyncMock(side_effect=reserve)
    engine = get_qa_readonly_engine().sync_engine
    event.listen(engine, "before_cursor_execute", observed)
    try:
        result = await checks.inspect_relation(session, user, definition, "relation", budget)
    finally:
        event.remove(engine, "before_cursor_execute", observed)
    assert budget.await_count == 2
    assert reads[0] == "reserved" and len([sql for sql in reads if sql != "reserved"]) == 4
    assert all("unused_note" not in sql for sql in reads)
    assert result["summary"]["sourceRows"] == 3 and result["summary"]["targetRows"] == 2
    assert result["summary"]["orphans"] == result["summary"]["foreignKeyNulls"] == 1
    assert {row["objectType"] for row in result["sources"]} == {SOURCE, TARGET}
    assert all(row["readAt"] and row["table"] for row in result["sources"])
    assert result["consistency"]["mode"] == "shared_local_snapshot"


async def test_real_postgres_limit_and_hidden_field_block_without_leaking_target(committed_checks, session):
    user = await resolve_user(session, "U010001")
    definition = await checks.inspection_contract(session, user, RELATION)
    budget = AsyncMock()
    with pytest.raises(AppError) as error:
        await checks.inspect_relation(session, user, definition, "source", budget, row_limit=2)
    assert error.value.code == "QA_TASK_ROW_LIMIT" and budget.await_count == 1
    obj = await session.scalar(select(ObjectType).where(ObjectType.code == TARGET))
    next(p for p in obj.properties if p.api_name == "relation_key").visibility = "hidden"
    await session.flush()
    with pytest.raises(AppError) as error:
        await checks.inspection_contract(session, user, RELATION)
    assert error.value.code == "QA_TASK_ACCESS_REVOKED"


async def test_real_postgres_relation_and_release_contract_cannot_be_invented(committed_checks, session):
    user = await resolve_user(session, "U010001")
    with pytest.raises(AppError) as error:
        await checks.inspection_contract(session, user, "missing-relation")
    assert error.value.code == "QA_TASK_RELATION_UNAVAILABLE"
    row = await session.scalar(select(LinkType).where(LinkType.code == RELATION))
    row.nullable = True
    await session.flush()
    with pytest.raises(AppError) as error:
        await checks.inspection_contract(session, user, RELATION)
    assert error.value.code == "QA_TASK_CONTRACT_CHANGED"


@pytest.mark.parametrize(
    "kind", ["canonical", "extra_predicate", "function", "wrong_endpoint", "via", "self", "many_to_many"]
)
async def test_formally_published_relation_must_match_supported_equality_semantics(
    committed_checks, session, kind
):
    from app.core import clock
    from app.modules.static import shapes
    from app.modules.static.models import Cardinality
    from app.modules.versioning.models import OntologyRelease, ReleaseKind
    from app.modules.versioning.service import next_ver

    row = await session.scalar(select(LinkType).where(LinkType.code == RELATION))
    if kind == "extra_predicate":
        row.join_sql += f" AND {SOURCE}.object_key <> 'excluded'"
    elif kind == "function":
        row.join_sql = f"lower({SOURCE}.relation_key) = {TARGET}.relation_key"
    elif kind == "wrong_endpoint":
        row.join_sql = f"{SOURCE}.relation_key = {TARGET}.object_key"
    elif kind == "via":
        row.via = "qa_task_intermediate"
    elif kind == "self":
        row.to_code = SOURCE
        row.join_sql = f"{SOURCE}.relation_key = {SOURCE}.relation_key"
    elif kind == "many_to_many":
        row.cardinality = Cardinality.many_to_many
    await session.flush()
    latest = await session.scalar(select(OntologyRelease).order_by(OntologyRelease.id.desc()).limit(1))
    snapshot = deepcopy(latest.snapshot)
    snapshot["links"][RELATION] = shapes.link(row, with_runtime=False)
    session.add(
        OntologyRelease(
            ver=next_ver(latest.ver, clock.now()),
            scope="formal",
            kind=ReleaseKind.publish,
            snapshot=snapshot,
            snapshot_sha256=checks._digest(snapshot),
            published_by_id=latest.published_by_id,
            published_at=clock.now(),
            change_order_ids=[],
        )
    )
    await session.flush()
    user = await resolve_user(session, "U010001")
    if kind == "canonical":
        assert (await checks.inspection_contract(session, user, RELATION))["relation"]["id"] == RELATION
    else:
        with pytest.raises(AppError) as error:
            await checks.inspection_contract(session, user, RELATION)
        assert error.value.code == "QA_TASK_RELATION_UNSUPPORTED"


async def test_real_postgres_partial_mirror_is_blocked_before_any_read_budget(committed_checks, session):
    from app.core import clock
    from app.modules.data.external_mirror import signature
    from app.modules.data.models import Datasource, ExternalMirrorState, ExternalReadBinding, GovernedBinding
    from app.modules.static import shapes
    from app.modules.static.sections import object_def
    from app.modules.versioning.models import OntologyRelease, ReleaseKind
    from app.modules.versioning.service import next_ver
    from tests.qa_task_check_support import SOURCE_TABLE

    obj = await session.scalar(select(ObjectType).where(ObjectType.code == SOURCE))
    await session.execute(delete(GovernedBinding).where(GovernedBinding.object_code == SOURCE))
    obj.source_table = f"public.{SOURCE_TABLE}"
    datasource = await session.scalar(select(Datasource).where(Datasource.code == obj.datasource_name))
    binding = ExternalReadBinding(
        object_code=SOURCE,
        datasource_code=datasource.code,
        schema_name="public",
        table_name=SOURCE_TABLE,
        read_columns=[p.source_column for p in obj.properties],
        declared_unique_key=None,
    )
    session.add(binding)
    await session.flush()
    session.add(
        ExternalMirrorState(
            object_code=SOURCE,
            binding_signature=signature(binding, datasource, obj),
            complete=False,
            status="succeeded",
            cursor_value={"deletionsAligned": False},
        )
    )
    objects = list(await session.scalars(select(ObjectType).where(ObjectType.code.in_([SOURCE, TARGET]))))
    relation = await session.scalar(select(LinkType).where(LinkType.code == RELATION))
    snapshot = {
        "objectTypes": {row.code: object_def(row) for row in objects},
        "properties": {row.code: {p.api_name: shapes.prop(p) for p in row.properties} for row in objects},
        "links": {RELATION: shapes.link(relation, with_runtime=False)},
    }
    latest = await session.scalar(select(OntologyRelease).order_by(OntologyRelease.id.desc()).limit(1))
    session.add(
        OntologyRelease(
            ver=next_ver(latest.ver, clock.now()),
            scope="formal",
            kind=ReleaseKind.publish,
            snapshot=snapshot,
            snapshot_sha256=checks._digest(snapshot),
            published_by_id=latest.published_by_id,
            published_at=clock.now(),
            change_order_ids=[],
        )
    )
    await session.flush()
    user = await resolve_user(session, "U010001")
    definition = await checks.inspection_contract(session, user, RELATION)
    budget = AsyncMock()
    with pytest.raises(AppError) as error:
        await checks.inspect_relation(session, user, definition, "source", budget)
    assert error.value.code == "QA_TASK_SOURCE_INCOMPLETE"
    budget.assert_not_awaited()
