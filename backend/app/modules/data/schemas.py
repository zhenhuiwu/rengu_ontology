"""Pydantic 输入输出（字段对齐 src/mock/datasources.ts 的 Datasource / DsTable / DsTest / DsRun）。

密码只写：DatasourceCreate / DatasourceUpdate 有 password，输出模型没有。
"""

from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.core.schema import ApiModel, CodeId, DateTimeMin, DisplayDate
from app.modules.data.models import DsRunResult, DsStatus, DsSyncMode, DsType

Str = Annotated[str, StringConstraints(strip_whitespace=True)]
Required = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
BindingMode = Literal["static", "dynamic_template"]


def _normalize_ds_type(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.lower() in ("iotdb", "apache_iotdb", "apache iotdb"):
            return DsType.iotdb
    return value


class ExternalBindingSpec(ApiModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    binding_mode: BindingMode = "static"
    template_spec: dict[str, Any] | None = None


def normalize_dm_mode(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    modes = {"0": "不兼容", "2": "Oracle", "3": "SQL Server", "4": "MySQL", "7": "PostgreSQL"}
    canonical = {name.casefold(): name for name in modes.values()}
    value = value.strip()
    result = modes.get(value) or canonical.get(value.casefold())
    if result is None:
        raise ValueError("达梦兼容模式必须选择已有的受支持选项")
    return result


class DsTest(ApiModel):
    time: str
    ok: bool
    ms: int
    msg: str


class DsSync(ApiModel):
    mode: DsSyncMode
    cron: str
    cron_text: str
    window: str
    cursor_field: str
    next_run: DateTimeMin | None = None
    mirror_schedule_enabled: bool = False


class DsRun(ApiModel):
    time: DateTimeMin
    result: DsRunResult
    rows: int
    secs: int
    msg: str
    origin: str = "unverified"


class DsRefOnly(ApiModel):
    objects: list[str]
    source: str


class DatasourceOut(ApiModel):
    """Datasource（不含密码）。可选字段为空时输出 null（mock 里是缺省 / undefined）。"""

    id: CodeId
    name: str
    type: DsType
    host: str
    port: int
    database: str
    user: str
    compat_mode: str | None = None
    database_mode: str | None = None
    erp_system: str | None = None
    app_id: str | None = None
    ssl: bool
    status: DsStatus
    last_test: DsTest | None = None
    owner: str
    object_types: list[str]
    sync: DsSync
    runs: list[DsRun]
    table_count: int
    created_at: DisplayDate
    is_external: bool = False
    note: str | None = None
    ref_only: DsRefOnly | None = None
    tsdb_config: dict[str, Any] | None = None


class DsTableOut(ApiModel):
    schema_: str = Field(alias="schema")
    name: str
    comment: str
    rows: int
    cols: int
    object_type: str | None = None
    updated_at: DateTimeMin
    ref: str | None = None


class DsMeta(ApiModel):
    types: list[str]
    default_port: dict[str, int]
    dm_compat: list[str]
    kb_modes: list[str]
    erp_systems: list[str]


class _DsWriteBase(ApiModel):
    """Datasource 的可写字段（前端抽屉表单 Form：mode / cron 写进 sync）。"""

    type: DsType = DsType.postgresql
    port: int | None = Field(None, ge=1, le=65535, description="不传 = 该类型默认端口")
    compat_mode: Str | None = None
    database_mode: Str | None = None
    erp_system: Str | None = None
    app_id: Str | None = None
    ssl: bool = True
    owner: Str = ""
    mode: DsSyncMode = DsSyncMode.incremental
    cron: Str = "0 * * * *"
    tsdb_config: dict[str, Any] | None = None

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: Any) -> Any:
        return _normalize_ds_type(value)

    @model_validator(mode="after")
    def require_database_for_other_types(self):
        if self.type in (DsType.elasticsearch, DsType.iotdb):
            # Default normalization must not become an explicit field update on legacy PUTs.
            if "ssl" not in self.model_fields_set:
                object.__setattr__(self, "ssl", False)
            if not getattr(self, "database", ""):
                object.__setattr__(self, "database", "root.**" if self.type == DsType.iotdb else "*")
            if "mode" not in self.model_fields_set:
                object.__setattr__(self, "mode", DsSyncMode.manual)
            if self.mode == DsSyncMode.manual:
                object.__setattr__(self, "cron", "-")
        if self.type == DsType.dm8 and "ssl" not in self.model_fields_set:
            object.__setattr__(self, "ssl", False)
        if self.type != DsType.dm8 and not getattr(self, "database", ""):
            raise ValueError("该数据源类型需要填写数据库")
        return self

    @field_validator("compat_mode")
    @classmethod
    def validate_compat_mode(cls, value: str | None) -> str | None:
        return normalize_dm_mode(value)


class DatasourceCreate(_DsWriteBase):
    mode: DsSyncMode = DsSyncMode.manual
    name: Required
    host: Required
    database: Str = ""
    user: Required
    password: Annotated[str, StringConstraints(min_length=1)]

    @model_validator(mode="after")
    def default_manual_for_mirror_sources(self):
        if self.type in (DsType.postgresql, DsType.elasticsearch, DsType.iotdb):
            if self.mode != DsSyncMode.manual:
                raise ValueError("该数据源不支持同步计划或 CDC")
            self.cron = "-"
        return self


class DatasourceUpdate(_DsWriteBase):
    """PUT：整表单提交；password 不传或为空 = 不修改。"""

    name: Required
    host: Required
    database: Str = ""
    user: Required
    password: str | None = None


class DsTestIn(ApiModel):
    """POST /datasources:test：表单里还没保存的连接参数（不落库）。"""

    type: DsType = DsType.postgresql
    host: Required
    port: int | None = Field(None, ge=1, le=65535)
    database: Str = ""
    user: Str = ""
    password: str | None = None
    compat_mode: Str | None = None
    database_mode: Str | None = None
    erp_system: Str | None = None
    app_id: Str | None = None
    ssl: bool = True
    tsdb_config: dict[str, Any] | None = None
    mock_fail: bool = Field(False, description="兼容旧调用保留；真实测试忽略，不影响连接结果")

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: Any) -> Any:
        return _normalize_ds_type(value)

    @model_validator(mode="after")
    def dm_tls_default(self):
        if self.type in (DsType.dm8, DsType.elasticsearch, DsType.iotdb) and "ssl" not in self.model_fields_set:
            self.ssl = False
        if self.type == DsType.elasticsearch and not self.database:
            self.database = "*"
        if self.type == DsType.iotdb and not self.database:
            self.database = "root.**"
        return self

    @field_validator("compat_mode")
    @classmethod
    def validate_compat_mode(cls, value: str | None) -> str | None:
        return normalize_dm_mode(value)
