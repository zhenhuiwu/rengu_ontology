"""Shared model configuration. Saving never calls a model or returns reversible credentials."""

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict, Field, SecretStr, TypeAdapter, field_validator, model_validator
from sqlalchemy import event, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.common.auth import CurrentUser, require_func
from app.core.config import get_settings
from app.core.errors import AppError, VersionConflict
from app.core.schema import ApiModel, DateTimeMin
from app.core.schema_probe import relation_exists
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.admin.models import PlatformSetting
from app.modules.admin.repo import insert_audit
from app.modules.data.secrets import decrypt_password, encrypt_password

Usage = Literal["qa", "ontology"]
RuntimeUsage = Literal["qa", "ontology", "fast", "reasoning", "vision", "embedding", "rerank"]
LABELS = {"qa": "问数解析", "ontology": "本体生成润色"}
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"
MODEL_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$"
router = APIRouter(prefix="/settings/models", tags=["admin"])
ViewUser = Annotated[CurrentUser, Depends(require_func("settings", "view"))]
ManageUser = Annotated[CurrentUser, Depends(require_func("settings", "manage"))]

MODEL_RUNTIME_CACHE_TTL_S = 30.0
_MODEL_RUNTIME_CACHE_MAX_ENTRIES = 64
_MODEL_RUNTIME_CACHE: OrderedDict[tuple[str, int | None, bool, str], tuple[float, "ModelRuntime"]] = OrderedDict()

