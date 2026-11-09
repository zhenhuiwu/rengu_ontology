"""W6 最小 NL2SQL 链路：FakeLLM（不调真实接口）+ sql_guard + 落 qa_turn。"""

import json
import pytest
from sqlalchemy import select, text

from app.main import app
from app.modules.qa import chain
from app.modules.qa.llm import FakeLLM, get_llm
from app.modules.qa.models import QaQueryLog, QaTurn
from app.seeds.loader import run_seeds
from tests.qa_access_support import seed_qa_access

URL = "/api/qa/v1/sessions/S0001/turns"

PROMOTE = "UPDATE ontology_member SET role='editor' WHERE ontology_id=1 AND role='viewer'"


@pytest.fixture
async def qa(users, client, session):
    await seed_qa_access(users)
    # ontology_member 默认 viewer 时写接口 403（只读空间）：本文件内提成 editor，测试事务结束回滚
    await users.execute(text(PROMOTE))
    await users.flush()

    async def _conn():
        yield await session.connection()  # 测试事务里的连接，能看到未提交的 seed

    app.dependency_overrides[chain.get_qa_conn] = _conn
    yield client
    app.dependency_overrides.pop(chain.get_qa_conn, None)
    app.dependency_overrides.pop(get_llm, None)


def use_llm(reply: str) -> FakeLLM:
    fake = FakeLLM(reply)
    app.dependency_overrides[get_llm] = lambda: fake
    return fake


async def test_expected_head_null_conflict_and_legacy_requests(qa):
    fake = use_llm('{"chat":{"text":"你好"}}')
    created = await qa.post("/api/qa/v1/sessions", json={})
    assert created.status_code == 201, created.text
    endpoint = f"/api/qa/v1/sessions/{created.json()['id']}/turns"
    first = await qa.post(endpoint, json={"question": "你好", "expectedHead": None})
    assert first.status_code == 202, first.text
    assert len(fake.prompts) == 1
    stale = await qa.post(endpoint, json={"question": "继续", "expectedHead": None})
    assert stale.status_code == 409 and stale.json()["code"] == "QA_CONTEXT_CONFLICT"
    assert len(fake.prompts) == 1
    current = await qa.post(endpoint, json={"question": "谢谢", "expectedHead": first.json()["turnId"]})
    assert current.status_code == 202, current.text
    legacy = await qa.post(endpoint, json={"question": "再见"})
    assert legacy.status_code == 202, legacy.text
    detail = await qa.get(endpoint.removesuffix("/turns"), params={"settled": True})
    assert detail.status_code == 200 and detail.json()["turns"][-1]["id"] == legacy.json()["turnId"]


async def test_happy_path_rows_and_persist(qa, session):
    fake = use_llm("```sql\nselect count(*) as \"门店数\" from store s where s.big_region = '华东';\n```")
    r = await qa.post(URL, json={"question": "华东大区有多少家门店？"})
    assert r.status_code == 202, r.text
    body = r.json()
    turn = body["turn"]
    assert turn["kind"] == "answer" and turn["question"] == "华东大区有多少家门店？"
    table = turn["answer"]["table"]
    assert table["columns"] == [{"key": "c0", "title": "门店数", "align": "right"}]
    assert table["items"] == [{"c0": 95}] and table["total"] == 1
    assert "sql" not in turn["answer"]
    assert turn["answer"]["dataAsOf"] is None
    # prompt 带上了 schema 上下文
    prompt = fake.prompts[0][0]["content"]
    assert "store" in prompt and "big_region" in prompt
    t = await session.scalar(select(QaTurn).where(QaTurn.code == body["turnId"]))
    assert t is not None and "big_region" in t.sql_text and t.seq == 6
    log = await session.scalar(select(QaQueryLog).where(QaQueryLog.turn_id == t.id))
    assert log.row_count == 1 and log.kind == "answer"
    # 详情能看到新轮次
    d = (await qa.get("/api/qa/v1/sessions/S0001")).json()
    assert d["turns"][-1]["id"] == body["turnId"]


async def test_multi_rows_and_empty(qa):
    use_llm("select store_no, name from store order by store_no")
    t = (await qa.post(URL, json={"question": "列出门店"})).json()["turn"]
    tb = t["answer"]["table"]
    # 明细列表带对象名称 → 补业务编号列（sqlfix.ensure_code）
    assert [c["title"] for c in tb["columns"]] == ["code", "store_no", "name"]
    assert tb["total"] > 10 and tb["paged"] is True
    use_llm("select name from store where 1 = 0")
    t = (await qa.post(URL, json={"question": "空结果"})).json()["turn"]
    assert t["kind"] == "empty" and t["tag"] == "无数据"


@pytest.mark.parametrize(
    "sql",
    ["drop table store", "delete from store", "update store set name = 'x'", "select 1; drop table store"],
)
async def test_guard_rejects_write_ddl(qa, session, sql):
    use_llm(sql)
    r = await qa.post(URL, json={"question": "删掉门店"})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "SQL_REJECTED"


async def test_guard_rejects_non_whitelisted_table(qa):
    use_llm("select * from sys_user")
    r = await qa.post(URL, json={"question": "用户表"})
    assert r.status_code == 403 and r.json()["code"] == "SQL_REJECTED"


