"""Deployment-authorized pure computation targets. Never accepts a caller URL or credential."""

import asyncio
import hashlib
import ipaddress
import json
import math
import re
import socket
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.errors import AppError
from app.core.request_id import get_request_id
from app.core.schema import ApiModel
from app.modules.functions.remote_schema import validate_schema, validate_value
from app.modules.functions.runtime import MAX_BYTES, json_value
from app.modules.integration.adapters import AdapterConfig, forbidden_metadata_host, tls_verify

SLOTS = asyncio.Semaphore(8)


def unavailable(message="远程计算目标未获部署授权或配置不可用"):
    return AppError(message, code="FUNCTION_REMOTE_UNAVAILABLE", status_code=503)


def transport_verify(target):
    # An approved HTTP loopback target has no TLS handshake; HTTPS retains the configured CA.
    return tls_verify() if urlsplit(target.url).scheme=="https" else True


class Target(ApiModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    ontology_id: int = Field(gt=0, strict=True)
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=128)
    revision: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    url: str
    mode: Literal["remote_http", "remote_job"] = "remote_http"
    resource_labels: list[str] = Field(default_factory=list, max_length=16)
    job_timeout_s: int = Field(default=3600, ge=1, le=604800)
    networks: list[str] = Field(min_length=1, max_length=32)
    token: SecretStr | None = None
    timeout_s: int = Field(default=10, ge=1, le=60)
    input_schema: dict
    output_schema: dict
    pure: bool = False
    allow_http_loopback: bool = False

    @model_validator(mode="after")
    def controlled(self):
        endpoint = urlsplit(self.url)
        if (not self.pure or not endpoint.hostname or endpoint.username or endpoint.password
            or endpoint.query or endpoint.fragment or forbidden_metadata_host(endpoint.hostname)):
            raise ValueError("Invalid pure computation target")
        if endpoint.scheme != "https" and not (
            endpoint.scheme == "http" and self.allow_http_loopback
            and ipaddress.ip_address(endpoint.hostname).is_loopback
        ):
            raise ValueError("HTTPS required")
        AdapterConfig.relative_path(endpoint.path or "/")
        if endpoint.port is not None and not 1 <= endpoint.port <= 65535:
            raise ValueError("Invalid port")
        for network in self.networks:
            ipaddress.ip_network(network)
        if self.token and any(ord(c) < 33 or ord(c) > 126 for c in self.token.get_secret_value()):
            raise ValueError("Invalid token")
        validate_schema(self.input_schema, inputs=True)
        validate_schema(self.output_schema)
        if any(not re.fullmatch(r"[A-Za-z0-9_. -]{1,64}", label) for label in self.resource_labels):
            raise ValueError("Invalid resource label")
        return self

    def public(self):
        return {"key": self.key, "label": self.label, "revision": self.revision, "mode": self.mode,
                "resourceLabels": self.resource_labels, "jobTimeoutS": self.job_timeout_s,
                "timeoutS": self.timeout_s,
                "inputSchema": self.input_schema, "outputSchema": self.output_schema}

    def binding_digest(self):
        value = {"url": self.url, "networks": sorted(self.networks), "timeout": self.timeout_s,
                 "input": self.input_schema, "output": self.output_schema}
        if self.mode == "remote_job":
            value.update(mode=self.mode, resources=self.resource_labels, jobTimeout=self.job_timeout_s)
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class RemoteSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RENGU_", env_file=".env", extra="ignore")
    function_targets: SecretStr = SecretStr("[]")
    function_rule_max_calls: int = Field(default=32, ge=1, le=32)
    function_rule_timeout_s: int = Field(default=20, ge=1, le=30)


def targets(ontology_id):
    try:
        raw = json.loads(RemoteSettings().function_targets.get_secret_value())
        if not isinstance(raw, list) or len(raw) > 64:
            raise ValueError
        result = [Target.model_validate(item) for item in raw]
        keys = [(item.ontology_id, item.key, item.revision) for item in result]
        if len(set(keys)) != len(keys):
            raise ValueError
        return [item for item in result if item.ontology_id == ontology_id]
    except (ValidationError, ValueError, TypeError, RecursionError, AppError):
        raise unavailable("远程计算部署配置无效，请联系管理员") from None


