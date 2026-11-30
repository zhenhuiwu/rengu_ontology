"""Permanent adversarial regression tests for Deep Red-Team Audit (RT-C1..RT-C11 & RT-H1..RT-H10)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.common.auth import CurrentUser
from app.core.errors import AppError
from app.main import app as fastapi_app
from app.modules.automation import runner as auto_runner
from app.modules.automation.plan import Plan
from app.modules.data.dynamic_pointer import _enforce_allowed_pattern_within_ceilings
from app.modules.data.iotdb_source import build_iotdb_sql, normalize_iotdb_response
from app.modules.functions.derived_props import (
    is_shared_cache_eligible,
    parse_derivation_spec,
    unpack_cached_value,
)
from app.modules.functions.logic_flow import execute_logic_flow
from app.modules.integration.models import ExtSystemStatus
from app.modules.integration.protocol_transports import (
    execute_action_prefetches,
    execute_connector_operation,
)
from app.modules.models.models import ModelEndpoint, ModelRoute
from app.modules.qa import page_execution, wakeup
from app.modules.qa.models import CardViz
from app.modules.static.metric_systems import _parse_eval_window, _resolve_preview_viewer


def _make_user(
    *,
    uid: str = "viewer1",
    func: dict[str, str] | None = None,
    ontology_role: str | None = "viewer",
    api_scopes: tuple[str, ...] | None = None,
    row_filters: dict[str, dict | None] | None = None,
) -> CurrentUser:
    return CurrentUser(
        id=uid,
        name=uid,
        func=func or {},
        roles=("viewer",),
        is_ontology_admin=False,
        ontology_id=1,
        ontology_role=ontology_role,
        row_filters=row_filters or {},
        api_scopes=api_scopes,
    )


def test_rt_c6_mcp_connector_routes_not_shadowed_by_ext_systems_id():
    """POST /api/data/v1/ext-systems/{sys_code}:discover-mcp-tools and :import-mcp-tools precede /{sys_id}."""
    paths = list(fastapi_app.openapi()["paths"].keys())
    catch_all = "/api/data/v1/ext-systems/{sys_id}"
    assert catch_all in paths
    catch_all_idx = paths.index(catch_all)
    for target in (
        "/api/data/v1/ext-systems/{sys_code}:discover-mcp-tools",
        "/api/data/v1/ext-systems/{sys_code}:import-mcp-tools",
    ):
        assert target in paths, f"Missing route {target}"
        assert paths.index(target) < catch_all_idx, f"{target} is shadowed by {catch_all}!"


def test_orm_platform_scoped_models_allow_null_ontology_id():
    """ModelEndpoint and ModelRoute must keep ontology_id nullable=True with no server_default."""
    for cls in (ModelEndpoint, ModelRoute):
        col = cls.__table__.c.ontology_id
        assert col.nullable is True, f"{cls.__name__}.ontology_id must be nullable for platform scope"
        assert col.server_default is None, f"{cls.__name__}.ontology_id must not force session ontology_id"


def test_rt_h9_quarter_eval_window_supported():
    """_parse_eval_window must parse period='quarter' / '90d' / '近一季度' cleanly."""
    for raw in ("quarter", "90d", "近一季度", "近90天"):
        snapshot, eval_period, eval_days = _parse_eval_window(raw, None)
        assert snapshot is False
        assert eval_period == "month"
        assert eval_days == 90


@pytest.mark.asyncio
async def test_rt_c7_metric_systems_preview_as_requires_roles_manage():
    """Low-privilege user passing ?previewAs=admin must be rejected with 403."""
    low_user = _make_user(func={"metrics": "view"})
    ctx = SimpleNamespace(preview_as="admin")
    with pytest.raises(AppError) as exc_info:
        await _resolve_preview_viewer(None, low_user, ctx)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 403


def test_rt_c11_iotdb_columnar_null_timestamps_table_dataset_and_bool_sql():
    """IoTDB parser handles columnar null timestamps, 2.0 Table dataset, bool filters, and dedup time."""
    col_resp = {
        "expressions": ["Database", "TTL"],
        "timestamps": None,
        "values": [["root.factory", "root.line2"], ["INF", "3600"]],
    }
    norm = normalize_iotdb_response(col_resp, "SHOW DATABASES")
    assert norm["columns"] == ["Database", "TTL"]
    assert norm["rows"] == [
        {"Database": "root.factory", "TTL": "INF"},
        {"Database": "root.line2", "TTL": "3600"},
    ]

    table_resp = {
        "column_names": ["time", "device_id", "temp"],
        "dataset": [[1700000000000, "D-01", 42.5], [1700000060000, "D-01", 43.1]],
    }
    norm2 = normalize_iotdb_response(table_resp, "SELECT * FROM telemetry_events")
    assert len(norm2["rows"]) == 2
    assert norm2["rows"][0]["temp"] == 42.5
    assert [p["ts"] for p in norm2["series"]["temp"]] == [1700000000000, 1700000060000]
    assert [p["value"] for p in norm2["series"]["temp"]] == [42.5, 43.1]

    sql = build_iotdb_sql(
        model="table",
        path_or_table="telemetry_events",
        measurements=[],
        mode="raw_points",
        agg="AVG",
        start_ms=1700000000000,
        end_ms=1700003600000,
        interval=None,
        tag_filters={"is_active": True, "severity": 2},
        limit=10,
    )
    assert "SELECT time, *" not in sql.upper()
    assert "SELECT *" in sql.upper()
    assert "is_active = true" in sql
    assert "severity = 2" in sql


def test_rt_h8_dynamic_pointer_ceiling_blocks_wildcard_escape():
    """Caller-supplied allowedPattern='*' must be rejected when datasource defines a narrower ceiling."""
    with pytest.raises(AppError) as exc_info:
        _enforce_allowed_pattern_within_ceilings("*", ["root.factory.**"], "iotdb_device")
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "POINTER_OUT_OF_DS_SCOPE"

    _enforce_allowed_pattern_within_ceilings("root.factory.line1.*", ["root.factory.**"], "iotdb_device")


def test_rt_c5_derived_props_spec_unpack_and_rls_cache_eligibility():
    """Derived props accept cacheMode/mode, honor enabled=False, unpack envelopes, and gate shared cache."""
    assert parse_derivation_spec({"enabled": False, "functionCode": "FN-1"}) is None
    spec = parse_derivation_spec({"enabled": True, "functionCode": "FN-1", "cacheMode": "ttl", "ttlSeconds": 60})
    assert spec is not None
    assert spec["mode"] == "ttl"
    assert spec["ttlSeconds"] == 60

    val, err = unpack_cached_value({"__derived_v1__": True, "value": 99.5})
    assert val == 99.5 and err is None
    val2, err2 = unpack_cached_value("plain")
    assert val2 == "plain" and err2 is None

    restricted = _make_user(ontology_role="viewer", row_filters={"order": {"field": "region", "op": "=", "value": "东"}})
    assert is_shared_cache_eligible(None, restricted) is False  # type: ignore[arg-type]
    api_owner = _make_user(ontology_role="owner", api_scopes=("objects:read",))
    assert is_shared_cache_eligible(None, api_owner) is False  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_rt_c9_logic_flow_step_ids_model_precedence_and_early_branch_return():
    """Logic Flow aligns trace IDs, does not hijack call_model with LLM override, and returns last data step on __end__."""
    spec = {
        "modelKey": "flow-default-model",
        "steps": [
            {"id": "step_ml", "kind": "call_model", "modelKey": "specialized-xgb", "payload": {"x": "{{input.x}}"}},
            {
                "id": "step_branch",
                "kind": "branch",
                "condition": {"left": "steps.step_ml.data.score", "op": "gt", "right": 0.5},
                "thenStep": "__end__",
            },
            {"id": "step_never", "kind": "return", "output": {"unreachable": True}},
        ],
    }
    captured_models: list[str] = []

    async def _fake_invoke(_session, _oid, mk, _payload):
        captured_models.append(mk)
        return {"output": {"score": 0.92}, "latencyMs": 12, "usage": {}}

    with patch("app.modules.models.router.invoke_registered_model", side_effect=_fake_invoke):
        res = await execute_logic_flow(
            session=SimpleNamespace(info={"ontology_id": 1}),  # type: ignore[arg-type]
            user=_make_user(ontology_role="owner"),
            flow_spec=spec,
            inputs={"x": 4},
            override_model_key="eval-llm-override",
        )
    # Specialized ML step must keep its own modelKey and NOT be hijacked by LLM override_model_key
    assert captured_models == ["specialized-xgb"]
    # Early __end__ branch must return the last data step output (NOT the branch boolean True!)
    assert res["output"] == {"score": 0.92}
    assert "step_ml" in res["stepOutputs"]
    assert "step_never" not in res["stepOutputs"]
    trace_ids = [t["id"] for t in res["agentTrace"]["steps"]]
    assert "step_ml" in trace_ids
    assert "step_branch" in trace_ids


@pytest.mark.asyncio
async def test_rt_c10_wakeup_cooperative_cancel_flag():
    """Cooperative cancel registry tracks active running message cancel signals cleanly."""
    code = "QMSG-TEST-CANCEL-01"
    wakeup.clear_cancel(code)
    assert wakeup.is_cancelled(code) is False
    ev = wakeup.get_cancel_event(code)
    assert not ev.is_set()
    wakeup.request_cancel(code)
    assert wakeup.is_cancelled(code) is True
    assert ev.is_set()
    wakeup.clear_cancel(code)
    assert wakeup.is_cancelled(code) is False


def test_rt_h7_automation_target_128_and_ambiguous_emit_classification():
    """Step.target supports up to 128 chars and emit transport timeouts/503 classify as ambiguous."""
    long_target = "SYS_LONG_CONNECTOR_NAME_FOR_ENTERPRISE." + ("op_segment_" * 6)
    assert 64 < len(long_target) <= 128
    plan = Plan.model_validate(
        {
            "steps": [
                {"id": "s1", "name": "拉取外部上下文", "kind": "fetch", "target": long_target, "params": {}},
            ]
        }
    )
    assert plan.steps[0].target == long_target

    assert auto_runner._is_ambiguous_emit_error(httpx.ReadTimeout("timeout")) is True
    assert auto_runner._is_ambiguous_emit_error(AppError("gateway timeout", code="EXT_HTTP_504", status_code=504)) is True
    assert auto_runner._is_ambiguous_emit_error(AppError("bad input", code="INVALID_PARAM", status_code=422)) is False


def test_rt_c1_page_execution_accepts_line_and_bar_for_metric_plan():
    """METRIC_VIZ must accept 折线图/柱状图 alongside 指标卡/表格."""
    for viz in (CardViz.kpi, CardViz.table, CardViz.line, CardViz.bar):
        assert viz.value in page_execution.METRIC_VIZ


@pytest.mark.asyncio
async def test_rt_c8_disabled_ext_system_and_non_readonly_prefetch_blocked():
    """Disabled ExtSystem cannot execute and action prefetch rejects non-fetch/probe operations."""
    disabled_sys = SimpleNamespace(
        id=1,
        code="SYS-OFF",
        name="停用系统",
        status=ExtSystemStatus.disabled,
        protocol_type="http_rest",
        protocol_config_json={},
    )
    op = SimpleNamespace(
        id=10,
        sys_id=1,
        code="op_emit",
        name="写回操作",
        purpose="emit",
        status="active",
        spec_json={},
    )
    fake_session = SimpleNamespace(
        info={"ontology_id": 1},
        scalar=AsyncMock(side_effect=[disabled_sys, op]),
        add=lambda *_a, **_kw: None,
        flush=AsyncMock(),
    )
    with pytest.raises(AppError) as exc_info:
        await execute_connector_operation(
            fake_session,  # type: ignore[arg-type]
            _make_user(ontology_role="owner"),
            "SYS-OFF",
            "op_emit",
            {},
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "CONNECTOR_DISABLED"

    # Action prefetch must reject purpose='emit' with 422 PREFETCH_PURPOSE_FORBIDDEN
    active_sys = SimpleNamespace(
        id=2,
        code="SYS-ON",
        name="在线系统",
        status=ExtSystemStatus.ok,
        protocol_type="http_rest",
        protocol_config_json={},
    )
    fake_session2 = SimpleNamespace(
        info={"ontology_id": 1},
        scalar=AsyncMock(side_effect=[active_sys, op]),
        add=lambda *_a, **_kw: None,
        flush=AsyncMock(),
    )
    with patch("app.modules.integration.protocol_transports.relation_exists", new=AsyncMock(return_value=False)):
        with pytest.raises(AppError) as prefetch_exc:
            await execute_action_prefetches(
                fake_session2,  # type: ignore[arg-type]
                _make_user(ontology_role="owner"),
                [{"alias": "erp", "connectorOp": "SYS-ON.op_emit"}],
                {},
            )
    assert prefetch_exc.value.status_code == 422
    assert prefetch_exc.value.code == "CONNECTOR_PURPOSE_FORBIDDEN"


# ---------------------------------------------------------------------------
# Round-2 Deep Audit Permanent Hardening Tests (R2-C1..C5, H1..H6, M3..M5)
# ---------------------------------------------------------------------------


def test_r2_c2_dynamic_pointer_spec_aliases_and_iotdb_table_scope():
    """DynamicPointerSpec accepts targetDatasourceId/allowedPatterns and iotdb_table is not blocked by ds.database."""
    from app.modules.data.dynamic_pointer import DynamicPointerSpec, expand_and_validate_pointer

    spec = DynamicPointerSpec.model_validate(
        {
            "targetDatasourceId": "DS-IOT-TBL",
            "pointerKind": "iotdb_table",
            "sourcePointerProp": "tbl_col",
            "allowedPatterns": ["telemetry_*", "metrics_*"],
        }
    )
    assert spec.target_datasource_code == "DS-IOT-TBL"
    assert spec.allowed_pattern == "telemetry_*,metrics_*"

    resolved = expand_and_validate_pointer(
        "telemetry_pump_01",
        pointer_kind="iotdb_table",
        pointer_template="{value}",
        allowed_pattern=spec.allowed_pattern,
        datasource_scope="*",
        datasource_ceilings=["telemetry_*"],
    )
    assert resolved == "telemetry_pump_01"


@pytest.mark.asyncio
async def test_r2_c3_logic_flow_fetch_connector_enforces_readonly_purposes():
    """Logic Flow fetch_connector step must pass allowed_purposes=('fetch', 'probe')."""
    captured: dict = {}

    async def _fake_exec(*_args, **kwargs):
        captured.update(kwargs)
        return {"ok": True, "data": {"status": "green"}, "degraded": False}

    spec = {
        "steps": [
            {
                "id": "s_fetch",
                "kind": "fetch_connector",
                "systemCode": "EXT-ERP",
                "operationCode": "get_stock",
                "inputs": {},
            }
        ]
    }
    with patch("app.modules.integration.protocol_transports.execute_connector_operation", side_effect=_fake_exec):
        res = await execute_logic_flow(
            session=SimpleNamespace(info={"ontology_id": 1}),  # type: ignore[arg-type]
            user=_make_user(ontology_role="owner"),
            flow_spec=spec,
            inputs={},
        )
    assert captured.get("allowed_purposes") == ("fetch", "probe")
    assert res["output"] == {"status": "green"}


@pytest.mark.asyncio
async def test_r2_c4_oauth2_space_label_and_custom_headers_on_cache_hit():
    """OAuth 2.0 label with space triggers token exchange and preserves custom headers on cache hit."""
    from app.modules.data.secrets import encrypt_password
    from app.modules.integration.protocol_transports import _OAUTH_TOKEN_CACHE, _build_sys_headers

    _OAUTH_TOKEN_CACHE.clear()
    sys_row = SimpleNamespace(
        id=9991,
        auth_type="OAuth 2.0（客户端凭证）",
        auth_cipher=encrypt_password("csec-1"),
        protocol_config_json={
            "oauth2": {"tokenUrl": "https://auth.example.com/token", "clientId": "cid-1"},
            "headers": {"X-Tenant-Id": "T-88"},
        },
        network_allowlist_json=[],
    )
    token_calls = 0

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"access_token": "tok-live-123", "expires_in": 3600}

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            nonlocal token_calls
            token_calls += 1
            return _FakeResp()

    with (
        patch("app.modules.integration.protocol_transports.pin_model_url", new=AsyncMock(return_value=("https://auth.example.com/token", {}, {}))),
        patch("app.modules.integration.protocol_transports.httpx.AsyncClient", _FakeClient),
    ):
        h1 = await _build_sys_headers(sys_row)  # type: ignore[arg-type]
        h2 = await _build_sys_headers(sys_row)  # type: ignore[arg-type]

    assert token_calls == 1
    assert h1["Authorization"] == "Bearer tok-live-123"
    assert h1["X-Tenant-Id"] == "T-88"
    assert h2["Authorization"] == "Bearer tok-live-123"
    assert h2["X-Tenant-Id"] == "T-88", "Custom headers dropped on OAuth2 cache hit!"
    _OAUTH_TOKEN_CACHE.clear()


def test_r2_h1_iotdb_dialect_agg_normalization_and_table_latest_unbounded():
    """IoTDB SQL builder normalizes MAX/MAX_VALUE by dialect and omits 24h cutoff on Table latest."""
    tree_sql = build_iotdb_sql(
        model="tree",
        path_or_table="root.factory.d1",
        measurements=["temp"],
        mode="downsample",
        agg="MAX",
        start_ms=1700000000000,
        end_ms=1700003600000,
        interval="5m",
        tag_filters={},
        limit=100,
    )
    assert "MAX_VALUE(" in tree_sql

    table_sql = build_iotdb_sql(
        model="table",
        path_or_table="telemetry_events",
        measurements=["temp"],
        mode="downsample",
        agg="MAX_VALUE",
        start_ms=1700000000000,
        end_ms=1700003600000,
        interval="5m",
        tag_filters={},
        limit=100,
    )
    assert "MAX(" in table_sql and "MAX_VALUE(" not in table_sql

    latest_sql = build_iotdb_sql(
        model="table",
        path_or_table="telemetry_events",
        measurements=["temp"],
        mode="latest",
        agg="LAST",
        start_ms=None,
        end_ms=None,
        interval=None,
        tag_filters={},
        limit=1,
    )
    assert "time >=" not in latest_sql.lower()


@pytest.mark.asyncio
async def test_r2_h5_pg_notify_large_cjk_payload_stays_valid_under_8000_bytes():
    """publish_pg_notify never slices mid-JSON and keeps UTF-8 payload strictly under 8000 bytes."""
    captured_payloads: list[str] = []

    class _FakeSess:
        async def execute(self, _stmt, params):
            captured_payloads.append(params["payload"])

    huge_payload = {
        "kind": "stream",
        "oid": 41,
        "cid": "S-LONG-1",
        "event": "answer_delta",
        "data": {"text": "本体知识图谱推演" * 600},
    }
    await wakeup.publish_pg_notify(_FakeSess(), "rengu_wakeup", huge_payload)  # type: ignore[arg-type]
    assert len(captured_payloads) == 1
    raw = captured_payloads[0]
    assert len(raw.encode("utf-8")) <= 7500
    import json as _json

    parsed = _json.loads(raw)
    assert parsed["kind"] == "stream"
    assert parsed["truncated"] is True


@pytest.mark.asyncio
async def test_r2_h6_ollama_and_anthropic_adapters_preserve_system_prompt_and_json_mode():
    """ollama_chat passes systemPrompt, format='json', temperature; anthropic_messages uses cfg systemPrompt."""
    from app.modules.models.adapters import invoke_model_endpoint

    captured_posts: list[tuple[str, dict]] = []

    async def _fake_post(url, body, **_kw):
        captured_posts.append((url, body))
        if "/api/chat" in url:
            return 200, {"message": {"content": '{"pass": true}'}}, 10
        return 200, {"content": [{"type": "text", "text": "ok"}]}, 10

    with patch("app.modules.models.adapters._post_json_bounded", side_effect=_fake_post):
        await invoke_model_endpoint(
            {
                "modelKey": "ol-test",
                "adapterType": "ollama_chat",
                "baseUrl": "http://127.0.0.1:11434",
                "modelName": "qwen2.5",
                "adapterConfig": {"systemPrompt": "judge-rubric"},
            },
            {"prompt": "evaluate", "jsonMode": True, "temperature": 0.0},
        )
        await invoke_model_endpoint(
            {
                "modelKey": "an-test",
                "adapterType": "anthropic_messages",
                "baseUrl": "https://api.anthropic.com",
                "modelName": "claude-3-7-sonnet",
                "adapterConfig": {"systemPrompt": "anth-sys"},
            },
            {"prompt": "hello"},
        )

    ol_body = captured_posts[0][1]
    assert ol_body["messages"][0] == {"role": "system", "content": "judge-rubric"}
    assert ol_body["format"] == "json"
    assert ol_body["options"]["temperature"] == 0.0
    assert captured_posts[1][1]["system"] == "anth-sys"


def test_r2_m4_invalid_cidr_rejected_at_schema_validation():
    """Invalid CIDR entries in networkAllowlist must fail schema validation (422), not runtime 500."""
    from pydantic import ValidationError

    from app.modules.integration.protocol_transports import ProtocolConfigIn
    from app.modules.models.router import ModelEndpointIn

    with pytest.raises(ValidationError):
        ProtocolConfigIn.model_validate({"networkAllowlist": ["not-a-cidr"]})

    with pytest.raises(ValidationError):
        ModelEndpointIn.model_validate(
            {
                "modelKey": "bad-cidr",
                "name": "Bad CIDR",
                "modelKind": "llm",
                "adapterType": "openai_chat",
                "baseUrl": "https://api.example.com/v1",
                "networkAllowlist": ["999.999.999.999/24"],
            }
        )


@pytest.mark.asyncio
async def test_r2_managed_endpoint_digest_compat():
    """Pre-masking DS-MANAGED-{oid} endpointDigest matches cleanly while forged or non-managed digests fail."""
    from sqlalchemy.engine import make_url
    from app.core.config import get_settings
    from app.modules.static.metric_execution_contract import _objects_match_contract, digest

    main = make_url(get_settings().database_url)
    legacy_row = [
        "10",
        "DS-MANAGED-41",
        "PostgreSQL",
        main.host or "127.0.0.1",
        str(int(main.port or 5432)),
        main.database or "rengu",
        None,
        None,
    ]
    masked_row = ["10", "DS-MANAGED-41", "PostgreSQL", "platform-managed", "0", "managed", None, None]

    class _FakeRes:
        def __iter__(self):
            return iter([tuple(masked_row)])

    fake_session = SimpleNamespace(execute=AsyncMock(return_value=_FakeRes()))
    actual_obj = [{"object": "purchase_order", "source": {"datasource": "DS-MANAGED-41", "table": "t1", "endpointDigest": digest([masked_row])}}]
    saved_legacy = [{"object": "purchase_order", "source": {"datasource": "DS-MANAGED-41", "table": "t1", "endpointDigest": digest([legacy_row])}}]
    saved_forged = [{"object": "purchase_order", "source": {"datasource": "DS-MANAGED-41", "table": "t1", "endpointDigest": "deadbeef"}}]

    assert await _objects_match_contract(fake_session, 41, actual_obj, saved_legacy) is True
    assert await _objects_match_contract(fake_session, 41, actual_obj, saved_forged) is False
