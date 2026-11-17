"""Pydantic 输入输出（继承 app.core.schema.ApiModel，字段对齐前端 mock 的 TS interface）。"""

from typing import Annotated, Literal

from pydantic import AfterValidator, AliasChoices, Field, field_validator, model_validator

from app.common.pagination import Page
from app.core.schema import ApiModel, CodeId, DateTimeMin, DateTimeSec, DisplayDate
from app.modules.admin.models import AuditResult, UserStatus

ResultFilter = Literal["全部", "成功", "失败", "拒绝"]
SearchField = Literal["actor", "target"]


def export_text(value: str) -> str:
    if "\x00" in value:
        raise ValueError("不能包含 NUL 字符")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("不能包含无效 Unicode 字符") from exc
    return value


AuditExportId = Annotated[str, AfterValidator(export_text)]


class AuditRowOut(ApiModel):
    """前端 AuditRow{id,time,actor,action,target,ip,result}（mock/admin.ts:39）。"""

    id: CodeId
    time: DateTimeSec
    actor: str
    action: str
    target: str
    ip: str
    result: AuditResult
    ontology_id: int | None = None


class AuditCursorOut(ApiModel):
    """CursorResult<AuditRow>（src/mock/paginate.ts）：没有 total；nextCursor=null 表示到底。"""

    items: list[AuditRowOut]
    next_cursor: str | None = None


class AuditExportIn(ApiModel):
    """导出：和列表同一套筛选条件（JSON body；from/to 必填）。"""

    from_: DateTimeSec = Field(alias="from")
    to: DateTimeSec
    action: str | None = None
    result: ResultFilter | None = None
    field: SearchField = "actor"
    kw: str | None = None
    ontology_id: int | None = Field(default=None, ge=1)

    @field_validator("action", "kw")
    @classmethod
    def valid_text(cls, value: str | None) -> str | None:
        return export_text(value) if value is not None else None


class AuditExportOut(ApiModel):
    job_id: str


class AuditExportJobOut(AuditExportOut):
    """ready = 固定成员已持久化、可以下载；没有后台生成文件阶段。"""

    status: Literal["ready"] = "ready"
    row_count: int
    download_url: str


# ---- 用户（Users.vue，api-index §4.1）----

StatusFilter = Literal["全部", "启用", "停用", "待激活"]
Email = Field(pattern=r"^\S+@\S+$", max_length=128)  # 前端 formOk：/^\S+@\S+$/


class AdminUserOut(ApiModel):
    """前端 AdminUser & {pendingApprovals}（mock/admin.ts:9）。"""

    id: CodeId
    name: str
    account: str | None
    dept: str | None
    role: str | None
    status: UserStatus
    last_login: DateTimeMin | None = Field(None, validation_alias=AliasChoices("last_login_at", "lastLogin"))
    created_at: DisplayDate | None = Field(None, validation_alias=AliasChoices("joined_on", "createdAt"))
    pending_approvals: int = 0
    login_enabled: bool | None = None
    must_change_password: bool | None = None
    lock_version: int


class AdminUserPage(Page[AdminUserOut]):
    """PageResult<AdminUser & {pendingApprovals}>：items、total（多出的 page、size 前端不用）。"""


def department_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("部门须为文本")
    value = value.strip()
    if not 1 <= len(value) <= 128:
        raise ValueError("请选择或填写1至128字的部门")
    export_text(value)
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("部门不能包含控制字符")
    return value


class UserUpdateIn(ApiModel):
    name: str = Field(min_length=1, max_length=64)
    dept: str = Field(min_length=1, max_length=128)
    role: str = Field(min_length=1, max_length=64)
    status: UserStatus
    lock_version: int | None = Field(None, ge=1)

    @field_validator("dept", mode="before")
    @classmethod
    def valid_department(cls, value: str) -> str:
        return department_name(value)


class UserCreateIn(UserUpdateIn):
    account: str = Email
    status: UserStatus = UserStatus.pending


class ImportRowIn(ApiModel):
    """导入行（模板列：姓名,账号,部门,角色）。全部可空，校验结果放 error 里，不报 422。"""

    name: str = ""
    account: str = ""
    dept: str = ""
    role: str = ""

    @field_validator("name", "account", "dept", "role")
    @classmethod
    def valid_text(cls, value: str) -> str:
        return export_text(value)


IMPORT_MAX_ROWS = 500
IMPORT_XLSX_MAX_BYTES = 2 * 1024 * 1024


