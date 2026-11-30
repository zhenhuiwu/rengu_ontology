"""Pydantic 输出模型（继承 app.core.schema.ApiModel）。

[推断] 记录本身按前端 mock 的 TS interface 原样输出（shapes.py 生成，键名已是 camelCase、可选键缺省），
这里只约束分页外壳：`{items,total,page,size}` +
页面要的附加键（diff / summary / levels / groups / conflictCount）。
"""

from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator

from app.common.pagination import Page
from app.core.schema import ApiModel
from app.modules.versioning.schemas import ReleaseOut

Rec = dict[str, Any]


class RecPage(Page[Rec]):
    """分页结果 = 骨架 app.common.pagination.Page（{items,total,page,size}）；附加键原样透传。"""

    model_config = ConfigDict(extra="allow")


class SynonymConflict(ApiModel):
    word: str
    ids: list[str]


class SynonymConflicts(ApiModel):
    """mock/knowledge.ts synonymConflicts（Map → 数组）+ CONFLICT_RULE。"""

    conflicts: list[SynonymConflict]
    rule: dict[str, str]


class PublishIn(ApiModel):
    """lockVersion 为 /releases/current 返回的当前发布头令牌；省略兼容旧客户端。"""

    note: str | None = None
    lock_version: int | None = Field(None, ge=0)


class PublishOut(ReleaseOut):
    skipped: list[str] = Field(default_factory=list)


class RollbackIn(ApiModel):
    note: str | None = None


class MergeCheckOut(ApiModel):
    rows: list[dict[str, Any]]
    blocked: bool


class RejectIn(ApiModel):
    """POST /change-requests/{id}:reject：驳回原因必填（前端 5 个预设之一，后台不限定取值 [推断]）。"""

    reject_reason: str | None = None


# ---------------------------------------------------------------- 变更单写接口（handoff 写接口契约）

TargetKind = Literal[
    "object", "link", "metric", "dimension", "knowledge", "action", "event", "rule", "function", "quality"
]
ItemOp = Literal["add", "update", "delete"]


class TargetIn(ApiModel):
    """变更目标（通用 kind + 业务编码）。name 只用于改动列表显示，可省。"""

    kind: TargetKind
    id: str = Field(min_length=1, max_length=64)
    is_new: bool = False
    name: str | None = Field(None, max_length=128)


class AllocateTargetIn(ApiModel):
    kind: Literal["link", "knowledge"]
    name: str | None = Field(None, max_length=128)

    @field_validator("name")
    @classmethod
    def pg_text(cls, value: str | None) -> str | None:
        if value is not None:
            if "\x00" in value:
                raise ValueError("名称不能包含 NUL 字符")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as error:
                raise ValueError("名称包含无效 Unicode 字符") from error
        return value


class CRCreateIn(ApiModel):
    title: str = Field(min_length=1, max_length=40)
    reason: str = ""
    target: TargetIn | None = None
    level: Literal["重大", "一般", "修订"] = "一般"
    reviewer: str | None = Field(None, max_length=64)


class CRPatchIn(ApiModel):
    title: str | None = Field(None, min_length=1, max_length=40)
    reason: str | None = None
    reviewer: str | None = Field(None, max_length=64)
    level: Literal["重大", "一般", "修订"] | None = None
    migration: str | None = None
    lock_version: int | None = None


class ItemIn(ApiModel):
    key: str = Field(min_length=1, max_length=128)
    op: ItemOp
    before: Any = None
    after: Any = None
    type: str | None = Field(None, max_length=32)
    field: str | None = Field(None, max_length=128)
    before_text: str | None = None
    after_text: str | None = None

    @field_validator("before", "after")
    @classmethod
    def jsonb_text(cls, value: Any) -> Any:
        pending = [value]
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                if "\x00" in item:
                    raise ValueError("变更内容不能包含空字符")
                try:
                    item.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError("变更内容含无效 Unicode 字符") from None
            elif isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
        return value


class ItemsPutIn(ApiModel):
    target: TargetIn
    section: str = Field(min_length=1, max_length=32)
    rows: list[ItemIn]
    lock_version: int | None = None


class ApplyTargetIn(ApiModel):
    kind: TargetKind
    id: str | None = Field(None, min_length=1, max_length=64)
    is_new: bool = False
    name: str | None = Field(None, max_length=128)