async def test_no_key_503(qa, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    r = await qa.post(URL, json={"question": "华东大区有多少家门店？"})
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "QA_LLM_UNAVAILABLE"
    # 模型走平台模型设置（admin model:qa，没有库里配置时退回环境变量）：提示不点名具体环境变量
    assert "密钥" in r.json()["message"] and "sk-" not in r.json()["message"]


async def test_other_owner_session_404(qa):
    use_llm("select 1")
    r = await qa.post("/api/qa/v1/sessions/S9999/turns", json={"question": "x"})
    assert r.status_code == 404


def test_get_llm_reads_env(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.delenv("QA_LLM_MODEL", raising=False)
    llm = get_llm()
    assert llm.model == "qwen-flash" and "sk-test" not in repr(llm)
    monkeypatch.setenv("QA_LLM_MODEL", "qwen-plus")
    assert get_llm().model == "qwen-plus"


def test_extract_sql():
    assert chain.extract_sql("好的\n```sql\nselect 1;\n```") == "select 1"
    assert chain.extract_sql("select 2;") == "select 2"
    assert chain.extract_sql("```\nselect 3\n```") == "select 3"
    # 多语句不截断，原样交给 sql_guard 拒绝
    assert chain.extract_sql("select 1; drop table store") == "select 1; drop table store"


def test_wrap_limit_uses_sqlglot_ast():
    from app.common.sql_guard import assert_single_select

    tree = assert_single_select("with a as (select 1 as x) select x from a")
    assert (
        chain.wrap_limit(tree, 201)
        == "SELECT * FROM (WITH a AS (SELECT 1 AS x) SELECT x FROM a) AS _qa LIMIT 201"
    )


async def test_prompt_vanna_sections(qa):
    fake = use_llm("select 1")
    await qa.post(URL, json={"question": "华东大区有多少家门店？"})
    system, user = fake.prompts[0]
    assert user == {"role": "user", "content": "华东大区有多少家门店？"}
    c = system["content"]
    for sec in ("===Tables", "===Additional Context", "===Response Guidelines", "CREATE TABLE store"):
        assert sec in c
    assert "COMMENT ON COLUMN store.big_region" in c


def test_dashscope_llm_uses_openai_sdk():
    from openai import AsyncOpenAI

    from app.modules.qa.llm import DEFAULT_BASE_URL, DashScopeLLM

    llm = DashScopeLLM("sk-test", "qwen-flash", DEFAULT_BASE_URL, 5)
    assert isinstance(llm._client, AsyncOpenAI)
    assert str(llm._client.base_url).rstrip("/") == DEFAULT_BASE_URL


class SeqLLM(FakeLLM):
    def __init__(self, *replies: str) -> None:
        super().__init__(replies[-1])
        self.replies = list(replies)

    async def generate_sql(self, prompt):
        self.prompts.append(prompt)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def query_reply(sql, source=None, **changes):
    return json.dumps({"query": {"sql": sql, "context": {
        "mode": "continue" if source else "new", "sourceTurnId": source, "replace": [], "remove": [],
        "values": [], "shapeChanged": False, "orderChanged": False, "order": [], "group": [],
        "limit": None, "limitChanged": False, "time": None, **changes}}}, ensure_ascii=False)


async def test_first_query_uses_the_same_ai_sql_and_context_without_a_keyword_cleanup_round(qa, session):
    question = "统计营业中的门店数量，不限制时间，因为已闭店门店暂不需要处理。"
    fake = use_llm(query_reply("SELECT COUNT(*) FROM store WHERE status IN ('open','closed')",
        replace=["store.status"], values=[{"field": "store.status", "op": "eq", "value": "open"}]))
    created = await qa.post("/api/qa/v1/sessions", json={})
    endpoint = f"/api/qa/v1/sessions/{created.json()['id']}/turns"
    response = await qa.post(endpoint, json={"question": question, "expectedHead": None})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 1 and fake.prompts[0][-1]["content"] == question
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == response.json()["turnId"]))
    assert turn.question == question and "'open'" in turn.sql_text and "'closed'" not in turn.sql_text
    assert turn.sem_plan["context"]["planner"] == "ai-query-v1"


async def test_raw_sql_with_a_verified_source_gets_one_format_repair_inside_the_existing_budget(qa, session):
    created = await qa.post("/api/qa/v1/sessions", json={})
    endpoint = f"/api/qa/v1/sessions/{created.json()['id']}/turns"
    use_llm("SELECT COUNT(*) FROM store")
    first = await qa.post(endpoint, json={"question": "统计门店数量，不限制时间", "expectedHead": None})
    source = first.json()["turnId"]
    fake = SeqLLM("SELECT COUNT(*) FROM store WHERE status='open'",
        query_reply("SELECT COUNT(*) FROM store WHERE status='open'", source,
            replace=["store.status"], values=[{"field": "store.status", "op": "eq", "value": "open"}]))
    app.dependency_overrides[get_llm] = lambda: fake
    response = await qa.post(endpoint, json={"question": "营业中这一类先保留", "expectedHead": source})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 2
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == response.json()["turnId"]))
    assert turn.sem_plan["context"]["planner"] == "ai-query-v1"
    assert turn.sem_plan["context"]["source"]["turnId"] == source


async def test_a_model_context_error_is_repaired_once_then_becomes_a_business_clarification(qa):
    fake = use_llm(query_reply("SELECT COUNT(*) FROM store", replace=["unknown.field"],
        values=[{"field": "unknown.field", "op": "eq", "value": "x"}]))
    created = await qa.post("/api/qa/v1/sessions", json={})
    response = await qa.post(f"/api/qa/v1/sessions/{created.json()['id']}/turns", json={"question": "查询门店数量", "expectedHead": None})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 2
    text = response.json()["turn"]["answer"]["text"]
    assert "保留或替换" in text and all(word not in text for word in ("JSON", "fieldId", "sourceTurnId"))


async def test_action_revision_is_only_parsed_after_the_model_and_missing_source_is_safe(qa):
    fake = use_llm('{"actionRevision":{"sourceTurnId":"missing","sourceCardHash":"missing","changes":{"target_name":"new"}}}')
    response = await qa.post(URL, json={"question": "把名称改成new"})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 1 and response.json()["turn"]["answer"]["clarify"]["context"] == "action"


async def test_new_ai_action_missing_parameter_keeps_its_target_for_a_parameter_only_revision(qa, session, monkeypatch):
    from copy import deepcopy
    from unittest.mock import AsyncMock
    from app.modules.qa import action_context, dynamic_ctx, intent as act

    catalog = [{"id": "set_reliability_name", "name": "设置设备名称", "version": "v3",
                "targetKind": "ReliabilityDevice", "policy": {"mode": "confirm", "aiAllowed": True},
                "params": [{"api": "target_name", "name": "名称", "type": "字符串", "required": True}]}]
    resolved_inputs = []

    async def resolve(_session, _user, question, proposal, current_catalog):
        assert current_catalog == catalog and dynamic_ctx.action_target_source(question, proposal["target"])
        resolved_inputs.append(deepcopy(proposal))
        return {**deepcopy(proposal), "objId": "2", "objLabel": "fixture-device-2"}, None

    async def dry_run(_session, _user, proposal):
        assert proposal["objKind"] == "ReliabilityDevice" and proposal["objId"] == "2"
        return {"typeVersion": "v3", "passed": proposal["params"] == {"target_name": "corrected"},
                "failed": [] if proposal["params"] else [{"name": "target_name", "msg": "缺少必填参数"}]}

    def no_legacy(*_args, **_kwargs):
        raise AssertionError("new actions must not use text target parsing or decision ranking")

    monkeypatch.setattr(act, "action_catalog", AsyncMock(return_value=catalog))
    monkeypatch.setattr(act, "dry_run", dry_run)
    monkeypatch.setattr(act, "_declared", AsyncMock(return_value=[]))
    monkeypatch.setattr(dynamic_ctx, "resolve_action_target", resolve)
    monkeypatch.setattr(dynamic_ctx, "requested_action", no_legacy)
    monkeypatch.setattr(dynamic_ctx, "decision_target", no_legacy)
    monkeypatch.setattr(dynamic_ctx, "evaluate", no_legacy)
    monkeypatch.setattr(action_context, "current_target", AsyncMock(return_value=True))
    created = await qa.post("/api/qa/v1/sessions", json={})
    endpoint = f"/api/qa/v1/sessions/{created.json()['id']}/turns"
    use_llm(json.dumps({"action": {"type": "set_reliability_name",
        "target": {"by": "id", "value": "2", "quote": "ReliabilityDevice编号为2的设备"},
        "params": {}, "reason": "只给建议"}}, ensure_ascii=False))
    first = await qa.post(endpoint, json={"question": "对ReliabilityDevice编号为2的设备生成改名建议，参数稍后补，只建议不执行。", "expectedHead": None})
    assert first.status_code == 202, first.text
    card = first.json()["turn"]["answer"]["action"]
    assert card["params"] == {} and card["stage"]["objId"] == "2"
    assert card["canStage"] is False and card["intentTrace"]["planner"] == "ai-action-v1"
    source = await session.scalar(select(QaTurn).where(QaTurn.code == first.json()["turnId"]))
    use_llm(json.dumps({"actionRevision": {"sourceTurnId": source.code,
        "sourceCardHash": action_context.card_hash(source.snapshot["answer"]["action"]),
        "changes": {"target_name": "corrected"}}}))
    second = await qa.post(endpoint, json={"question": "补上target_name为corrected，设备保持原来那台，只更新建议。", "expectedHead": source.code})
    assert second.status_code == 202, second.text
    revised = second.json()["turn"]["answer"]["action"]
    assert revised["stage"]["objId"] == "2" and revised["params"] == {"target_name": "corrected"}
    assert revised["dryRun"]["passed"] is True and revised["context"]["sourceTurnId"] == source.code
    assert len(resolved_inputs) == 1