class ImportPreviewIn(ApiModel):
    """rows / UTF-8 CSV / XLSX base64 三选一；只预览，不写库。"""

    rows: list[ImportRowIn] | None = Field(None, max_length=IMPORT_MAX_ROWS)
    csv: str | None = Field(None, max_length=1_000_000)
    xlsx_base64: str | None = Field(None, max_length=((IMPORT_XLSX_MAX_BYTES + 2) // 3) * 4)

    @field_validator("csv")
    @classmethod
    def valid_csv(cls, value: str | None) -> str | None:
        return export_text(value) if value is not None else None

    @model_validator(mode="after")
    def one_source(self) -> "ImportPreviewIn":
        if sum(v is not None for v in (self.rows, self.csv, self.xlsx_base64)) != 1:
            raise ValueError("rows、csv、xlsxBase64 必须且只能提供一个")
        return self


class ImportRowOut(ImportRowIn):
    error: str | None = None


class ImportPreviewOut(ApiModel):
    rows: list[ImportRowOut]


class ImportIn(ApiModel):
    rows: list[ImportRowIn] = Field(max_length=IMPORT_MAX_ROWS)


class ImportOut(ApiModel):
    imported: int


class DisableIn(ApiModel):
    transfer_to: str | None = None


# ---- 角色与权限（Roles.vue，api-index §4.2）----

FuncLevel = Literal["none", "view", "manage"]
ScopeOp = Literal["=", "∈"]


class ObjPermIo(ApiModel):
    """mock/roles.ts ObjPerm{objType,api,view,export,actions}。"""

    obj_type: str
    api: str
    view: bool
    export: bool
    actions: list[str] = Field(default_factory=list)


class RowScopeOut(ApiModel):
    """RowScope{id,objType,prop,op,values}。"""

    id: CodeId
    # 引用对象类型的范围显示对象当前名称（admin_0025）；历史范围显示存储的中文名
    obj_type: str = Field(validation_alias=AliasChoices("label", "obj_type", "objType"))
    object_type_code: str | None = None
    prop: str
    op: ScopeOp
    values: list[str]


class RowScopeIn(ApiModel):
    """新增范围：不含 id；op 不传时按取值个数推（一个 =，多个 ∈），与 Roles.vue addScope 一致。"""

    obj_type: str = Field(min_length=1, max_length=64)
    # 可选：当前本体里对象类型编号（优先于 objType 显示名定位）
    object_type_code: str | None = Field(default=None, max_length=64)
    prop: str = Field(min_length=1, max_length=384)
    op: ScopeOp | None = None
    values: list[str] = Field(min_length=1, max_length=200)


class RoleOut(ApiModel):
    """Role（mock/roles.ts）+ memberCount。"""

    id: CodeId
    name: str
    desc: str = Field(validation_alias=AliasChoices("description", "desc"))
    built_in: bool
    updated_at: DateTimeMin = Field(validation_alias=AliasChoices("changed_at", "updatedAt"))
    updated_by: str = Field(validation_alias=AliasChoices("changed_by", "updatedBy"))
    func: dict[str, FuncLevel]
    objs: list[ObjPermIo]
    scopes: list[RowScopeOut] = Field(default_factory=list)
    default_deny: bool = False
    member_count: int = 0
    lock_version: int = 1


class FuncPageOut(ApiModel):
    area: str
    area_key: str
    module: str
    key: str
    title: str


class ActionPermissionRefOut(ApiModel):
    id: str
    api: str
    name: str


class PermObjectOut(ApiModel):
    name: str
    api: str
    actions: list[str]
    action_refs: list[ActionPermissionRefOut] = Field(default_factory=list)


class ScopePropOut(ApiModel):
    obj_type: str
    object_type_code: str | None = None  # 添加范围时回传的稳定引用（admin_0025）
    prop: str
    values: list[str]
    display_name: str | None = None
    data_type: str = "string"


class RolesMetaOut(ApiModel):
    """页面、权限对象和可执行范围属性；空本体时使用 mock 元数据。"""

    func_pages: list[FuncPageOut]
    perm_objects: list[PermObjectOut]
    scope_props: list[ScopePropOut]
    obj_actions: dict[str, list[str]]


class RoleCreateIn(ApiModel):
    """新建：copyFrom = 复制某角色（权限、范围照抄，没有成员）；perms = 新建抽屉的权限模板 NR_PERMS。"""

    name: str = Field(min_length=1, max_length=20)
    desc: str = Field("", max_length=512)
    perms: list[str] = Field(default_factory=list)
    copy_from: str | None = None


class RoleUpdateIn(ApiModel):
    name: str = Field(min_length=1, max_length=20)
    desc: str = Field("", max_length=512)
    lock_version: int | None = None


class RolePermissionsIn(ApiModel):
    func: dict[str, FuncLevel]
    objs: list[ObjPermIo]
    lock_version: int | None = None


class MembersAddIn(ApiModel):
    user_ids: list[str] = Field(min_length=1, max_length=500)


class MembersAddOut(ApiModel):
    added: int


class RoleMemberPage(Page[AdminUserOut]):
    """PageResult<AdminUser>。"""


class EffectiveFuncOut(FuncPageOut):
    lv: FuncLevel


class EffectiveObjOut(ApiModel):
    name: str
    scope: str
    actions: list[str]
    exp: bool


class EffectiveAccessOut(ApiModel):
    """mock/roles.ts EffectiveAccess{rs,func,objs,areasIn}：用户所有角色合并后的有效权限。"""

    rs: list[RoleOut]
    func: list[EffectiveFuncOut]
    objs: list[EffectiveObjOut]
    areas_in: list[str]


# ---- 当前用户行级范围 / 租户与组织 ----


class MyScopeCondOut(ApiModel):
    prop: str
    op: str
    values: list[str]
    text: str


class MyObjScopeOut(ApiModel):
    """某对象类型上当前用户能看到的行：unrestricted=不限；否则 conditions 之间是「或」。"""

    obj_type: str
    visible: bool
    unrestricted: bool
    conditions: list[MyScopeCondOut]
    text: str


class MeRowScopeOut(ApiModel):
    user_id: str
    user_name: str
    items: list[MyObjScopeOut]


class TenantOptionOut(ApiModel):
    """顶栏租户 / 组织下拉（api-index GET /tenants）：value = 组织编号，label = 「租户简称 / 组织名」。"""

    value: str
    label: str
    tenant_id: str
    tenant_name: str
    org_name: str
    default: bool
