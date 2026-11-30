"""Phase P1 unit & contract tests: Functions on Objects sandbox, Ontology SDK, AIP Logic, and Function-backed Actions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.functions import llm_runtime, runtime
from app.modules.functions.ontology_sdk import OntologySdk
from app.modules.integration.action_edits import _compile_function_edits


def test_python_sandbox_loops_comprehensions_helpers_and_stdlib():
    code = """
import math
from statistics import mean

def distance(p1: list[float], p2: list[float]) -> float:
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])

def analyze_nodes(points: list[list[float]], label: str = "阵位") -> dict[str, object]:
    if not points:
        return {"summary": f"{label}:空", "avgDist": 0.0, "tags": []}
    dists: list[float] = []
    for idx in range(len(points) - 1):
        d = round(distance(points[idx], points[idx + 1]), 3)
        dists.append(d)
    tags = [f"N{i + 1}" for i, _ in enumerate(points) if i < 10]
    avg_val = round(mean(dists), 3) if dists else 0.0
    return {"summary": label.strip() + f":{len(points)}", "avgDist": avg_val, "tags": tags}
"""
    out = runtime.run(code, "analyze_nodes", {"points": [[0.0, 0.0], [3.0, 4.0], [6.0, 8.0]]}, 5)
    assert out == {"summary": "阵位:3", "avgDist": 5.0, "tags": ["N1", "N2", "N3"]}


def test_python_sandbox_blocks_unsafe_imports_dunders_and_infinite_loops():
    with pytest.raises(AppError) as exc_import:
        runtime.validate_source("import os\ndef f(x: int) -> int:\n    return x\n", "f")
    assert exc_import.value.code == "FUNCTION_UNSUPPORTED"

    with pytest.raises(AppError) as exc_dunder:
        runtime.validate_source("def f(x: str) -> str:\n    return x.__class__.__name__\n", "f")
    assert exc_dunder.value.code == "FUNCTION_UNSUPPORTED"

    with pytest.raises(AppError) as exc_loop:
        runtime.run("def spin(n: int) -> int:\n    while True:\n        n += 1\n    return n\n", "spin", {"n": 0}, 1)
    assert exc_loop.value.code == "FUNCTION_LIMIT"


def test_ont_edit_builder_and_function_backed_action_compilation():
    code = """
def plan_dispatch(asset_id: str, ticket_title: str) -> dict[str, object]:
    return ont.edit.batch(
        ont.edit.modify("Asset", asset_id, {"status": "维修中"}, lock_version=2),
        ont.edit.create("WorkOrder", {"title": ticket_title, "priority": "高"}),
        ont.edit.link("asset_work_order", asset_id, "WO-001"),
    )