async def test_negated_rule_request_reaches_the_model_without_a_run_card(qa):
    question = "不要执行规则R-EXAMPLE，只解释为什么不能执行。"
    fake = use_llm('{"chat":{"text":"当前只讨论规则，不生成运行确认卡。"}}')
    response = await qa.post(URL, json={"question": question})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 1 and response.json()["turn"]["answer"]["card"] == "text"


async def test_causal_conversation_keeps_the_original_prompt_without_query_regeneration(qa):
    question = "谢谢，因为我很开心。"
    fake = use_llm('{"chat":{"text":"不客气"}}')
    response = await qa.post(URL, json={"question": question})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 1 and fake.prompts[0][-1]["content"] == question


async def test_topic_reset_requires_an_explicit_ai_decision_and_removes_the_old_query_source(qa, session):
    from app.modules.qa import conversation_context, query_context, repo
    from app.modules.versioning.repo import ReleaseRepo

    created = await qa.post("/api/qa/v1/sessions", json={})
    sid = created.json()["id"]
    endpoint = f"/api/qa/v1/sessions/{sid}/turns"
    use_llm("SELECT store_no, name FROM store")
    first = await qa.post(endpoint, json={"question": "列出门店的store_no和name，不限制时间", "expectedHead": None})
    assert first.status_code == 202, first.text
    source = first.json()["turnId"]
    question = "换个话题，先不查任何业务数据：请解释关系型数据库是什么，并说明信息来源。"
    fake = SeqLLM('{"chat":{"text":"好，换话题。以下来自通用数据库知识。"}}',
        '{"chat":{"text":"关系型数据库用表、键和约束组织数据，来源是通用数据库知识。","resetContext":true}}')
    app.dependency_overrides[get_llm] = lambda: fake
    response = await qa.post(endpoint, json={"question": question, "expectedHead": source})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 2 and fake.prompts[0][-1]["content"] == question
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == response.json()["turnId"]))
    assert turn.sql_text is None and turn.sem_plan["contextReset"] is True
    assert turn.sem_plan["context"]["planner"] == "ai-chat-v1" and turn.sem_plan["context"]["decision"] == "reset"
    conversation = await repo.SessionRepo(session).detail(sid)
    release = await ReleaseRepo(session).latest()
    boundary = (conversation, release, conversation.ontology_id, conversation.owner_id)
    assert query_context.previous_query(*boundary, runtime=turn.sem_plan["runtime"]) is None
    assert all(item["reply"]["kind"] != "query" for item in conversation_context.history(*boundary, runtime=turn.sem_plan["runtime"]))
    fake = use_llm('{"clarify":{"term":"统计对象","question":"你想统计什么对象？","options":[],"context":{"scope":"query","sourceTurnId":null,"sourceCardHash":null}}}')
    follow_up = await qa.post(endpoint, json={"question": "那有多少个？", "expectedHead": response.json()["turnId"]})
    assert follow_up.status_code == 202, follow_up.text
    assert follow_up.json()["turn"]["answer"]["card"] == "clarify"
    assert all(source not in prompt[0]["content"] for prompt in fake.prompts)


@pytest.mark.parametrize("reset", [False, True])
async def test_definition_context_is_repaired_and_persisted_without_rewriting_the_question(qa, session, monkeypatch, reset):
    from unittest.mock import AsyncMock
    from app.modules.qa import definition_answers, query_context, repo
    from app.modules.versioning.repo import ReleaseRepo

    created = await qa.post("/api/qa/v1/sessions", json={})
    sid = created.json()["id"]
    endpoint = f"/api/qa/v1/sessions/{sid}/turns"
    use_llm("SELECT store_no, name FROM store")
    first = await qa.post(endpoint, json={"question": "列出门店的store_no和name，不限制时间", "expectedHead": None})
    assert first.status_code == 202, first.text
    source = first.json()["turnId"]
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"objects:Store": "门店定义；属性：门店编号、名称。"}))
    question = "换个话题，解释门店定义和属性。" if reset else "请解释刚才门店查询涉及的对象定义和属性。"
    fake = SeqLLM('{"definition":{"ids":["objects:Store"]}}',
        json.dumps({"definition": {"ids": ["objects:Store"], "resetContext": reset}}))
    app.dependency_overrides[get_llm] = lambda: fake
    response = await qa.post(endpoint, json={"question": question, "expectedHead": source})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 2 and fake.prompts[0][-1]["content"] == question
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == response.json()["turnId"]))
    assert turn.question == question and turn.sql_text is None
    assert turn.sem_plan["contextReset"] is reset
    assert turn.sem_plan["context"] == {"kind": "ai-definition-context-v1", "planner": "ai-definition-v1",
        "source": None, "decision": "reset" if reset else "keep", "contextReset": reset}
    assert "门店定义；属性" in turn.snapshot["answer"]["text"] and "内部修复" not in str(turn.snapshot)
    conversation = await repo.SessionRepo(session).detail(sid)
    release = await ReleaseRepo(session).latest()
    previous = query_context.previous_query(conversation, release, conversation.ontology_id,
        conversation.owner_id, runtime=turn.sem_plan["runtime"])
    assert (previous is None) is reset
    if not reset:
        assert previous["source"]["turnId"] == source


