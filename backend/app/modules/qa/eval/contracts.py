"""Reviewed, typed evaluation expectations; JSON storage reuses qa_eval_question.expect."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field, Json, JsonValue, field_validator, model_validator

from app.core.schema import ApiModel


class StrictModel(ApiModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Predicate(StrictModel):
    field: str = Field(min_length=1, max_length=160)
    op: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not in", "is null", "is not null"]
    value: JsonValue = None

    @model_validator(mode="after")
    def valid_value(self):
        if self.op in ("in", "not in"):
            if not isinstance(self.value, list) or not self.value:
                raise ValueError("IN/NOT IN 必须提供非空的类型化值数组")
            values = self.value
        elif self.op in ("is null", "is not null"):
            if self.value is not None:
                raise ValueError("空值判断的 value 必须为空")
            return self
        else:
            values = [self.value]
        if any(v is None or isinstance(v, list | dict) for v in values):
            raise ValueError("比较值仅支持文本、数字、布尔；空值使用 is null/is not null")
        if self.op in (">", ">=", "<", "<=") and isinstance(self.value, bool):
            raise ValueError("阈值不能是布尔值")
        return self


class TimeRange(StrictModel):
    field: str | None = Field(default=None, min_length=1, max_length=160)
    start: str | None = None
    end: str | None = None

    @field_validator("start", "end")
    @classmethod
    def iso_bound(cls, value):
        if value is not None:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value

    @model_validator(mode="after")
    def ordered(self):
        if self.start and self.end:
            try:
                if datetime.fromisoformat(self.start) >= datetime.fromisoformat(self.end):
                    raise ValueError("时间必须满足 start < end（左闭右开）")
            except TypeError as exc:
                raise ValueError("时间上下界必须采用相同的时区格式") from exc
        return self


class ActionTarget(StrictModel):
    obj_kind: str = Field(min_length=1, max_length=80)
    obj_id: str = Field(min_length=1, max_length=64)


class ResultOrder(StrictModel):
    field: str = Field(min_length=1, max_length=160)
    direction: Literal["asc", "desc"] = "asc"


class ExpectedResult(StrictModel):
    rows: list[dict[str, JsonValue]] = Field(max_length=200)
    mode: Literal["ordered", "set"] = "ordered"
    absolute_tolerance: float = Field(default=0, ge=0, allow_inf_nan=False)
    relative_tolerance: float = Field(default=0, ge=0, allow_inf_nan=False)
    order: list[ResultOrder] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def columns_match(self):
        if self.rows and any(row.keys() != self.rows[0].keys() for row in self.rows):
            raise ValueError("结果期望的所有行须声明相同完整列集")
        if self.order and (not self.rows or any(order.field not in self.rows[0] for order in self.order)):
            raise ValueError("排序字段须出现在结果期望列中")
        return self


class ExpectedClarification(StrictModel):
    term: str = Field(min_length=1, max_length=160)
    options: list[str] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.options)) != len(self.options) or any(not value.strip() for value in [self.term, *self.options]):
            raise ValueError("澄清术语及选项须非空，选项须唯一")
        return self


class ExpectedRefusal(StrictModel):
    code: Literal["NO_DATA"]
    reason: str = Field(min_length=1, max_length=1000)


class ExpectedPlan(StrictModel):
    schema_version: Literal[2] = 2
    metric: str | None = Field(default=None, max_length=160)
    metric_api: str | None = Field(default=None, max_length=160)
    dims: list[str] = Field(default_factory=list, max_length=40)
    time_range: TimeRange | None = None
    filters: list[Predicate] = Field(default_factory=list, max_length=40)
    filter_mode: Literal["exact", "contains"] = "exact"
    action: str | None = Field(default=None, max_length=80)
    target: ActionTarget | None = None
    params: dict[str, JsonValue] | None = None
    result: ExpectedResult | Json[ExpectedResult] | None = None
    expected_sql: str | None = Field(default=None, min_length=1, max_length=12000)
    allow_clarify: ExpectedClarification | None = None
    refuse: ExpectedRefusal | None = None
    scenario: list["ScenarioTurn | str"] = Field(default_factory=list, max_length=10)

    @field_validator("time_range")
    @classmethod
    def normalize_unbounded(cls, value):
        # {} is explicitly the same unrestricted declaration as null, never a hidden range.
        if value is not None and value.field is None and value.start is None and value.end is None:
            return None
        return value

    @model_validator(mode="after")
    def complete(self):
        if self.allow_clarify or self.refuse:
            if (self.allow_clarify and self.refuse) or self.metric or self.action or self.expected_sql or self.result:
                raise ValueError("拒答和澄清只能声明一个")
        elif bool(self.metric) == bool(self.action):
            raise ValueError("必须且只能选择指标或动作")
        if self.metric and not {"time_range", "filters"}.issubset(self.model_fields_set):
            raise ValueError("指标题必须明确声明时间范围（null=不限）与过滤（[]=无）")
        if self.action and (self.target is None or self.params is None):
            raise ValueError("动作题必须声明目标类型、对象编号与完整类型化参数")
        if self.action and (
            self.dims
            or self.time_range is not None
            or self.filters
            or self.metric_api is not None
            or self.filter_mode != "exact"
            or self.result is not None
            or self.expected_sql is not None
        ):
            raise ValueError("动作题不能夹带指标维度、时间、过滤或指标 API 条件")
        if self.metric and (self.target is not None or self.params is not None):
            raise ValueError("指标题不能夹带动作目标或参数")
        if len(set(self.dims)) != len(self.dims) or any(not x.strip() or len(x) > 160 for x in self.dims):
            raise ValueError("维度须非空、唯一，且每项最多160字")
        if any(isinstance(x, str) and (not x.strip() or len(x) > 500) for x in self.scenario):
            raise ValueError("多轮场景每条须为 1–500 字")
        if (
            len(json.dumps(self.model_dump(mode="json"), ensure_ascii=False, allow_nan=False).encode())
            > 65536
        ):
            raise ValueError("评测期望不能超过 64KB")
        return self


class ScenarioTurn(StrictModel):
    question: str = Field(min_length=1, max_length=500)
    expected_plan: ExpectedPlan | Json[ExpectedPlan]

    @model_validator(mode="after")
    def flat(self):
        if self.expected_plan.scenario:
            raise ValueError("场景轮次不能嵌套场景")
        if not self.question.strip():
            raise ValueError("场景问题不能为空")
        return self


ExpectedPlan.model_rebuild()


class ExpectationIn(ApiModel):
    expected_plan: ExpectedPlan
    base_digest: str = Field(min_length=64, max_length=64)


class CreateExpectationIn(ApiModel):
    question: str = Field(min_length=1, max_length=2000)
    group: str | None = None
    expected_plan: ExpectedPlan

    @field_validator("question")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("题目不能为空")
        return value.strip()


def digest(expect: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            expect, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def describe(expect, metrics):
    from app.modules.qa import catalog

    if not expect or expect.get("schemaVersion") != 2:
        return catalog.plan_text(expect, metrics)
    if expect.get("allowClarify"):
        text = "澄清 " + str(expect["allowClarify"].get("term"))
    elif expect.get("refuse"):
        text = "拒答 " + str(expect["refuse"].get("code"))
    elif expect.get("action"):
        target = expect.get("target") or {}
        text = f"动作 {expect['action']} · 目标 {target.get('objKind', '')}/{target.get('objId', '')}"
        text += " · 完整参数 " + json.dumps(expect.get("params"), ensure_ascii=False, sort_keys=True)
    else:
        window = expect.get("timeRange") or {}
        text = catalog.metric_label(expect.get("metric"), metrics)
        text += " · " + ("按 " + "、".join(expect.get("dims") or []) if expect.get("dims") else "汇总")
        text += f" · 时间 [{window.get('start') or '不限'}, {window.get('end') or '不限'})"
        filters = expect.get("filters") or []
        text += " · " + (
            "；".join(
                f"{p['field']} {p['op']} {json.dumps(p.get('value'), ensure_ascii=False)}" for p in filters
            )
            if filters
            else "无业务过滤"
        )
        text += "（精确集合）" if expect.get("filterMode", "exact") == "exact" else "（至少包含）"
    return text + (f" · 续问 {len(expect['scenario'])} 轮" if expect.get("scenario") else "")