_METADATA_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.aws.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "metadata.azure.internal",
    "metadata.tencentyun.com",
    "metadata.aliyun.com",
    "169.254.169.254",
    "100.100.100.200",
    "fd00:ec2::254",
})
_METADATA_NETWORKS = (
    ipaddress.ip_network("169.254.169.254/32"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("192.0.0.192/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


def _allowed_llm_hosts(settings=None) -> frozenset[str]:
    if settings is None:
        settings = get_settings()
    raw = getattr(settings, "llm_allowed_hosts", None) or ""
    parts = [str(item) for item in raw] if isinstance(raw, (list, tuple, set, frozenset)) else str(raw).split(",")
    out: set[str] = set()
    for part in parts:
        host = part.strip().lower().rstrip(".")
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if host:
            out.add(host)
    return frozenset(out)


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    clean = host.strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    if "%" in clean:
        clean = clean.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_obfuscated_ip_host(host: str) -> bool:
    if _parse_ip(host) is not None or not host:
        return False
    labels = host.split(".")
    if len(labels) == 1:
        return host.isdigit() or bool(re.fullmatch(r"0x[0-9a-f]+", host))
    return all(
        label.isdigit() or bool(re.fullmatch(r"0x[0-9a-f]+", label))
        for label in labels
        if label
    )


def _is_loopback_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    ip = _parse_ip(host)
    return ip is not None and ip.is_loopback


def _check_ip_policy(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    host: str,
    provider: str,
    settings=None,
) -> None:
    if settings is None:
        settings = get_settings()
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if any(ip in net for net in _METADATA_NETWORKS):
        raise ValueError("模型地址不允许指向云元数据服务地址")
    if ip.is_link_local:
        raise ValueError("模型地址不允许指向链路本地地址（link-local）")
    if ip.is_multicast:
        raise ValueError("模型地址不允许指向多播地址")
    if ip.is_unspecified:
        raise ValueError("模型地址不允许指向未指定地址（0.0.0.0 / ::）")
    if ip.is_loopback:
        allowed = _allowed_llm_hosts(settings)
        if not (
            provider == "ollama"
            or host in allowed
            or str(ip) in allowed
            or getattr(settings, "env", "dev") != "prod"
        ):
            raise ValueError("生产环境仅允许本机 Ollama 或白名单主机访问回环地址")
    elif ip.is_private and getattr(settings, "env", "dev") == "prod":
        allowed = _allowed_llm_hosts(settings)
        if not (host in allowed or str(ip) in allowed):
            raise ValueError("生产环境禁止模型地址指向内网私有 IP 地址（请在 RENGU_LLM_ALLOWED_HOSTS 显式放行）")


def validate_model_url_static(value: str) -> str:
    value = value.strip().rstrip("/")
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ValueError("模型地址格式无效") from None
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or any(c.isspace() or ord(c) < 32 for c in value)
        or "\\" in value
        or port == 0
    ):
        raise ValueError("模型地址格式无效，请填写 HTTP(S) Base URL")
    if "@" in url.netloc or url.username or url.password:
        raise ValueError("模型地址不能包含凭据，请填写密钥字段")
    if "?" in value or url.query:
        raise ValueError("模型地址暂不支持查询参数，请移除后重试")
    if "#" in value or url.fragment:
        raise ValueError("地址片段不会发送给模型服务，请移除后重试")
    host = url.hostname.lower().rstrip(".")
    if host in _METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        raise ValueError("模型地址不允许指向云元数据服务主机")
    ip = _parse_ip(host)
    if ip is not None:
        if any(ip in net for net in _METADATA_NETWORKS):
            raise ValueError("模型地址不允许指向云元数据服务地址")
        if ip.is_link_local:
            raise ValueError("模型地址不允许指向链路本地地址（link-local）")
        if ip.is_multicast:
            raise ValueError("模型地址不允许指向多播地址")
        if ip.is_unspecified:
            raise ValueError("模型地址不允许指向未指定地址（0.0.0.0 / ::）")
    elif _is_obfuscated_ip_host(host):
        raise ValueError("模型地址不支持非标准数值主机格式，请填写标准域名或 IP 地址")
    return value


def validate_model_url_policy(value: str, *, provider: str = "openai", settings=None) -> str:
    value = validate_model_url_static(value)
    if settings is None:
        settings = get_settings()
    url = urlsplit(value)
    host = (url.hostname or "").lower().rstrip(".")
    allowed = _allowed_llm_hosts(settings)
    ip = _parse_ip(host)
    if ip is not None:
        _check_ip_policy(ip, host=host, provider=provider, settings=settings)
    elif _is_loopback_host(host):
        if not (provider == "ollama" or host in allowed or getattr(settings, "env", "dev") != "prod"):
            raise ValueError("生产环境仅允许本机 Ollama 或白名单主机访问回环地址")
    if getattr(settings, "env", "dev") == "prod" and url.scheme != "https":
        is_loopback_ollama = provider == "ollama" and _is_loopback_host(host)
        if host not in allowed and not is_loopback_ollama:
            raise ValueError("生产环境模型地址必须使用 HTTPS，除非主机位于白名单或为本机 Ollama")
    return value


async def check_model_endpoint_ssrf(base_url: str, *, provider: str, settings=None) -> None:
    """Validate static URL policy AND resolve DNS to block SSRF to forbidden IPs."""
    if settings is None:
        settings = get_settings()
    validated = validate_model_url_policy(base_url, provider=provider, settings=settings)
    url = urlsplit(validated)
    host = (url.hostname or "").lower().rstrip(".")
    port = url.port or (443 if url.scheme == "https" else 80)
    infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise socket.gaierror("无法解析模型服务主机")
    allowed = _allowed_llm_hosts(settings)
    is_prod_http_unlisted = (
        getattr(settings, "env", "dev") == "prod"
        and url.scheme != "https"
        and host not in allowed
    )
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        raw_ip = sockaddr[0]
        ip = _parse_ip(raw_ip)
        if ip is None:
            raise ValueError("模型服务主机解析结果无效")
        _check_ip_policy(ip, host=host, provider=provider, settings=settings)
        if is_prod_http_unlisted and not (provider == "ollama" and ip.is_loopback):
            raise ValueError("生产环境非回环模型地址必须使用 HTTPS")


class ModelValue(ApiModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai", "ollama"] = "openai"
    model: str = Field(pattern=MODEL_PATTERN)
    fast_model: str | None = Field(default=None, pattern=MODEL_PATTERN)
    embedding_model: str | None = Field(default=None, pattern=MODEL_PATTERN)
    base_url: str = Field(min_length=1, max_length=1000)
    timeout_sec: float = Field(ge=5, le=300, allow_inf_nan=False, strict=True)
    enabled: bool = Field(strict=True)
    auth_mode: Literal["key", "none"] = "key"

    @field_validator("fast_model", "embedding_model", mode="before")
    @classmethod
    def normalize_optional_model(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="before")
    @classmethod
    def ollama_defaults(cls, value):
        if isinstance(value, dict) and value.get("provider") == "ollama":
            value = dict(value)
            if "baseUrl" not in value and "base_url" not in value:
                value["base_url"] = DEFAULT_OLLAMA_BASE_URL
            if "authMode" not in value and "auth_mode" not in value:
                value["auth_mode"] = "none"
        return value

    @model_validator(mode="after")
    def compatible_url(self):
        self.base_url = validate_model_url_policy(self.base_url, provider=self.provider)
        if self.provider == "ollama" and not self.base_url.endswith("/v1"):
            self.base_url += "/v1"
        return self

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        return validate_model_url_static(value)


class ModelConnectionIn(ModelValue):
    model: str | None = Field(default=None, pattern=r"^(?:[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127})?$")
    api_key: SecretStr | None = None  # Omitted means keep; an empty string is never a delete command.

    @field_validator("api_key")
    @classmethod
    def valid_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            raw = value.get_secret_value()
            if not raw or len(raw) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in raw):
                raise ValueError("密钥不能为空，且须为不含空白的有效密钥")
        return value


class ModelSaveIn(ModelConnectionIn):
    model: str = Field(pattern=MODEL_PATTERN)
    lock_version: int = Field(ge=0, strict=True)


@dataclass(frozen=True)
class ModelRuntime:
    value: ModelValue
    api_key: SecretStr
    source: str
    key_source: str
    lock_version: int = 0
    updated_at: str | None = None
    # Model Hub retains the serving backend independently of the compatible wire protocol.
    serving_backend: str | None = None

    @property
    def chat_provider(self) -> str:
        return self.serving_backend or self.value.provider


def chat_provider_options(runtime: ModelRuntime) -> dict[str, str]:
    provider = getattr(runtime, "chat_provider", None)
    return {"provider": provider} if provider else {}


def environment_model(usage: RuntimeUsage | str) -> ModelRuntime:
    settings = get_settings()
    qa = usage != "ontology"
    prefix = "QA" if qa else "AUTO_ONTOLOGY"
    provider = os.environ.get(f"{prefix}_LLM_PROVIDER") or (
        settings.qa_llm_provider if qa else settings.auto_llm_provider
    )
    key = os.environ.get(
        "DASHSCOPE_API_KEY", settings.llm_api_key.get_secret_value() if settings.llm_api_key else ""
    ).strip()
    if provider == "ollama":
        key = ""  # A local provider must never inherit the shared cloud credential.
    base_model = (
        os.environ.get(f"{prefix}_LLM_MODEL")
        or (settings.qa_llm_model if qa else settings.auto_llm_model)
        or ("qwen3:8b" if provider == "ollama" else "qwen-flash")
    )
    fast_model = os.environ.get(f"{prefix}_LLM_FAST_MODEL") or (
        settings.qa_llm_fast_model if qa else settings.auto_llm_fast_model
    )
    embedding_model = (os.environ.get("QA_EMBEDDING_MODEL") or settings.qa_embedding_model) if qa else None
    if usage == "fast" and fast_model:
        base_model = fast_model
    elif usage == "embedding" and embedding_model:
        base_model = embedding_model
    value = ModelValue(
        provider=provider,
        model=base_model,
        fast_model=fast_model,
        embedding_model=embedding_model,
        base_url=os.environ.get(f"{prefix}_LLM_BASE_URL")
        or (settings.qa_llm_base_url if qa else settings.auto_llm_base_url)
        or (DEFAULT_OLLAMA_BASE_URL if provider == "ollama" else DEFAULT_BASE_URL),
        timeout_sec=float(
            os.environ.get(f"{prefix}_LLM_TIMEOUT_S")
            or (settings.qa_llm_timeout_s if qa else settings.auto_llm_timeout_s)
            or (30 if qa else 60)
        ),
        enabled=provider == "ollama" or bool(key),
        auth_mode="none" if provider == "ollama" else "key",
    )
    return ModelRuntime(value, SecretStr(key), "environment", "environment" if key else "none")


def origin(value: str) -> str:
    url = urlsplit(value)
    host = f"[{url.hostname}]" if ":" in (url.hostname or "") else url.hostname
    return f"{url.scheme}://{host}:{url.port or (443 if url.scheme == 'https' else 80)}"


def same_key_source(value: ModelValue, previous: ModelValue) -> bool:
    return (
        value.provider == previous.provider
        and origin(value.base_url) == origin(previous.base_url)
        and previous.auth_mode == "key"
    )


def _env_fingerprint(usage: RuntimeUsage | str) -> str:
    settings = get_settings()
    qa = usage != "ontology"
    prefix = "QA" if qa else "AUTO_ONTOLOGY"
    parts = (
        str(usage),
        getattr(settings, "env", "dev"),
        str(getattr(settings, "llm_allowed_hosts", "") or ""),
        os.environ.get(f"{prefix}_LLM_PROVIDER")
        or (settings.qa_llm_provider if qa else settings.auto_llm_provider),
        os.environ.get(f"{prefix}_LLM_MODEL")
        or (settings.qa_llm_model if qa else settings.auto_llm_model)
        or "",
        os.environ.get(f"{prefix}_LLM_FAST_MODEL")
        or (settings.qa_llm_fast_model if qa else settings.auto_llm_fast_model)
        or "",
        (os.environ.get("QA_EMBEDDING_MODEL") or settings.qa_embedding_model or "") if qa else "",
        os.environ.get(f"{prefix}_LLM_BASE_URL")
        or (settings.qa_llm_base_url if qa else settings.auto_llm_base_url)
        or "",
        str(
            os.environ.get(f"{prefix}_LLM_TIMEOUT_S")
            or (settings.qa_llm_timeout_s if qa else settings.auto_llm_timeout_s)
            or ""
        ),
        os.environ.get(
            "DASHSCOPE_API_KEY", settings.llm_api_key.get_secret_value() if settings.llm_api_key else ""
        ),
    )
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def clear_model_runtime_cache(usage: RuntimeUsage | str | None = None) -> None:
    """Clear the 30s process cache for load_model_runtime (all usages or a single usage)."""
    if usage is None:
        _MODEL_RUNTIME_CACHE.clear()
        return
    for key in [k for k in _MODEL_RUNTIME_CACHE if k[0] == usage]:
        _MODEL_RUNTIME_CACHE.pop(key, None)


_MODEL_HUB_SLOTS = frozenset({"qa", "ontology", "fast", "reasoning", "vision", "embedding", "rerank"})


def _valid_model_id(candidate: str | None) -> str | None:
    cleaned = str(candidate or "").strip()
    if cleaned and re.fullmatch(MODEL_PATTERN, cleaned):
        return cleaned
    return None


async def _load_model_hub_runtime(
    session: AsyncSession,
    usage: str,
    *,
    oid: int | None,
    decrypt_key: bool,
) -> ModelRuntime | None:
    """Resolve an active Model Hub `ml_model_route` -> `ml_model_endpoint` into a `ModelRuntime` (fail-soft)."""
    if usage not in _MODEL_HUB_SLOTS:
        return None
    if session is None or not isinstance(getattr(session, "info", None), dict) or not hasattr(session, "scalars"):
        return None
    try:
        if not await relation_exists(session, "public.ml_model_route"):
            return None
        if not await relation_exists(session, "public.ml_model_endpoint"):
            return None
    except Exception:
        return None

    from app.modules.models.models import ModelEndpoint, ModelRoute

    async def _find_route(slot_name: str) -> ModelRoute | None:
        scope_cond = (
            or_(ModelRoute.ontology_id == oid, ModelRoute.ontology_id.is_(None))
            if oid is not None
            else ModelRoute.ontology_id.is_(None)
        )
        rows = list(
            await session.scalars(
                select(ModelRoute)
                .where(ModelRoute.slot == slot_name, scope_cond)
                .order_by(ModelRoute.ontology_id.desc().nullslast())
                .execution_options(populate_existing=True)
            )
        )
        return rows[0] if rows else None

    async def _find_endpoint(model_key: str) -> ModelEndpoint | None:
        if not model_key:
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
                    ModelEndpoint.model_key == model_key,
                    ModelEndpoint.status == "active",
                    scope_cond,
                )
                .order_by(ModelEndpoint.ontology_id.desc().nullslast())
                .execution_options(populate_existing=True)
            )
        )
        return rows[0] if rows else None

    try:
        route = await _find_route(usage)
    except Exception:
        return None
    if route is None:
        return None

    candidate_keys = [route.primary_model_key, *(route.fallback_model_keys_json or [])]
    ep: ModelEndpoint | None = None
    for mk in candidate_keys:
        ep = await _find_endpoint(str(mk or "").strip())
        if ep is not None:
            break
    if ep is None:
        return None

    adapter_l = str(ep.adapter_type or "").lower()
    provider_l = str(ep.provider or "").lower()
    provider: Literal["openai", "ollama"] = (
        "ollama" if (adapter_l in ("ollama_chat", "ollama_embeddings") or provider_l == "ollama") else "openai"
    )
    model_id = _valid_model_id(ep.model_name) or _valid_model_id(ep.model_key)
    if not model_id:
        return None

    cfg = ep.adapter_config_json if isinstance(ep.adapter_config_json, dict) else {}
    caps = ep.capabilities_json if isinstance(ep.capabilities_json, dict) else {}
    raw_timeout = cfg.get("timeoutS") or cfg.get("timeoutSec") or (30.0 if usage != "ontology" else 60.0)
    try:
        timeout_sec = max(5.0, min(300.0, float(raw_timeout)))
    except (TypeError, ValueError):
        timeout_sec = 30.0 if usage != "ontology" else 60.0

    fast_model: str | None = _valid_model_id(cfg.get("fastModel") or caps.get("fastModel"))
    embedding_model: str | None = _valid_model_id(cfg.get("embeddingModel") or caps.get("embeddingModel"))
    if usage == "qa":
        fast_route = await _find_route("fast")
        if fast_route is not None:
            fast_ep = await _find_endpoint(fast_route.primary_model_key)
            if fast_ep is not None:
                fast_model = _valid_model_id(fast_ep.model_name) or _valid_model_id(fast_ep.model_key) or fast_model
        emb_route = await _find_route("embedding")
        if emb_route is not None:
            emb_ep = await _find_endpoint(emb_route.primary_model_key)
            if emb_ep is not None:
                embedding_model = _valid_model_id(emb_ep.model_name) or _valid_model_id(emb_ep.model_key) or embedding_model

    auth_type_l = str(ep.auth_type or "none").lower()
    use_key = auth_type_l != "none" and bool(ep.auth_cipher)
    auth_mode: Literal["key", "none"] = "key" if use_key else "none"
    key = ""
    if use_key and decrypt_key:
        decrypted = decrypt_password(ep.auth_cipher)
        if decrypted is None:
            raise AppError(
                "已保存的模型密钥无法解密，请更换密钥", code="MODEL_SECRET_UNAVAILABLE", status_code=503
            )
        key = decrypted

    try:
        value = ModelValue(
            provider=provider,
            model=model_id,
            fast_model=fast_model,
            embedding_model=embedding_model,
            base_url=str(ep.base_url or "").strip(),
            timeout_sec=timeout_sec,
            enabled=ep.status == "active",
            auth_mode=auth_mode,
        )
    except ValueError:
        return None

    updated_str = (
        TypeAdapter(DateTimeMin).dump_python(ep.updated_at, mode="json")
        if ep.updated_at is not None
        else None
    )
    return ModelRuntime(
        value,
        SecretStr(key),
        "model_hub",
        "model_hub" if use_key else "none",
        int(ep.lock_version or 1),
        updated_str,
        "ollama" if provider == "ollama" else provider_l,
    )


