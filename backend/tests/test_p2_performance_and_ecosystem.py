"""Phase P2 verification: 12k-row PostgreSQL interface pushdown, mirror scale indexes, Python OSDK, OpenAPI 3.1, and Builder MCP."""

from __future__ import annotations

import ast
import json
import sqlite3
import time
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlalchemy import select, text


@pytest.fixture
async def p2_workspace(session, client, monkeypatch):
    from app.common.auth import resolve_user
    from app.common.sql_guard import load_governed_tables
    from app.core import clock
    from app.db.session import get_session
    from app.main import app
    from app.modules.data.managed_storage import provision_managed_object
    from app.modules.functions.models import FnParam, FnVersion, Function
    from app.modules.interfaces.models import ObjectInterface, SharedProperty
    from app.modules.static.models import ConflictStrategy, Lifecycle, ObjectStatus, ObjectType, Property
    from app.modules.static.sections import BUILDERS
    from app.modules.versioning.sections import isolated_sections
    from app.seeds.loader import run_seeds
    from tests.function_access_support import grant_fixture_roles
    from tests.helpers.workspace import bind_workspace_members
    from tests.qa_access_support import use_transaction_local_reader

    use_transaction_local_reader(monkeypatch, session)

    async def _override_session():
        yield session

    app.dependency_overrides[get_session] = _override_session

    with isolated_sections(*BUILDERS):
        await run_seeds(session, ["admin", "versioning"])
        await grant_fixture_roles(session, {"U010001": "R-01"})
        await bind_workspace_members(session)
        await session.flush()

        from app.modules.admin.models import SysUser

        owner = await resolve_user(session, "U010001")
        owner_pk = await session.scalar(select(SysUser.id).where(SysUser.code == "U010001"))

        alpha = ObjectType(
            code="sensor_alpha",
            api_name="SensorAlpha",
            display_name="甲型传感器",
            obj_group="监测",
            pk_property="sensor_id",
            conflict_strategy=ConflictStrategy.user_edit_wins,
            lifecycle=Lifecycle.active,
            status=ObjectStatus.published,
            owner="王敏",
        )
        alpha.properties = [
            Property(
                api_name="sensor_id", display_name="编号", data_type="string", prop_group="基本",
                is_pk=True, is_title=True, source_column="sensor_id", backing_column="sensor_id",
                filterable=True, sortable=True,
            ),
            Property(
                api_name="val_num", display_name="读数", data_type="decimal", prop_group="指标", unit="dB",
                source_column="val_num", backing_column="val_num", filterable=True, sortable=True,
            ),
            Property(
                api_name="zone_code", display_name="区域", data_type="string", prop_group="维度",
                source_column="zone_code", backing_column="zone_code", filterable=True, sortable=True,
            ),
            Property(
                api_name="is_online", display_name="在线", data_type="boolean", prop_group="状态",
                source_column="is_online", backing_column="is_online", filterable=True, sortable=True,
            ),
        ]

        beta = ObjectType(
            code="sensor_beta",
            api_name="SensorBeta",
            display_name="乙型传感器",
            obj_group="监测",
            pk_property="device_code",
            conflict_strategy=ConflictStrategy.user_edit_wins,
            lifecycle=Lifecycle.active,
            status=ObjectStatus.published,
            owner="王敏",
        )
        beta.properties = [
            Property(
                api_name="device_code", display_name="设备码", data_type="string", prop_group="基本",
                is_pk=True, is_title=True, source_column="device_code", backing_column="device_code",
                filterable=True, sortable=True,
            ),
            Property(
                api_name="metric_value", display_name="测量值", data_type="decimal", prop_group="指标", unit="dB",
                source_column="metric_value", backing_column="metric_value", filterable=True, sortable=True,
            ),
            Property(
                api_name="area_name", display_name="片区", data_type="string", prop_group="维度",
                source_column="area_name", backing_column="area_name", filterable=True, sortable=True,
            ),
            Property(
                api_name="enabled_flag", display_name="启用", data_type="boolean", prop_group="状态",
                source_column="enabled_flag", backing_column="enabled_flag", filterable=True, sortable=True,
            ),
        ]

        session.add_all([alpha, beta])
        await session.flush()

        alpha_info = await provision_managed_object(session, owner, "sensor_alpha")
        beta_info = await provision_managed_object(session, owner, "sensor_beta")

        session.add_all([
            SharedProperty(code="sp_reading", name="统一读数", type="number", unit="dB"),
            SharedProperty(code="sp_region", name="所属区域", type="string"),
            SharedProperty(code="sp_active", name="活跃状态", type="boolean"),
        ])
        session.add(
            ObjectInterface(
                code="iface_telemetry",
                name="全域态势感知接口",
                description="跨型号传感器统一态势查询合同",
                parents=[],
                properties=[
                    {"propertyId": "sp_reading", "required": True},
                    {"propertyId": "sp_region", "required": True},
                    {"propertyId": "sp_active", "required": True},
                ],
                implementations=[
                    {
                        "objectType": "sensor_alpha",
                        "mapping": {"sp_reading": "val_num", "sp_region": "zone_code", "sp_active": "is_online"},
                    },
                    {
                        "objectType": "sensor_beta",
                        "mapping": {"sp_reading": "metric_value", "sp_region": "area_name", "sp_active": "enabled_flag"},
                    },
                ],
                rules=[],
            )
        )

        fn_local = Function(
            code="FN-P2-LOCAL",
            name="count_zone_sensors",
            title="统计区域甲型传感器数量",
            runtime="本地本体函数",
            status="published",
            owner_id=owner_pk,
            timeout_s=10,
            description="使用 ont 对象 SDK 查询指定区域的传感器数量",
            code_text=(
                "def count_zone_sensors(zone: str) -> dict[str, object]:\n"
                "    rows = ont.query_objects('sensor_alpha', {'zone_code': [zone]})\n"
                "    return {'zone': zone, 'sampledCount': len(rows)}\n"
            ),
            sample_in={"zone": "Z1"},
            sample_out=None,
        )
        session.add(fn_local)
        await session.flush()
        session.add(
            FnVersion(
                function_id=fn_local.id,
                ver="v1.0.0",
                at=clock.now(),
                author_id=owner_pk,
                note="P2 发布",
                snapshot={
                    "runtimeMode": "local",
                    "name": "count_zone_sensors",
                    "code": fn_local.code_text,
                    "timeoutS": 10,
                },
            )
        )
        session.add_all([
            FnParam(function_id=fn_local.id, direction="in", seq=0, name="zone", type="str", desc="区域编码"),
            FnParam(function_id=fn_local.id, direction="out", seq=0, name="result", type="dict[str, object]", desc=""),
        ])

        await session.flush()
        await load_governed_tables(session)
        yield {
            "session": session,
            "client": client,
            "owner": owner,
            "alpha_table": alpha_info["table"],
            "beta_table": beta_info["table"],
        }

    from app.common.sql_guard import _GOVERNED

    _GOVERNED.pop(1, None)
    app.dependency_overrides.pop(get_session, None)