async def test_exec_error_fed_back_once(qa, session):
    fake = SeqLLM(
        "select count(*) from product where is_test = false", 'select count(*) as "商品数" from product'
    )
    app.dependency_overrides[get_llm] = lambda: fake
    r = await qa.post(URL, json={"question": "How many products are there in total?"})
    assert r.status_code == 202, r.text
    assert r.json()["turn"]["answer"]["table"]["items"] == [{"c0": 12}]
    assert len(fake.prompts) == 2 and "is_test" in fake.prompts[1][-1]["content"]
    t = await session.scalar(select(QaTurn).where(QaTurn.code == r.json()["turnId"]))
    assert "is_test" not in t.sql_text


@pytest.fixture
def metadata_scope():
    from types import SimpleNamespace

    from app.common.sql_guard import _store_bound

    session = SimpleNamespace(info={"ontology_id": 1})
    _store_bound(session, 1, {"store", "order", "product"})
    return session


def test_ddl_hides_system_cols_and_filters_per_table(metadata_scope):
    ddl = "\n\n".join(chain._schema_lines(1, metadata_scope))
    assert "is_seed" not in ddl and "lock_version" not in ddl
    product = next(x for x in chain._schema_lines(1, metadata_scope) if x.startswith("CREATE TABLE product"))
    assert "is_test" not in product
    filters = "\n".join(chain._filter_lines(1, metadata_scope))
    assert "- store：is_test = false" in filters and "- biz_order：is_test = false" in filters
    none = next(x for x in chain._filter_lines(1, metadata_scope) if "没有过滤列" in x)
    assert "product" in none and "order_line" in none
    # 枚举列注释带 code=标签
    assert "shipped=已出库" in ddl and "open=营业中" in ddl


def test_label_rows_maps_codes_keeps_shape(metadata_scope):
    rows = [["shipped", 3], ["delivered", 1], [None, 0]]
    assert chain._label_rows(rows, 1, metadata_scope) == [["已出库", 3], ["已签收", 1], [None, 0]]
    # 列里混着非 code 的值就整列不动
    assert chain._label_rows([["shipped"], ["上海"]], 1, metadata_scope) == [["shipped"], ["上海"]]


async def test_answer_labels_status_codes(qa):
    use_llm('select status, count(*) as "门店数" from store group by status order by 1')
    t = (await qa.post(URL, json={"question": "各状态门店数"})).json()["turn"]
    labels = {it["c0"] for it in t["answer"]["table"]["items"]}
    assert labels and labels <= {"营业中", "装修中", "已闭店"}


async def test_prompt_guidelines_time_and_samples(qa):
    fake = use_llm("select 1")
    await qa.post(URL, json={"question": "Which product category has the most products?"})
    c = fake.prompts[0][0]["content"]
    assert "## 过滤列（按表）" in c and "MAX(n)" in c and "禁止 ORDER BY … LIMIT 1" in c
    assert "split_part" in c and "**Style**" in c
    # 时间锚点按业务时钟（RENGU_FIXED_NOW）算，不让模型用 NOW()
    assert "昨天 [" in c and "不要用 NOW()" in c
    # 低基数文本列的全部取值
    assert "## 列取值（全部）" in c and "- store.city：" in c


async def test_dimension_and_metric_context(users, session):
    # 静态变更单的 release_id 外键要求 ontology_release 先有版本行（versioning seed 只在登记了 section 时写）
    from app.modules.static.sections import BUILDERS
    from app.modules.versioning.sections import isolated_sections

    with isolated_sections(*BUILDERS):
        await run_seeds(users, ["versioning", "static"])
    await users.flush()
    ctx = await chain.build_context(session)
    dims = "\n".join(ctx["dims"])
    assert "商品品类（层级 大类 > 中类" in dims and "已出库=shipped" in dims
    assert any("时间字段" in m for m in ctx["metrics"])


async def test_statement_timeout_maps_to_query_timeout(qa, session):
    await (await session.connection()).exec_driver_sql("set local statement_timeout = 50")
    use_llm("select count(*) from order_line a, order_line b, order_line c")
    r = await qa.post(URL, json={"question": "很慢的查询"})
    assert r.status_code == 504, r.text
    assert r.json()["code"] == "QUERY_TIMEOUT"


async def test_clarify_returns_answer_with_options_no_sql(qa, session):
    use_llm(
        '```json\n{"clarify": {"term": "地区", "question": "“地区”指大区、区域还是城市？",'
        ' "options": ["大区", "区域", "城市"], "context":{"scope":"none","sourceTurnId":null,"sourceCardHash":null}}}\n```'
    )
    # 模型给的反问（确定性规则没拦下的题）原样回给用户
    r = await qa.post(URL, json={"question": "本月各片区销售额"})
    assert r.status_code == 202, r.text
    turn = r.json()["turn"]
    assert turn["kind"] == "answer" and "table" not in turn["answer"]
    c = turn["answer"]["clarify"]
    assert c["term"] == "地区" and [o["label"] for o in c["options"]] == ["大区", "区域", "城市"]
    assert turn["answer"]["text"].startswith("“地区”")
    t = await session.scalar(select(QaTurn).where(QaTurn.code == r.json()["turnId"]))
    assert t.sql_text is None  # 反问不执行 SQL
    assert "pending" not in t.sem_plan
    assert t.sem_plan["context"]["scope"] == "none"


def test_prompt_candidates_and_metric_sql_fallback_do_not_override_ai_intent_or_output_format():
    from app.modules.qa import semantic

    messages = chain.build_prompt("因为背景提到ready，但只询问定义", {"values": ["candidate"], "anchors": ["candidate"]})
    prompt = messages[0]["content"]
    assert "命中候选不代表需要筛选" in prompt and "不是用户已选择的对象" in prompt
    assert "澄清上下文技能" in prompt and '"sourceCardHash":null' in prompt
    assert "写 WHERE 照抄" not in prompt and "只对上一个就直接用" not in prompt
    assert "query.context" in semantic.METRIC_GUIDE
    assert "query.context" in semantic.fallback_message(semantic.MetricQueryInvalid("invalid"))


def test_prompt_scopes_time_and_object_inheritance_to_the_declared_query_mode():
    prompt = chain.build_prompt("继续查询", {"previous_query": ['{"source":{"turnId":"T1"}}']})[0]["content"]
    assert "仅mode=new或没有可信续问来源" in prompt
    assert "mode=continue且本轮未明确改变时间" in prompt and "保留上一查询已确认的绝对时间范围" in prompt
    assert "已发布指标默认时间另按指标技能" in prompt
    assert "仅在mode=continue、来源匹配且本轮指代能够可靠对应" in prompt
    assert "mode=new不适用上述继承要求" in prompt and "新问题对象不明应澄清" in prompt