async def load_model_runtime(
    session: AsyncSession, usage: RuntimeUsage | str, *, decrypt_key: bool = True, use_cache: bool = True
) -> ModelRuntime:
    session_info = getattr(session, "info", None)
    raw_oid = session_info.get("ontology_id") if isinstance(session_info, dict) else None
    oid: int | None = raw_oid if isinstance(raw_oid, int) and raw_oid > 0 else None

    cache_key: tuple[str, int | None, bool, str] | None = None
    if use_cache:
        cache_key = (str(usage), oid, bool(decrypt_key), _env_fingerprint(usage))
        cached = _MODEL_RUNTIME_CACHE.get(cache_key)
        if cached is not None:
            ts, runtime = cached
            if time.monotonic() - ts < MODEL_RUNTIME_CACHE_TTL_S:
                _MODEL_RUNTIME_CACHE.move_to_end(cache_key)
                return runtime
            _MODEL_RUNTIME_CACHE.pop(cache_key, None)

    hub_runtime = await _load_model_hub_runtime(session, str(usage), oid=oid, decrypt_key=decrypt_key)
    if hub_runtime is not None:
        runtime = hub_runtime
    else:
        row = await session.scalar(
            select(PlatformSetting)
            .where(PlatformSetting.code == f"model:{usage}")
            .execution_options(populate_existing=True)
        )
        env = environment_model(usage)
        if row is None:
            runtime = env
        else:
            value = ModelValue.model_validate(row.value)
            env_allowed = same_key_source(value, env.value)
            key = env.api_key.get_secret_value() if value.auth_mode == "key" and env_allowed else ""
            if row.secret_enc and value.auth_mode == "key":
                key = decrypt_password(row.secret_enc) if decrypt_key else ""
            if decrypt_key and value.auth_mode == "key" and row.secret_enc and key is None:
                raise AppError(
                    "已保存的模型密钥无法解密，请更换密钥", code="MODEL_SECRET_UNAVAILABLE", status_code=503
                )
            runtime = ModelRuntime(
                value,
                SecretStr(key or ""),
                "database",
                ("database" if row.secret_enc else env.key_source if env_allowed else "none")
                if value.auth_mode == "key"
                else "none",
                row.lock_version,
                TypeAdapter(DateTimeMin).dump_python(row.updated_at, mode="json"),
            )
    if use_cache and cache_key is not None:
        if len(_MODEL_RUNTIME_CACHE) >= _MODEL_RUNTIME_CACHE_MAX_ENTRIES:
            _MODEL_RUNTIME_CACHE.popitem(last=False)
        _MODEL_RUNTIME_CACHE[cache_key] = (time.monotonic(), runtime)
    return runtime