class ApplySectionIn(ApiModel):
    section: str = Field(min_length=1, max_length=32)
    rows: list[ItemIn] = Field(max_length=1000)


class ApplyModelIn(ApiModel):
    target: ApplyTargetIn
    sections: list[ApplySectionIn] = Field(min_length=1, max_length=32)
    title: str | None = Field(None, min_length=1, max_length=40)
    note: str | None = None
    lock_version: int = Field(ge=0)


class ItemsPutOut(ApiModel):
    id: str
    changes: int
    lock_version: int
    items: list[dict[str, Any]]


class ValidateOut(ApiModel):
    id: str
    checked_at: str
    checks: list[dict[str, Any]]
    summary: str
    blocked: bool


# ---------------------------------------------------------------- Wave 3/4 扩展属性与动态指针关系 Schema

LinkMode = Literal["standard", "value_join", "dynamic_es_index", "dynamic_iotdb_path"]


class PropertySchema(ApiModel):
    """对象属性读写 Schema（含 Wave 3 派生属性 `derivation` 与 Wave 4 时序测点 `timeseriesSpec`）。"""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    api: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    type: str = Field(default="string", max_length=32)
    group: str = Field(default="基本", max_length=32)
    source: str = Field(default="", max_length=256)
    desc: str = Field(default="")
    pk: bool = False
    title: bool = False
    dim: bool = False
    sensitive: bool = False
    derivation: dict[str, Any] | None = None
    timeseries_spec: dict[str, Any] | None = None

    @classmethod
    def from_orm_property(cls, prop: Any) -> "PropertySchema":
        return cls.model_validate(
            {
                "api": prop.api_name,
                "name": prop.display_name,
                "type": prop.data_type,
                "group": prop.prop_group,
                "source": prop.source_column,
                "desc": prop.description,
                "pk": bool(prop.is_pk),
                "title": bool(prop.is_title),
                "dim": bool(prop.is_dimension),
                "sensitive": bool(prop.is_sensitive),
                "derivation": getattr(prop, "derivation_json", None),
                "timeseriesSpec": getattr(prop, "timeseries_spec_json", None),
            }
        )


class PropertyCreate(PropertySchema):
    pass


class PropertyUpdate(PropertySchema):
    pass


class PropertyOut(PropertySchema):
    pass


class LinkTypeSchema(ApiModel):
    """关系类型读写 Schema（含 Wave 4 动态索引 / 路径指针 `linkMode` 与 `pointerSpec`）。"""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    id: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    api: str | None = Field(default=None, max_length=64)
    from_code: str = Field(alias="from", min_length=1, max_length=64)
    to_code: str = Field(alias="to", min_length=1, max_length=64)
    card: str = Field(default="1 : N", max_length=16)
    key: str = Field(default="", max_length=256)
    from_prop: str = Field(default="", max_length=64)
    to_prop: str = Field(default="", max_length=64)
    join: str = Field(default="")
    reverse: str = Field(default="", max_length=64)
    nullable: bool = True
    desc: str = Field(default="")
    link_mode: LinkMode = "standard"
    pointer_spec: dict[str, Any] | None = None

    @classmethod
    def from_orm_link(cls, lt: Any) -> "LinkTypeSchema":
        raw_mode = str(getattr(lt, "link_mode", "standard") or "standard")
        return cls.model_validate(
            {
                "id": lt.code,
                "name": lt.display_name,
                "api": lt.api_name,
                "from": lt.from_code,
                "to": lt.to_code,
                "card": getattr(lt.cardinality, "value", str(lt.cardinality)),
                "key": lt.key_expr,
                "fromProp": lt.from_prop,
                "toProp": lt.to_prop,
                "join": lt.join_sql,
                "reverse": lt.reverse_name,
                "nullable": bool(lt.nullable),
                "desc": lt.description,
                "linkMode": raw_mode,
                "pointerSpec": getattr(lt, "pointer_spec_json", None),
            }
        )


class LinkTypeCreate(LinkTypeSchema):
    pass


class LinkTypeUpdate(LinkTypeSchema):
    pass


class LinkTypeOut(LinkTypeSchema):
    pass
