from typing import Any, Literal

from pydantic import ConfigDict, Field, model_validator

from app.core.schema import ApiModel


class Input(ApiModel):
    model_config = ConfigDict(extra="forbid")


class Condition(Input):
    kind: Literal["field", "condition", "all", "any", "not", "metric", "relation"]
    field: str | None = Field(None, min_length=1, max_length=64)
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "between", "in", "notIn", "isNull", "notNull"] = "eq"
    value: Any = None
    condition: str | None = Field(None, min_length=1, max_length=64)
    version: int | None = Field(None, ge=1, le=2147483647, strict=True)
    metric: str | None = Field(None, min_length=1, max_length=64)
    metric_version: str | None = Field(None, pattern=r"^v[1-9][0-9]{0,14}$")
    relation: str | None = Field(None, min_length=1, max_length=64)
    resource_version: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    query: dict[str, Any] = Field(default_factory=dict, max_length=16)
    measure: Literal["count", "exists", "forall", "sum", "min", "max", "avg"] = "count"
    agg_field: str | None = Field(default=None, min_length=1, max_length=64)
    match: dict[str, Any] = Field(default_factory=dict, max_length=20)
    children: list["Condition"] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def shape(self):
        import json
        import math

        literals = self.value if isinstance(self.value, list) else [self.value]
        for literal in literals:
            if type(literal) is int and literal.bit_length() > 256:
                raise ValueError("条件整数超过256位计算范围")
            if type(literal) is float and not math.isfinite(literal):
                raise ValueError("条件数值必须有限")
            if isinstance(literal, str) and "\x00" in literal:
                raise ValueError("条件文本不能包含空字符")

        if self.kind == "field" and not self.field:
            raise ValueError("请选择条件属性")
        if self.kind == "condition" and (not self.condition or self.version is None):
            raise ValueError("引用业务条件必须固定编号和版本")
        if self.kind == "metric":
            from app.modules.qa.metric_query import MetricQueryIn

            if not self.metric or not self.metric_version:
                raise ValueError("指标条件需要固定指标编号和口径版本")
            if self.measure != "count" or self.match:
                raise ValueError("指标条件使用固定查询口径和数值比较")
            if set(self.query) & {"metricVersion", "metric_version", "page", "size"}:
                raise ValueError("指标条件的版本单独固定，标量核验不能指定分页")
            MetricQueryIn.model_validate({**self.query, "metricVersion": self.metric_version})
        if self.kind == "relation":
            if not self.relation:
                raise ValueError("关系条件需要选择已发布关系")
            if self.measure in ("exists", "forall"):
                if self.op not in ("eq", "ne") or type(self.value) is not bool:
                    raise ValueError("关系存在性或全称量词条件只比较明确真假")
            elif self.measure == "count":
                thresholds = self.value if self.op == "between" else [self.value]
                if not isinstance(thresholds, list) or any(type(v) is not int or v < 0 for v in thresholds):
                    raise ValueError("关系数量条件需要非负整数阈值")
            else:
                if not self.agg_field:
                    raise ValueError("关系聚合条件（sum/min/max/avg）须指定 aggField 属性")
            if self.measure not in ("sum", "min", "max", "avg") and self.agg_field:
                raise ValueError("仅数值聚合关系条件支持指定 aggField")
            if self.query:
                raise ValueError("关系条件只支持明确的目标属性筛选")
            for field, comparison in self.match.items():
                if (
                    not isinstance(field, str)
                    or not 1 <= len(field) <= 64
                    or not isinstance(comparison, dict)
                    or set(comparison) - {"op", "value"}
                    or "op" not in comparison
                ):
                    raise ValueError("关系目标筛选使用属性到op/value条件的映射")
                Condition.model_validate({"kind": "field", "field": field, **comparison})
        if self.kind in ("metric", "relation") and self.measure not in ("exists", "forall"):
            if self.op not in ("eq", "ne", "gt", "gte", "lt", "lte", "between"):
                raise ValueError("数值资源条件只支持阈值或区间比较")
            values = self.value if self.op == "between" else [self.value]
            if (
                not isinstance(values, list)
                or len(values) != (2 if self.op == "between" else 1)
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)
            ):
                raise ValueError("数值资源条件需要有限数值阈值")
        if self.kind in ("all", "any", "not"):
            if not self.children or self.kind == "not" and len(self.children) != 1:
                raise ValueError("组合条件需要子条件，否定只能包含一项")
        elif self.children:
            raise ValueError("叶子条件不能包含子条件")
        if self.kind == "field":
            values = self.value if self.op in ("between", "in", "notIn") else [self.value]
            if not isinstance(values, list) or not 1 <= len(values) <= 100:
                raise ValueError("条件值必须是有界标量或列表")
            if self.op == "between" and len(values) != 2:
                raise ValueError("区间需要两个边界")
            if any(v is not None and type(v) not in (str, bool, int, float) for v in values):
                raise ValueError("条件值仅支持JSON标量")
        value = self.model_dump(mode="json", by_alias=True)
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False)) > 16000:
            raise ValueError("条件定义过大")

        def count(node, depth=0):
            if depth > 6:
                raise ValueError("条件最多嵌套6层")
            return 1 + sum(count(child, depth + 1) for child in node.children)

        if count(self) > 50:
            raise ValueError("条件最多50项")
        return self


class Definition(Input):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    object_type: str = Field(min_length=1, max_length=64)
    expression: Condition
    freshness_seconds: int = Field(default=300, ge=1, le=86400, strict=True)
    expected_version: int | None = Field(None, ge=1, strict=True)


class Evaluation(Input):
    object_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1, le=2147483647, strict=True)


class Version(Input):
    expected_version: int = Field(ge=1, strict=True)


class Maintenance(Input):
    enabled: bool = Field(strict=True)
    expected_version: int = Field(ge=0, strict=True)


class FactQuery(Input):
    id: str = Field(min_length=1, max_length=64)
    after: int = Field(default=0, ge=0, strict=True)
    size: int = Field(default=20, ge=1, le=50, strict=True)
