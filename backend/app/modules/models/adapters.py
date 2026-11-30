"""Heterogeneous Model Adapters + Safe Outbound Gateway (WP-FM1).

Supports:
- `openai_chat`: OpenAI-compatible / DeepSeek / Qwen / vLLM / OneAPI chat completions (handles `<think>` stripping & JSON mode)
- `anthropic_messages`: Anthropic Messages API
- `ollama_chat`: Ollama `/api/chat`
- `openai_embeddings` / `ollama_embeddings`: batch dense vector generation
- `cohere_rerank`: Cohere / BGE-Reranker / Jina / DashScope reranking
- `kserve_v2`: Triton / Seldon / TorchServe KServe v2 inference protocol
- `rest_mapped`: Declarative JSON request template + JSONPath response extractor for ANY FastAPI / BentoML / PAI-EAS / sklearn / XGBoost REST model
- `rengu_envelope_v1`: Legacy `{"revision", "output"}` protocol compatibility
- `rengu_job_v1`: Asynchronous submit -> poll -> cancel job protocol

All outbound requests pass DNS IP Pinning, forbidden metadata IP blocking, optional CIDR allowlists,
`trust_env=False`, response size bounds (default 2 MiB, max 10 MiB), and external-cloud sensitive field redaction.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import get_settings
from app.core.errors import AppError
from app.modules.data.secrets import decrypt_password
from app.modules.integration.adapters import forbidden_metadata_host, tls_verify

DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB (breaks legacy 64 KiB cap)
HARD_MAX_RESPONSE_BYTES = 10 * 1024 * 1024    # 10 MiB hard ceiling
_SENSITIVE_KEY_RE = re.compile(r"(?i)(password|passwd|secret|token|id_card|ssn|bank_card|phone|mobile|email|salary)")
_PATH_TOKEN_RE = re.compile(r"([A-Za-z0-9_$-]+)|\[(\d+|\*)\]")
_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\[\]]+)\s*\}\}")
_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def extract_json_path(data: Any, path: str | None) -> Any:
    """Safe, bounded JSONPath-subset extractor supporting `$.a.b[0].c` and `$.items[*].score`."""
    if not path or path.strip() in ("$", ""):
        return data
    expr = path.strip()
    if expr.startswith("$."):
        expr = expr[2:]
    elif expr.startswith("$"):
        expr = expr[1:]

    def _walk(curr: Any, tokens: list[tuple[str, str]], pos: int) -> Any:
        if pos >= len(tokens):
            return curr
        key, idx = tokens[pos]
        if key:
            if isinstance(curr, dict):
                return _walk(curr.get(key), tokens, pos + 1)
            if isinstance(curr, list):
                return [_walk(item.get(key) if isinstance(item, dict) else None, tokens, pos + 1) for item in curr]
            return None
        if idx == "*":
            if isinstance(curr, list):
                return [_walk(item, tokens, pos + 1) for item in curr]
            return None
        if isinstance(curr, list):
            i = int(idx)
            return _walk(curr[i], tokens, pos + 1) if 0 <= i < len(curr) else None
        return None

    tokens = _PATH_TOKEN_RE.findall(expr)
    return _walk(data, tokens, 0)


def render_template(template: Any, context: dict[str, Any]) -> Any:
    """Render declarative JSON request template substituting `{{input.x}}` / `{{model}}`."""
    if isinstance(template, str):
        stripped = template.strip()
        # Exact single placeholder returns native JSON type (int/float/list/dict) instead of forcing string!
        full = _TEMPLATE_VAR_RE.fullmatch(stripped)
        if full:
            return extract_json_path(context, full.group(1))
        return _TEMPLATE_VAR_RE.sub(
            lambda m: "" if (v := extract_json_path(context, m.group(1))) is None else str(v),
            template,
        )
    if isinstance(template, list):
        return [render_template(item, context) for item in template]
    if isinstance(template, dict):
        return {k: render_template(v, context) for k, v in template.items()}
    return template


def redact_sensitive_payload(payload: Any, *, sensitive_fields: set[str] | None = None) -> tuple[Any, list[str]]:
    """Redact sensitive fields before sending business data to an `external_cloud` model endpoint."""
    redacted_keys: list[str] = []
    explicit = {f.casefold() for f in (sensitive_fields or set())}

    def _clean(val: Any) -> Any:
        if isinstance(val, dict):
            out = {}
            for k, v in val.items():
                kl = str(k).casefold()
                if kl in explicit or _SENSITIVE_KEY_RE.search(kl):
                    out[k] = "[已脱敏]"
                    redacted_keys.append(str(k))
                else:
                    out[k] = _clean(v)
            return out
        if isinstance(val, list):
            return [_clean(x) for x in val]
        return val

    return _clean(payload), sorted(set(redacted_keys))


async def pin_model_url(url: str, *, allowlist_cidrs: list[str] | None = None, provider: str = "") -> tuple[str, dict[str, str], dict[str, Any]]:
    """Validate URL against SSRF, cloud metadata, prod HTTPS policy, and CIDR allowlist; return pinned target."""
    settings = get_settings()
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AppError("模型端点 URL 须为合法的 http 或 https 地址", code="MODEL_URL_INVALID", status_code=422)
    hostname = parts.hostname.rstrip(".").lower()
    if forbidden_metadata_host(hostname):
        raise AppError("模型端点地址被安全策略禁止（云元数据或链路本地地址）", code="MODEL_URL_FORBIDDEN", status_code=422)

    allowed_hosts = {
        h.strip().lower().rstrip(".")
        for h in (settings.llm_allowed_hosts or "").split(",")
        if h.strip()
    }
    is_loopback_name = hostname in ("localhost", "127.0.0.1", "::1")
    if settings.env == "prod" and parts.scheme != "https":
        if not (hostname in allowed_hosts or (provider.lower() == "ollama" and is_loopback_name)):
            raise AppError("生产环境外部模型端点必须使用 https://（或在 RENGU_LLM_ALLOWED_HOSTS 显式放行）", code="MODEL_HTTPS_REQUIRED", status_code=422)

    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        records = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(hostname, port, type=socket.SOCK_STREAM),
            timeout=5.0,
        )
        ips = {ipaddress.ip_address(r[4][0].split("%")[0]) for r in records}
    except (OSError, asyncio.TimeoutError, ValueError):
        raise AppError("无法解析模型端点主机地址", code="MODEL_HOST_UNRESOLVABLE", status_code=503) from None

    if not ips:
        raise AppError("无法解析模型端点主机地址", code="MODEL_HOST_UNRESOLVABLE", status_code=503)

    networks = []
    for c in allowlist_cidrs or ():
        if not isinstance(c, str):
            raise AppError("无效的网段白名单格式", code="INVALID_CIDR", status_code=422)
        cidr = c.strip()
        if not cidr:
            continue
        try:
            networks.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            raise AppError(f"无效的网段白名单格式：{cidr}", code="INVALID_CIDR", status_code=422) from None
    for ip in ips:
        if forbidden_metadata_host(str(ip)) or ip.is_multicast or ip.is_unspecified:
            raise AppError("模型端点解析到受禁地址", code="MODEL_URL_FORBIDDEN", status_code=422)
        if ip.is_loopback and settings.env == "prod" and hostname not in allowed_hosts and provider.lower() != "ollama":
            raise AppError("生产环境禁止模型端点指向本机回环地址", code="MODEL_URL_FORBIDDEN", status_code=422)
        if networks and not any(ip in net for net in networks):
            raise AppError("模型端点 IP 不在配置的允许网段白名单中", code="MODEL_NETWORK_DENIED", status_code=422)

    chosen = sorted(ips, key=lambda item: (item.version, int(item)))[0]
    host_lit = f"[{chosen}]" if chosen.version == 6 else str(chosen)
    pinned = f"{parts.scheme}://{host_lit}:{port}{parts.path or '/'}"
    if parts.query:
        pinned += f"?{parts.query}"
    headers = {"Host": parts.netloc}
    extensions = {"sni_hostname": hostname} if parts.scheme == "https" else {}
    return pinned, headers, extensions


def _serialize_json_body(body: Any) -> bytes:
    if body is None:
        return b""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _auth_headers(
    endpoint: dict[str, Any],
    *,
    method: str = "POST",
    path: str = "/",
    body_bytes: bytes = b"",
    timestamp: str | None = None,
) -> dict[str, str]:
    auth_type = str(endpoint.get("authType") or "none").lower()
    cipher = endpoint.get("authCipher")
    raw_secret = decrypt_password(cipher) if cipher else None
    if not raw_secret or auth_type == "none":
        return {}
    header_name = str(endpoint.get("authHeader") or "Authorization").strip() or "Authorization"
    if auth_type == "bearer":
        return {header_name: f"Bearer {raw_secret}"}
    if auth_type == "api_key":
        return {header_name: raw_secret}
    if auth_type == "basic":
        encoded = base64.b64encode(raw_secret.encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {encoded}"}
    if auth_type == "hmac":
        ts = timestamp if timestamp is not None else str(int(time.time()))
        canonical_path = path if path.startswith("/") else f"/{path}"
        body_hash = hashlib.sha256(body_bytes).hexdigest()
        signing_string = f"{ts}\n{method.upper()}\n{canonical_path}\n{body_hash}"
        sig = hmac.new(raw_secret.encode("utf-8"), signing_string.encode("utf-8"), hashlib.sha256).hexdigest()
        sig_value = f"sha256={sig}"
        out = {
            "X-Rengu-Timestamp": ts,
            "X-Rengu-Signature": sig_value,
        }
        custom_hdr = str(endpoint.get("authHeader") or "").strip()
        if custom_hdr and custom_hdr.lower() not in ("authorization", "x-rengu-signature", "x-rengu-timestamp"):
            out[custom_hdr] = sig_value
        return out
    return {header_name: raw_secret}


def _build_request_headers(
    endpoint: dict[str, Any],
    cfg: dict[str, Any],
    *,
    method: str,
    url: str,
    body: Any = None,
) -> dict[str, str]:
    parsed = urlsplit(url)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    headers = _auth_headers(
        endpoint,
        method=method,
        path=path,
        body_bytes=_serialize_json_body(body),
    )
    extra_headers = cfg.get("headers")
    if isinstance(extra_headers, dict):
        for hk, hv in extra_headers.items():
            if isinstance(hk, str) and isinstance(hv, str) and hk.lower() != "host":
                headers[hk] = hv
    return headers


async def _http_json_bounded(
    method: str,
    url: str,
    body: Any = None,
    *,
    headers: dict[str, str],
    allowlist_cidrs: list[str] | None,
    provider: str,
    timeout_s: float,
    max_bytes: int,
) -> tuple[int, Any, int]:
    pinned, pin_headers, extensions = await pin_model_url(url, allowlist_cidrs=allowlist_cidrs, provider=provider)
    merged_headers = {"Accept": "application/json", **pin_headers, **headers}
    req_kwargs: dict[str, Any] = {"headers": merged_headers, "extensions": extensions}
    if body is not None:
        merged_headers.setdefault("Content-Type", "application/json")
        req_kwargs["content"] = _serialize_json_body(body)
    started = time.monotonic()
    async with httpx.AsyncClient(
        timeout=max(1.0, min(timeout_s, 180.0)),
        verify=tls_verify(),
        trust_env=False,
        follow_redirects=False,
    ) as client:
        async with client.stream(method.upper(), pinned, **req_kwargs) as resp:
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise AppError(f"模型响应体超过上限（{max_bytes // 1024} KiB）", code="MODEL_RESPONSE_TOO_LARGE", status_code=502)
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            raw_text = buf.decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw_text) if raw_text.strip() else {}
            except ValueError:
                parsed = {"rawText": raw_text[:2000]}
            return resp.status_code, parsed, elapsed_ms


async def _post_json_bounded(
    url: str,
    body: dict[str, Any],
    *,
    headers: dict[str, str],
    allowlist_cidrs: list[str] | None,
    provider: str,
    timeout_s: float,
    max_bytes: int,
) -> tuple[int, Any, int]:
    return await _http_json_bounded(
        "POST",
        url,
        body,
        headers=headers,
        allowlist_cidrs=allowlist_cidrs,
        provider=provider,
        timeout_s=timeout_s,
        max_bytes=max_bytes,
    )


async def _get_json_bounded(
    url: str,
    *,
    headers: dict[str, str],
    allowlist_cidrs: list[str] | None,
    provider: str,
    timeout_s: float,
    max_bytes: int,
) -> tuple[int, Any, int]:
    return await _http_json_bounded(
        "GET",
        url,
        None,
        headers=headers,
        allowlist_cidrs=allowlist_cidrs,
        provider=provider,
        timeout_s=timeout_s,
        max_bytes=max_bytes,
    )


async def cancel_rengu_job(
    endpoint: dict[str, Any],
    job_id: str,
    *,
    timeout_s: float = 5.0,
) -> bool:
    """Best-effort cancel helper for a timed-out `rengu_job_v1` remote job."""
    if not _SAFE_JOB_ID_RE.fullmatch(str(job_id or "")):
        return False
    base_url = str(endpoint.get("baseUrl") or "").rstrip("/")
    cfg = endpoint.get("adapterConfig") if isinstance(endpoint.get("adapterConfig"), dict) else {}
    path_suffix = str(cfg.get("path") or "/jobs").strip() or "/jobs"
    cancel_url = f"{base_url}{path_suffix.rstrip('/')}/{job_id}/cancel"
    allowlist = endpoint.get("networkAllowlist") or []
    provider = str(endpoint.get("provider") or "")
    max_bytes = min(int(cfg.get("maxResponseBytes") or DEFAULT_MAX_RESPONSE_BYTES), HARD_MAX_RESPONSE_BYTES)
    cancel_body: dict[str, Any] = {"jobId": job_id}
    headers = _build_request_headers(endpoint, cfg, method="POST", url=cancel_url, body=cancel_body)
    try:
        status, _, _ = await _post_json_bounded(
            cancel_url,
            cancel_body,
            headers=headers,
            allowlist_cidrs=allowlist,
            provider=provider,
            timeout_s=max(1.0, min(float(timeout_s), 15.0)),
            max_bytes=max_bytes,
        )
        return 200 <= status < 300
    except Exception:
        return False


def _strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()


def _kserve_encode_inputs(payload: dict[str, Any]) -> dict[str, Any]:
    """Encode a plain dict or `{inputs: [...]}` into KServe v2 inference request format."""
    if isinstance(payload.get("inputs"), list) and all(isinstance(x, dict) and "name" in x for x in payload["inputs"]):
        return payload
    tensors = []
    for k, v in payload.items():
        if isinstance(v, list):
            flat = v
            shape = [len(v)]
            sample = v[0] if v else 0.0
        else:
            flat = [v]
            shape = [1]
            sample = v
        if isinstance(sample, bool):
            dtype = "BOOL"
        elif isinstance(sample, int):
            dtype = "INT64"
        elif isinstance(sample, float):
            dtype = "FP32"
        else:
            dtype = "BYTES"
            flat = [str(item) for item in flat]
        tensors.append({"name": str(k), "shape": shape, "datatype": dtype, "data": flat})
    return {"inputs": tensors}


def _kserve_decode_outputs(body: Any) -> Any:
    if isinstance(body, dict) and isinstance(body.get("outputs"), list):
        out: dict[str, Any] = {}
        for item in body["outputs"]:
            if isinstance(item, dict) and "name" in item:
                data = item.get("data")
                out[str(item["name"])] = data[0] if isinstance(data, list) and len(data) == 1 else data
        return out
    return body


def _kserve_encode_batch_inputs(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Stack homogeneous dict payloads into batched KServe v2 tensors `[N, ...]`."""
    if not items or any(not isinstance(it, dict) for it in items):
        return None
    if any(isinstance(it.get("inputs"), list) for it in items):
        return None
    first_keys = list(items[0].keys())
    if not first_keys or any(list(it.keys()) != first_keys for it in items[1:]):
        return None
    n = len(items)
    tensors = []
    for k in first_keys:
        vals = [it[k] for it in items]
        if all(isinstance(v, list) for v in vals):
            inner_len = len(vals[0])
            if any(len(v) != inner_len for v in vals):
                return None
            flat = [elem for sub in vals for elem in sub]
            shape = [n, inner_len]
            sample = flat[0] if flat else 0.0
        elif all(not isinstance(v, (list, dict)) for v in vals):
            flat = list(vals)
            shape = [n]
            sample = next((v for v in flat if v is not None), 0.0)
        else:
            return None
        if isinstance(sample, bool):
            dtype = "BOOL"
        elif isinstance(sample, int):
            dtype = "INT64"
        elif isinstance(sample, float):
            dtype = "FP32"
        else:
            dtype = "BYTES"
            flat = [str(elem) for elem in flat]
        tensors.append({"name": str(k), "shape": shape, "datatype": dtype, "data": flat})
    return {"inputs": tensors}