def public_model(usage: Usage, runtime: ModelRuntime) -> dict:
    return {
        "usage": usage,
        "label": LABELS[usage],
        **runtime.value.model_dump(by_alias=True),
        "hasKey": runtime.key_source != "none",
        "source": runtime.source,
        "keySource": runtime.key_source,
        "lockVersion": runtime.lock_version,
        "updatedAt": runtime.updated_at,
    }


@router.get("")
async def model_settings(session: SessionDep, user: ViewUser) -> dict:
    return {
        "items": [
            public_model(usage, await load_model_runtime(session, usage, decrypt_key=False))
            for usage in LABELS
        ],
        "canManage": user.func.get("settings") == "manage",
    }


async def connection_key(session, usage: Usage, body: ModelConnectionIn) -> str:
    if body.auth_mode == "none":
        if body.api_key is not None:
            raise AppError("无鉴权模式不能同时提交密钥", code="VALIDATION_FAILED", status_code=422)
        return ""
    if body.api_key is not None:
        return body.api_key.get_secret_value()
    saved = await load_model_runtime(session, usage, decrypt_key=False)
    if not same_key_source(body, saved.value):
        raise AppError(
            "更换模型提供方、源站或启用密钥认证时，请填写新密钥",
            code="MODEL_SECRET_REQUIRED",
            status_code=422,
        )
    key = (await load_model_runtime(session, usage)).api_key.get_secret_value()
    if not key:
        raise AppError("检测密钥认证服务前请填写密钥", code="MODEL_SECRET_REQUIRED", status_code=422)
    return key


