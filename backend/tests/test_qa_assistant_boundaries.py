"""Offline guard checks; intentionally not run as part of the local demo."""
from sqlglot import parse_one
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace as Namespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from app.modules.qa.sqlfix import strip_unasked_enum


def test_unrequested_status_is_removed():
    tree = parse_one("SELECT count(*) FROM incidents WHERE status = 'open'", read="postgres")
    strip_unasked_enum(tree, {"status": {"open": "open"}}, "本月事件数", set())
    assert not tree.args.get("where")
    tree = parse_one("SELECT count(*) FROM incidents WHERE status = 'open'", read="postgres")
    strip_unasked_enum(tree, {"status": {"open": "open"}}, "open 事件数", set())
    assert tree.args.get("where")


def test_action_target_exclusions_require_a_unique_positive_clause():
    from app.modules.qa.dynamic_ctx import requested_action

    proposal = {"type": "update", "name": "更新评分", "objKind": "Device", "objId": "1",
                "params": {"score": 40}}
    objects = [{"kind": "Device", "id": str(i), "label": f"device-{i}", "typeLabel": "合成设备"}
               for i in (1, 2)]
    question = ("请准备“更新评分”动作，只对编号为2的合成设备将score设为40；编号为1的设备保持不变。"
                "只生成确认卡，不执行。")
    requested, conflict = requested_action(question, proposal, objects)
    assert conflict is None and requested["objId"] == "2" and requested["params"] == {"score": 40}
    assert proposal["objId"] == "1"
    assert requested_action(question, proposal, [])[1], "excluded IDs cannot pass the fallback identity check"
    for invalid in (
        question.replace("编号为1的设备", "编号为2的设备"),
        question.replace("的设备保持不变", "的Name保持不变"),
        question.replace("的设备保持不变", "的设备不保持不变"),
        question.replace("只对编号为2", "对编号为2"),
        question.replace("；编号为1", "和编号为1"),
        question.replace("只生成确认卡", "再把它的score改为50"),
    ):
        assert requested_action(invalid, proposal, objects)[1]


def test_ai_action_target_evidence_is_literal_without_identity_sentence_patterns():
    from app.modules.qa.dynamic_ctx import action_target_source

    question = "请对ReliabilityDevice编号为2将score改为40，只生成建议。"
    target = {"by": "id", "value": "2", "quote": "ReliabilityDevice编号为2"}
    assert action_target_source(question, target)
    assert action_target_source("请对设备Name-X调整评分", {"by": "name", "value": "Name-X", "quote": "设备Name-X"})
    for patch in ({"value": 2}, {"value": True}, {"quote": "2"}, {"quote": "(2)"},
                  {"quote": "设备编号为3"}, {"by": "code"}, {"extra": 1}):
        assert not action_target_source(question, {**target, **patch})
    for source, quote in (("对设备编号12调整", "设备编号12"), ("对设备编号12调整", "设备编号1"),
                          ("对设备编号A2调整", "设备编号A2"), ("对设备编号2-A调整", "设备编号2")):
        value = "1" if quote.endswith("1") else "2"
        assert not action_target_source(source, {"by": "id", "value": value, "quote": quote})


@pytest.fixture
def ai_target_reader(monkeypatch):
    from app.modules.qa import dynamic_ctx, explore_api

    @asynccontextmanager
    async def nested():
        yield

    table = sa.table("visible_devices", sa.column("id", sa.Integer), sa.column("name", sa.String),
                     sa.column("ontology_id", sa.Integer))
    reader = Namespace(execute=AsyncMock(return_value=Namespace(all=lambda: [(2, "设备二", 2)])))

    @asynccontextmanager
    async def read(session):
        yield reader

    bound = Namespace(code="ReliabilityDevice", out=["id", "name"], cols={"id": table.c.id, "name": table.c.name},
                      id_col=table.c.id, title="name", id_value=int, read=read,
                      stmt=AsyncMock(return_value=sa.select(table.c.id.label("__id"), table.c.name).where(table.c.ontology_id == 8)))
    bind = AsyncMock(return_value=(None, bound))
    access = AsyncMock()
    monkeypatch.setattr(explore_api, "_bind", bind)
    monkeypatch.setattr(dynamic_ctx, "_identity_access", access)
    session = Namespace(info={"ontology_id": 8}, begin_nested=nested)
    user = Namespace(ontology_id=8, func={"object-search": "view"})
    catalog = [{"id": "adjust", "version": "v1", "targetKind": "ReliabilityDevice"}]
    proposal = {"type": "adjust", "typeVersion": "v1", "name": "调整", "objKind": "ReliabilityDevice",
                "params": {"score": 40, "enabled": False}, "reason": "本轮请求",
                "target": {"by": "id", "value": "2", "quote": "ReliabilityDevice编号为2"}}
    return Namespace(session=session, user=user, catalog=catalog, proposal=proposal, reader=reader,
                     bind=bind, access=access, bound=bound)


