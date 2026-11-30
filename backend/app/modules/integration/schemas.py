"""Pydantic 输入输出（继承 app.core.schema.ApiModel，字段对齐前端 mock 的 TS interface）。"""

from typing import Any, Literal, Self
from urllib.parse import urlsplit
import ipaddress
import re

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.core.schema import ApiModel
from app.modules.action.models import TypeStatus
from app.modules.integration.adapters import forbidden_metadata_host
from app.modules.integration.models import ExtSystemStatus

_ALLOWED_ENDPOINT_SCHEMES = frozenset({
    "http",
    "https",
    "redis",
    "rediss",
    "amqp",
    "amqps",
    "kafka",
    "bolt",
    "bolt+s",
})


def _host_allowed(host: str | None) -> bool:
    if not host:
        return False
    cleaned = host.strip().lower().rstrip(".")
    if not cleaned or forbidden_metadata_host(cleaned):
        return False
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return True
    if (
        ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped)
        or ip == ipaddress.ip_address("100.100.100.200")
    ):
        return False
    return True


class ExtSystemOut(ApiModel):
    """EXT_SYSTEMS 一行。密钥不返回（表里也没有明文）。"""

    id: str = Field(validation_alias="code")
    name: str
    vendor: str
    category: str
    endpoint: str
    auth: str = Field(validation_alias="auth_type")
    auth_detail: str
    idempotent: bool
    idem_key: str = Field(validation_alias="idem_header")
    timeout_ms: int
    max_retry: int
    retry: str = Field(validation_alias="retry_text")
    rate_limit: str
    owner: str
    status: ExtSystemStatus
    env: str
    usage: dict[str, Any] | None = None
    # 列表接口填：写回到该系统的动作类型数（前端原来用 ACTION_TYPES.filter(sysId) 数）；详情接口看 actionTypes
    action_count: int | None = None
    protocol: str = "http_rest"
    protocol_config: dict[str, Any] = Field(default_factory=dict)
    data_boundary: str = "internal_only"
    network_allowlist: list[str] = Field(default_factory=list)
    has_secret: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_protocol_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            out = dict(data)
            if "protocol_config" not in out and "protocolConfig" not in out:
                out["protocol_config"] = dict(out.get("protocol_config_json") or {})
            elif out.get("protocol_config") is None and out.get("protocolConfig") is None:
                out["protocol_config"] = {}
            if "network_allowlist" not in out and "networkAllowlist" not in out:
                out["network_allowlist"] = list(out.get("network_allowlist_json") or [])
            elif out.get("network_allowlist") is None and out.get("networkAllowlist") is None:
                out["network_allowlist"] = []
            if "has_secret" not in out and "hasSecret" not in out:
                out["has_secret"] = bool(out.get("auth_cipher"))
            if not out.get("protocol"):
                out["protocol"] = "http_rest"
            if not out.get("data_boundary") and not out.get("dataBoundary"):
                out["data_boundary"] = "internal_only"
            return out
        if hasattr(data, "code") and hasattr(data, "endpoint"):
            out = {
                "code": data.code,
                "name": data.name,
                "vendor": data.vendor,
                "category": data.category,
                "endpoint": data.endpoint,
                "auth_type": data.auth_type,
                "auth_detail": data.auth_detail,
                "idempotent": data.idempotent,
                "idem_header": data.idem_header,
                "timeout_ms": data.timeout_ms,
                "max_retry": data.max_retry,
                "retry_text": data.retry_text,
                "rate_limit": data.rate_limit,
                "owner": data.owner,
                "status": data.status,
                "env": data.env,
                "usage": data.usage,
                "protocol": getattr(data, "protocol", None) or "http_rest",
                "protocol_config": dict(getattr(data, "protocol_config_json", None) or {}),
                "data_boundary": getattr(data, "data_boundary", None) or "internal_only",
                "network_allowlist": list(getattr(data, "network_allowlist_json", None) or []),
                "has_secret": bool(getattr(data, "auth_cipher", None)),
            }
            if hasattr(data, "lock_version"):
                out["lock_version"] = data.lock_version
            return out
        return data


class LinkedActionTypeOut(ApiModel):
    id: str = Field(validation_alias="code")
    name: str
    group: str = Field(validation_alias="grp")
    status: TypeStatus
    endpoint: str
    http_endpoint_id: str | None = None


class ExtSystemDetailOut(ExtSystemOut):
    lock_version: int
    action_types: list[LinkedActionTypeOut] = []


class ExtSystemListOut(ApiModel):
    items: list[ExtSystemOut]
    total: int = 0
    page: int = 1
    size: int = 10