"""
    raw = runtime.run(code, "plan_dispatch", {"asset_id": "AST-9", "ticket_title": "水听器检修"}, 5)
    compiled = _compile_function_edits(raw, "*")
    assert len(compiled) == 3
    assert compiled[0][0]["op"] == "修改"
    assert compiled[0][1]["target"] == {"literalTarget": "AST-9"}
    assert compiled[0][1]["lockVersion"] == {"value": 2}
    assert compiled[1][0]["op"] == "新建"
    assert compiled[1][1]["values"] == {"title": {"value": "水听器检修"}, "priority": {"value": "高"}}
    assert compiled[2][0]["op"] == "关联"
    assert compiled[2][1] == {"from": {"literalTarget": "AST-9"}, "to": {"literalTarget": "WO-001"}}


@pytest.mark.asyncio
async def test_aip_logic_llm_function_validation_and_repair_retry():
    replies = [
        '{"severity": "INVALID_ENUM", "summary": "第一次输出枚举越界"}',
        '{"severity": "高", "summary": "主推进电机温升异常，建议立即停机排查"}',
    ]

    class StubLlm:
        def __init__(self) -> None:
            self.calls: list[list[dict[str, str]]] = []

        async def generate_json(self, messages: list[dict[str, str]]) -> str:
            self.calls.append(messages)
            return replies[len(self.calls) - 1]

    stub = StubLlm()
    fake_session = SimpleNamespace(info={"function_llm_client": stub})
    llm_spec = {
        "modelUsage": "qa",
        "temperature": 0.0,
        "systemPrompt": "你是装备故障分级助手",
        "inputSchema": {
            "type": "object",
            "properties": {"report": {"type": "string", "description": "故障描述"}},
            "required": ["report"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["高", "中", "低"], "description": "等级"},
                "summary": {"type": "string", "description": "摘要"},
            },
            "required": ["severity", "summary"],
            "additionalProperties": False,
        },
        "contextBindings": [],
    }
    inputs, output = llm_runtime.signature(llm_spec)
    assert inputs == [{"name": "report", "type": "str", "desc": "故障描述"}]
    assert output["type"] == "dict[str, Any]"

    result = await llm_runtime.invoke(
        session=fake_session,
        user=None,
        prompt_template="请分析以下报修单：{{report}}",
        llm_spec=llm_spec,
        inputs={"report": "主推进电机轴承温度达到 98℃，伴随异响"},
        timeout_s=10,
    )
    assert result == {"severity": "高", "summary": "主推进电机温升异常，建议立即停机排查"}
    assert len(stub.calls) == 2


def test_aip_logic_rejects_embedded_credentials():
    spec = {
        "modelUsage": "qa",
        "temperature": 0,
        "systemPrompt": "Authorization: Bearer sk-1234567890abcdef",
        "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "outputSchema": {"type": "string"},
        "contextBindings": [],
    }
    with pytest.raises(AppError) as exc:
        llm_runtime.validate_llm_spec(spec, "分析")
    assert exc.value.code == "FUNCTION_LLM_INVALID"
    assert isinstance(OntologySdk().edit.delete("Asset", "A1"), dict)


@pytest.fixture
async def p1_runtime(session, monkeypatch):
    from sqlalchemy import select

    from app.common.auth import resolve_user
    from app.common.sql_guard import load_governed_tables
    from app.modules.admin.models import SysRole
    from app.modules.data.managed_storage import provision_managed_object
    from app.modules.static.models import Cardinality, ConflictStrategy, DefStatus, Lifecycle, LinkType, ObjectStatus, ObjectType, Property
    from app.modules.static.sections import BUILDERS
    from app.modules.versioning.sections import isolated_sections
    from app.seeds.loader import run_seeds
    from tests.function_access_support import grant_fixture_roles
    from tests.helpers.workspace import bind_workspace_members
    from tests.qa_access_support import use_transaction_local_reader

    use_transaction_local_reader(monkeypatch, session)

    with isolated_sections(*BUILDERS):
        await run_seeds(session, ["admin", "versioning"])
        await grant_fixture_roles(session, {"U010001": "R-01"})
        await bind_workspace_members(session)
        await session.flush()

        owner = await resolve_user(session, "U010001")
        role = await session.scalar(select(SysRole).where(SysRole.code == "R-01"))
        asset_obj = ObjectType(
            code="asset",
            api_name="Asset",
            display_name="设备",
            obj_group="测试",
            pk_property="asset_code",
            conflict_strategy=ConflictStrategy.user_edit_wins,
            lifecycle=Lifecycle.active,
            status=ObjectStatus.published,
            owner="王敏",
        )
        asset_obj.properties = [
            Property(
                api_name="asset_code",
                display_name="设备编号",
                data_type="string",
                prop_group="基本",
                is_pk=True,
                source_column="asset_code",
                backing_column="asset_code",
            ),
            Property(
                api_name="name",
                display_name="名称",
                data_type="string",
                prop_group="基本",
                is_title=True,
                source_column="name",
                backing_column="name",
            ),
            Property(
                api_name="status",
                display_name="状态",
                data_type="string",
                prop_group="状态",
                source_column="status",
                backing_column="status",
                filterable=True,
            ),
        ]
        order_obj = ObjectType(
            code="work_order",
            api_name="WorkOrder",
            display_name="工单",
            obj_group="测试",
            pk_property="order_code",
            conflict_strategy=ConflictStrategy.user_edit_wins,
            lifecycle=Lifecycle.active,
            status=ObjectStatus.published,
            owner="王敏",
        )
        order_obj.properties = [
            Property(
                api_name="order_code",
                display_name="工单号",
                data_type="string",
                prop_group="基本",
                is_pk=True,
                source_column="order_code",
                backing_column="order_code",
            ),
            Property(
                api_name="title",
                display_name="标题",
                data_type="string",
                prop_group="基本",
                is_title=True,
                source_column="title",
                backing_column="title",
            ),
        ]
        join_obj = ObjectType(
            code="asset_order_link",
            api_name="AssetOrderLink",
            display_name="设备工单关联",
            obj_group="测试",
            pk_property="link_code",
            conflict_strategy=ConflictStrategy.user_edit_wins,
            lifecycle=Lifecycle.active,
            status=ObjectStatus.published,
            owner="王敏",
        )
        join_obj.properties = [
            Property(
                api_name="link_code",
                display_name="关联编号",
                data_type="string",
                prop_group="基本",
                is_pk=True,
                source_column="link_code",
                backing_column="link_code",
            ),
            Property(
                api_name="asset_code",
                display_name="设备编号",
                data_type="string",
                prop_group="基本",
                source_column="asset_code",
                backing_column="asset_code",
            ),
            Property(
                api_name="order_code",
                display_name="工单号",
                data_type="string",
                prop_group="基本",
                source_column="order_code",
                backing_column="order_code",
            ),
        ]
        session.add_all([asset_obj, order_obj, join_obj])
        await session.flush()

        link = LinkType(
            code="asset_work_order",
            api_name="asset_work_order",
            display_name="设备工单",
            from_code="asset",
            to_code="work_order",
            from_object_id=asset_obj.id,
            to_object_id=order_obj.id,
            cardinality=Cardinality.many_to_many,
            key_expr="asset_code=asset_code,order_code=order_code",
            from_prop="asset_code",
            to_prop="order_code",
            via="asset_order_link",
            join_sql="",
            reverse_name="所属设备",
            nullable=True,
            status=DefStatus.published,
            owner="王敏",
        )
        session.add(link)
        if role is not None:
            role.objs = [
                {"api": "Asset", "objType": "设备", "view": True, "actions": ["fn_dispatch", "native_crud"], "export": True},
                {"api": "WorkOrder", "objType": "工单", "view": True, "actions": ["fn_dispatch", "native_crud"], "export": True},
                {"api": "AssetOrderLink", "objType": "设备工单关联", "view": True, "actions": ["fn_dispatch", "native_crud"], "export": True},
            ]
        await session.flush()

        await provision_managed_object(session, owner, "asset")
        await provision_managed_object(session, owner, "work_order")
        await provision_managed_object(session, owner, "asset_order_link")
        await load_governed_tables(session)
        yield session, owner


@pytest.mark.asyncio
async def test_p1_managed_table_crud_function_sdk_and_function_backed_action_e2e(p1_runtime, client):
    import json

    from sqlalchemy import select

    from app.common.sql_guard import governed_tables
    from app.core import clock
    from app.modules.dynamic.models import ActionRun, ActionStatus, SourceType
    from app.modules.integration.action_edits import business_edits

    session, owner = p1_runtime
    headers = {"X-Demo-As": "U010001"}

    fn_code_src = """
