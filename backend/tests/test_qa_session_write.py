"""W2 新建 / W4 重命名、改范围口径 / W5 删除会话 / W15 移出常用问题（工作台联调）。"""

import json

import pytest
from sqlalchemy import func, select, update

from app.core.errors import AppError
from app.modules.admin.models import SysUser, UserStatus
from app.modules.ontology.models import OntologyMember
from app.modules.qa.models import QaPermissionRequest, QaTurn
from tests import qa_page_test_support
from tests.function_access_support import grant_fixture_roles
from tests.qa_access_support import seed_qa_access, use_transaction_local_reader

qa_workspace = qa_page_test_support.qa_workspace
users = qa_page_test_support.users

B = "/api/qa/v1"


def test_expected_head_presence_survives_public_request_forwarding():
    from app.modules.agent.router import AskIn as PublicAskIn
    from app.modules.qa.schemas import AskIn

    for extra in ({}, {"expectedHead": None}, {"expectedHead": "S1-T001"}):
        public = PublicAskIn.model_validate({"ontologyId": 8, "question": "你好", **extra})
        forwarded = AskIn.model_validate(public.model_dump(exclude={"ontology_id"}, exclude_unset=True))
        assert ("expected_head" in forwarded.model_fields_set) == ("expectedHead" in extra)
        assert forwarded.expected_head == extra.get("expectedHead")


@pytest.mark.asyncio
@pytest.mark.parametrize("expected", [None, "S1-T000"])
async def test_stale_expected_head_stops_before_model(monkeypatch, expected):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.modules.qa import router, service
    from app.modules.qa.schemas import AskIn

    row = SimpleNamespace(owner_id=4, turns=[SimpleNamespace(code="S1-T001")])
    read = AsyncMock(return_value=row)
    generate = AsyncMock()
    monkeypatch.setattr(service, "read_session", read)
    monkeypatch.setattr(router.chain, "answer", generate)
    session = SimpleNamespace()
    with pytest.raises(AppError) as conflict:
        await router._ask_once(session, None, None, None, None, 4, "S1",
                               AskIn(question="继续", expected_head=expected))
    assert conflict.value.code == "QA_CONTEXT_CONFLICT" and conflict.value.status_code == 409
    read.assert_awaited_once_with(session, "S1", settled=True)
    generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_settled_read_locks_before_loading_fresh_history(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.modules.qa import service

    events, row = [], object()

    async def lock(session, key):
        events.append(key)

    async def scalars(statement):
        assert events == ["qa.session.ask.S1"]
        assert statement.get_execution_options()["populate_existing"] is True
        events.append("read")
        return SimpleNamespace(unique=lambda: SimpleNamespace(one_or_none=lambda: row))

    monkeypatch.setattr(service, "get_adapter", lambda session: SimpleNamespace(xact_lock=lock))
    session = SimpleNamespace(scalars=scalars)
    assert await service.read_session(session, "S1", settled=True) is row
    detail = AsyncMock(return_value=row)
    monkeypatch.setattr(service.r, "SessionRepo", lambda session: SimpleNamespace(detail=detail))
    events.clear()
    assert await service.read_session(session, "S1") is row and events == []
    detail.assert_awaited_once_with("S1")


@pytest.fixture
async def qa(users, client, monkeypatch):
    await seed_qa_access(users)
    use_transaction_local_reader(monkeypatch, users)
    await users.execute(update(SysUser).where(SysUser.code == "U010006").values(status=UserStatus.active))
    await grant_fixture_roles(users, {"U010001": "R-01", "U010006": "R-05"})
    # 用空间可写身份验证资源所有权，不能先被空间 viewer 的写入禁令短路。
    await users.execute(
        update(OntologyMember)
        .where(
            OntologyMember.ontology_id == 1,
            OntologyMember.user_id.in_(select(SysUser.id).where(SysUser.code == "U010006")),
        )
        .values(role="editor")
    )
    await users.flush()
    return client


async def test_create_session_then_listed_first(qa):
    r = await qa.post(f"{B}/sessions", json={"scope": "华东", "caliber": "不含税"})
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["title"] == "新对话" and s["turns"] == [] and s["caliber"] == "不含税"
    assert s["id"] == "S0104" and s["ownerId"] == "U010001"
    first = (await qa.get(f"{B}/sessions", params={"q": "新对话"})).json()["items"][0]
    assert first["id"] == s["id"] and first["title"] == "新对话"


def test_follow_up_uses_one_matching_query_and_never_result_rows():
    from types import SimpleNamespace

    from app.modules.qa import chain, query_context

    release = SimpleNamespace(id=7, ver="v7", ontology_id=2)
    sql = "SELECT id, name FROM vehicle WHERE status = 'ready' AND score >= 20"
    source = SimpleNamespace(
        kind="answer", status="done", is_seed=False, session_id=3, ontology_id=2,
        release_id=7, answered_ver="v7", question="列出ready且得分不低于20的车辆编号和名称",
        sql_text=sql, sem_plan={"conversation": query_context.session_context(2, 4, None, None), "execution": {
            "kind": "guarded-sql-v1", "sql": sql, "releaseId": 7, "releaseVer": "v7", "scope": None,
        }}, snapshot={"answer": {"table": {"items": [{"secret": "never-send-this-result"}]}}},
    )
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=2, scope=None, caliber=None, turns=[source])
    question = "把得分门槛改为不低于5，其他条件和展示列保持不变。"
    assert query_context.is_follow_up(question)
    assert not query_context.is_follow_up("列出另一种对象的编号，不限制时间和状态")
    assert not query_context.is_follow_up("列出车辆的上次巡检时间在2026年之前的记录")
    context = query_context.previous_query(conversation, release, 2, 4)
    assert context["question"] == source.question and context["sql"] == sql
    prompt = chain.build_prompt(question, {"previous_query": [json.dumps(context)]})
    assert prompt[-1]["content"] == question and "never-send-this-result" not in str(prompt)
    assert "明确取消的条件必须移除" in prompt[0]["content"]
    assert query_context.previous_query(conversation, release, 2, 5) is None
    assert query_context.previous_query(conversation, release, 1, 4) is None
    for attr, invalid in (("is_seed", True), ("status", "failed"), ("release_id", 8), ("session_id", 9)):
        original = getattr(source, attr)
        setattr(source, attr, invalid)
        assert query_context.previous_query(conversation, release, 2, 4) is None
        setattr(source, attr, original)
    source.sem_plan["execution"]["scope"] = "changed"
    assert query_context.previous_query(conversation, release, 2, 4) is None
    source.sem_plan["execution"]["scope"] = None
    conversation.caliber = "changed"
    source.sem_plan["conversation"] = query_context.session_context(2, 4, None, None)
    assert query_context.previous_query(conversation, release, 2, 4) is None
    conversation.caliber = None
    conversation.turns.append(SimpleNamespace(kind="system", sem_plan=None))
    assert query_context.previous_query(conversation, release, 2, 4) is None
    conversation.turns = [source, *[SimpleNamespace(kind="denied", sem_plan=None) for _ in range(8)]]
    assert query_context.previous_query(conversation, release, 2, 4) is None
    tree = chain.assert_single_select("SELECT id, name FROM vehicle WHERE status = 'standby' AND score >= 5")
    notes = chain.sqlfix.strip_unasked_enum(tree, {"status": {"ready": "ready", "standby": "standby"}},
                                          "Status改为standby", {"ready"})
    assert not notes and "'standby'" in tree.sql() and "'ready'" not in tree.sql()