@router.post("/{usage}/connection")
async def model_connection(
    usage: Usage, body: ModelConnectionIn, session: SessionDep, user: ManageUser
) -> dict:
    """Read the draft endpoint's model directory; never save, infer, pull or follow redirects."""
    key = await connection_key(session, usage, body)
    result = {
        "ok": False,
        "provider": body.provider,
        "baseUrl": body.base_url,
        "modelOptions": [],
        "selectedModelAvailable": None,
        "fastModelAvailable": None,
        "embeddingModelAvailable": None,
        "error": None,
    }
    try:
        await check_model_endpoint_ssrf(body.base_url, provider=body.provider)
    except ValueError as exc:
        raise AppError(str(exc), code="MODEL_URL_BLOCKED", status_code=422) from None
    except socket.gaierror:
        result["error"] = "无法解析模型服务主机地址，请核对服务地址、网络及 DNS 配置"
        return result
    try:
        async with (
            httpx.AsyncClient(
                timeout=min(body.timeout_sec, 30),
                follow_redirects=False,
                trust_env=False,
                verify=True,
            ) as client,
            client.stream(
                "GET", f"{body.base_url}/models", headers={"Authorization": f"Bearer {key}"} if key else {}
            ) as response,
        ):
            response.raise_for_status()
            content = bytearray()
            async for part in response.aiter_bytes():
                content.extend(part)
                if len(content) > 1_048_576:
                    raise ValueError("directory too large")
        payload = json.loads(content)
        rows = payload.get("data") if isinstance(payload, dict) else None
        if (
            not isinstance(rows, list)
            or len(rows) > 10000
            or any(
                not isinstance(row, dict)
                or not isinstance(row.get("id"), str)
                or not re.fullmatch(MODEL_PATTERN, row["id"])
                for row in rows
            )
        ):
            raise ValueError("invalid model directory")
        models = sorted({row["id"] for row in rows})
        result.update(
            ok=True,
            modelOptions=[{"value": model, "label": model} for model in models],
            selectedModelAvailable=body.model in models if body.model else None,
            fastModelAvailable=body.fast_model in models if body.fast_model else None,
            embeddingModelAvailable=body.embedding_model in models if body.embedding_model else None,
        )
    except httpx.HTTPStatusError as error:
        result["error"] = (
            f"模型目录返回 HTTP {error.response.status_code}，请核对地址、认证及服务是否支持模型列表"
        )
    except httpx.TimeoutException:
        result["error"] = "读取模型目录超时，请核对服务状态和超时设置"
    except httpx.HTTPError:
        result["error"] = "无法连接模型目录，请核对服务地址、网络及 TLS 证书"
    except (ValueError, UnicodeError):
        result["error"] = "服务返回的模型目录格式无效或过大"
    return result