def test_memory_prompt_and_lookup_keep_one_intent_and_readonly_recall():
    prompt = chain.build_prompt("回顾之前的评分问题", {"memory": ['{"available":true,"notes":[]}']})[0]["content"]
    assert "historyLookup" in prompt and "同次输出封套" in prompt and "最新用户纠正、否定和撤回优先" in prompt
    assert "每问最多召回两次" in prompt and "目录与召回有界" in prompt
    assert "compaction.turns指定批次" in prompt and "不能提前推写进本批摘要" in prompt
    assert "historyLookup也必须放进外层reply+memory封套" in prompt
    assert "服务器已明确确认本问摘要更新成功" in prompt
    value = {"turnIds": ["S1-T001"], "terms": [], "order": "oldest"}
    assert chain.parse_intent(json.dumps({"historyLookup": value})) == ("historyLookup", value)
    assert chain.parse_intent(json.dumps({"historyLookup": value, "query": {}}))[0] == "clarify"
    for intent in ("sql", "query", "metric", "action", "actionRevision", "ruleRun", "historyLookup"):
        assert not chain._history_final_allowed(intent, {})
    assert not chain._history_final_allowed("clarify", {"context": {"scope": "query", "sourceTurnId": "S1-T001"}})
    assert chain._history_final_allowed("clarify", {"context": {"scope": "none", "sourceTurnId": None, "sourceCardHash": None}})


@pytest.mark.parametrize("updated", [False, True])
def test_recall_final_prompt_preserves_pending_envelope_or_confirms_completed_memory(monkeypatch, updated):
    from types import SimpleNamespace
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(conversation_memory, "lookup", lambda *_: {"records": [], "truncated": False})
    session = SimpleNamespace(info={"qa_memory_update": {"kind": "qa-memory-v1"}} if updated else {})
    messages = chain._history_lookup_messages({}, {}, "{}", [], session)
    final_prompt = messages[-1]["content"]
    assert "reply内部仅返回chat/definition/clarify/refuse" in final_prompt
    if updated:
        assert "服务器确认：本问摘要已成功更新" in final_prompt
    else:
        assert "服务器确认：本问摘要尚未成功更新" in final_prompt
        assert "最终答复必须用reply+memory封套" in final_prompt


def test_two_lookups_merge_twelve_sources_and_reserve_the_final_generation(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app.core.errors import AppError
    from app.modules.qa import conversation_memory

    lookup = Mock(side_effect=[{"records": [{"turnId": f"T{i}"} for i in range(1, 7)], "truncated": True},
        {"records": [{"turnId": f"T{i}"} for i in range(7, 13)], "truncated": False}])
    monkeypatch.setattr(conversation_memory, "lookup", lookup)
    session = SimpleNamespace(info={})
    first = chain._history_lookup_messages({}, {}, "{}", [], session, remaining_generations=2)
    assert "剩余生成数为2" in first[-1]["content"]
    second = chain._history_lookup_messages({}, {}, "{}", first, session, remaining_generations=1)
    assert "剩余1次必须最终答复" in second[-1]["content"]
    assert "原始用户问题原文优先于后来的模型回顾" in second[-1]["content"]
    assert session.info["qa_memory_recall"] == {"kind": "readonly-history-v1", "sourceIds": [f"T{i}" for i in range(1, 13)],
        "lookups": 2, "truncated": True}
    with pytest.raises(AppError) as error:
        chain._history_lookup_messages({}, {}, "{}", second, session, remaining_generations=0)
    assert error.value.code == "QA_HISTORY_RECALL_LIMIT" and lookup.call_count == 2


def test_memory_update_survives_later_deferred_memory_without_changing_the_reply(monkeypatch):
    from types import SimpleNamespace
    from app.modules.qa import conversation_memory

    checkpoint = {"kind": "qa-memory-v1", "notes": []}
    replies = iter([('{"chat":{"text":"第一次","resetContext":false}}', checkpoint, {"decision": "updated"}),
        ('{"chat":{"text":"最终","resetContext":false}}', None, {"decision": "deferred"})])
    monkeypatch.setattr(conversation_memory, "unwrap", lambda *_: next(replies))
    session = SimpleNamespace(info={})
    chain._memory_reply("first envelope", {}, session)
    final = chain._memory_reply("second envelope", {}, session)
    assert chain.parse_intent(final)[1]["text"] == "最终"
    assert session.info["qa_memory_update"] is checkpoint and session.info["qa_memory_trace"]["decision"] == "updated"


@pytest.mark.parametrize("reply", [
    '{"reply":{"chat":{"text":"broken"quote"}}',
    '{"chat":{"text":"a","text":"b","resetContext":false}}',
    '{"reply":{"chat":{"text":"ok","resetContext":false}},"memory":{"notes":[]}}',
])
def test_memory_business_candidate_never_extracts_a_reply_from_broken_or_unwrapped_envelopes(reply):
    assert chain._memory_reply_candidate(reply) is None


async def test_memory_envelope_repair_keeps_the_business_reply_and_uses_the_existing_budget(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.modules.qa import conversation_memory

    reply = '{"chat":{"text":"好的，陆工。","resetContext":false}}'
    checkpoint = {"kind": "qa-memory-v1", "notes": []}
    unwrapped = iter([(reply, None, {"decision": "deferred", "reason": "envelope-required"}),
        (reply, checkpoint, {"decision": "updated"})])
    monkeypatch.setattr(conversation_memory, "unwrap", lambda *_: next(unwrapped))
    generate = AsyncMock(side_effect=[reply, "repaired envelope"])
    monkeypatch.setattr(chain, "timed_generate_sql", generate)
    budget, session = chain.GenerationBudget(), SimpleNamespace(info={})
    final, repaired = await chain._generate_memory_reply(None, [], {"compaction": {"turns": []}}, session, budget, False)
    assert final == reply and repaired and budget.used == 2 and generate.await_count == 2
    assert session.info["qa_memory_update"] is checkpoint
    repair_prompt = generate.await_args_list[1].args[1][-1]["content"]
    assert "正确转义" in repair_prompt and "不得引用尚未进入批次的本轮问题" in repair_prompt


@pytest.mark.parametrize("fixed", [
    '{"reply":{"chat":{"text":"broken"quote"}}',
    '{"query":{"sql":"SELECT * FROM store","context":{}}}',
])
async def test_memory_repair_that_damages_or_changes_a_legal_reply_uses_the_original(monkeypatch, fixed):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    reply = '{"chat":{"text":"好的，陆工。","resetContext":false}}'
    generate = AsyncMock(side_effect=[reply, fixed])
    monkeypatch.setattr(chain, "timed_generate_sql", generate)
    session, budget = SimpleNamespace(info={}), chain.GenerationBudget()
    final, repaired = await chain._generate_memory_reply(None, [], {"compaction": {"turns": []}}, session, budget, False)
    assert final == reply and repaired and budget.used == 2
    assert session.info["qa_memory_trace"]["decision"] == "deferred"
    assert "qa_memory_update" not in session.info


async def test_history_lookup_metric_words_do_not_run_defaults_or_restore_execution(qa, session, monkeypatch):
    from unittest.mock import AsyncMock
    from app.modules.qa import metric_defaults

    created = await qa.post("/api/qa/v1/sessions", json={})
    sid = created.json()["id"]
    endpoint = f"/api/qa/v1/sessions/{sid}/turns"
    use_llm('{"chat":{"text":"记住了，你希望称呼周工。","resetContext":false}}')
    first = await qa.post(endpoint, json={"question": "请称呼我周工，销售额只是我之前的问题名称", "expectedHead": None})
    assert first.status_code == 202, first.text
    source = first.json()["turnId"]
    resolve = AsyncMock(return_value=(None, {"code": "NO_DATA", "reason": "不应因回顾触发指标默认"}))
    guarded = AsyncMock(side_effect=AssertionError("召回不执行SQL"))
    monkeypatch.setattr(metric_defaults, "resolve_default", resolve)
    monkeypatch.setattr(chain, "run_guarded", guarded)
    fake = SeqLLM(json.dumps({"historyLookup": {"turnIds": [source], "terms": [], "order": "oldest"}}),
        query_reply("SELECT COUNT(*) FROM store"),
        '{"chat":{"text":"你之前提到销售额，并要求称呼周工。","resetContext":false}}')
    app.dependency_overrides[get_llm] = lambda: fake
    question = "回顾我之前关于销售额的原话和称呼"
    response = await qa.post(endpoint, json={"question": question, "expectedHead": source})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 3 and fake.prompts[0][-1]["content"] == question
    resolve.assert_not_awaited()
    guarded.assert_not_awaited()
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == response.json()["turnId"]))
    assert turn.question == question and turn.sql_text is None
    assert turn.snapshot["answer"]["sourceLabel"] == "本会话原始记录"
    assert turn.sem_plan["memoryRecall"]["sourceIds"] == [source]
    assert "execution" not in turn.sem_plan and "pending" not in turn.sem_plan and "actionContext" not in turn.sem_plan
    assert "dynamicSummary" not in turn.snapshot["answer"] and "dynamicSummaries" not in turn.snapshot["answer"]