def plan_asset_dispatch(asset_id: str, order_id: str) -> dict[str, object]:
    obj = ont.get_object("asset", asset_id)
    hits = ont.query_objects("asset", {"status": "待检"})
    total = ont.count_objects("asset", {"status": "待检"})
    links = ont.get_links("asset", asset_id, "asset_work_order")
    return ont.edit.batch(
        ont.edit.modify("asset", asset_id, {"status": "维修中"}),
        ont.edit.create("work_order", {"order_code": order_id, "title": f"{obj['name']}:{total}:{len(hits)}:{len(links)}"}),
        ont.edit.link("asset_work_order", asset_id, order_id),
    )
"""
    created_fn = await client.post(
        "/api/ontology/v1/functions",
        headers=headers,
        json={
            "name": "plan_asset_dispatch",
            "title": "设备派单编排",
            "desc": "读取设备状态并生成编辑批",
            "code": fn_code_src,
            "runtimeMode": "local",
        },
    )
    assert created_fn.status_code == 201, created_fn.text
    fn_code = created_fn.json()["id"]

    # 1) Native CRUD: 新建 asset AST-9 via business_edits
    create_run = ActionRun(
        code="ACT-FN-CR",
        action_name="新建设备",
        action_type_code="native_crud",
        type_version="v1",
        status=ActionStatus.executing,
        source_type=SourceType.manual,
        source_label="手动",
        initiator="U010001",
        confirmer="U010001",
        idem_key="idem-crud-create",
        submitted_at=clock.now(),
        params={"assetCode": "AST-9", "assetName": "1号水听器阵"},
    )
    session.add(create_run)
    await session.flush()
    create_def = {
        "id": "native_crud",
        "api": "native_crud",
        "name": "新建设备",
        "version": "v1",
        "targetKind": None,
        "conds": [],
        "params": [
            {"api": "assetCode", "name": "设备编号", "type": "文本", "required": True},
            {"api": "assetName", "name": "设备名称", "type": "文本", "required": True},
        ],
        "writeback": {
            "kind": "local",
            "effects": [],
            "edits": [
                {
                    "op": "新建",
                    "obj": "asset",
                    "field": json.dumps(
                        {
                            "values": {
                                "asset_code": {"param": "assetCode"},
                                "name": {"param": "assetName"},
                                "status": {"value": "待检"},
                            }
                        }
                    ),
                }
            ],
        },
    }
    await business_edits(session, owner, create_run, create_def, apply=True)

    # 2) Test Python function with real PG Ontology SDK (`ont.get_object`, `ont.query_objects`, `ont.count_objects`, `ont.get_links`)
    tested = await client.post(
        f"/api/ontology/v1/functions/{fn_code}:test",
        headers=headers,
        json={"input": {"asset_id": "AST-9", "order_id": "WO-901"}},
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["output"] == {
        "edits": [
            {"op": "修改", "obj": "asset", "target": "AST-9", "values": {"status": "维修中"}},
            {"op": "新建", "obj": "work_order", "values": {"order_code": "WO-901", "title": "1号水听器阵:1:1:0"}},
            {"op": "关联", "obj": "asset_work_order", "from": "AST-9", "to": "WO-901"},
        ]
    }

    # 3) Execute Function-backed Action (`op="函数"`) against real managed PostgreSQL tables
    fn_run = ActionRun(
        code="ACT-FN-RUN",
        action_name="函数派单",
        action_type_code="fn_dispatch",
        type_version="v1",
        status=ActionStatus.executing,
        source_type=SourceType.manual,
        source_label="手动",
        initiator="U010001",
        confirmer="U010001",
        idem_key="idem-fn-dispatch",
        submitted_at=clock.now(),
        params={"assetId": "AST-9", "orderId": "WO-901"},
    )
    session.add(fn_run)
    await session.flush()
    fn_def = {
        "id": "fn_dispatch",
        "api": "fn_dispatch",
        "name": "函数派单",
        "version": "v1",
        "targetKind": None,
        "conds": [],
        "params": [
            {"api": "assetId", "name": "设备编号", "type": "文本", "required": True},
            {"api": "orderId", "name": "工单号", "type": "文本", "required": True},
        ],
        "writeback": {
            "kind": "local",
            "effects": [],
            "edits": [
                {
                    "op": "函数",
                    "obj": "*",
                    "field": json.dumps(
                        {
                            "function": fn_code,
                            "version": "v1.0.0",
                            "inputs": {"asset_id": {"param": "assetId"}, "order_id": {"param": "orderId"}},
                        }
                    ),
                }
            ],
        },
    }
    await business_edits(session, owner, fn_run, fn_def, apply=True)

    gov = governed_tables(1, session)
    asset_tbl = next(g.table for g in gov.values() if g.object_type == "asset")
    order_tbl = next(g.table for g in gov.values() if g.object_type == "work_order")
    join_tbl = next(g.table for g in gov.values() if g.object_type == "asset_order_link")

    assert await session.scalar(select(asset_tbl.c.status).where(asset_tbl.c.asset_code == "AST-9")) == "维修中"
    assert await session.scalar(select(order_tbl.c.title).where(order_tbl.c.order_code == "WO-901")) == "1号水听器阵:1:1:0"
    assert await session.scalar(select(join_tbl.c.order_code).where(join_tbl.c.asset_code == "AST-9")) == "WO-901"

    # 4) Native 解绑 + 删除 on managed tables
    cleanup_run = ActionRun(
        code="ACT-FN-DEL",
        action_name="清理工单",
        action_type_code="native_crud",
        type_version="v1",
        status=ActionStatus.executing,
        source_type=SourceType.manual,
        source_label="手动",
        initiator="U010001",
        confirmer="U010001",
        idem_key="idem-crud-cleanup",
        submitted_at=clock.now(),
        params={"assetId": "AST-9", "orderId": "WO-901"},
    )
    session.add(cleanup_run)
    await session.flush()
    cleanup_def = {
        "id": "native_crud",
        "api": "native_crud",
        "name": "清理工单",
        "version": "v1",
        "targetKind": None,
        "conds": [],
        "params": [
            {"api": "assetId", "name": "设备编号", "type": "对象引用 · asset", "required": True},
            {"api": "orderId", "name": "工单号", "type": "对象引用 · work_order", "required": True},
        ],
        "writeback": {
            "kind": "local",
            "effects": [],
            "edits": [
                {
                    "op": "解绑",
                    "obj": "asset_work_order",
                    "field": json.dumps({"from": {"param": "assetId"}, "to": {"param": "orderId"}}),
                },
                {
                    "op": "删除",
                    "obj": "work_order",
                    "field": json.dumps({"target": {"param": "orderId"}}),
                },
            ],
        },
    }
    await business_edits(session, owner, cleanup_run, cleanup_def, apply=True)
    assert await session.scalar(select(join_tbl.c.id).where(join_tbl.c.asset_code == "AST-9")) is None
    assert await session.scalar(select(order_tbl.c.id).where(order_tbl.c.order_code == "WO-901")) is None


@pytest.mark.asyncio
async def test_p1_aip_logic_db_save_test_invoke_with_context_bindings(p1_runtime, client):
    from sqlalchemy import insert, select

    from app.common.sql_guard import governed_tables
    from app.modules.functions.models import FnInvocation

    session, _ = p1_runtime
    headers = {"X-Demo-As": "U010001"}
    gov = governed_tables(1, session)
    asset_tbl = next(g.table for g in gov.values() if g.object_type == "asset")
    await session.execute(
        insert(asset_tbl).values(ontology_id=1, asset_code="AST-10", name="声呐发射阵", status="告警")
    )
    await session.flush()

    llm_spec = {
        "modelUsage": "qa",
        "temperature": 0.0,
        "systemPrompt": "你是水声装备诊断助手",
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "设备编号"},
                "symptom": {"type": "string", "description": "故障现象"},
            },
            "required": ["asset_id", "symptom"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["高", "中", "低"], "description": "级别"},
                "summary": {"type": "string", "description": "结论"},
            },
            "required": ["severity", "summary"],
            "additionalProperties": False,
        },
        "contextBindings": [
            {
                "key": "asset",
                "kind": "object",
                "objectType": "asset",
                "idParam": "asset_id",
                "properties": ["name", "status"],
            }
        ],
    }
    created = await client.post(
        "/api/ontology/v1/functions",
        headers=headers,
        json={
            "name": "diagnose_sonar",
            "title": "声呐状态诊断",
            "desc": "结合本体设备上下文做结构化诊断",
            "code": "请分析设备 {{context.asset.name}}（状态 {{context.asset.status}}）：{{symptom}}",
            "runtimeMode": "llm",
            "llm": llm_spec,
        },
    )
    assert created.status_code == 201, created.text
    fn_code = created.json()["id"]

    caps = (await client.get("/api/ontology/v1/meta/capabilities", headers=headers)).json()
    fn_cap = next(item for item in caps["functions"] if item["id"] == fn_code)
    assert fn_cap["runtimeMode"] == "llm" and fn_cap["machine"]["invoke"]["path"].endswith(f"/machine/functions/{fn_code}:invoke")

    replies = [
        '{"severity": "BAD", "summary": "需要修复重试"}',
        '{"severity": "高", "summary": "声呐发射阵处于告警状态，需立即检查功放供电"}',
        '{"severity": "高", "summary": "机器调用验证通过"}',
    ]

    class StubLlm:
        def __init__(self) -> None:
            self.prompts: list[list[dict[str, str]]] = []

        async def generate_json(self, messages: list[dict[str, str]]) -> str:
            self.prompts.append(messages)
            return replies[len(self.prompts) - 1]

    stub = StubLlm()
    session.info["function_llm_client"] = stub

    tested = await client.post(
        f"/api/ontology/v1/functions/{fn_code}:test",
        headers=headers,
        json={"input": {"asset_id": "AST-10", "symptom": "功率跌落 30%"}},
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["output"] == {
        "severity": "高",
        "summary": "声呐发射阵处于告警状态，需立即检查功放供电",
    }
    rendered_user_prompt = stub.prompts[0][-1]["content"]
    assert "声呐发射阵" in rendered_user_prompt and "告警" in rendered_user_prompt and "功率跌落 30%" in rendered_user_prompt
    assert len(stub.prompts) == 2  # initial invalid enum + 1 repair retry

    key_resp = await client.post(
        "/api/admin/v1/api-keys",
        headers=headers,
        json={
            "name": "p1-llm-caller",
            "env": "测试",
            "scopes": ["functions:invoke", "objects:read"],
            "binding": {"kind": "用户", "userId": "U010001"},
            "functionTypes": [fn_code],
        },
    )
    assert key_resp.status_code == 201, key_resp.text
    secret = key_resp.json()["secret"]

    invoked = await client.post(
        f"/api/ontology/v1/machine/functions/{fn_code}:invoke",
        headers={"Authorization": f"Bearer {secret}", "X-Ontology-Id": "1"},
        json={"input": {"asset_id": "AST-10", "symptom": "通道温度偏高"}},
    )
    assert invoked.status_code == 200, invoked.text
    assert invoked.json()["output"] == {"severity": "高", "summary": "机器调用验证通过"}

    inv_list = (await client.get(f"/api/ontology/v1/functions/{fn_code}/invocations", headers=headers)).json()
    inv_rows = list(await session.scalars(select(FnInvocation).where(FnInvocation.function_code == fn_code)))
    succeeded_inv = [r for r in inv_rows if r.status == "succeeded"]
    assert len(succeeded_inv) >= 2 and inv_list["total"] >= 2
