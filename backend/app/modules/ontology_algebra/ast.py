"""Declarative ObjectSet Algebraic AST (Palantir OSS / OBDA Semantic IR).

Represents lazy, composable set expressions over Ontology ObjectTypes, ObjectInterfaces,
and LinkTypes before terminal materialization or pushed-down SQL aggregation.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import AwareDatetime, ConfigDict, Field, model_validator

from app.core.schema import ApiModel


def _expr_depth(node: Any, depth: int = 0) -> int:
    if depth > 8:
        raise ValueError("对象集代数表达式最多嵌套 8 层")
    kind = getattr(node, "kind", None)
    if kind in ("base", "interface"):
        return depth + 1
    if kind in ("filter", "traverse"):
        return _expr_depth(node.source, depth + 1)
    if kind in ("union", "intersect", "subtract"):
        return max(_expr_depth(node.left, depth + 1), _expr_depth(node.right, depth + 1))
    return depth + 1


class AlgebraModel(ApiModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class BaseObjectSet(AlgebraModel):
    kind: Literal["base"] = "base"
    object_type: str = Field(min_length=1, max_length=64)


class InterfaceObjectSet(AlgebraModel):
    kind: Literal["interface"] = "interface"
    interface_id: str = Field(min_length=1, max_length=64)


class FilterObjectSet(AlgebraModel):
    kind: Literal["filter"] = "filter"
    source: ObjectSetExpr
    filters: dict[str, Any] = Field(default_factory=dict)
    kw: str = Field(default="", max_length=100)
    object_ids: list[str] = Field(default_factory=list, max_length=10000)


class TraverseObjectSet(AlgebraModel):
    kind: Literal["traverse"] = "traverse"
    source: ObjectSetExpr
    relation_id: str = Field(min_length=1, max_length=64)
    direction: Literal["forward", "reverse"] | None = None
    recursive: bool = False
    max_hops: int = Field(default=1, ge=1, le=6, strict=True)
    include_self: bool = False


class SetOpObjectSet(AlgebraModel):
    kind: Literal["union", "intersect", "subtract"]
    left: ObjectSetExpr
    right: ObjectSetExpr


ObjectSetExpr = Annotated[
    Union[BaseObjectSet, InterfaceObjectSet, FilterObjectSet, TraverseObjectSet, SetOpObjectSet],
    Field(discriminator="kind"),
]

FilterObjectSet.model_rebuild()
TraverseObjectSet.model_rebuild()
SetOpObjectSet.model_rebuild()


class ObjectSetAggregate(AlgebraModel):
    field: str | None = Field(default=None, min_length=1, max_length=64)
    op: Literal["count", "countDistinct", "sum", "min", "max", "avg"] = "count"
    name: str = Field(default="value", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


class ObjectSetEvaluateIn(AlgebraModel):
    expression: ObjectSetExpr
    fields: list[str] = Field(default_factory=list, max_length=64)
    group_by: list[str] = Field(default_factory=list, max_length=5)
    aggregates: list[ObjectSetAggregate] = Field(default_factory=list, max_length=10)
    sort: str | None = Field(default=None, max_length=65)
    page: int = Field(default=1, ge=1, strict=True)
    size: int = Field(default=50, ge=1, le=200, strict=True)
    as_of: AwareDatetime | None = None
    include_pending_overlay: bool = False

    @model_validator(mode="after")
    def validate_tree(self) -> ObjectSetEvaluateIn:
        _expr_depth(self.expression, 0)
        if self.group_by and not self.aggregates:
            raise ValueError("分组查询需要至少指定一项聚合指标（如 count、sum）")
        return self