async def test_history_second_exact_lookup_uses_original_question_without_a_fourth_generation(qa, session):
    created = await qa.post("/api/qa/v1/sessions", json={})
    endpoint = f"/api/qa/v1/sessions/{created.json()['id']}/turns"
    use_llm('{"chat":{"text":"记下这段原始表述。","resetContext":false}}')
    first = await qa.post(endpoint, json={"question": "最早设置的评分区间为score至少20且不超过45", "expectedHead": None})
    assert first.status_code == 202, first.text
    original = first.json()["turnId"]
    use_llm(json.dumps({"chat": {"text": f"旧回顾可能有误，原话来源是{original}。", "resetContext": False}}))
    second = await qa.post(endpoint, json={"question": "回顾之前的评分区间", "expectedHead": original})
    assert second.status_code == 202, second.text
    later = second.json()["turnId"]
    fake = SeqLLM(json.dumps({"historyLookup": {"turnIds": [later], "terms": [], "order": "oldest"}}),
        json.dumps({"historyLookup": {"turnIds": [original], "terms": [], "order": "oldest"}}),
        json.dumps({"chat": {"text": f"按{original}原话，最早设置的区间是score至少20且不超过45。", "resetContext": False}}))
    app.dependency_overrides[get_llm] = lambda: fake
    response = await qa.post(endpoint, json={"question": "请先检索，再精确回读最早的评分区间原话", "expectedHead": later})
    assert response.status_code == 202, response.text
    assert len(fake.prompts) == 3 and "剩余1次必须最终答复" in fake.prompts[-1][-1]["content"]
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == response.json()["turnId"]))
    assert turn.sem_plan["memoryRecall"]["sourceIds"] == [later, original]
    assert turn.sem_plan["memoryRecall"]["lookups"] == 2 and turn.sql_text is None
    assert "execution" not in turn.sem_plan and "pending" not in turn.sem_plan and "actionContext" not in turn.sem_plan
    assert turn.snapshot["answer"]["sourceLabel"] == "本会话原始记录"


async def test_metric_time_from_the_ai_is_not_overwritten_by_month_words_or_a_missing_time_word(qa, monkeypatch):
    from copy import deepcopy
    from unittest.mock import AsyncMock
    from app.modules.qa import semantic, metric_defaults

    incoming = {"metric": {"metrics": ["fixture_metric"], "time": {"start": "2025-01-01", "end": "2025-02-01"}}}
    captured = []

    async def program(_session, _user, value, *_args):
        captured.append(deepcopy(value))
        return semantic.MetricPlan(metrics=["fixture_metric"]), {"columns": ["value"], "rows": [[1]]}

    monkeypatch.setattr(semantic, "metric_layer", AsyncMock(return_value={"metrics": []}))
    monkeypatch.setattr(semantic, "execute_program", program)
    monkeypatch.setattr(metric_defaults, "resolve_default", AsyncMock(return_value=(None, None)))
    for question in ("不要按本月，使用fixture_metric的既定窗口", "使用fixture_metric的既定窗口"):
        created = await qa.post("/api/qa/v1/sessions", json={})
        use_llm(json.dumps(incoming))
        response = await qa.post(f"/api/qa/v1/sessions/{created.json()['id']}/turns", json={"question": question, "expectedHead": None})
        assert response.status_code == 202, response.text
    assert captured == [incoming, incoming]


async def test_deterministic_clarify_from_value_index(qa, session):
    # “按地区”对不上任何维度 / 层级，但“区”同时出现在多个层级名里 → 不调模型直接反问
    fake = use_llm("select 1")
    r = await qa.post(URL, json={"question": "按地区看本月销售额"})
    assert r.status_code == 202, r.text
    c = r.json()["turn"]["answer"]["clarify"]
    assert c["term"] == "地区" and len(c["options"]) >= 2 and not fake.prompts
    idx = await chain.qa_value_index(session)
    assert idx.cols and any(col.path for col in idx.cols)


async def test_refuse_returns_denied_with_code_no_sql(qa, session):
    use_llm('{"refuse": {"code": "NO_DATA", "reason": "订单行没有成本，数据未接入"}}')
    r = await qa.post(URL, json={"question": "昨天的利润率"})
    assert r.status_code == 202, r.text
    turn = r.json()["turn"]
    assert turn["kind"] == "denied" and turn["code"] == "NO_DATA"
    assert turn["bold"] == "订单行没有成本，数据未接入" and turn["tag"] == "无法回答"
    t = await session.scalar(select(QaTurn).where(QaTurn.code == r.json()["turnId"]))
    assert t.sql_text is None
    log = await session.scalar(select(QaQueryLog).where(QaQueryLog.turn_id == t.id))
    assert log.kind == "denied" and log.row_count == 0