def resolve(ontology_id, remote):
    found = [item for item in targets(ontology_id)
             if item.key == remote.get("targetKey") and item.revision == remote.get("revision")]
    if len(found) != 1:
        raise unavailable()
    target = found[0]
    if "bindingDigest" in remote and remote["bindingDigest"] != target.binding_digest():
        raise unavailable("远程目标部署绑定已变化，请保留旧修订或登记新修订")
    if any(key in remote and remote[key] != value for key, value in (
        ("inputSchema", target.input_schema), ("outputSchema", target.output_schema)
    )):
        raise unavailable("远程目标 schema 与固定版本不一致，请登记新的实现修订")
    return target


async def pinned(target):
    endpoint = urlsplit(target.url)
    port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
    records = await asyncio.get_running_loop().getaddrinfo(endpoint.hostname, port, type=socket.SOCK_STREAM)
    addresses = {ipaddress.ip_address(row[4][0]) for row in records}
    networks = [ipaddress.ip_network(network) for network in target.networks]
    if not addresses or any(forbidden_metadata_host(str(ip)) or ip.is_multicast or ip.is_unspecified
                            or not any(ip in network for network in networks) for ip in addresses):
        raise unavailable("远程目标地址解析不在部署网络授权内")
    address = sorted(addresses, key=lambda ip: (ip.version, int(ip)))[0]
    host = f"[{address}]" if address.version == 6 else str(address)
    url = f"{endpoint.scheme}://{host}:{port}{endpoint.path or '/'}"
    return url, endpoint.netloc, endpoint.hostname


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


async def invoke(ontology_id, code, version, remote, inputs, timeout_s):
    target = resolve(ontology_id, remote)
    if target.mode != "remote_http":
        raise unavailable("同步函数不能调用异步计算目标")
    validate_value(inputs, target.input_schema, "input")
    limit = min(timeout_s, target.timeout_s)
    try:
        async with asyncio.timeout(limit), SLOTS:
            url, host, server_name = await pinned(target)
            headers = {"Accept": "application/json", "Host": host,
                       "X-Ontology-Id": str(ontology_id), "X-Request-ID": get_request_id() or "-"}
            if target.token:
                headers["Authorization"] = f"Bearer {target.token.get_secret_value()}"
            payload = {"functionId": code, "version": version, "revision": target.revision, "input": inputs}
            async with httpx.AsyncClient(timeout=limit, follow_redirects=False, trust_env=False,  # noqa: SIM117
                                         verify=transport_verify(target)) as client:
                async with client.stream("POST", url, json=payload, headers=headers,
                                         extensions={"sni_hostname": server_name}) as response:
                    if response.status_code < 200 or response.status_code >= 300:
                        raise AppError("远程计算未返回成功状态",
                                       code="FUNCTION_REMOTE_HTTP_ERROR", status_code=502,
                                       details={"status": response.status_code})
                    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if content_type != "application/json":
                        raise ValueError
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_BYTES:
                            raise ValueError
            result = json.loads(data, object_pairs_hook=unique_object)
            try:
                json_value(result)
                validate_value(result.get("output") if isinstance(result, dict) else None,
                               target.output_schema, "output")
            except AppError:
                raise ValueError from None
            if (not isinstance(result, dict) or set(result) != {"revision", "output"}
                or result["revision"] != target.revision):
                raise ValueError
            return result["output"]
    except TimeoutError:
        raise AppError("远程计算超时；未自动重试", code="FUNCTION_REMOTE_TIMEOUT", status_code=504) from None
    except httpx.TimeoutException:
        raise AppError("远程计算超时；未自动重试", code="FUNCTION_REMOTE_TIMEOUT", status_code=504) from None
    except (httpx.HTTPError, OSError):
        raise unavailable("远程计算连接失败；未自动重试") from None
    except (ValueError, UnicodeError, RecursionError):
        raise AppError("远程计算响应不符合固定版本合同", code="FUNCTION_REMOTE_INVALID_RESPONSE",
                       status_code=502) from None


