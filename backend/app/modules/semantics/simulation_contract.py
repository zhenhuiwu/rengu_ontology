"""Published, bounded assumptions about duration and external outcomes."""
from typing import Literal
from pydantic import AwareDatetime, Field, field_validator, model_validator
from app.modules.qa.goal_contracts import Code, Input
from app.modules.functions.runtime import json_value


class Effect(Input):
    field: Code
    source: dict = Field(max_length=3)


class Outcome(Input):
    name: str = Field(min_length=1, max_length=80)
    result: Literal["success", "failure", "unknown"]
    effects: list[Effect] = Field(default_factory=list, max_length=20)
    unchanged: bool = False
    unknown_fields: list[Code] = Field(default_factory=list, max_length=20)

    @field_validator("name")
    @classmethod
    def normalized_name(cls, value):
        if not value.strip():
            raise ValueError("情景名称不能为空")
        return value.strip()


class Simulation(Input):
    schema_version: Literal[1] = 1
    min_duration_seconds: int = Field(default=0, ge=0, le=604800, strict=True)
    max_duration_seconds: int = Field(default=0, ge=0, le=604800, strict=True)
    not_before: AwareDatetime | None = None
    deadline: AwareDatetime | None = None
    outcomes: list[Outcome] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def shape(self):
        if self.max_duration_seconds and self.max_duration_seconds < self.min_duration_seconds:
            raise ValueError("最长耗时不能短于最短耗时")
        if self.not_before and self.deadline and self.not_before >= self.deadline:
            raise ValueError("最晚完成时间须晚于最早开始时间")
        if self.outcomes and {o.result for o in self.outcomes} != {"success", "failure", "unknown"}:
            raise ValueError("外部结果须覆盖成功、失败及结果未知三类情景")
        if len({o.name for o in self.outcomes}) != len(self.outcomes):
            raise ValueError("情景名称不能重复")
        for outcome in self.outcomes:
            if bool(outcome.effects or outcome.unknown_fields) == outcome.unchanged:
                raise ValueError("每个情景须配置效果或明确声明建模字段不变")
            if len(set(outcome.unknown_fields)) != len(outcome.unknown_fields) or set(outcome.unknown_fields) & {e.field for e in outcome.effects}:
                raise ValueError("未知属性不能重复或同时赋予确定值")
            if len({e.field for e in outcome.effects}) != len(outcome.effects):
                raise ValueError("同一情景不能重复赋值同一属性")
        json_value(self.model_dump(mode="json", by_alias=True))
        return self


def parse(value, _field="simulation"):
    return Simulation.model_validate(value).model_dump(mode="json", by_alias=True) if value is not None else None


async def action_window(session, arguments):
    from app.common.context import ViewContext
    from app.modules.action.checker import definition
    from app.modules.qa.goal_tools import ActionCall
    from datetime import datetime
    call = ActionCall.model_validate(arguments)
    action = await definition(session, call.id, ViewContext(), "published", None)
    if action.get("version") != call.version:
        raise ValueError("动作版本已变化，需重新核对时间窗口")
    value = action.get("simulation") or {}
    return {key: datetime.fromisoformat(value[key]) for key in ("notBefore", "deadline") if value.get(key)}


async def validate_for_publish(session, action):
    value = getattr(action, "simulation", None)
    if value is None:
        return
    model = Simulation.model_validate(value)
    if not model.outcomes:
        return
    from sqlalchemy import select
    from app.modules.static.models import ObjectType
    from app.modules.integration.action_edits import validate_source_definition
    from app.modules.semantics.service import validate_properties
    if not action.sys_id and not action.effects:
        raise ValueError("外部情景需要绑定实际外部写入或副作用")
    target = await session.scalar(select(ObjectType).where(ObjectType.code == action.target_kind))
    if target is None:
        raise ValueError("情景缺少明确目标对象")
    properties = {p.api_name: {"type": p.data_type} for p in target.properties
                  if not p.is_sensitive and p.visibility != "hidden" and not p.transform}
    parameters = {p.api for p in action.params}
    def parameter_refs(source, depth=0):
        if depth > 4:
            raise ValueError("情景取值映射最多嵌套4层")
        if set(source) == {"param"} and source["param"] not in parameters:
            raise ValueError("情景引用了未声明动作参数")
        for child in source.get("inputs", {}).values():
            parameter_refs(child, depth + 1)
    for outcome in model.outcomes:
        if not set(outcome.unknown_fields) <= properties.keys():
            raise ValueError("未知情景属性没有公开的目标映射")
        for effect in outcome.effects:
            if effect.field not in properties:
                raise ValueError("情景属性没有公开的目标映射")
            await validate_source_definition(session, effect.source)
            parameter_refs(effect.source)
            if set(effect.source) == {"value"}:
                validate_properties({"kind": "field", "field": effect.field, "value": effect.source["value"]}, properties)