@pytest.mark.asyncio
async def test_ai_action_target_reads_only_exact_kind_with_scope_and_preserves_parameters(ai_target_reader):
    from app.modules.qa.dynamic_ctx import resolve_action_target

    f = ai_target_reader
    original = deepcopy(f.proposal)
    resolved, problem = await resolve_action_target(f.session, f.user, "请对ReliabilityDevice编号为2调整", f.proposal, f.catalog)
    assert problem is None and resolved["objId"] == "2" and resolved["objLabel"] == "设备二"
    assert resolved["params"] == {"score": 40, "enabled": False} and resolved["target"] == original["target"]
    assert f.proposal == original
    f.bind.assert_awaited_once_with(f.session, "ReliabilityDevice", allow_dm=True)
    f.access.assert_awaited_once_with(f.session, f.user, f.bound, filter_keys=["id"])
    stmt = f.reader.execute.await_args.args[0]
    sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "ontology_id = 8" in sql and "__id = 2" in sql and "LIMIT 2" in sql


@pytest.mark.asyncio
async def test_ai_action_target_name_requires_one_exact_visible_literal(ai_target_reader):
    from app.modules.qa.dynamic_ctx import resolve_action_target

    f = ai_target_reader
    f.proposal["target"] = {"by": "name", "value": "设备二", "quote": "名称为设备二"}
    f.reader.execute.return_value = Namespace(all=lambda: [(2, "设备二", "设备二")])
    resolved, problem = await resolve_action_target(f.session, f.user, "对名称为设备二调整", f.proposal, f.catalog)
    assert problem is None and resolved["objId"] == "2"
    f.access.assert_awaited_with(f.session, f.user, f.bound, filter_keys=["name"])
    for rows in ([], [(2, "设备二", "设备二"), (3, "设备二", "设备二")], [(2, "设备二", "设备二 ")]):
        f.reader.execute.return_value = Namespace(all=lambda: rows)
        result, problem = await resolve_action_target(f.session, f.user, "对名称为设备二调整", f.proposal, f.catalog)
        assert result is None and problem


@pytest.mark.asyncio
async def test_ai_action_target_rejects_wrong_context_version_identity_and_permission(ai_target_reader):
    from app.core.errors import AppError
    from app.modules.qa.dynamic_ctx import resolve_action_target

    f = ai_target_reader
    for patch in ({"typeVersion": "v2"}, {"objKind": "Other"}, {"objId": "2"}, {"objLabel": "model label"}):
        result, problem = await resolve_action_target(f.session, f.user, f.proposal["target"]["quote"],
                                                      {**f.proposal, **patch}, f.catalog)
        assert result is None and problem
    f.bind.assert_not_awaited()
    result, problem = await resolve_action_target(f.session, Namespace(ontology_id=9), f.proposal["target"]["quote"], f.proposal, f.catalog)
    assert result is None and problem
    f.bind.assert_not_awaited()
    f.access.side_effect = AppError("SECRET_MASKED", code="GOVERNANCE_MASK_REQUIRED", status_code=403)
    result, problem = await resolve_action_target(f.session, f.user, f.proposal["target"]["quote"], f.proposal, f.catalog)
    assert result is None and problem and "SECRET" not in problem
    f.reader.execute.assert_not_awaited()
    f.access.side_effect = None
    f.proposal["target"]["value"] = "02"
    f.proposal["target"]["quote"] = "设备编号为02"
    result, problem = await resolve_action_target(f.session, f.user, "对设备编号为02调整", f.proposal, f.catalog)
    assert result is None and problem


@pytest.mark.asyncio
@pytest.mark.parametrize("masked_key", ["id", "name"])
async def test_action_identity_guard_rejects_masked_primary_or_label_before_filtering(monkeypatch, masked_key):
    from app.core.errors import AppError
    from app.modules.governance import policy
    from app.modules.qa import dynamic_ctx, explore_api
    from app.modules.static.lineage import identity

    table = sa.table("device", sa.column("id", sa.Integer), sa.column("name", sa.String))
    bound = Namespace(code="Device", out=["id", "name"], cols={"id": table.c.id, "name": table.c.name},
                      id_col=table.c.id, title="name")
    monkeypatch.setattr(explore_api, "_governance_access", AsyncMock())
    enforce = AsyncMock(return_value={identity("property", "Device", key): {"mask": "partial" if key == masked_key else "none"}
                                      for key in bound.out})
    monkeypatch.setattr(policy, "enforce", enforce)
    with pytest.raises(AppError) as denied:
        await dynamic_ctx._identity_access(Namespace(info={}), Namespace(), bound, filter_keys=["id"])
    assert denied.value.code == "GOVERNANCE_MASK_REQUIRED"
    enforce.assert_awaited_once()