def job_response(value, request_id, revision, output_schema, *, query=False):
    """Validate the entire control envelope before accepting any task evidence."""
    try:
        json_value(value)
        required = {"v", "requestId", "revision", "status", "jobId"}
        if (not isinstance(value, dict) or not required <= value.keys()
            or set(value) - required - {"progress", "output", "errorCode"}
            or type(value["v"]) is not int or value["v"] != 1
            or value["requestId"] != request_id or value["revision"] != revision):
            raise ValueError
        state = value["status"]
        if state not in {"queued", "running", "succeeded", "failed", "cancelled", "not_found"}:
            raise ValueError
        if state == "not_found":
            if not query or value["jobId"] is not None:
                raise ValueError
        elif not isinstance(value["jobId"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value["jobId"]):
            raise ValueError
        progress = value.get("progress")
        if "progress" in value and (type(progress) not in (int, float) or not math.isfinite(progress)
                                     or not 0 <= progress <= 100):
            raise ValueError
        if ("output" in value) != (state == "succeeded") or ("errorCode" in value) != (state == "failed"):
            raise ValueError
        if state == "succeeded":
            validate_value(value["output"], output_schema, "output")
        if state == "failed" and (not isinstance(value["errorCode"], str)
                                  or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", value["errorCode"])):
            raise ValueError
        return value
    except (AppError, ValueError, TypeError, KeyError, RecursionError):
        raise AppError("远程任务响应不符合固定版本合同", code="FUNCTION_JOB_INVALID_RESPONSE",
                       status_code=502) from None


async def job_request(target, *, ontology_id, request_id, revision, timeout_s, operation,
                      payload=None, remote_job_id=None):
    """Every operation stays on the deployment-authorized collection and pinned address."""
    limit = min(timeout_s, target.timeout_s)
    try:
        async with asyncio.timeout(limit), SLOTS:
            url, host, server_name = await pinned(target)
            method, params = "POST", None
            if operation == "query":
                method, params = "GET", {"requestId": request_id}
            elif operation == "cancel":
                if not isinstance(remote_job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_job_id):
                    raise ValueError
                url = f"{url.rstrip('/')}/{remote_job_id}/cancel"
            elif operation != "submit":
                raise ValueError
            headers = {"Accept": "application/json", "Host": host, "Idempotency-Key": request_id,
                       "X-Ontology-Id": str(ontology_id), "X-Request-ID": get_request_id() or "-"}
            if target.token:
                headers["Authorization"] = f"Bearer {target.token.get_secret_value()}"
            async with httpx.AsyncClient(timeout=limit, follow_redirects=False, trust_env=False,
                                         verify=transport_verify(target)) as client:
                async with client.stream(method, url, params=params, json=payload, headers=headers,
                                         extensions={"sni_hostname": server_name}) as response:
                    if not 200 <= response.status_code < 300:
                        raise AppError("远程任务控制请求未返回成功状态", code="FUNCTION_JOB_HTTP_ERROR",
                                       status_code=502)
                    if response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                        raise ValueError
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_BYTES:
                            raise ValueError
            return job_response(json.loads(data, object_pairs_hook=unique_object), request_id,
                                revision, target.output_schema, query=operation == "query")
    except (TimeoutError, httpx.TimeoutException):
        raise AppError("远程任务控制请求超时，后续仅核对原任务", code="FUNCTION_JOB_TIMEOUT", status_code=504) from None
    except (httpx.HTTPError, OSError):
        raise AppError("远程任务连接中断，后续仅核对原任务", code="FUNCTION_JOB_UNAVAILABLE", status_code=503) from None
    except (ValueError, UnicodeError, RecursionError):
        raise AppError("远程任务响应不符合固定版本合同", code="FUNCTION_JOB_INVALID_RESPONSE", status_code=502) from None