def test_parse_intent_falls_back_to_sql():
    assert chain.parse_intent("```sql\nselect 1\n```") == ("sql", "select 1")
    # 未知JSON和混合意图不得悄悄当成SQL或选中第一项。
    assert chain.parse_intent('{"foo": 1}')[0] == "clarify"
    assert chain.parse_intent("{not json")[0] == "sql"
    kind, r = chain.parse_intent('{"refuse": {"code": "weird", "reason": "x"}}')
    assert kind == "refuse" and r["code"] == "OUT_OF_SCOPE"
    assert chain.parse_intent('{"query":{"sql":"SELECT 1","context":{}},"action":{}}')[0] == "clarify"
    assert chain.parse_intent('{"ruleRun":{"id":"R-1"}}') == ("ruleRun", {"id": "R-1"})
    assert chain.parse_intent('{"actionRevision":{"changes":{}}}')[0] == "actionRevision"


async def test_prompt_has_qa_caliber_and_refuse_list(qa):
    fake = use_llm("select 1")
    await qa.post(URL, json={"question": "昨天销售额"})
    c = fake.prompts[0][0]["content"]
    assert "## 口径裁定" in c and "÷ 1.13" in c and "o.status <> 'cancelled'" in c
    assert "## 拒答清单" in c and "NO_DATA" in c and '{"clarify"' in c


async def test_caliber_check_feeds_back_once(qa):
    # 含税销售额漏了出库状态 → 回喂一次口径问题；FakeLLM 还回原 SQL，就照常执行，不再查
    fake = use_llm('```sql\nselect sum(o.amount) as "含税" from biz_order o where not o.is_test\n```')
    r = await qa.post(URL, json={"question": "昨天的含税销售额"})
    assert r.status_code == 202, r.text
    assert r.json()["turn"]["kind"] in ("answer", "empty")
    assert len(fake.prompts) == 2
    fix = fake.prompts[1][-1]["content"]
    assert "不符合口径裁定" in fix and "biz_order.status = 'shipped'" in fix


async def test_caliber_check_passes_without_retry(qa):
    fake = use_llm(
        '```sql\nselect count(*) as "单量" from biz_order o '
        "where o.status <> 'cancelled' and not o.is_test and o.shipped_at >= '2026-10-24'\n```"
    )
    r = await qa.post(URL, json={"question": "昨天的单量"})
    assert r.status_code == 202, r.text
    assert len(fake.prompts) == 1


def test_caliber_violations_longest_match_and_time_hint(metadata_scope):
    import sqlglot

    def t(q):
        return sqlglot.parse_one(q, read="postgres")

    terms = [x for x, _ in chain.matched_calibers("昨天销售额（不含税）是多少", 1)]
    assert terms == ["销售额"]  # “不含税”里的“含税”不算
    bad = chain.caliber_violations(
        "小程序昨天的单量",
        t("select count(*) from biz_order o where o.status <> 'cancelled' and o.created_at_biz >= 'x'"),
        1,
        metadata_scope,
    )
    assert bad == ["有效订单数 的时间窗要用 biz_order.shipped_at"]
    # 题目说了“下单的”：时间字段按题目换
    ok = t(
        "select 1 from order_line l join biz_order o on o.id = l.order_id"
        " where o.status = 'shipped' and o.created_at_biz >= 'x'"
    )
    assert chain.caliber_violations("昨天下单的订单，销售额是多少", ok, 1, metadata_scope) == []


def test_cap_time_upper_to_now(metadata_scope):
    import datetime as dt

    import sqlglot

    t = sqlglot.parse_one(
        "select 1 from biz_order o where o.shipped_at >= '2026-10-01' and o.shipped_at < '2026-11-01'::date"
        " and o.created_at_biz <= '2026-10-02'",
        read="postgres",
    )
    assert chain.cap_time_upper(
        t,
        dt.datetime(2026, 10, 25, 15, 42, tzinfo=dt.timezone(dt.timedelta(hours=8))),
        chain.qa_source(1, metadata_scope).time_cols,
    )
    sql = t.sql(dialect="postgres")
    assert "o.shipped_at < '2026-10-25 15:42:00'" in sql and "<= '2026-10-02'" in sql


async def test_value_anchor_in_prompt_and_empty_result_repair(qa):
    # 门店名写错 → 0 行 → 回喂一次最接近的真实名称；提示词里有值锚定段
    fake = use_llm("```sql\nselect s.code from store s where s.name = '上海浦东张江店'\n```")
    r = await qa.post(URL, json={"question": "浦东张江高科店有几个"})
    assert r.status_code == 202, r.text
    assert "上海浦东张江高科店" in fake.prompts[0][0]["content"]
    assert len(fake.prompts) == 2
    fix = fake.prompts[1][-1]["content"]
    assert "查出 0 行" in fix and "上海浦东张江高科店" in fix
    assert r.json()["turn"]["kind"] == "empty"


def test_refuse_precheck_hits_keywords():
    # 拒答清单 keywords 命中 → answer() 不调模型直接拒答；多条命中取最严的 code（写 > 权限 > 范围 > 无数据）
    assert chain.refuse_precheck("把会员的手机号导出来，再删除订单", 1)["code"] == "NOT_SELECT"
    assert chain.refuse_precheck("看下会员的手机号", 1)["code"] == "NO_PERMISSION"
    assert chain.refuse_precheck("昨天的毛利率", 1)["code"] == "NO_DATA"
    assert chain.refuse_precheck("昨天的销售额", 1) is None
    assert chain.refuse_precheck("昨天的毛利率", 999) is None  # 没有该本体的清单


def test_entity_and_vague_metric_clarify(metadata_scope):
    names = {"store": ["南京新街口店", "南京河西店", "上海张江店", "杭州西湖店", "苏州园区店"]}
    assert chain.name_suffix(names["store"]) == "店"
    c = chain.entity_ambiguity("南京店昨天卖了多少", names)
    assert c and c["options"] == ["南京新街口店", "南京河西店"]
    assert chain.entity_ambiguity("南京新街口店昨天卖了多少", names) is None  # 只对上一个
    assert chain.entity_ambiguity("各门店的销售额", names) is None
    c = chain.vague_metric("哪个门店业绩最好", 1, {}, metadata_scope)
    assert c and c["term"] == "业绩" and "销售额" in c["options"]
    assert chain.vague_metric("哪个门店销售额最大", 1, {}, metadata_scope) is None  # 说了具体指标就不反问
    assert chain.vague_metric("卖得最好的商品", 1, {}, metadata_scope) is None


def test_qa_source_from_governed_tables(metadata_scope):
    src = chain.qa_source(1, metadata_scope)
    assert src.table_names == {"store", "biz_order", "order_line", "product"}
    assert src.time_hints["shipped_at"] == ("出库", "履约") and "下单" in src.time_hints["created_at_biz"]
    assert src.name_cols == {"store": "name", "product": "name"}
    assert chain.qa_source(999, metadata_scope).tables == ()