@router.put("/{usage}")
async def save_model_settings(
    usage: Usage, body: ModelSaveIn, session: SessionDep, user: ManageUser, request: Request
) -> dict:
    await get_adapter(session).xact_lock(session, f"platform:model:{usage}")
    row = await session.scalar(
        select(PlatformSetting)
        .where(PlatformSetting.code == f"model:{usage}")
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    actual = row.lock_version if row is not None else 0
    if actual != body.lock_version:
        raise VersionConflict(details={"expected": body.lock_version, "actual": actual})
    previous = ModelValue.model_validate(row.value) if row else environment_model(usage).value
    if body.auth_mode == "key" and body.api_key is None and not same_key_source(body, previous):
        raise AppError(
            "更换模型提供方、源站或启用密钥认证时，请填写该服务的新密钥",
            code="MODEL_SECRET_REQUIRED",
            status_code=422,
        )
    if body.auth_mode == "none" and body.api_key is not None:
        raise AppError("无鉴权模式不能同时提交密钥", code="VALIDATION_FAILED", status_code=422)
    if (
        body.enabled
        and body.auth_mode == "key"
        and body.api_key is None
        and not (row and row.secret_enc)
        and not (
            same_key_source(body, environment_model(usage).value)
            and environment_model(usage).api_key.get_secret_value()
        )
    ):
        raise AppError("启用模型前请配置密钥", code="MODEL_SECRET_REQUIRED", status_code=422)
    value_data = body.model_dump(include=set(ModelValue.model_fields))
    if usage != "qa":
        value_data["embedding_model"] = None
    value = ModelValue.model_validate(value_data)
    if row is None:
        row = PlatformSetting(code=f"model:{usage}", value=value.model_dump(), created_by=user.id)
        session.add(row)
    else:
        row.value = value.model_dump()
        flag_modified(row, "value")
    if body.auth_mode == "none":
        row.secret_enc = None
    elif body.api_key is not None:
        row.secret_enc = encrypt_password(body.api_key.get_secret_value())
    await session.flush()
    clear_model_runtime_cache(usage)
    sync_session = getattr(session, "sync_session", None)
    if sync_session is not None:
        event.listen(
            sync_session,
            "after_commit",
            lambda _s, u=usage: clear_model_runtime_cache(u),
            once=True,
        )
    from app.modules.qa.llm import clear_capability_cache

    clear_capability_cache(value.base_url)
    auth_label = (
        "无鉴权" if body.auth_mode == "none" else "密钥更换" if body.api_key is not None else "密钥保留"
    )
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="修改模型配置",
        target=(
            f"{LABELS[usage]}；提供方 {value.provider}；模型 {value.model}"
            + (f"；快速模型 {value.fast_model}" if value.fast_model else "")
            + (f"；向量模型 {value.embedding_model}" if value.embedding_model else "")
            + f"；{'启用' if value.enabled else '停用'}；认证{auth_label}"
        ),
        ip=(request.client.host if request.client else "")[:64],
        created_by=user.id,
    )
    return public_model(usage, await load_model_runtime(session, usage, decrypt_key=False, use_cache=False))