class ExtSystemIn(ApiModel):
    """新建 / 编辑外部系统的请求体：字段同 ExtSystemOut（前端表单 blank() 的字段）。

    `id` 不收（编号由后台生成）。

    校验规则包括名称、供应商必填，HTTP(S) 地址，支持幂等时幂等键必填；
    超时 1～60 秒）；`retry` 不传时按前端 retryText() 生成。不支持幂等时幂等键存 '-'、最多重试存 0（同前端）。
    """

    name: str = Field(max_length=64)
    vendor: str = Field(max_length=64)
    category: str = Field(default="", max_length=32)
    endpoint: str = Field(max_length=255)
    auth: str = Field(default="", max_length=64)
    auth_detail: str = ""
    idempotent: bool = False
    idem_key: str = Field(default="", max_length=64)
    timeout_ms: int = Field(ge=1000, le=60000)
    max_retry: int = Field(default=0, ge=0, le=5)
    retry: str | None = None
    rate_limit: str = Field(default="", max_length=64)
    owner: str = Field(default="", max_length=64)
    status: ExtSystemStatus = ExtSystemStatus.ok
    env: str = Field(default="生产", max_length=16)
    usage: dict[str, Any] | None = None
    protocol: Literal["http_rest", "mcp_client", "message_queue", "knowledge_graph"] | None = None
    protocol_config: dict[str, Any] | None = None
    data_boundary: Literal["internal_only", "external_cloud"] | None = None
    network_allowlist: list[str] | None = Field(default=None, max_length=32)

    @field_validator("name", "vendor", "endpoint", "auth", "idem_key")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("network_allowlist")
    @classmethod
    def _network_allowlist(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned: list[str] = []
        for entry in v:
            if not isinstance(entry, str) or not entry.strip():
                raise PydanticCustomError("value_error", "网段白名单条目不能为空，须为合法 CIDR（如 10.0.0.0/8）")
            cidr = entry.strip()
            try:
                ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                raise PydanticCustomError("value_error", f"无效的网段白名单 CIDR 格式：{cidr}") from None
            cleaned.append(cidr)
        return cleaned

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v:
            raise PydanticCustomError("value_error", "请填写系统名称")
        return v

    @field_validator("vendor")
    @classmethod
    def _vendor(cls, v: str) -> str:
        if not v:
            raise PydanticCustomError("value_error", "请填写供应商")
        return v

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, v: str) -> str:
        if re.fullmatch(r"database://[A-Za-z_][A-Za-z0-9_-]{0,63}", v):
            return v
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in v) or "\\" in v:
            raise PydanticCustomError("value_error", "接口地址不能包含空白、控制字符或反斜杠")
        try:
            parts = urlsplit(v)
            scheme = (parts.scheme or "").lower()
            if scheme not in _ALLOWED_ENDPOINT_SCHEMES:
                valid = False
            elif "@" in parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
                valid = False
            elif not re.fullmatch(r"[A-Za-z0-9._~!$&'()*+,;=:@/\-]*", parts.path):
                valid = False
            elif any(segment in (".", "..") for segment in parts.path.split("/")) or "//" in parts.path:
                valid = False
            elif scheme == "kafka" and "," in parts.netloc:
                brokers = [b.strip() for b in parts.netloc.split(",")]
                valid = bool(brokers)
                for broker in brokers:
                    sub = urlsplit(f"kafka://{broker}")
                    port = sub.port
                    if not sub.hostname or not _host_allowed(sub.hostname) or (port is not None and not (1 <= port <= 65535)):
                        valid = False
                        break
            else:
                port = parts.port
                valid = bool(parts.hostname) and _host_allowed(parts.hostname) and (port is None or 1 <= port <= 65535)
        except ValueError:
            valid = False
        if not valid:
            raise PydanticCustomError(
                "value_error",
                "接口地址须为受支持协议（http/https/database/redis/rediss/amqp/amqps/kafka/bolt/bolt+s）的合法地址，禁止凭据、查询参数、片段、非规范路径或受禁元数据地址",
            )
        return v.rstrip("/") if scheme in ("http", "https") else v

    @model_validator(mode="after")
    def _idem(self) -> Self:
        if self.endpoint.startswith('database://'):
            self.category = '数据库写回'
        elif self.category == '数据库写回':
            raise PydanticCustomError('value_error', '数据库写回的地址须为 database://当前本体数据连接编号')
        if self.idempotent and not self.idem_key:
            raise PydanticCustomError("value_error", "支持幂等时需填写幂等键")
        return self


class ExtSystemTestIn(ApiModel):
    op: str | None = None


class ExtSystemTestOut(ApiModel):
    """测试调用结果。字段同前端 ExtCall（页面把它插到「最近调用」最前面）。

    文档 §3.1 的 {http, ms, result, msg} 是它的子集。
    """

    id: str
    sys_id: str
    time: str
    action: str
    target: str
    method: str
    path: str
    idem_key: str | None = None
    ms: int
    http: int | None
    result: str
    attempt: int
    actor: str
    msg: str


class ExtCallOut(ApiModel):
    """外部调用记录（前端 extsys.ts ExtCall）。runId 只有写回调用结果未知时有（mock 同），其余为 null。"""

    id: str
    sys_id: str
    time: str
    action: str
    target: str
    method: str
    path: str
    idem_key: str | None = None
    ms: int
    http: int | None
    result: str
    attempt: int
    actor: str
    msg: str
    run_id: str | None = None


class ExtCallPageOut(ApiModel):
    items: list[ExtCallOut]
    total: int
    page: int
    size: int
    # 「最近调用」单选按钮上的数字，键 = 按钮文字（全部 / 成功 / 失败 / 结果未知），不受 result 筛选影响
    counts: dict[str, int]