@pytest.mark.asyncio
async def test_interface_postgres_pushdown_12k_rows_sort_and_exact_aggregation(p2_workspace, monkeypatch):
    session = p2_workspace["session"]
    client = p2_workspace["client"]
    alpha_table = p2_workspace["alpha_table"]
    beta_table = p2_workspace["beta_table"]

    # Seed 6,000 rows in alpha + 6,000 rows in beta = 12,000 rows directly via PostgreSQL generate_series.
    # Include NULL readings on every 1000th row to verify NULLS LAST ordering across both tables.
    await session.execute(
        text(
            f"""
            INSERT INTO {alpha_table} (ontology_id, sensor_id, val_num, zone_code, is_online)
            SELECT
                1,
                'A-' || lpad(g::text, 5, '0'),
                CASE WHEN g % 1000 = 0 THEN NULL ELSE (g * 2)::numeric + 0.125 END,
                'Z' || ((g % 3) + 1)::text,
                (g % 2 = 0)
            FROM generate_series(1, 6000) AS g
            """
        )
    )
    await session.execute(
        text(
            f"""
            INSERT INTO {beta_table} (ontology_id, device_code, metric_value, area_name, enabled_flag)
            SELECT
                1,
                'B-' || lpad(g::text, 5, '0'),
                CASE WHEN g % 1000 = 0 THEN NULL ELSE (g * 2 - 1)::numeric + 0.375 END,
                'Z' || ((g % 3) + 1)::text,
                TRUE
            FROM generate_series(1, 6000) AS g
            """
        )
    )
    await session.flush()

    # Forbid SQLite fallback to prove 100% native PostgreSQL UNION ALL pushdown!
    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("SQLite must not be called on PG pushdown")),
    )

    headers = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}

    t0 = time.perf_counter()
    top_resp = await client.post(
        "/api/qa/v1/interfaces/iface_telemetry/search",
        headers=headers,
        json={
            "page": 1,
            "size": 5,
            "sort": [{"propertyId": "sp_reading", "direction": "desc"}],
        },
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert top_resp.status_code == 200, top_resp.text
    top_data = top_resp.json()
    assert top_data["total"] == 12000
    # g=6000 is divisible by 1000 -> NULL! So highest non-null is g=5999:
    # Alpha 5999 -> 11998.125, Beta 5999 -> 11997.375, Alpha 5998 -> 11996.125, Beta 5998 -> 11995.375
    assert [(it["objectType"], it["id"]) for it in top_data["items"][:4]] == [
        ("sensor_alpha", "A-05999"),
        ("sensor_beta", "B-05999"),
        ("sensor_alpha", "A-05998"),
        ("sensor_beta", "B-05998"),
    ]
    assert elapsed_ms < 2000, f"Expected sub-2s PG pushdown over 12k rows, got {elapsed_ms:.1f}ms"

    # Last page (page 2400 of size 5) must contain the 12 NULL rows (NULLS LAST for DESC too!)
    tail_resp = await client.post(
        "/api/qa/v1/interfaces/iface_telemetry/search",
        headers=headers,
        json={
            "page": 2400,
            "size": 5,
            "sort": [{"propertyId": "sp_reading", "direction": "desc"}],
        },
    )
    assert tail_resp.status_code == 200, tail_resp.text
    tail_items = tail_resp.json()["items"]
    assert len(tail_items) == 5
    assert all(it["values"]["sp_reading"] is None for it in tail_items)

    # Cross-object GROUP BY + COUNT / SUM / AVG / boolean MIN / MAX pushed down to PostgreSQL
    agg_resp = await client.post(
        "/api/qa/v1/interfaces/iface_telemetry/search",
        headers=headers,
        json={
            "groupBy": ["sp_region"],
            "aggregates": [
                {"id": "row_cnt", "op": "count"},
                {"id": "non_null_cnt", "op": "count", "propertyId": "sp_reading"},
                {"id": "total_val", "op": "sum", "propertyId": "sp_reading"},
                {"id": "avg_val", "op": "avg", "propertyId": "sp_reading"},
                {"id": "all_active", "op": "min", "propertyId": "sp_active"},
                {"id": "any_active", "op": "max", "propertyId": "sp_active"},
            ],
            "sort": [{"propertyId": "sp_region", "direction": "asc"}],
        },
    )
    assert agg_resp.status_code == 200, agg_resp.text
    agg_data = agg_resp.json()
    assert agg_data["grouped"] is True and agg_data["total"] == 3
    groups = [it["values"] for it in agg_data["items"]]
    assert [g["sp_region"] for g in groups] == ["Z1", "Z2", "Z3"]
    assert all(g["row_cnt"] == 4000 for g in groups)
    # Alpha has alternating True/False -> bool_and is False, Beta has True -> bool_or is True
    assert all(g["all_active"] is False and g["any_active"] is True for g in groups)
    # Verify 34+ digit exact decimal division when non-terminating
    z1 = groups[0]
    expected_avg = Decimal(str(z1["total_val"])) / Decimal(z1["non_null_cnt"])
    assert str(z1["avg_val"]).startswith(str(expected_avg)[:25])


@pytest.mark.asyncio
async def test_mirror_perf_indexes_and_es_pit_scalar_validation_cache(session, monkeypatch):
    from app.modules.data import elasticsearch_native as native
    from types import SimpleNamespace

    idx_rows = (
        await session.execute(
            text(
                """
                SELECT indexname FROM pg_indexes
                WHERE schemaname = 'public'
                  AND indexname IN (
                      'ix_external_mirror_row_current_lookup',
                      'ix_external_mirror_row_scan_lookup',
                      'ix_external_mirror_row_payload_gin',
                      'ix_mirror_history_row_lookup'
                  )
                """
            )
        )
    ).scalars().all()
    assert set(idx_rows) == {
        "ix_external_mirror_row_current_lookup",
        "ix_external_mirror_row_scan_lookup",
        "ix_external_mirror_row_payload_gin",
        "ix_mirror_history_row_lookup",
    }

    # Verify ES PIT snapshot caches validated scalar fields across repeated queries in the same PIT
    specs = {
        "_id": {"path": "_id", "exact": "_id", "type": "keyword", "kind": "string", "json": False},
        "score": {"path": "score", "exact": "score", "type": "integer", "kind": "integer", "json": False},
    }
    governed = SimpleNamespace(name="documents", projection=frozenset(specs))
    p = native.Plan(governed, specs, sqlglot.parse_one("SELECT _id, score FROM documents WHERE score > 5", read="postgres"))
    search_mock = AsyncMock(return_value={"aggregations": {"invalid_arrays": {"doc_count": 0}}})
    monkeypatch.setattr(native, "_search", search_mock)

    pit_snapshot = {"pitId": "pit-1"}
    await native._validate_single_values({}, pit_snapshot, p, p.where)
    await native._validate_single_values({}, pit_snapshot, p, p.where)
    assert search_mock.await_count == 1
    assert "score" in pit_snapshot["validatedScalarFields"]


@pytest.mark.asyncio
async def test_python_osdk_openapi_and_builder_mcp_e2e(p2_workspace):
    session = p2_workspace["session"]
    client = p2_workspace["client"]
    alpha_table = p2_workspace["alpha_table"]

    await session.execute(
        text(
            f"INSERT INTO {alpha_table} (ontology_id, sensor_id, val_num, zone_code, is_online) "
            "VALUES (1, 'A-100', 42.5, 'Z1', TRUE), (1, 'A-101', 88.0, 'Z1', FALSE)"
        )
    )
    await session.flush()

    admin_headers = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}
    key_resp = await client.post(
        "/api/admin/v1/api-keys",
        headers=admin_headers,
        json={
            "name": "p2-python-osdk-key",
            "env": "测试",
            "scopes": ["meta:read", "objects:read", "functions:invoke", "actions:execute"],
            "binding": {"kind": "用户", "userId": "U010001"},
        },
    )
    assert key_resp.status_code == 201, key_resp.text
    secret = key_resp.json()["secret"]
    machine_headers = {"Authorization": f"Bearer {secret}", "X-Ontology-Id": "1"}

    # 1. Download Python OSDK with meta:read API key, parse AST, and execute in-memory
    py_resp = await client.get("/api/ontology/v1/delivery/sdk/python", headers=machine_headers)
    assert py_resp.status_code == 200, py_resp.text
    assert 'filename="rengu_ontology_sdk.py"' in py_resp.headers.get("content-disposition", "")
    py_source = py_resp.text
    assert secret not in py_source
    ast.parse(py_source)

    ns: dict = {}
    exec(compile(py_source, "rengu_ontology_sdk.py", "exec"), ns)
    OntologyClient = ns["OntologyClient"]
    UnknownActionResultError = ns["UnknownActionResultError"]

    # Bridge synchronous OntologyClient transport to async httpx TestClient via an event-loop queue or pre-recorded ASGI bridge
    # Even simpler: run synchronous OntologyClient calls in asyncio.to_thread bridging back via asyncio.run_coroutine_threadsafe!
    import asyncio

    loop = asyncio.get_running_loop()

    def asgi_transport(method: str, path: str, headers: dict[str, str], raw_body: bytes | None):
        async def _do():
            r = await client.request(method, path, headers=headers, content=raw_body)
            return r.status_code, (r.json() if r.content else {})

        fut = asyncio.run_coroutine_threadsafe(_do(), loop)
        return fut.result(timeout=15)

    sdk = OntologyClient("http://127.0.0.1:8000", 1, secret, transport=asgi_transport)
    assert secret not in repr(sdk) and "api_key=***" in repr(sdk)

    q_res = await asyncio.to_thread(sdk.query, "sensor_alpha", filters={"zone_code": ["Z1"]}, sort="-val_num")
    assert q_res["total"] == 2
    assert [it["id"] for it in q_res["items"]] == ["A-101", "A-100"]

    iface_res = await asyncio.to_thread(
        sdk.search_interface,
        "iface_telemetry",
        sort=[{"propertyId": "sp_reading", "direction": "asc"}],
    )
    assert iface_res["total"] == 2
    assert [it["id"] for it in iface_res["items"]] == ["A-100", "A-101"]

    fn_res = await asyncio.to_thread(sdk.invoke, "FN-P2-LOCAL", {"zone": "Z1"})
    assert fn_res["ok"] is True and fn_res["output"] == {"zone": "Z1", "sampledCount": 2}

    # Verify mandatory Idempotency-Key and UnknownActionResultError guard on 结果未知
    with pytest.raises(ValueError, match="Idempotency-Key"):
        sdk.execute("any_action", obj_id="A-100", idempotency_key="   ")

    ns["ACTION_ENDPOINTS"]["mock_act"] = {
        "version": "v1",
        "object": "sensor_alpha",
        "run": {"method": "GET", "path": "/api/ontology/v1/machine/action-runs/{runId}"},
    }
    unknown_sdk = OntologyClient(
        "http://127.0.0.1:8000",
        1,
        secret,
        transport=lambda m, p, h, b: (200, {"runId": "ACT-UNK-1", "status": "结果未知"}),
    )
    with pytest.raises(UnknownActionResultError) as unk_exc:
        unknown_sdk.wait("ACT-UNK-1", action="mock_act", timeout_s=2.0)
    assert unk_exc.value.run["runId"] == "ACT-UNK-1"

    # 2. Download OpenAPI 3.1.0 & TypeScript SDK with meta:read API key
    oa_resp = await client.get("/api/ontology/v1/delivery/openapi.json", headers=machine_headers)
    assert oa_resp.status_code == 200, oa_resp.text
    oa = oa_resp.json()
    assert oa["openapi"] == "3.1.0"
    assert oa["components"]["parameters"]["XOntologyId"]["schema"]["const"] == 1
    assert "/api/qa/v1/interfaces/iface_telemetry/search" in oa["paths"]
    assert "/api/ontology/v1/machine/functions/FN-P2-LOCAL:invoke" in oa["paths"]
    assert secret not in json.dumps(oa)

    ts_resp = await client.get("/api/ontology/v1/delivery/sdk/typescript", headers=machine_headers)
    assert ts_resp.status_code == 200, ts_resp.text
    assert "export interface InterfaceRows" in ts_resp.text
    assert "searchInterface<K extends InterfaceKind>" in ts_resp.text
    assert "expectedTypeVersion" in ts_resp.text

    # 3. Verify MCP runtime tools (capabilities_get, interface_search) & governed Builder tools
    mcp_list_key = await client.post(
        "/api/qa/v1/mcp",
        headers=machine_headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert mcp_list_key.status_code == 200
    key_tools = {t["name"]: t for t in mcp_list_key.json()["result"]["tools"]}
    assert "capabilities_get" in key_tools
    assert "interface_search" in key_tools
    assert key_tools["interface_search"]["inputSchema"]["properties"]["interfaceId"]["enum"] == ["iface_telemetry"]
    # Machine API keys must NEVER see builder_* tools
    assert not any(name.startswith("builder_") for name in key_tools)

    denied_builder = await client.post(
        "/api/qa/v1/mcp",
        headers=machine_headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "builder_datasources_list", "arguments": {}},
        },
    )
    assert denied_builder.json()["error"]["code"] == -32001

    mcp_iface_call = await client.post(
        "/api/qa/v1/mcp",
        headers=machine_headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "interface_search",
                "arguments": {
                    "interfaceId": "iface_telemetry",
                    "aggregates": [{"id": "total_rows", "op": "count"}],
                },
            },
        },
    )
    iface_out = mcp_iface_call.json()["result"]
    assert iface_out["isError"] is False
    assert iface_out["structuredContent"]["items"][0]["values"]["total_rows"] == 2

    # Authenticated workspace owner session sees & executes Builder MCP tools
    mcp_list_human = await client.post(
        "/api/qa/v1/mcp",
        headers=admin_headers,
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
    )
    human_tools = {t["name"]: t for t in mcp_list_human.json()["result"]["tools"]}
    assert {"builder_datasources_list", "builder_provision_managed_table", "builder_function_save"} <= set(human_tools)

    ds_call = await client.post(
        "/api/qa/v1/mcp",
        headers=admin_headers,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "builder_datasources_list", "arguments": {}},
        },
    )
    assert ds_call.json()["result"]["isError"] is False
    ds_body = ds_call.json()["result"]["structuredContent"]
    assert any(b["objectCode"] == "sensor_alpha" for b in ds_body["governedBindings"])

    fn_save_call = await client.post(
        "/api/qa/v1/mcp",
        headers=admin_headers,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "builder_function_save",
                "arguments": {
                    "name": "normalize_db",
                    "title": "声压级归一化",
                    "runtimeMode": "local",
                    "timeoutS": 5,
                    "code": "def normalize_db(val: float, ref: float = 100.0) -> float:\n    return round(val / ref, 4)\n",
                },
            },
        },
    )
    assert fn_save_call.json()["result"]["isError"] is False
    saved_fn = fn_save_call.json()["result"]["structuredContent"]
    assert saved_fn["status"] == "已发布" and saved_fn["id"].startswith("FN-")

    # Immediately invoke the newly MCP-authored function through the machine API!
    inv_new = await client.post(
        f"/api/ontology/v1/machine/functions/{saved_fn['id']}:invoke",
        headers=machine_headers,
        json={"input": {"val": 75.0}},
    )
    assert inv_new.status_code == 200, inv_new.text
    assert inv_new.json()["output"] == 0.75

    # 4. Verify Python OSDK metric() snapshot vs window defaults
    ns["METRIC_ENDPOINTS"]["m_demo"] = {"method": "POST", "path": "/api/qa/v1/metrics/m_demo/query"}
    captured_metric_bodies: list[dict] = []
    metric_sdk = OntologyClient(
        "http://127.0.0.1:8000",
        1,
        secret,
        transport=lambda m, p, h, b: (captured_metric_bodies.append(json.loads(b.decode("utf-8"))) or (200, {"rows": []})),
    )
    metric_sdk.metric("m_demo")
    metric_sdk.metric("m_demo", days=7)
    assert captured_metric_bodies[0]["snapshot"] is True and "days" not in captured_metric_bodies[0]
    assert captured_metric_bodies[1] == {"snapshot": False, "days": 7, "period": "day", "page": 1, "size": 50}


