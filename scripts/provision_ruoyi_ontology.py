"""Provision the RuoYi Simulation Ontology into a running Rengu Ontology Platform.

Stdlib-only CLI supporting:
  1) --dry-run (default safe preview: prints planned workspace, DM8 datasource,
     EXT-RUOYI HTTP endpoints, action authorizations, MCP build-plan batches,
     and sanitized backend .env snippets without making any network calls).
  2) --execute --mode mcp: creates workspace (optional) and applies definitions
     via MCP `ontology:build` (`POST /api/qa/v1/mcp`, chunked <=20 steps/plan).
  3) --execute --mode package: imports docs/ruoyi-simulation-ontology-package.v2.json
     via `/api/ontology/v1/delivery/packages/{preflight,install,advance}` using
     human session Cookie (or registers DM8 datasource + EXT-RUOYI + endpoints).

Secrets are ONLY read from environment variables (never hardcoded or printed):
  RENGU_API_KEY               Bearer API key (with meta:read + ontology:build)
  RENGU_SESSION_COOKIE        Human browser Cookie (required for package/datasource HTTP APIs)
  RUOYI_DM_PASSWORD           Dameng DM8 password (only when --register-dm is passed)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACKAGE = ROOT / "docs" / "ruoyi-simulation-ontology-package.v2.json"

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


RUOYI_RESPONSE_MAPPING = {
    "status": "code",
    "success": "200",
    "failed": "500",
    "unknown": "202",
    "receiptId": "data",
    "reason": "msg",
    "code": "code",
}


ACTION_ENDPOINT_SPECS = [
    ("ruoyi_platform_maneuver", "platform_maneuver", "平台综合机动", "/ontology/external/platform/maneuver", ["roomId", "entityId", "direction", "speed", "deep", "move", "reason"]),
    ("ruoyi_platform_turn", "platform_turn", "平台转向", "/ontology/external/platform/turn", ["roomId", "entityId", "direction", "move", "reason"]),
    ("ruoyi_platform_speed", "platform_speed", "平台变速", "/ontology/external/platform/speed", ["roomId", "entityId", "speed", "reason"]),
    ("ruoyi_terminate_task", "simulation_terminate_task", "终止推演任务", "/ontology/external/simulation/terminate-task", ["roomId", "reason"]),
    ("ruoyi_route_analysis", "route_analysis", "航线分析", "/ontology/external/route/analysis", ["roomId", "entityId", "startLon", "startLat", "endLon", "endLat", "speed", "reason"]),
    ("ruoyi_simu_control", "simulation_control", "仿真推演控制", "/ontology/external/simulation/control", ["roomId", "orderType", "speed", "reason"]),
    ("ruoyi_plan_launch", "plan_launch", "启动想定推演", "/ontology/external/plan/launch", ["scenarioId", "name", "replayStartOffsetSec", "reason"]),
    ("ruoyi_plan_copy", "plan_copy", "复制想定方案", "/ontology/external/plan/copy", ["planId", "name", "replayStartOffsetSec", "reason"]),
    ("ruoyi_replay_start", "replay_start", "启动ES回放", "/ontology/external/replay/start", ["replayId", "roomId", "speed", "observerCamp", "multiSession", "reason"]),
    ("ruoyi_replay_control", "replay_control", "控制ES回放", "/ontology/external/replay/control", ["roomId", "cmd", "value", "sessionId", "reason"]),
    ("ruoyi_teach_group_state", "teaching_group_state", "切换教学分组状态", "/ontology/external/teaching/group/state", ["groupId", "state", "operator", "reason"]),
    ("ruoyi_teach_force_bind", "teaching_force_bind", "教学兵力绑定解绑", "/ontology/external/teaching/force/bind", ["operation", "groupId", "userId", "planId", "entityId", "forceName", "bindId", "operator", "reason"]),
    ("ruoyi_launch_weapon", "platform_launch_weapon", "武器与载荷通用发控", "/ontology/external/platform/launch-weapon", ["roomId", "entityId", "dstEntityId", "modelId", "autoLaunch", "extend", "simuTime", "reason"]),
    ("ruoyi_batch_control", "platform_batch_control", "多兵力批量协同操控", "/ontology/external/platform/batch-control", ["roomId", "commandsJson", "reason"]),
    ("ruoyi_plan_compose", "plan_compose_create", "组合创建想定与兵力部署", "/ontology/external/plan/compose", ["exerciseId", "exerciseName", "scenarioName", "description", "simulationDuration", "type", "envModelId", "classId", "groupId", "forcesJson", "autoLaunch", "reason"]),
]


def build_http_endpoints() -> list[dict[str, Any]]:
    endpoints: list[dict[str, Any]] = [
        {
            "id": "ruoyi_health_probe",
            "name": "RuoYi 本体接入探活",
            "purpose": "probe",
            "method": "GET",
            "path": "/ontology/external/health",
        }
    ]
    for _action_code, ep_id, label, path, param_apis in ACTION_ENDPOINT_SPECS:
        req_map = [{"source": f"params.{api}", "target": api} for api in param_apis]
        req_map.append({"source": "idemKey", "target": "idempotencyKey"})
        endpoints.append(
            {
                "id": ep_id,
                "name": label,
                "purpose": "action",
                "method": "POST",
                "path": path,
                "httpMapping": {
                    "request": req_map,
                    "response": dict(RUOYI_RESPONSE_MAPPING),
                },
            }
        )
    return endpoints


def build_adapter_snippet(ontology_id: str, sys_code: str, ruoyi_origin: str) -> dict[str, Any]:
    return {
        f"{ontology_id}/{sys_code}": {
            "origin": ruoyi_origin.rstrip("/"),
            "probe_path": "/ontology/external/health",
            "submit_path": ACTION_ENDPOINT_SPECS[0][3],
            "submit_paths": [row[3] for row in ACTION_ENDPOINT_SPECS],
            "query_path": "/ontology/external/action/query",
            "actions": [row[0] for row in ACTION_ENDPOINT_SPECS],
            "token": "REPLACE_WITH_RENGU_ONTOLOGY_INBOUND_TOKEN",
            "signing_secret": "REPLACE_WITH_AT_LEAST_16_BYTE_HMAC_SECRET",
        }
    }


def topological_keys(nodes: dict[str, dict[str, Any]]) -> list[str]:
    pending = {k: set(v.get("dependsOn", [])) for k, v in nodes.items()}
    order: list[str] = []
    while pending:
        ready = sorted(k for k, deps in pending.items() if not deps)
        if not ready:
            raise ValueError(f"Dependency cycle among: {sorted(pending)}")
        for k in ready:
            order.append(k)
            pending.pop(k)
        for deps in pending.values():
            deps.difference_update(ready)
    return order


def chunk_mcp_build_plans(
    manifest: dict[str, Any],
    chunk_size: int = 18,
    approver_id: str | None = None,
) -> list[dict[str, Any]]:
    """Split package nodes into ordered MCP ontology_build_plan_create payloads (<=20 steps each)."""
    nodes = manifest["nodes"]
    ordered_keys = topological_keys(nodes)
    batches: list[dict[str, Any]] = []
    filtered_keys = [
        k for k in ordered_keys
        if not (nodes[k]["target"] == "automation" and not approver_id)
    ]
    for idx in range(0, len(filtered_keys), chunk_size):
        slice_keys = filtered_keys[idx : idx + chunk_size]
        in_slice = set(slice_keys)
        steps: list[dict[str, Any]] = []
        key_to_step: dict[str, str] = {}
        for pos, node_key in enumerate(slice_keys, start=1):
            node = nodes[node_key]
            step_key = f"s{pos}_{node['target'][:6]}_{pos}"
            key_to_step[node_key] = step_key
        for node_key in slice_keys:
            node = nodes[node_key]
            deps = [key_to_step[d] for d in node.get("dependsOn", []) if d in in_slice]
            patch = json.loads(json.dumps(node["draft"], ensure_ascii=False))
            if node["target"] == "automation":
                patch["id"] = node["id"]
                for step in patch.get("definition", {}).get("steps", []):
                    if isinstance(step.get("approval"), dict) and approver_id:
                        step["approval"]["assigneeId"] = approver_id
            elif node["target"] == "condition":
                patch["publish"] = True
            steps.append(
                {
                    "key": key_to_step[node_key],
                    "target": node["target"],
                    "targetId": node["id"] if node["target"] not in {"condition", "automation"} else None,
                    "dependsOn": deps,
                    "patch": patch,
                }
            )
        batches.append(
            {
                "title": f"RuoYi 本体构建批次 {len(batches) + 1}（{len(steps)} 步）",
                "steps": steps,
            }
        )
    return batches


def http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} {method} {url}: {detail}") from exc


def mcp_call(base: str, api_key: str, ontology_id: str, rpc_id: int, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    resp = http_json(
        "POST",
        f"{base.rstrip('/')}/api/qa/v1/mcp",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "X-Ontology-Id": ontology_id,
        },
        body={
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    if "error" in resp:
        raise RuntimeError(f"MCP error calling {tool}: {resp['error']}")
    result = resp.get("result") or {}
    if result.get("isError"):
        raise RuntimeError(f"MCP tool {tool} returned error: {result.get('content')}")
    return result.get("structuredContent") or {}


def run_dry_preview(args: argparse.Namespace, manifest: dict[str, Any]) -> int:
    batches = chunk_mcp_build_plans(manifest)
    endpoints = build_http_endpoints()
    adapter = build_adapter_snippet(args.ontology_id or "<ONTOLOGY_ID>", args.sys_code, args.ruoyi_origin)
    summary = {
        "dryRun": True,
        "packagePath": str(args.package),
        "packageFormat": manifest["format"],
        "packageDigest": manifest["digest"],
        "nodeCount": len(manifest["nodes"]),
        "mcpBatches": [{"title": b["title"], "steps": len(b["steps"])} for b in batches],
        "extSystem": {
            "code": args.sys_code,
            "origin": args.ruoyi_origin,
            "endpointCount": len(endpoints),
            "probePath": endpoints[0]["path"],
            "actionPaths": [e["path"] for e in endpoints if e["purpose"] == "action"],
        },
        "datasource": {
            "type": "达梦 DM8",
            "host": args.dm_host,
            "port": args.dm_port,
            "schema": args.dm_schema,
            "ssl": False,
            "mode": "实时（CDC）",
        },
        "backendEnvSnippet": {
            "RENGU_INTEGRATION_ADAPTERS": adapter,
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def run_mcp_provision(args: argparse.Namespace, manifest: dict[str, Any]) -> int:
    api_key = os.environ.get("RENGU_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("Missing environment variable RENGU_API_KEY (requires meta:read + ontology:build)")

    ontology_id = (args.ontology_id or "1").strip()
    rpc_id = 1

    if args.create_workspace:
        created = mcp_call(
            args.base,
            api_key,
            ontology_id,
            rpc_id,
            "ontology_workspace_create",
            {
                "code": args.workspace_code,
                "name": args.workspace_name,
                "domain": "军事航海仿真",
                "description": "RuoYi 仿真推演、模型中心 v2 与教学班组本体工作空间",
            },
        )
        rpc_id += 1
        ontology_id = str(created["id"])
        print(f"Created workspace id={ontology_id} code={args.workspace_code}")

    oid_int = int(ontology_id)
    batches = chunk_mcp_build_plans(manifest, approver_id=args.approver_id or None)
    if not args.approver_id:
        print("Note: skipped automation node in MCP mode because --approver-id was not provided.")
    for batch in batches:
        plan = mcp_call(
            args.base,
            api_key,
            ontology_id,
            rpc_id,
            "ontology_build_plan_create",
            {"ontologyId": oid_int, "title": batch["title"], "steps": batch["steps"]},
        )
        rpc_id += 1
        plan_id = plan["id"]
        applied = mcp_call(
            args.base,
            api_key,
            ontology_id,
            rpc_id,
            "ontology_build_plan_apply",
            {"ontologyId": oid_int, "planId": plan_id, "applyAll": True, "maxSteps": len(batch["steps"])},
        )
        rpc_id += 1
        print(f"Applied {plan_id} ({batch['title']}): state={applied.get('state')}")

    if args.provision_managed_tables:
        for key, node in sorted(manifest["nodes"].items()):
            if node["target"] == "object":
                res = mcp_call(
                    args.base,
                    api_key,
                    ontology_id,
                    rpc_id,
                    "builder_provision_managed_table",
                    {"ontologyId": oid_int, "objectCode": node["id"]},
                )
                rpc_id += 1
                print(f"Provisioned managed table for {node['id']}: {res.get('table')}")

    print("MCP provisioning complete. Next: configure DM8 datasource / EXT-RUOYI / action-authorizations and verify in UI.")
    return 0


def run_package_provision(args: argparse.Namespace, manifest: dict[str, Any]) -> int:
    cookie = os.environ.get("RENGU_SESSION_COOKIE", "").strip()
    if not cookie or not args.ontology_id:
        raise SystemExit("Package mode requires RENGU_SESSION_COOKIE env var and --ontology-id")

    headers = {
        "Content-Type": "application/json",
        "Cookie": cookie,
        "X-Ontology-Id": args.ontology_id.strip(),
        "Origin": args.base.rstrip("/"),
    }
    base = args.base.rstrip("/")

    if args.register_dm:
        dm_password = os.environ.get("RUOYI_DM_PASSWORD", "").strip()
        if not dm_password:
            raise SystemExit("--register-dm requires RUOYI_DM_PASSWORD env var")
        ds = http_json(
            "POST",
            f"{base}/api/data/v1/datasources",
            headers=headers,
            body={
                "name": "RuoYi 仿真达梦主库",
                "type": "达梦 DM8",
                "host": args.dm_host,
                "port": args.dm_port,
                "database": args.dm_schema,
                "user": args.dm_user,
                "password": dm_password,
                "compatMode": "Oracle",
                "ssl": False,
                "mode": "实时（CDC）",
                "owner": "admin",
            },
        )
        print(f"Registered DM8 datasource: {ds.get('id')}")

    if args.register_ext_system:
        ext = http_json(
            "POST",
            f"{base}/api/data/v1/ext-systems",
            headers=headers,
            body={
                "name": "RuoYi 仿真与教学控制服务",
                "vendor": "RenGu-RuoYi",
                "category": "仿真控制系统",
                "endpoint": args.ruoyi_origin.rstrip("/"),
                "auth": "Bearer Token",
                "authDetail": "Bearer + HMAC-SHA256",
                "idempotent": True,
                "idemKey": "Idempotency-Key",
                "timeoutMs": 10000,
                "maxRetry": 0,
                "rateLimit": "20 次/秒",
                "owner": "admin",
                "env": "生产",
            },
        )
        sys_id = ext["id"]
        lock_ver = ext.get("version", ext.get("lockVersion", 1))
        http_json(
            "PUT",
            f"{base}/api/data/v1/ext-systems/{sys_id}/http-endpoints",
            headers=headers,
            body={"version": lock_ver, "endpoints": build_http_endpoints()},
        )
        print(f"Registered EXT system {sys_id} with {len(ACTION_ENDPOINT_SPECS) + 1} endpoints")

    print(
        "To install the v2 package with target bindings (DM8 tables or managed tables + EXT system + approver),\n"
        f"upload {args.package} in platform UI「交付与包管理 → 导入交付包」or call:\n"
        "  POST /api/ontology/v1/delivery/packages/preflight\n"
        "  POST /api/ontology/v1/delivery/packages/install\n"
        "  POST /api/ontology/v1/delivery/packages/installs/{code}/advance"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=DEFAULT_PACKAGE, help="Path to v2 package JSON")
    parser.add_argument("--base", default=os.environ.get("RENGU_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--ontology-id", default=os.environ.get("RENGU_ONTOLOGY_ID", ""))
    parser.add_argument("--mode", choices=("mcp", "package"), default="package")
    parser.add_argument("--execute", action="store_true", help="Actually call platform HTTP/MCP APIs (default is safe --dry-run)")
    parser.add_argument("--create-workspace", action="store_true", help="(mcp mode) create a fresh workspace first")
    parser.add_argument("--workspace-code", default="ruoyi-simulation")
    parser.add_argument("--workspace-name", default="RuoYi 仿真推演本体")
    parser.add_argument("--approver-id", default="", help="(mcp mode) target workspace approver user ID for Saga approval step")
    parser.add_argument("--provision-managed-tables", action="store_true", help="(mcp mode) provision workspace managed tables")
    parser.add_argument("--register-dm", action="store_true", help="(package mode) register DM8 datasource")
    parser.add_argument("--register-ext-system", action="store_true", help="(package mode) register EXT-RUOYI + endpoints")
    parser.add_argument("--sys-code", default="EXT-RUOYI")
    parser.add_argument("--ruoyi-origin", default="http://127.0.0.1:8081")
    parser.add_argument("--dm-host", default="192.168.31.141")
    parser.add_argument("--dm-port", type=int, default=5236)
    parser.add_argument("--dm-schema", default="HYHJ_TY_DT_JC")
    parser.add_argument("--dm-user", default="SYSDBA")
    args = parser.parse_args()

    manifest = json.loads(args.package.read_text(encoding="utf-8"))
    if not args.execute:
        return run_dry_preview(args, manifest)
    if args.mode == "mcp":
        return run_mcp_provision(args, manifest)
    return run_package_provision(args, manifest)


if __name__ == "__main__":
    raise SystemExit(main())