def _kserve_decode_batch_outputs(body: Any, batch_size: int) -> list[Any]:
    if not isinstance(body, dict) or not isinstance(body.get("outputs"), list):
        return [body for _ in range(batch_size)]
    per_item: list[dict[str, Any]] = [{} for _ in range(batch_size)]
    for item in body["outputs"]:
        if not isinstance(item, dict) or "name" not in item:
            continue
        name = str(item["name"])
        data = item.get("data")
        if isinstance(data, list) and batch_size > 0 and len(data) >= batch_size and len(data) % batch_size == 0:
            stride = len(data) // batch_size
            for i in range(batch_size):
                chunk = data[i * stride : (i + 1) * stride]
                per_item[i][name] = chunk[0] if stride == 1 else chunk
        else:
            val = data[0] if isinstance(data, list) and len(data) == 1 else data
            for i in range(batch_size):
                per_item[i][name] = val
    return per_item


async def invoke_model_endpoint(
    endpoint: dict[str, Any],
    payload: dict[str, Any],
    *,
    sensitive_fields: set[str] | None = None,
    timeout_override_s: float | None = None,
) -> dict[str, Any]:
    """Invoke any registered ModelEndpoint via its configured protocol adapter."""
    adapter = str(endpoint.get("adapterType") or "rest_mapped").lower()
    base_url = str(endpoint.get("baseUrl") or "").rstrip("/")
    cfg = endpoint.get("adapterConfig") if isinstance(endpoint.get("adapterConfig"), dict) else {}
    timeout_s = float(timeout_override_s or cfg.get("timeoutS") or 30.0)
    max_bytes = min(int(cfg.get("maxResponseBytes") or DEFAULT_MAX_RESPONSE_BYTES), HARD_MAX_RESPONSE_BYTES)
    allowlist = endpoint.get("networkAllowlist") or []
    provider = str(endpoint.get("provider") or "")

    redacted_fields: list[str] = []
    safe_payload = payload
    if endpoint.get("dataBoundary") == "external_cloud":
        safe_payload, redacted_fields = redact_sensitive_payload(payload, sensitive_fields=sensitive_fields)

    model_name = str(endpoint.get("modelName") or "")
    path_suffix = str(cfg.get("path") or "").strip()

    if adapter == "openai_chat":
        url = f"{base_url}{path_suffix or '/chat/completions'}"
        messages = safe_payload.get("messages")
        if not isinstance(messages, list):
            sys_prompt = str(safe_payload.get("systemPrompt") or cfg.get("systemPrompt") or "")
            user_prompt = str(safe_payload.get("prompt") or json.dumps(safe_payload, ensure_ascii=False))
            messages = ([
                {"role": "system", "content": sys_prompt}
            ] if sys_prompt else []) + [{"role": "user", "content": user_prompt}]
        req_body: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": float(safe_payload.get("temperature", cfg.get("temperature", 0.2))),
        }
        if safe_payload.get("jsonMode") or cfg.get("jsonMode"):
            req_body["response_format"] = {"type": "json_object"}
        headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
        status, body, ms = await _post_json_bounded(
            url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
        )
        if status >= 400:
            raise AppError(f"模型服务返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502, details={"httpStatus": status})
        choice = ((body.get("choices") or [{}])[0] if isinstance(body, dict) else {})
        msg = choice.get("message") if isinstance(choice, dict) else {}
        content = _strip_think(str((msg or {}).get("content") or ""))
        reasoning = str((msg or {}).get("reasoning_content") or "")
        usage = body.get("usage") if isinstance(body, dict) else {}
        return {
            "output": content,
            "reasoning": reasoning,
            "usage": usage,
            "latencyMs": ms,
            "modelKey": endpoint.get("modelKey"),
            "redactedFields": redacted_fields,
        }

    if adapter == "anthropic_messages":
        url = f"{base_url}{path_suffix or '/v1/messages'}"
        messages = safe_payload.get("messages") or [{"role": "user", "content": str(safe_payload.get("prompt") or json.dumps(safe_payload, ensure_ascii=False))}]
        req_body = {
            "model": model_name,
            "max_tokens": int(safe_payload.get("maxTokens") or cfg.get("maxTokens") or 2048),
            "messages": messages,
        }
        sys_prompt = str(safe_payload.get("systemPrompt") or cfg.get("systemPrompt") or "")
        if sys_prompt:
            req_body["system"] = sys_prompt
        headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
        headers.setdefault("anthropic-version", "2023-06-01")
        status, body, ms = await _post_json_bounded(
            url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
        )
        if status >= 400:
            raise AppError(f"Anthropic 模型返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
        blocks = body.get("content") if isinstance(body, dict) else []
        text_out = "".join(b.get("text", "") for b in (blocks or []) if isinstance(b, dict) and b.get("type") == "text")
        return {"output": text_out, "usage": body.get("usage") or {}, "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}

    if adapter == "ollama_chat":
        url = f"{base_url}{path_suffix or '/api/chat'}"
        raw_messages = safe_payload.get("messages")
        if isinstance(raw_messages, list):
            messages = list(raw_messages)
        else:
            messages = [{"role": "user", "content": str(safe_payload.get("prompt") or json.dumps(safe_payload, ensure_ascii=False))}]
        sys_prompt = str(safe_payload.get("systemPrompt") or cfg.get("systemPrompt") or "")
        if sys_prompt and not (messages and isinstance(messages[0], dict) and messages[0].get("role") == "system"):
            messages = [{"role": "system", "content": sys_prompt}, *messages]
        req_body = {"model": model_name, "messages": messages, "stream": False}
        if safe_payload.get("jsonMode") or cfg.get("jsonMode"):
            req_body["format"] = "json"
        temp = safe_payload.get("temperature") if safe_payload.get("temperature") is not None else cfg.get("temperature")
        if temp is not None and not isinstance(temp, bool):
            req_body["options"] = {"temperature": float(temp)}
        headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
        status, body, ms = await _post_json_bounded(
            url, req_body, headers=headers, allowlist_cidrs=allowlist, provider="ollama", timeout_s=timeout_s, max_bytes=max_bytes
        )
        if status >= 400:
            raise AppError(f"Ollama 模型返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
        content = _strip_think(str(((body.get("message") or {}) if isinstance(body, dict) else {}).get("content") or ""))
        usage: dict[str, Any] = {}
        if isinstance(body, dict) and ("prompt_eval_count" in body or "eval_count" in body):
            pt = int(body.get("prompt_eval_count") or 0)
            ct = int(body.get("eval_count") or 0)
            usage = {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}
        return {"output": content, "usage": usage, "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}

    if adapter in ("openai_embeddings", "ollama_embeddings"):
        texts = safe_payload.get("texts") or ([safe_payload["text"]] if "text" in safe_payload else [])
        if adapter == "openai_embeddings":
            url = f"{base_url}{path_suffix or '/embeddings'}"
            req_body = {"model": model_name, "input": texts}
            headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
            status, body, ms = await _post_json_bounded(
                url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
            )
            if status >= 400:
                raise AppError(f"向量模型返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
            rows = sorted(body.get("data") or [], key=lambda x: x.get("index", 0)) if isinstance(body, dict) else []
            vectors = [r.get("embedding") for r in rows if isinstance(r, dict)]
            usage = body.get("usage") if isinstance(body, dict) and isinstance(body.get("usage"), dict) else {}
        else:
            url = f"{base_url}{path_suffix or '/api/embed'}"
            req_body = {"model": model_name, "input": texts}
            headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
            status, body, ms = await _post_json_bounded(
                url, req_body, headers=headers, allowlist_cidrs=allowlist, provider="ollama", timeout_s=timeout_s, max_bytes=max_bytes
            )
            if status >= 400:
                raise AppError(f"Ollama 向量模型返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
            vectors = body.get("embeddings") or [] if isinstance(body, dict) else []
            usage = {}
        return {"output": {"embeddings": vectors, "count": len(vectors)}, "usage": usage, "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}

    if adapter == "cohere_rerank":
        url = f"{base_url}{path_suffix or '/rerank'}"
        req_body = {
            "model": model_name,
            "query": str(safe_payload.get("query") or ""),
            "documents": list(safe_payload.get("documents") or []),
            "top_n": int(safe_payload.get("topN") or safe_payload.get("top_n") or 10),
        }
        headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
        status, body, ms = await _post_json_bounded(
            url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
        )
        if status >= 400:
            raise AppError(f"重排模型返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
        results = body.get("results") if isinstance(body, dict) else []
        return {"output": {"results": results}, "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}

    if adapter == "kserve_v2":
        url = f"{base_url}{path_suffix or f'/v2/models/{model_name}/infer'}"
        req_body = _kserve_encode_inputs(safe_payload)
        headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
        status, body, ms = await _post_json_bounded(
            url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
        )
        if status >= 400:
            raise AppError(f"KServe v2 模型服务返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
        return {"output": _kserve_decode_outputs(body), "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}

    if adapter == "rengu_envelope_v1":
        url = f"{base_url}{path_suffix}"
        req_body = {
            "functionId": str(safe_payload.get("_functionId") or endpoint.get("code") or ""),
            "version": str(safe_payload.get("_version") or "v1.0.0"),
            "revision": str(cfg.get("revision") or model_name or "1"),
            "input": safe_payload,
        }
        headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
        status, body, ms = await _post_json_bounded(
            url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
        )
        if status >= 400 or not isinstance(body, dict) or "output" not in body:
            raise AppError(f"远程模型信封响应无效（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
        return {"output": body["output"], "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}

    if adapter == "rengu_job_v1":
        started_wall = time.monotonic()
        submit_url = f"{base_url}{path_suffix or '/jobs'}"
        clean_input = {k: v for k, v in safe_payload.items() if not str(k).startswith("_")}
        submit_body = {
            "functionId": str(safe_payload.get("_functionId") or endpoint.get("code") or endpoint.get("modelKey") or ""),
            "version": str(safe_payload.get("_version") or "v1.0.0"),
            "revision": str(cfg.get("revision") or model_name or "1"),
            "input": clean_input,
        }
        poll_timeout_s = max(1.0, min(float(timeout_override_s or cfg.get("jobTimeoutS") or cfg.get("timeoutS") or 60.0), 300.0))
        submit_headers = _build_request_headers(endpoint, cfg, method="POST", url=submit_url, body=submit_body)
        status, body, submit_ms = await _post_json_bounded(
            submit_url,
            submit_body,
            headers=submit_headers,
            allowlist_cidrs=allowlist,
            provider=provider,
            timeout_s=min(poll_timeout_s, 30.0),
            max_bytes=max_bytes,
        )
        if status >= 400 or not isinstance(body, dict):
            raise AppError(
                f"异步模型任务提交失败（HTTP {status}）",
                code="MODEL_UPSTREAM_ERROR",
                status_code=502,
                details={"httpStatus": status},
            )
        job_id = str(body.get("jobId") or body.get("job_id") or body.get("id") or "").strip()
        init_state = str(body.get("status") or "").lower()
        if init_state in ("succeeded", "completed") and "output" in body:
            return {
                "output": body.get("output"),
                "jobId": job_id or None,
                "status": "succeeded",
                "progress": body.get("progress", 100),
                "latencyMs": submit_ms,
                "modelKey": endpoint.get("modelKey"),
                "redactedFields": redacted_fields,
            }
        if init_state in ("failed", "error"):
            raise AppError(
                f"异步模型任务执行失败（{body.get('errorCode') or body.get('error') or 'FAILED'}）",
                code="MODEL_JOB_FAILED",
                status_code=502,
                details={"jobId": job_id or None, "errorCode": body.get("errorCode")},
            )
        if init_state in ("cancelled", "canceled"):
            raise AppError("异步模型任务已被取消", code="MODEL_JOB_CANCELLED", status_code=502, details={"jobId": job_id or None})
        if not job_id or not _SAFE_JOB_ID_RE.fullmatch(job_id):
            raise AppError("异步模型任务未返回有效的 jobId", code="MODEL_UPSTREAM_ERROR", status_code=502)

        poll_url = f"{submit_url.rstrip('/')}/{job_id}"
        deadline = started_wall + poll_timeout_s
        interval = max(0.02, min(float(cfg.get("pollIntervalS") or 0.5), 5.0))
        max_interval = max(interval, min(5.0, poll_timeout_s / 4.0))
        max_polls = max(1, min(int(cfg.get("maxPolls") or 200), 500))

        for _ in range(max_polls):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            poll_headers = _build_request_headers(endpoint, cfg, method="GET", url=poll_url, body=None)
            poll_status, poll_body, _ = await _get_json_bounded(
                poll_url,
                headers=poll_headers,
                allowlist_cidrs=allowlist,
                provider=provider,
                timeout_s=min(remaining, 30.0),
                max_bytes=max_bytes,
            )
            if poll_status >= 400 or not isinstance(poll_body, dict):
                raise AppError(
                    f"异步模型任务轮询失败（HTTP {poll_status}）",
                    code="MODEL_UPSTREAM_ERROR",
                    status_code=502,
                    details={"httpStatus": poll_status, "jobId": job_id},
                )
            job_state = str(poll_body.get("status") or "").lower()
            if job_state in ("succeeded", "completed"):
                return {
                    "output": poll_body.get("output"),
                    "jobId": job_id,
                    "status": "succeeded",
                    "progress": poll_body.get("progress", 100),
                    "latencyMs": max(0, int((time.monotonic() - started_wall) * 1000)),
                    "modelKey": endpoint.get("modelKey"),
                    "redactedFields": redacted_fields,
                }
            if job_state in ("failed", "error"):
                raise AppError(
                    f"异步模型任务执行失败（{poll_body.get('errorCode') or poll_body.get('error') or 'FAILED'}）",
                    code="MODEL_JOB_FAILED",
                    status_code=502,
                    details={"jobId": job_id, "errorCode": poll_body.get("errorCode")},
                )
            if job_state in ("cancelled", "canceled"):
                raise AppError(
                    "异步模型任务已被取消",
                    code="MODEL_JOB_CANCELLED",
                    status_code=502,
                    details={"jobId": job_id},
                )
            sleep_for = min(interval, max(0.0, deadline - time.monotonic()))
            if sleep_for <= 0:
                break
            await asyncio.sleep(sleep_for)
            interval = min(max_interval, interval * 1.5)

        cancelled = await cancel_rengu_job(endpoint, job_id, timeout_s=5.0)
        raise AppError(
            f"异步模型任务执行超时（jobId={job_id}）",
            code="MODEL_JOB_TIMEOUT",
            status_code=504,
            details={"jobId": job_id, "cancelAttempted": True, "cancelled": cancelled},
        )

    # Default: `rest_mapped` — declarative JSON request mapping + JSONPath response extraction for ANY REST ML API!
    url = f"{base_url}{path_suffix}"
    req_template = cfg.get("requestMapping")
    req_body = render_template(req_template, {"input": safe_payload, "model": model_name}) if req_template is not None else safe_payload
    if not isinstance(req_body, dict):
        req_body = {"input": req_body}
    headers = _build_request_headers(endpoint, cfg, method="POST", url=url, body=req_body)
    status, body, ms = await _post_json_bounded(
        url, req_body, headers=headers, allowlist_cidrs=allowlist, provider=provider, timeout_s=timeout_s, max_bytes=max_bytes
    )
    if status >= 400:
        raise AppError(f"外部模型 REST 服务返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502, details={"httpStatus": status})

    extract_spec = cfg.get("responseExtract")
    if isinstance(extract_spec, str) and extract_spec.strip():
        output = extract_json_path(body, extract_spec)
    elif isinstance(extract_spec, dict) and extract_spec:
        output = {out_k: extract_json_path(body, str(jpath)) for out_k, jpath in extract_spec.items()}
    else:
        output = body
    return {"output": output, "latencyMs": ms, "modelKey": endpoint.get("modelKey"), "redactedFields": redacted_fields}


def endpoint_to_runtime_dict(ep: Any) -> dict[str, Any]:
    """Normalize a `ModelEndpoint` ORM row or runtime dict into the adapter runtime dict."""
    if isinstance(ep, dict):
        return ep
    return {
        "id": ep.id,
        "code": ep.code,
        "modelKey": ep.model_key,
        "name": ep.name,
        "description": ep.description,
        "scope": ep.scope,
        "ontologyId": ep.ontology_id,
        "modelKind": ep.model_kind,
        "adapterType": ep.adapter_type,
        "provider": ep.provider,
        "baseUrl": ep.base_url,
        "modelName": ep.model_name,
        "capabilities": ep.capabilities_json or {},
        "adapterConfig": ep.adapter_config_json or {},
        "authType": ep.auth_type,
        "authHeader": ep.auth_header,
        "authCipher": ep.auth_cipher,
        "hasSecret": bool(ep.auth_cipher),
        "networkAllowlist": ep.network_allowlist_json or [],
        "dataBoundary": ep.data_boundary,
        "fallbackModelKey": ep.fallback_model_key,
        "status": ep.status,
    }


async def resolve_model_chain(
    session: Any,
    oid: int | None,
    key_or_slot: str,
) -> list[Any]:
    """Resolve an ordered, deduplicated fallback chain: primary -> route fallbacks -> endpoint fallback."""
    from sqlalchemy import or_, select
    from app.core.schema_probe import relation_exists
    from app.modules.models.models import ModelEndpoint, ModelRoute

    if session is None or not await relation_exists(session, "public.ml_model_endpoint"):
        return []

    async def _resolve_ep(mk: str) -> ModelEndpoint | None:
        cleaned = str(mk or "").strip()
        if not cleaned:
            return None
        scope_cond = (
            or_(ModelEndpoint.ontology_id == oid, ModelEndpoint.ontology_id.is_(None))
            if oid is not None
            else ModelEndpoint.ontology_id.is_(None)
        )
        rows = list(
            await session.scalars(
                select(ModelEndpoint)
                .where(
                    ModelEndpoint.model_key == cleaned,
                    ModelEndpoint.status == "active",
                    scope_cond,
                )
                .order_by(ModelEndpoint.ontology_id.desc().nullslast())
            )
        )
        return rows[0] if rows else None

    primary_key = str(key_or_slot or "").strip()
    route_fallbacks: list[str] = []
    if primary_key.startswith("slot:") or primary_key.startswith("default_"):
        slot_name = primary_key.split(":", 1)[1] if ":" in primary_key else primary_key.removeprefix("default_")
        if await relation_exists(session, "public.ml_model_route"):
            scope_cond = (
                or_(ModelRoute.ontology_id == oid, ModelRoute.ontology_id.is_(None))
                if oid is not None
                else ModelRoute.ontology_id.is_(None)
            )
            route = await session.scalar(
                select(ModelRoute)
                .where(ModelRoute.slot == slot_name, scope_cond)
                .order_by(ModelRoute.ontology_id.desc().nullslast())
            )
            if route is not None:
                primary_key = route.primary_model_key
                route_fallbacks = [str(k).strip() for k in (route.fallback_model_keys_json or []) if str(k or "").strip()]

    chain: list[ModelEndpoint] = []
    seen_ids: set[int] = set()

    def _append(ep: ModelEndpoint | None) -> None:
        if ep is not None and ep.id not in seen_ids:
            seen_ids.add(ep.id)
            chain.append(ep)

    primary = await _resolve_ep(primary_key)
    _append(primary)
    for fb_key in route_fallbacks:
        _append(await _resolve_ep(fb_key))
    if primary is not None and primary.fallback_model_key:
        _append(await _resolve_ep(primary.fallback_model_key))
    return chain


async def invoke_model_with_fallback(
    chain: list[Any],
    payload: dict[str, Any],
    *,
    sensitive_fields: set[str] | None = None,
    timeout_override_s: float | None = None,
    before_invoke: Callable[[Any], Awaitable[None]] | None = None,
    invoker: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Invoke endpoints across a resolved fallback chain (primary -> route fallbacks -> endpoint fallback)."""
    if not chain:
        raise AppError("未找到可用模型端点", code="MODEL_NOT_FOUND", status_code=404)
    call_fn = invoker or invoke_model_endpoint
    last_err: Exception | None = None
    for idx, ep in enumerate(chain):
        if before_invoke is not None:
            await before_invoke(ep)
        try:
            result = await call_fn(
                endpoint_to_runtime_dict(ep),
                payload,
                sensitive_fields=sensitive_fields,
                timeout_override_s=timeout_override_s,
            )
            result["fallbackUsed"] = idx > 0
            return result
        except AppError as err:
            last_err = err
            if idx + 1 >= len(chain) or err.status_code < 500:
                raise
    assert last_err is not None
    raise last_err


async def invoke_model_batch(
    ep_runtime: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    max_concurrency: int = 8,
    sensitive_fields: set[str] | None = None,
    timeout_override_s: float | None = None,
    invoker: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """True batch execution: native batch for embeddings & KServe v2 stacked tensors; bounded asyncio concurrency otherwise."""
    if not items:
        return []
    ep_dict = endpoint_to_runtime_dict(ep_runtime)
    adapter = str(ep_dict.get("adapterType") or "rest_mapped").lower()
    call_fn = invoker or invoke_model_endpoint

    # 1) Native batch array for OpenAI / Ollama embeddings
    if adapter in ("openai_embeddings", "ollama_embeddings"):
        all_texts: list[str] = []
        slices: list[tuple[int, int]] = []
        for item in items:
            if isinstance(item.get("texts"), list):
                part = [str(t) for t in item["texts"]]
            elif "text" in item and item["text"] is not None:
                part = [str(item["text"])]
            else:
                part = []
            start = len(all_texts)
            all_texts.extend(part)
            slices.append((start, len(part)))
        if all_texts:
            res = await call_fn(
                ep_dict,
                {"texts": all_texts},
                sensitive_fields=sensitive_fields,
                timeout_override_s=timeout_override_s,
            )
            vectors = ((res.get("output") or {}) if isinstance(res, dict) else {}).get("embeddings") or []
            total_ms = int(res.get("latencyMs") or 0)
            mk = res.get("modelKey") or ep_dict.get("modelKey")
            redacted = list(res.get("redactedFields") or [])
            usage = res.get("usage") or {}
            out_list: list[dict[str, Any]] = []
            for idx, (start, count) in enumerate(slices):
                sub_vecs = vectors[start : start + count] if count > 0 else []
                out_list.append({
                    "output": {"embeddings": sub_vecs, "count": len(sub_vecs)},
                    "latencyMs": total_ms,
                    "modelKey": mk,
                    "usage": usage if idx == 0 else {},
                    "redactedFields": redacted,
                    "batched": True,
                })
            return out_list
        return [
            {
                "output": {"embeddings": [], "count": 0},
                "latencyMs": 0,
                "modelKey": ep_dict.get("modelKey"),
                "usage": {},
                "redactedFields": [],
                "batched": True,
            }
            for _ in items
        ]

    # 2) Native stacked tensors for KServe v2 when inputs are homogeneous
    if adapter == "kserve_v2" and len(items) > 1 and invoker is None:
        safe_items = items
        redacted_all: list[str] = []
        if ep_dict.get("dataBoundary") == "external_cloud":
            safe_items = []
            for item in items:
                cleaned, red = redact_sensitive_payload(item, sensitive_fields=sensitive_fields)
                safe_items.append(cleaned)
                redacted_all.extend(red)
            redacted_all = sorted(set(redacted_all))
        stacked = _kserve_encode_batch_inputs(safe_items)
        if stacked is not None:
            base_url = str(ep_dict.get("baseUrl") or "").rstrip("/")
            cfg = ep_dict.get("adapterConfig") if isinstance(ep_dict.get("adapterConfig"), dict) else {}
            model_name = str(ep_dict.get("modelName") or "")
            path_suffix = str(cfg.get("path") or "").strip()
            url = f"{base_url}{path_suffix or f'/v2/models/{model_name}/infer'}"
            timeout_s = float(timeout_override_s or cfg.get("timeoutS") or 30.0)
            max_bytes = min(int(cfg.get("maxResponseBytes") or DEFAULT_MAX_RESPONSE_BYTES), HARD_MAX_RESPONSE_BYTES)
            allowlist = ep_dict.get("networkAllowlist") or []
            provider = str(ep_dict.get("provider") or "")
            headers = _build_request_headers(ep_dict, cfg, method="POST", url=url, body=stacked)
            status, body, ms = await _post_json_bounded(
                url,
                stacked,
                headers=headers,
                allowlist_cidrs=allowlist,
                provider=provider,
                timeout_s=timeout_s,
                max_bytes=max_bytes,
            )
            if status >= 400:
                raise AppError(f"KServe v2 模型服务返回错误（HTTP {status}）", code="MODEL_UPSTREAM_ERROR", status_code=502)
            decoded_list = _kserve_decode_batch_outputs(body, len(items))
            return [
                {
                    "output": decoded_out,
                    "latencyMs": ms,
                    "modelKey": ep_dict.get("modelKey"),
                    "usage": {},
                    "redactedFields": redacted_all,
                    "batched": True,
                }
                for decoded_out in decoded_list
            ]

    # 3) Bounded asyncio.Semaphore concurrency for chat / rest / rerank / job / heterogeneous KServe
    sem = asyncio.Semaphore(max(1, int(max_concurrency)))

    async def _run_one(item: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            return await call_fn(
                ep_dict,
                dict(item),
                sensitive_fields=sensitive_fields,
                timeout_override_s=timeout_override_s,
            )

    return list(await asyncio.gather(*(_run_one(it) for it in items)))
