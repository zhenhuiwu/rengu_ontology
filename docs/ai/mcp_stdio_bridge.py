"""Zero-dependency stdio-to-Streamable-HTTP bridge for Rengu Ontology MCP.

Allows desktop or CLI MCP clients that only speak stdio (JSON-RPC 2.0 over stdin/stdout)
to connect directly to Rengu Ontology Platform's stateless Streamable HTTP MCP endpoint
(`POST /api/qa/v1/mcp`).

Environment variables:
  RENGU_MCP_URL       Full MCP URL (default: http://127.0.0.1:8000/api/qa/v1/mcp)
  RENGU_BASE_URL      Alternative base URL if RENGU_MCP_URL is not set
  RENGU_API_KEY       Bearer API key (rg_live_... or rg_test_...); required
  RENGU_ONTOLOGY_ID   Default X-Ontology-Id header (default: 1)
  RENGU_DATA_PURPOSE  Optional X-Data-Purpose header
  RENGU_MCP_TIMEOUT   HTTP timeout in seconds (default: 120)
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def _endpoint() -> str:
    url = os.environ.get("RENGU_MCP_URL", "").strip()
    if url:
        return url
    base = os.environ.get("RENGU_BASE_URL", "http://127.0.0.1:8000").strip().rstrip("/")
    return f"{base}/api/qa/v1/mcp"


def _headers(api_key: str, ontology_id: str, data_purpose: str) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
        "X-Ontology-Id": ontology_id,
    }
    if data_purpose:
        headers["X-Data-Purpose"] = data_purpose
    return headers


def _emit(message: Any) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _rpc_error(rid: Any, code: int, msg: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": msg}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def _forward(url: str, headers: dict[str, str], raw_line: bytes, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=raw_line, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def main() -> int:
    api_key = os.environ.get("RENGU_API_KEY", "").strip()
    if not api_key:
        sys.stderr.write("rengu-mcp-bridge: RENGU_API_KEY environment variable is required.\n")
        return 2

    url = _endpoint()
    ontology_id = os.environ.get("RENGU_ONTOLOGY_ID", "1").strip() or "1"
    data_purpose = os.environ.get("RENGU_DATA_PURPOSE", "").strip()
    try:
        timeout = max(5.0, float(os.environ.get("RENGU_MCP_TIMEOUT", "120")))
    except ValueError:
        timeout = 120.0
    headers = _headers(api_key, ontology_id, data_purpose)

    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            _emit(_rpc_error(None, -32700, f"Invalid JSON from stdio client: {exc.msg}"))
            continue

        is_notification = isinstance(parsed, dict) and "id" not in parsed
        rid = parsed.get("id") if isinstance(parsed, dict) else None

        try:
            status, body = _forward(url, headers, text.encode("utf-8"), timeout)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"rengu-mcp-bridge: network error ({type(exc).__name__}): {exc}\n")
            if not is_notification:
                _emit(_rpc_error(rid, -32000, f"MCP upstream unreachable: {type(exc).__name__}"))
            continue

        if status == 202 or not body.strip():
            continue

        if status >= 400:
            detail: Any
            try:
                detail = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                detail = body.decode("utf-8", "replace")[:500]
            sys.stderr.write(f"rengu-mcp-bridge: HTTP {status}\n")
            if not is_notification:
                code = -32001 if status in (401, 403) else -32000
                _emit(_rpc_error(rid, code, f"MCP upstream HTTP {status}", detail))
            continue

        try:
            response = json.loads(body.decode("utf-8"))
        except ValueError:
            sys.stderr.write("rengu-mcp-bridge: invalid JSON from upstream\n")
            if not is_notification:
                _emit(_rpc_error(rid, -32000, "Invalid JSON response from MCP upstream"))
            continue

        if not is_notification:
            _emit(response)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
