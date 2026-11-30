"""External-system ontology creation & AI authoring via MCP (`ontology:build` scope)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select, text

from app.db.session import get_session
from app.main import app
from app.modules.admin.models import ApiKey, AuditLog, SysRole
from app.modules.ontology.models import OntologyMember, OntologyWorkspace
from app.modules.qa import mcp_tools
from tests.qa_access_support import seed_qa_access, use_transaction_local_reader

URL = "/api/qa/v1/mcp"
ADMIN = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}
BUILD_TOOLS = {
    "ontology_workspace_create",
    "ontology_build_schema",
    "ontology_build_search",
    "ontology_build_read",
    "ontology_build_inspect",
    "ontology_build_source_search",
    "ontology_build_source_read",
    "ontology_build_plan_create",
    "ontology_build_plan_get",
    "ontology_build_plan_apply",
    "ontology_build_plan_revise",
    "ontology_build_plan_verify",
    "ontology_build_plan_submit",
    "ontology_build_job_get",
    "ontology_build_definition_save",
    "ontology_build_ai_generate",
    "ontology_release_precheck",
    "ontology_release_publish",
    "builder_datasources_list",
    "builder_provision_managed_table",
    "builder_function_save",
}


@pytest.fixture
async def mcp_env(users, client, session, monkeypatch):
    from app.modules.versioning.sections import load_sections

    # Restore full real section builders for ontology authoring & release writes.
    load_sections()
    await seed_qa_access(users)
    await users.execute(
        text("UPDATE ontology_member SET role='owner' WHERE ontology_id=1 AND user_id=(SELECT id FROM sys_user WHERE code='U010001')")
    )
    await users.flush()
    client.headers["X-Ontology-Id"] = "1"
    use_transaction_local_reader(monkeypatch, session)

    async def _plain():
        yield session

    app.dependency_overrides[get_session] = _plain
    yield client, session
    app.dependency_overrides.pop(get_session, None)


async def rpc(client, method: str, params: dict | None = None, rid: int = 1, headers: dict | None = None):
    body = {
        "jsonrpc": "2.0",
        "id": rid,
        "method": method,
        **({"params": params} if params is not None else {}),
    }
    res = await client.post(URL, json=body, headers=headers or {})
    assert res.status_code == 200, res.text
    assert res.headers.get("MCP-Protocol-Version") == mcp_tools.PROTOCOL_VERSION
    return res.json()


async def call(client, name: str, args: dict | None = None, headers: dict | None = None):
    return await rpc(client, "tools/call", {"name": name, "arguments": args or {}}, headers=headers)


def unwrap(res: dict):
    out = res["result"]
    assert out["content"][0]["type"] == "text"
    return out, json.loads(out["content"][0]["text"])


async def issue_key(client, name: str, scopes: list[str], *, binding: dict | None = None, headers: dict | None = None):
    return await client.post(
        "/api/admin/v1/api-keys",
        json={
            "name": name,
            "env": "测试",
            "scopes": scopes,
            "binding": binding or {"kind": "用户", "userId": "U010001"},
        },
        headers=headers or ADMIN,
    )


async def test_ontology_build_scope_issuance_and_service_account_denial(mcp_env):
    client, session = mcp_env

    # 1. Service account cannot be granted ontology:build.
    role = await session.scalar(select(SysRole).where(SysRole.code == "R-02"))
    sa = await client.post(
        "/api/admin/v1/service-accounts",
        json={"name": "svc-mcp-build-test", "roleId": role.code, "description": "test"},
        headers=ADMIN,
    )
    assert sa.status_code == 201, sa.text
    denied_sa = await issue_key(
        client,
        "k-sa-build-denied",
        ["meta:read", "ontology:build"],
        binding={"kind": "服务账号", "serviceAccountId": sa.json()["id"]},
    )
    assert denied_sa.status_code == 403

    # 2. User-bound key without ontology:build cannot see or call any build tool.
    meta_only = await issue_key(client, "k-meta-only-mcp", ["meta:read"])
    assert meta_only.status_code == 201, meta_only.text
    meta_hdr = {"Authorization": f"Bearer {meta_only.json()['secret']}", "X-Ontology-Id": "1"}
    listed = (await rpc(client, "tools/list", headers=meta_hdr))["result"]["tools"]
    names = {t["name"] for t in listed}
    assert "ontology_workspaces_list" in names
    assert not (names & BUILD_TOOLS)

    denied_call = await call(
        client,
        "ontology_workspace_create",
        {"code": "should-fail", "name": "无权限空间"},
        headers=meta_hdr,
    )
    assert denied_call["error"]["code"] == mcp_tools.FORBIDDEN
    assert denied_call["error"]["data"] == {"required": "ontology:build"}

    # 3. User-bound key WITH ontology:build exposes full build suite (excluding governance/roles).
    build_key = await issue_key(client, "k-ext-builder", ["meta:read", "ontology:build", "objects:read"])
    assert build_key.status_code == 201, build_key.text
    build_hdr = {"Authorization": f"Bearer {build_key.json()['secret']}", "X-Ontology-Id": "1"}
    build_names = {t["name"] for t in (await rpc(client, "tools/list", headers=build_hdr))["result"]["tools"]}
    assert BUILD_TOOLS <= build_names


async def test_mcp_prompts_and_delete_session(mcp_env):
    client, _ = mcp_env

    init = await rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}, headers=ADMIN)
    caps = init["result"]["capabilities"]
    assert caps["tools"] == {"listChanged": False}
    assert caps["prompts"] == {"listChanged": False}

    prompts = (await rpc(client, "prompts/list", headers=ADMIN))["result"]["prompts"]
    assert any(p["name"] == "create_system_ontology" for p in prompts)

    got = (
        await rpc(
            client,
            "prompts/get",
            {"name": "create_system_ontology", "arguments": {"systemName": "WMS 仓储系统", "domain": "物流"}},
            headers=ADMIN,
        )
    )["result"]
    assert got["messages"][0]["role"] == "user"
    assert "WMS 仓储系统" in got["messages"][0]["content"]["text"]
    assert "ontology_workspace_create" in got["messages"][0]["content"]["text"]

    missing_arg = await rpc(
        client,
        "prompts/get",
        {"name": "create_system_ontology", "arguments": {}},
        headers=ADMIN,
    )
    assert missing_arg["error"]["code"] == mcp_tools.INVALID_PARAMS

    closed = await client.delete(URL, headers=ADMIN)
    assert closed.status_code == 204


async def test_external_ai_creates_workspace_and_builds_ontology_end_to_end(mcp_env):
    client, session = mcp_env

    created_key = await issue_key(client, "k-erp-mcp-ai", ["meta:read", "ontology:build", "objects:read"])
    assert created_key.status_code == 201, created_key.text
    key_id = created_key.json()["id"]
    hdr = {"Authorization": f"Bearer {created_key.json()['secret']}", "X-Ontology-Id": "1"}

    # 1. List workspaces before creation.
    out, ws_list = unwrap(await call(client, "ontology_workspaces_list", {}, headers=hdr))
    assert out["isError"] is False
    assert ws_list["canCreate"] is True
    assert any(w["id"] == 1 for w in ws_list["items"])

    # 2. Create dedicated workspace for external ERP system.
    out, created_ws = unwrap(
        await call(
            client,
            "ontology_workspace_create",
            {"code": "ext-erp-oms", "name": "外部 ERP 订单本体", "domain": "供应链", "description": "MCP 自动创建"},
            headers=hdr,
        )
    )
    assert out["isError"] is False
    new_oid = created_ws["id"]
    assert new_oid > 1 and created_ws["role"] == "owner" and created_ws["keyBound"] is True

    # Confirm API key ontology_ids auto-bound & audit logged.
    key_row = await session.scalar(select(ApiKey).where(ApiKey.code == key_id))
    assert key_row is not None and new_oid in key_row.ontology_ids
    audit_row = await session.scalar(select(AuditLog).where(AuditLog.action == "MCP 新建本体工作空间"))
    assert audit_row is not None and "ext-erp-oms" in audit_row.target

    # Duplicate code is cleanly rejected as tool error.
    dup_out, dup_data = unwrap(
        await call(
            client,
            "ontology_workspace_create",
            {"code": "ext-erp-oms", "name": "重复编号"},
            headers=hdr,
        )
    )
    assert dup_out["isError"] is True and dup_data["code"] == "DUPLICATE_KEY"

    # 3. Inspect schema inside new workspace (governance excluded for API key without roles:manage).
    out, schema = unwrap(await call(client, "ontology_build_schema", {"ontologyId": new_oid}, headers=hdr))
    assert out["isError"] is False
    assert schema["ontologyId"] == new_oid
    assert {"object", "relation", "metric", "action", "read_binding"} <= set(schema["targets"])
    assert "governance" not in schema["targets"]

    # 4. Create multi-step plan (Customer + Order + Relation using ${stepKey}) in the NEW workspace.
    plan_steps = [
        {
            "key": "customer",
            "target": "object",
            "patch": {
                "name": "客户",
                "api": "erp_customer",
                "desc": "外部 ERP 客户主数据",
                "properties": [
                    {"name": "客户编号", "api": "customer_id", "type": "string", "pk": True, "title": True},
                    {"name": "客户名称", "api": "customer_name", "type": "string"},
                ],
            },
        },
        {
            "key": "order",
            "target": "object",
            "patch": {
                "name": "销售订单",
                "api": "erp_order",
                "desc": "外部 ERP 订单",
                "properties": [
                    {"name": "订单号", "api": "order_id", "type": "string", "pk": True, "title": True},
                    {"name": "客户编号", "api": "customer_id", "type": "string"},
                    {"name": "订单金额", "api": "amount", "type": "decimal"},
                ],
            },
        },
        {
            "key": "order_customer",
            "target": "relation",
            "dependsOn": ["customer", "order"],
            "patch": {
                "name": "订单归属客户",
                "api": "erp_order_customer",
                "from": "${order}",
                "to": "${customer}",
                "fromProp": "customer_id",
                "toProp": "customer_id",
                "card": "N : 1",
            },
        },
    ]
    out, plan = unwrap(
        await call(
            client,
            "ontology_build_plan_create",
            {"ontologyId": new_oid, "title": "ERP 核心实体与关系", "steps": plan_steps},
            headers=hdr,
        )
    )
    assert out["isError"] is False
    plan_id = plan["id"]
    assert plan["ontologyId"] == new_oid and plan["state"] == "pending"

    # 5. Apply all steps sequentially inside the new workspace.
    out, applied = unwrap(
        await call(
            client,
            "ontology_build_plan_apply",
            {"ontologyId": new_oid, "planId": plan_id, "applyAll": True},
            headers=hdr,
        )
    )
    assert out["isError"] is False
    assert applied["state"] == "completed"
    assert applied["appliedCount"] == 3
    assert applied["stoppedReason"] == "completed"

    customer_id = next(s["receipt"]["targetId"] for s in applied["steps"] if s["key"] == "customer")
    order_id = next(s["receipt"]["targetId"] for s in applied["steps"] if s["key"] == "order")

    # 6. Verify saved definitions, inspect readiness, search & capabilities inside new workspace.
    out, verified = unwrap(
        await call(client, "ontology_build_plan_verify", {"ontologyId": new_oid, "planId": plan_id}, headers=hdr)
    )
    assert out["isError"] is False and verified["available"] is True

    out, search_new = unwrap(
        await call(client, "ontology_build_search", {"ontologyId": new_oid, "target": "object"}, headers=hdr)
    )
    assert out["isError"] is False
    assert {i["targetId"] for i in search_new["items"]} >= {customer_id, order_id}

    # Isolation check: new objects do NOT leak into workspace 1!
    out, search_default = unwrap(
        await call(client, "ontology_build_search", {"ontologyId": 1, "query": "erp_order", "target": "object"}, headers=hdr)
    )
    assert out["isError"] is False
    assert not any(i["api"] == "erp_order" for i in search_default["items"])

    out, inspected = unwrap(
        await call(client, "ontology_build_inspect", {"ontologyId": new_oid, "objectType": order_id}, headers=hdr)
    )
    assert out["isError"] is False and inspected["objectType"] == order_id

    out, read_back = unwrap(
        await call(client, "ontology_build_read", {"ontologyId": new_oid, "target": "object", "targetId": customer_id}, headers=hdr)
    )
    assert out["isError"] is False and read_back["targetId"] == customer_id

    out, caps = unwrap(
        await call(client, "capabilities_get", {"ontologyId": new_oid, "section": "objects"}, headers=hdr)
    )
    assert out["isError"] is False
    assert any(o["id"] == order_id for o in caps["items"])

    # 7. Single-definition direct save inside new workspace.
    out, saved_dim = unwrap(
        await call(
            client,
            "ontology_build_definition_save",
            {
                "ontologyId": new_oid,
                "target": "dictionary",
                "patch": {
                    "name": "订单状态字典",
                    "api": "erp_order_status",
                    "kind": "码表",
                    "values": [
                        {"key": "OPEN", "code": "OPEN", "name": "待处理"},
                        {"key": "CLOSED", "code": "CLOSED", "name": "已完成"},
                    ],
                },
            },
            headers=hdr,
        )
    )
    assert out["isError"] is False and saved_dim["targetId"]

    # 8. Plan failure recovery via ontology_build_plan_revise & re-apply.
    bad_plan_out, bad_plan = unwrap(
        await call(
            client,
            "ontology_build_plan_create",
            {
                "ontologyId": new_oid,
                "title": "修订测试",
                "steps": [
                    {
                        "key": "bad_metric",
                        "target": "metric",
                        "patch": {
                            "name": "订单总额",
                            "api": "erp_order_total",
                            "formula": "自然语言非法公式",
                        },
                    }
                ],
            },
            headers=hdr,
        )
    )
    assert bad_plan_out["isError"] is False
    bad_plan_id = bad_plan["id"]
    fail_out, failed = unwrap(
        await call(
            client,
            "ontology_build_plan_apply",
            {"ontologyId": new_oid, "planId": bad_plan_id, "applyAll": True},
            headers=hdr,
        )
    )
    assert fail_out["isError"] is False
    assert failed["state"] == "failed" and failed["stoppedReason"] == "step_failed"

    rev_out, revised = unwrap(
        await call(
            client,
            "ontology_build_plan_revise",
            {
                "ontologyId": new_oid,
                "planId": bad_plan_id,
                "stepKey": "bad_metric",
                "patch": {
                    "name": "订单总额",
                    "api": "erp_order_total",
                    "formula": f"SUM({order_id}.amount)",
                },
            },
            headers=hdr,
        )
    )
    assert rev_out["isError"] is False and revised["state"] == "pending"

    get_out, fetched = unwrap(
        await call(client, "ontology_build_plan_get", {"ontologyId": new_oid, "planId": bad_plan_id}, headers=hdr)
    )
    assert get_out["isError"] is False and fetched["id"] == bad_plan_id

    # 9. Release precheck inside new workspace returns lockVersion & quality status cleanly.
    out, precheck = unwrap(
        await call(client, "ontology_release_precheck", {"ontologyId": new_oid}, headers=hdr)
    )
    assert out["isError"] is False
    assert precheck["ontologyId"] == new_oid and isinstance(precheck["lockVersion"], int)


async def test_cross_workspace_authorization_and_ai_generate(mcp_env, monkeypatch):
    client, session = mcp_env

    # Create a workspace NOT bound to the API key.
    foreign_ws = OntologyWorkspace(code="foreign-isolated-ws", name="未授权外部空间", created_by="U010001")
    session.add(foreign_ws)
    await session.flush()
    owner_uid = await session.scalar(text("SELECT id FROM sys_user WHERE code='U010001'"))
    session.add(OntologyMember(ontology_id=foreign_ws.id, user_id=owner_uid, role="owner"))
    await session.flush()

    build_key = await issue_key(client, "k-scoped-builder", ["meta:read", "ontology:build"])
    assert build_key.status_code == 201, build_key.text
    hdr = {"Authorization": f"Bearer {build_key.json()['secret']}", "X-Ontology-Id": "1"}

    # Accessing a workspace outside key.ontology_ids is rejected.
    out, err = unwrap(
        await call(client, "ontology_build_search", {"ontologyId": foreign_ws.id}, headers=hdr)
    )
    assert out["isError"] is True and err["code"] == "NO_PERMISSION"

    # Delegating to built-in AI (`ontology_build_ai_generate`) forwards cleanly to converse().
    from app.modules.auto_ontology import build_conversation

    seen: list[tuple[int, str, bool]] = []

    async def fake_converse(body, ws_session, ws_user, *, require_plan=False, **_kw):
        seen.append((ws_user.ontology_id, body.prompt, require_plan))
        return {"message": "已生成方案", "plan": None}

    monkeypatch.setattr(build_conversation, "converse", fake_converse)
    out, gen = unwrap(
        await call(
            client,
            "ontology_build_ai_generate",
            {"prompt": "构建库存与仓库对象"},
            headers=hdr,
        )
    )
    assert out["isError"] is False
    assert gen["message"] == "已生成方案"
    assert seen == [(1, "构建库存与仓库对象", True)]


async def test_api_key_ontologies_display_and_narrow_only_policy(mcp_env):
    client, _ = mcp_env

    created_key = await issue_key(client, "k-multi-ws-narrow", ["meta:read", "ontology:build"])
    assert created_key.status_code == 201, created_key.text
    key_code = created_key.json()["id"]
    hdr = {"Authorization": f"Bearer {created_key.json()['secret']}", "X-Ontology-Id": "1"}

    # Create a second workspace via MCP so the key now spans [1, new_oid].
    out, ws = unwrap(
        await call(client, "ontology_workspace_create", {"code": "narrow-target-ws", "name": "可收窄空间"}, headers=hdr)
    )
    assert out["isError"] is False
    new_oid = ws["id"]

    detail = (await client.get(f"/api/admin/v1/api-keys/{key_code}", headers=ADMIN)).json()
    assert detail["ontologyIds"] == [1, new_oid]
    assert {o["id"]: o["name"] for o in detail["ontologies"]}[new_oid] == "可收窄空间"

    # Widening ontologyIds is rejected with 403.
    widen = await client.patch(
        f"/api/admin/v1/api-keys/{key_code}",
        json={"version": detail["version"], "ontologyIds": [1, new_oid, 99999]},
        headers=ADMIN,
    )
    assert widen.status_code == 403

    # Narrowing ontologyIds to [1] succeeds and blocks subsequent access to new_oid.
    narrowed = await client.patch(
        f"/api/admin/v1/api-keys/{key_code}",
        json={"version": detail["version"], "ontologyIds": [1]},
        headers=ADMIN,
    )
    assert narrowed.status_code == 200 and narrowed.json()["ontologyIds"] == [1]

    blocked_out, blocked_err = unwrap(
        await call(client, "ontology_build_search", {"ontologyId": new_oid}, headers=hdr)
    )
    assert blocked_out["isError"] is True and blocked_err["code"] == "NO_PERMISSION"


async def test_mcp_source_inspection_async_jobs_and_cross_workspace_actions(mcp_env, monkeypatch):
    client, _ = mcp_env

    key_res = await issue_key(
        client, "k-mcp-full-ops", ["meta:read", "ontology:build", "objects:read", "actions:execute"]
    )
    assert key_res.status_code == 201, key_res.text
    hdr = {"Authorization": f"Bearer {key_res.json()['secret']}", "X-Ontology-Id": "1"}

    # Source search & source read forward cleanly through build_sources.
    from app.modules.auto_ontology import build_sources

    async def fake_source_search(_s, ws_user, query="", cursor=None, limit=10):
        return {"items": [{"datasourceId": "DS-1", "schema": "public", "table": "orders"}], "nextCursor": None, "query": query}

    async def fake_source_def(_s, ws_user, ds_id, schema, table, offset=0, limit=50):
        return {"datasourceId": ds_id, "schema": schema, "table": table, "columns": [{"name": "id", "type": "text"}]}

    monkeypatch.setattr(build_sources, "source_search", fake_source_search)
    monkeypatch.setattr(build_sources, "source_definition", fake_source_def)

    out, s_res = unwrap(await call(client, "ontology_build_source_search", {"query": "orders"}, headers=hdr))
    assert out["isError"] is False and s_res["items"][0]["table"] == "orders"

    out, d_res = unwrap(
        await call(
            client,
            "ontology_build_source_read",
            {"datasourceId": "DS-1", "schema": "public", "table": "orders"},
            headers=hdr,
        )
    )
    assert out["isError"] is False and d_res["columns"][0]["name"] == "id"

    # Cross-workspace generic action tools validate params and forward X-Ontology-Id & Idempotency-Key.
    forwarded: list[tuple[str, str, dict | None, dict | None, int | None]] = []

    async def fake_forward(_c, method, path, body, extra=None, *, ontology_id=None):
        forwarded.append((method, path, body, extra, ontology_id))
        return {"runId": "ACT-20261123-0001", "status": "成功"}

    monkeypatch.setattr(mcp_tools, "_forward", fake_forward)

    bad_idem = await call(
        client, "ontology_action_execute", {"actionId": "AT-1", "idempotencyKey": "bad key!"}, headers=hdr
    )
    assert bad_idem["error"]["code"] == mcp_tools.INVALID_PARAMS

    out, exec_res = unwrap(
        await call(
            client,
            "ontology_action_execute",
            {"ontologyId": 42, "actionId": "AT-1", "objKind": "order", "params": {"amount": 10}, "idempotencyKey": "idem-001"},
            headers=hdr,
        )
    )
    assert out["isError"] is False and exec_res["runId"] == "ACT-20261123-0001"
    assert forwarded[-1][0] == "POST" and forwarded[-1][1].endswith("/machine/actions/AT-1:execute")
    assert forwarded[-1][3] == {"Idempotency-Key": "idem-001"} and forwarded[-1][4] == 42

    out, run_res = unwrap(
        await call(client, "ontology_action_run_get", {"ontologyId": 42, "runId": "ACT-20261123-0001"}, headers=hdr)
    )
    assert out["isError"] is False and forwarded[-1][0] == "GET" and forwarded[-1][4] == 42


async def test_incremental_working_snapshot_skips_untouched_sections(monkeypatch):
    from app.modules.versioning.sections import SectionSnapshotProvider, isolated_sections
    from app.modules.versioning.service import VersioningService

    calls: list[str] = []

    class _FakeSection:
        def __init__(self, section: str, payload: dict):
            self.section = section
            self._payload = payload

        async def build_section(self, session, base, change_order_ids):
            calls.append(self.section)
            return dict(self._payload)

        def seed_section(self, ver, ctx):
            return dict(self._payload)

    async def fake_get_snapshot(_self, _session, _ver):
        return {"objectTypes": {"old": 1}, "metrics": {"m1": {"v": 1}}}

    monkeypatch.setattr(VersioningService, "get_snapshot", fake_get_snapshot)

    with isolated_sections(
        _FakeSection("objectTypes", {"new": 2}),
        _FakeSection("metrics", {"m1": {"v": 999}}),
    ):
        provider = SectionSnapshotProvider()
        snap = await provider.build_snapshot(None, "v2026.11.1", ["CR-1"], sections={"objectTypes"})
        assert calls == ["objectTypes"]
        assert snap == {"objectTypes": {"new": 2}, "metrics": {"m1": {"v": 1}}}

        # Full formal rebuild (sections=None) rebuilds every section.
        calls.clear()
        full_snap = await provider.build_snapshot(None, "v2026.11.1", ["CR-1"], sections=None)
        assert set(calls) == {"objectTypes", "metrics"}
        assert full_snap == {"objectTypes": {"new": 2}, "metrics": {"m1": {"v": 999}}}