async def test_create_session_rejects_bad_caliber(qa, session):
    from app.modules.qa import service as svc

    idx = await svc.variant_index(session)  # 静态有口径变体才校验标签；超长总是 422
    r = await qa.post(f"{B}/sessions", json={"caliber": "ex"})
    assert r.status_code == (422 if idx else 201)
    assert (await qa.post(f"{B}/sessions", json={"caliber": "长" * 33})).status_code == 422


async def test_rename_trims_and_blank_keeps(qa):
    r = await qa.patch(f"{B}/sessions/S0002", json={"title": "  客流 Top10  "})
    assert r.status_code == 200 and r.json()["title"] == "客流 Top10"
    assert r.json()["turns"] == []  # 只改标题不加系统轮次
    r = await qa.patch(f"{B}/sessions/S0002", json={"title": "   "})
    assert r.json()["title"] == "客流 Top10"


async def test_change_scope_caliber_appends_system_turn(qa):
    r = await qa.patch(f"{B}/sessions/S0001", json={"scope": "华东一区", "caliber": "含税"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["scope"] == "华东一区" and d["caliber"] == "含税"
    last = d["turns"][-1]
    assert last["kind"] == "system" and last["text"] == "从这里开始按 范围 = 华东一区、口径 = 含税 回答"
    n = len(d["turns"])
    # 值没变不再插入
    d2 = (await qa.patch(f"{B}/sessions/S0001", json={"scope": "华东一区"})).json()
    assert len(d2["turns"]) == n


async def test_caliber_free_text_by_static_variants(qa, session):
    from app.modules.qa import chain
    from app.modules.qa import service as svc

    idx = await svc.variant_index(session)
    p = f"{B}/sessions/S0001"
    r = await qa.patch(p, json={"caliber": "  含税 "})  # 旧标签总是收；strip
    assert r.status_code == 200 and r.json()["caliber"] == "含税"
    d = (await qa.patch(p, json={"caliber": ""})).json()  # 空 → 不限
    assert d.get("caliber") is None and d["turns"][-1]["text"].endswith("口径 = 不限 回答")
    assert (await qa.patch(p, json={"caliber": "x" * 33})).status_code == 422
    r = await qa.patch(p, json={"caliber": "随便口径"})
    assert r.status_code == (422 if idx else 200)  # 静态有变体才校验
    if idx:
        label = next(iter(idx))
        assert (await qa.patch(p, json={"caliber": label})).json()["caliber"] == label
        lines = svc.caliber_lines(label, idx)
        assert all(v["api"] in "\n".join(lines) for v in idx[label])
    fake = {"零售价": [{"code": "M1", "name": "销售额（零售价）", "api": "gmv_retail", "version": "v1"}]}
    assert svc.check_caliber("零售价", fake) == "零售价" and svc.check_caliber("含税", fake) == "含税"
    with pytest.raises(AppError):
        svc.check_caliber("随便口径", fake)
    assert "`gmv_retail`" in "\n".join(svc.caliber_lines("零售价", fake))
    assert "含税口径" in svc.caliber_lines("含税", {})[0] and svc.caliber_lines(None, idx) == []
    msgs = chain.build_prompt("销售额", {"session_caliber": ["- 用户选定口径「含税」"]})
    assert "会话口径" in msgs[0]["content"] and "用户选定口径「含税」" in msgs[0]["content"]
    s = (await qa.post(f"{B}/sessions", json={"caliber": ""})).json()
    assert s.get("caliber") is None


async def test_delete_session(qa):
    assert (await qa.delete(f"{B}/sessions/S0001")).status_code == 204
    assert (await qa.get(f"{B}/sessions/S0001")).status_code == 404
    assert (await qa.delete(f"{B}/sessions/S0001")).status_code == 404


async def test_other_user_cannot_touch(qa):
    h = {"X-Demo-As": "U010006"}
    assert (await qa.patch(f"{B}/sessions/S0001", json={"title": "x"}, headers=h)).status_code == 404
    assert (await qa.delete(f"{B}/sessions/S0001", headers=h)).status_code == 404
    assert (await qa.delete(f"{B}/favorites/F001", headers=h)).status_code == 404


async def test_delete_favorite(qa):
    before = (await qa.get(f"{B}/favorites")).json()["total"]
    assert (await qa.delete(f"{B}/favorites/F001")).status_code == 204
    after = (await qa.get(f"{B}/favorites")).json()
    assert after["total"] == before - 1 and after["items"][0]["id"] == "F002"


async def test_writes_readonly_in_history(qa):
    r = await qa.post(f"{B}/sessions?ver=v2026.10.2", json={})
    assert r.status_code == 403 and r.json()["code"] == "READONLY"


async def test_ask_sql_exec_error_is_422_not_500(qa, session):
    """LLM 生成的 SQL 过了网关但执行报错（列不存在）→ 422 QA_SQL_FAILED，不是 500。"""
    from app.main import app
    from app.modules.qa import chain
    from app.modules.qa.llm import FakeLLM, get_llm

    async def _conn():
        conn = await session.connection()
        await conn.begin_nested()  # 执行报错只回滚到这个保存点，不污染测试事务
        yield conn

    app.dependency_overrides[chain.get_qa_conn] = _conn
    app.dependency_overrides[get_llm] = lambda: FakeLLM("select count(*) from product p where p.no_such_col")
    try:
        r = await qa.post(f"{B}/sessions/S0001/turns", json={"question": "有多少商品？"})
    finally:
        app.dependency_overrides.pop(chain.get_qa_conn, None)
        app.dependency_overrides.pop(get_llm, None)
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "QA_SQL_FAILED"


async def _denied_turn(qa) -> str:
    turns = (await qa.get(f"{B}/sessions/S0001")).json()["turns"]
    return next(t["id"] for t in turns if t["kind"] == "denied")


async def test_permission_request_marks_turn_applied(qa, session):
    tid = await _denied_turn(qa)
    denied = await session.scalar(select(QaTurn).where(QaTurn.code == tid))
    denied.snapshot = {**denied.snapshot, "code": "OUT_OF_SCOPE"}
    await session.flush()
    body = {
        "scope": "大区 = 华南",
        "object": "复购客户销售额（不含税） v3",
        "reason": " Q4 复购对比 ",
        "duration": 90,
        "sourceTurnId": tid,
    }
    r = await qa.post(f"{B}/permission-requests", json=body)
    assert r.status_code == 201, r.text
    assert r.json() == {"id": "AP0001", "status": "待审批", "approver": None}
    turn = next(t for t in (await qa.get(f"{B}/sessions/S0001")).json()["turns"] if t["id"] == tid)
    assert turn["applied"] is True
    before = await session.scalar(select(func.count()).select_from(QaPermissionRequest))
    for query in ("ver=v2026.10.2", "previewAs=U010006"):
        r = await qa.post(f"{B}/permission-requests?{query}", json=body)
        assert r.status_code == 403 and r.json()["code"] == "READONLY"
    assert await session.scalar(select(func.count()).select_from(QaPermissionRequest)) == before
    stored = await session.scalar(select(QaPermissionRequest).where(QaPermissionRequest.code == "AP0001"))
    assert stored.approver is None and stored.reason == "Q4 复购对比"
    assert stored.source_turn_id == denied.id


async def test_permission_request_validation(qa):
    tid = await _denied_turn(qa)
    base = {"scope": "大区 = 华南", "object": "x", "reason": "r", "sourceTurnId": tid}
    assert (await qa.post(f"{B}/permission-requests", json={**base, "duration": 45})).status_code == 422
    assert (
        await qa.post(f"{B}/permission-requests", json={**base, "duration": 30, "reason": ""})
    ).status_code == 422
    r = await qa.post(
        f"{B}/permission-requests", json={**base, "duration": 30}, headers={"X-Demo-As": "U010006"}
    )
    assert r.status_code == 404


async def test_permission_request_rejects_unencodable_and_blank_text(qa, session):
    body = {"scope": "请求范围", "object": "请求对象", "reason": "业务原因", "duration": 30}
    before = await session.scalar(select(func.count()).select_from(QaPermissionRequest))
    for field in ("scope", "object", "reason", "sourceTurnId"):
        for value in ("bad\x00text", "bad\ud800text"):
            response = await qa.post(
                f"{B}/permission-requests",
                content=json.dumps({**body, field: value}),
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code == 422, (field, response.text)
            assert response.json()["code"] == "VALIDATION_FAILED"
    for field in ("scope", "object", "reason"):
        response = await qa.post(f"{B}/permission-requests", json={**body, field: "  "})
        assert response.status_code == 422
    assert await session.scalar(select(func.count()).select_from(QaPermissionRequest)) == before


async def test_caliber_index_uses_published_explicit_variants_and_historical_definition(users):
    from app.core import clock
    from app.modules.admin.models import SysUser
    from app.modules.qa import service as svc
    from app.modules.static.models import Metric, MetricStatus
    from app.modules.versioning.models import OntologyRelease

    def metric(code, name):
        return Metric(
            code=code,
            api_name=code,
            display_name=name,
            metric_group="测试",
            unit="元",
            version="v2",
            status=MetricStatus.published,
            owner="测试",
        )

    source = metric("M-variant-source", "来源指标")
    target = metric("M-variant-target", "真实目标指标")
    source.variants = [{"code": target.code, "label": "实际口径", "api": "STALE", "version": "v99"}]
    users.add_all([source, target])
    await users.flush()
    idx = await svc.variant_index(users)
    assert idx["实际口径"][0]["api"] == target.api_name
    assert idx["实际口径"][0]["version"] == "v2" and idx["实际口径"][0]["name"] == target.display_name
    with pytest.raises(AppError):
        svc.check_caliber("不存在口径", idx)
    target.status = MetricStatus.draft
    await users.flush()
    assert "实际口径" not in await svc.variant_index(users)
    publisher = await users.scalar(select(SysUser.id).limit(1))
    users.add(
        OntologyRelease(
            ver="v2099.12.1",
            published_by_id=publisher,
            published_at=clock.now(),
            snapshot={
                "metrics": {
                    source.code: {
                        "id": source.code,
                        "api": source.api_name,
                        "name": "旧定义（含税）",
                        "version": "v1",
                        "status": "已发布",
                    }
                }
            },
            snapshot_sha256="0" * 64,
        )
    )
    await users.flush()
    assert await svc.variant_index(users, "v2099.12.1") == {}