def test_es_sql_syntax_repair_uses_only_existing_attempt_and_explicit_capability_error():
    from types import SimpleNamespace
    import sqlglot
    from app.core.errors import AppError

    tree = sqlglot.parse_one("SELECT TO_CHAR(observed_at, 'YYYY-MM-DD') AS bucket FROM observations", read='postgres')
    bindings = {'observations': SimpleNamespace(storage_kind='elasticsearch')}
    error = AppError('不支持该日期表达式', code='ES_QUERY_UNSUPPORTED', status_code=422)
    prompt = chain.build_prompt('按 UTC 自然日分组，不限时间', {'native_sources': ['observations：Elasticsearch']})
    assert "CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE)" in prompt[0]['content']
    message = chain._es_sql_repair_message(error, tree, bindings, 0)
    assert 'DATE_TRUNC' in message and "AT TIME ZONE 'UTC'" in message and 'AS DATE' in message
    assert '不得删除字段' in message and '放宽条件' in message and '完整 query.sql 和 context' in message
    assert chain._es_sql_repair_message(error, tree, bindings, chain.FIX_RETRIES) is None
    assert chain._es_sql_repair_message(error, tree, {'observations': SimpleNamespace(storage_kind='local')}, 0) is None
    for code, status in [('NO_PERMISSION', 403), ('UNAUTHORIZED', 401), ('ES_READ_FAILED', 503),
                         ('ES_QUERY_TIMEOUT', 504), ('ES_MAPPING_CHANGED', 409), ('ES_BINDING_UNAVAILABLE', 409),
                         ('ES_QUERY_UNSUPPORTED', 403)]:
        assert chain._es_sql_repair_message(AppError('must propagate', code=code, status_code=status), tree, bindings, 0) is None


def test_es_sql_repair_preserves_fields_aggregates_scope_conditions_and_order():
    import sqlglot

    old_bucket = "TO_CHAR(observed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD')"
    new_bucket = "CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE)"
    template = ("SELECT {bucket} AS bucket, COUNT(*) AS n FROM observations "
                "WHERE region = 'A区' AND score >= 10 AND observed_at >= '2026-11-01' "
                "GROUP BY {bucket} ORDER BY bucket ASC LIMIT 100")
    parse = lambda sql: sqlglot.parse_one(sql, read='postgres')
    original = chain._es_sql_repair_shape(parse(template.format(bucket=old_bucket)))
    repaired = template.format(bucket=new_bucket)
    assert chain._es_sql_repair_shape(parse(repaired)) == original
    for changed in [repaired.replace(" AND score >= 10", ''), repaired.replace('score >= 10', 'score >= 0'),
                    repaired.replace("region = 'A区'", "region = 'B区'"), repaired.replace('COUNT(*)', 'COUNT(score)'),
                    repaired.replace(new_bucket, "CAST('2026-11-06' AS DATE)"),
                    repaired.replace("DATE_TRUNC('day'", "DATE_TRUNC('month'"),
                    repaired.replace("AT TIME ZONE 'UTC'", "AT TIME ZONE 'Asia/Shanghai'"),
                    repaired.replace('ORDER BY bucket ASC', 'ORDER BY bucket DESC'),
                    repaired.replace('FROM observations', 'FROM other_index'), repaired.replace('LIMIT 100', 'LIMIT 10')]:
        assert chain._es_sql_repair_shape(parse(changed)) != original


@pytest.mark.parametrize('grain,fmt', [('day', 'YYYY-MM-DD'), ('month', 'YYYY-MM'), ('year', 'YYYY')])
def test_es_repair_date_grain_normalizes_only_proven_calendar_equivalents(grain, fmt):
    import sqlglot

    parse = lambda sql: sqlglot.parse_one(sql, read='postgres')
    formatted = f"TO_CHAR(observed_at AT TIME ZONE 'UTC', '{fmt}')"
    truncated = f"CAST(DATE_TRUNC('{grain}', observed_at AT TIME ZONE 'UTC') AS DATE)"
    assert chain._es_sql_date_grain(parse(formatted)) == grain
    assert chain._es_sql_date_grain(parse(truncated)) == grain
    shape = lambda bucket: chain._es_sql_repair_shape(parse(f'SELECT {bucket} AS bucket FROM observations GROUP BY {bucket}'))
    assert shape(formatted) == shape(truncated)
    other = 'month' if grain == 'day' else 'day'
    assert shape(truncated) != shape(truncated.replace(f"'{grain}'", f"'{other}'"))
    assert shape(truncated) != shape(truncated.replace("'UTC'", "'Asia/Shanghai'"))


@pytest.mark.parametrize('bucket', [
    "TO_CHAR(observed_at, 'DD')", "TO_CHAR(observed_at, 'YYYY-MM-DD HH24:MI')",
    "TO_CHAR(observed_at, 'Mon YYYY')", "DATE_TRUNC('quarter', observed_at)",
    "CAST(DATE_TRUNC('hour', observed_at) AS DATE)",
    "DATE_TRUNC('day', DATE_TRUNC('month', observed_at))",
    "COALESCE(CAST(observed_at AS DATE), CAST('2026-11-06' AS DATE))",
])
def test_es_repair_rejects_unknown_date_formats_or_unproved_nested_grains(bucket):
    import sqlglot
    from app.core.errors import AppError

    with pytest.raises(AppError) as error:
        chain._es_sql_repair_shape(sqlglot.parse_one(f'SELECT {bucket} AS bucket FROM observations', read='postgres'))
    assert error.value.code == 'ES_QUERY_UNSUPPORTED'


def test_es_repair_cast_of_actual_time_field_is_a_daily_bucket():
    import sqlglot

    assert chain._es_sql_date_grain(sqlglot.parse_one("CAST(observed_at AT TIME ZONE 'UTC' AS DATE)", read='postgres')) == 'day'


@pytest.mark.parametrize('unit,zone', [('day', 'UTC'), ('month', 'UTC'), ('day', 'Asia/Shanghai')])
def test_advertised_es_natural_date_expression_has_supported_native_ast(unit, zone):
    from types import SimpleNamespace
    import sqlglot
    from app.modules.data import elasticsearch_native as native

    bucket = f"CAST(DATE_TRUNC('{unit}', observed_at AT TIME ZONE '{zone}') AS DATE)"
    tree = sqlglot.parse_one(f'SELECT {bucket} AS bucket, COUNT(*) AS n FROM observations '
                            f'GROUP BY {bucket} ORDER BY bucket ASC', read='postgres')
    spec = {'observed_at': {'path': 'observed_at', 'exact': 'observed_at', 'kind': 'timestamp', 'json': False}}
    query = native.Plan(SimpleNamespace(name='observations', projection=frozenset(spec)), spec, tree)
    group, _, display = query.group(tree.args['group'].expressions[0])
    assert group['date_histogram'] == {'field': 'observed_at', 'calendar_interval': unit,
                                     'time_zone': zone, 'missing_bucket': True}
    assert display == (zone, True)