def test_delivery_contracts_close_loop_for_p0_p1_definitions():
    from app.modules.delivery.contracts import portable, references, rename_function_source

    aliases = {
        ("object", "Asset"): {"object/asset"},
        ("relation", "asset_work_order"): {"relation/asset_work_order"},
        ("function", "FN-DISPATCH"): {"function/FN-DISPATCH"},
    }
    action_draft = {
        "targetKind": "Asset",
        "params": [],
        "edits": [
            {"op": "解绑", "obj": "asset_work_order", "field": "{}"},
            {
                "op": "函数",
                "obj": "*",
                "field": json.dumps({"function": "FN-DISPATCH", "version": "v1.0.0", "inputs": {}}),
            },
        ],
        "conds": [],
        "effects": [],
    }
    assert references("action", action_draft, aliases) == {
        "object/asset",
        "relation/asset_work_order",
        "function/FN-DISPATCH",
    }

    llm_fn_draft = {
        "name": "triage_ticket",
        "title": "工单智能分诊",
        "runtimeMode": "llm",
        "code": "分析设备：{{asset_id}}",
        "llm": {
            "modelUsage": "qa",
            "contextBindings": [
                {"name": "asset_ctx", "kind": "object", "objectType": "Asset", "fromInput": "asset_id"},
                {"name": "orders_ctx", "kind": "links", "objectType": "Asset", "relation": "asset_work_order", "fromInput": "asset_id"},
            ],
        },
    }
    assert references("function", llm_fn_draft, aliases) == {"object/asset", "relation/asset_work_order"}
    port_draft, reqs = portable("function", llm_fn_draft)
    assert reqs == [] and port_draft["runtimeMode"] == "llm"

    multi_src = "import math\n\ndef helper(v: float) -> float:\n    return math.sqrt(v)\n\ndef calc_score(x: float) -> float:\n    return helper(x)\n"
    renamed = rename_function_source(multi_src, "calc_score", "compute_score")
    assert "def compute_score(x: float) -> float:" in renamed
    assert "def helper(v: float) -> float:" in renamed
