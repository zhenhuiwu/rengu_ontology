"""A bounded forward graph; bindings refer to explicit inputs or completed prior steps."""

import json
import operator
import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, model_validator

from app.core.schema import ApiModel


class InputField(ApiModel):
    api: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
    name: str = Field(min_length=1, max_length=80)
    type: Literal["string", "integer", "number", "boolean", "object", "array"] = "string"
    required: bool = True


class Binding(ApiModel):
    source: Literal["literal", "input", "step", "context"] = "literal"
    value: Any = None
    path: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def valid(self):
        if self.source != "literal" and not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+){0,9}", self.path):
            raise ValueError("请选择有效的取值路径")
        bounded_json(self.value)
        return self


class Condition(ApiModel):
    left: Binding
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "in", "notIn", "isNull", "notNull"]
    right: Binding | None = None

    @model_validator(mode="after")
    def comparison(self):
        if self.op not in ("isNull", "notNull") and self.right is None:
            raise ValueError("比较条件缺少右侧取值")
        return self


class ActionCall(ApiModel):
    target: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=32)
    object_id: Binding
    params: dict[str, Binding] = Field(default_factory=dict, max_length=40)


class WorkflowCall(ApiModel):
    target: str = Field(min_length=1, max_length=48)
    version: int = Field(ge=1, strict=True)
    inputs: dict[str, Binding] = Field(default_factory=dict, max_length=40)


class CollectionTarget(ApiModel):
    id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)


class Approval(ApiModel):
    model_config = ConfigDict(extra="forbid")
    assignee_id: str = Field(min_length=1, max_length=64, pattern=r"^\S+$")
    timeout_seconds: int = Field(ge=1, le=604800, strict=True)
    escalate_to: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^\S+$")

    @model_validator(mode="after")
    def distinct_reviewer(self):
        if self.escalate_to == self.assignee_id:
            raise ValueError("超时接收人须与初始审批人不同")
        return self


class Step(ApiModel):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["action", "function", "fetch", "emit", "branch", "parallel", "foreach", "repeat", "approval"]
    target: str = Field(default="", max_length=128)
    version: str = Field(default="", max_length=32)
    object_id: Binding | None = None
    params: dict[str, Binding] = Field(default_factory=dict, max_length=40)
    condition: Condition | None = None
    next: str | None = Field(default=None, max_length=40)
    otherwise: str | None = Field(default=None, max_length=40)
    compensation: ActionCall | None = None
    approval: Approval | None = None
    calls: list[WorkflowCall] = Field(default_factory=list, max_length=16)
    items: Binding | None = None
    collection: CollectionTarget | None = None
    repeat_count: int = Field(default=1, ge=1, le=1000)
    concurrency: int = Field(default=1, ge=1, le=8)

    @model_validator(mode="after")
    def executable(self):
        if self.kind != "approval" and self.approval is not None:
            raise ValueError("只有人工审批步骤可配置审批人和时限")
        if self.kind in ("parallel", "foreach", "repeat"):
            if not self.calls or self.kind != "parallel" and len(self.calls) != 1:
                raise ValueError("并行组需选择子流程；逐项和循环步骤只能选择一个子流程")
            if self.kind == "foreach" and (self.items is None) == (self.collection is None):
                raise ValueError("逐项处理须选择数组或对象集合其中一种来源")
            if self.kind != "foreach" and (self.items is not None or self.collection is not None):
                raise ValueError("仅逐项处理使用数组或集合来源")
            if self.compensation is not None:
                raise ValueError("子流程的补偿由各自步骤配置，不能用一个动作冒充整组补偿")
        elif self.calls or self.items is not None or self.collection is not None:
            raise ValueError("普通步骤不能携带子流程配置")
        elif self.kind == "branch":
            if self.condition is None:
                raise ValueError("分支步骤需要条件")
            if self.compensation is not None:
                raise ValueError("分支步骤不执行业务动作，无需补偿")
        elif self.kind == "approval":
            if self.approval is None:
                raise ValueError("人工审批需要配置审批人和时限")
            if self.compensation or self.object_id or self.target or self.version or self.params or self.condition:
                raise ValueError("人工审批不调用动作或函数，也不配置补偿")
        elif self.kind in ("fetch", "emit"):
            if not self.target or "." not in self.target:
                raise ValueError("外部连接器步骤（fetch/emit）须指定「系统编码.操作编码」目标")
            if self.compensation is not None:
                raise ValueError("只读获取或消息投递步骤不配置逆序补偿")
        elif not self.target or not self.version or self.version == "current":
            raise ValueError("步骤必须选择明确的动作或函数版本")
        if self.kind == "action" and self.object_id is None:
            raise ValueError("动作步骤需要明确的目标对象取值")
        return self


class Plan(ApiModel):
    model_config = ConfigDict(extra="forbid")
    inputs: list[InputField] = Field(default_factory=list, max_length=40)
    steps: list[Step] = Field(min_length=1, max_length=32)
    failure: Literal["stop", "compensate"] = "stop"
    validity_seconds: int = Field(default=3600, ge=0, le=604800, alias="validitySeconds")

    @model_validator(mode="after")
    def graph(self):
        positions = {step.id: i for i, step in enumerate(self.steps)}
        if "__end__" in positions or len(positions) != len(self.steps) or len({f.api for f in self.inputs}) != len(self.inputs):
            raise ValueError("步骤编码或输入编码重复")
        for index, step in enumerate(self.steps):
            for target in (step.next, step.otherwise):
                if target and target != "__end__" and (target not in positions or positions[target] <= index):
                    raise ValueError("流程只能连接后续步骤，不能形成循环或悬空连接")
            if step.kind != "branch" and step.otherwise:
                raise ValueError("只有分支步骤可以设置不满足条件时的去向")
            for binding in bindings(step, compensation=False):
                if binding.source == "step":
                    key = binding.path.split(".", 1)[0]
                    if key not in positions or positions[key] >= index:
                        raise ValueError("只能引用前面已完成步骤的结果")
                if binding.source == "input" and binding.path.split(".", 1)[0] not in {f.api for f in self.inputs}:
                    raise ValueError("取值引用了未定义的流程输入")
            if step.compensation:
                for binding in [step.compensation.object_id, *step.compensation.params.values()]:
                    if binding.source == "step":
                        key = binding.path.split(".", 1)[0]
                        if key not in positions or positions[key] > index:
                            raise ValueError("补偿只能引用本步骤或之前步骤的原始结果")
                    if binding.source == "input" and binding.path.split(".", 1)[0] not in {f.api for f in self.inputs}:
                        raise ValueError("补偿引用了未定义的流程输入")
        predecessors = {step.id: set() for step in self.steps}
        for step in self.steps:
            destinations = [next_step(self, step)]
            if step.kind == "branch":
                destinations.append(next_step(self, step, False))
            for target in destinations:
                if target:
                    predecessors[target].add(step.id)
        dominates = {}
        for index, step in enumerate(self.steps):
            previous = predecessors[step.id]
            if index and not previous:
                raise ValueError(f"步骤「{step.name}」没有可到达连接，请连接或删除")
            common = set.intersection(*(dominates[key] for key in previous)) if previous else set()
            dominates[step.id] = common | {step.id}
            for binding in bindings(step, compensation=False):
                if binding.source == "step" and binding.path.split(".", 1)[0] not in common:
                    raise ValueError(f"步骤「{step.name}」引用的结果可能被分支跳过，请调整连接")
            if step.compensation:
                for binding in [step.compensation.object_id, *step.compensation.params.values()]:
                    if binding.source == "step" and binding.path.split(".", 1)[0] not in dominates[step.id]:
                        raise ValueError(f"步骤「{step.name}」的补偿引用了可能未执行的分支")
        bounded_json(self.model_dump(mode="json", by_alias=True))
        return self


def bindings(step, *, compensation=True):
    result = [*step.params.values()]
    result.extend(binding for call in step.calls for binding in call.inputs.values())
    if step.items is not None:
        result.append(step.items)
    if step.object_id:
        result.append(step.object_id)
    if step.condition:
        result.append(step.condition.left)
        if step.condition.right:
            result.append(step.condition.right)
    if compensation and step.compensation:
        result.extend([step.compensation.object_id, *step.compensation.params.values()])
    return result


def bounded_json(value):
    from app.modules.static.schemas import ItemIn
    ItemIn.jsonb_text(value)
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()) > 131072:
        raise ValueError("流程输入、定义或结果不能超过128KiB")
    return value


def validate_inputs(plan, values):
    bounded_json(values)
    fields = {f.api: f for f in plan.inputs}
    if set(values) - fields.keys():
        raise ValueError("流程输入包含未定义字段")
    types = {"string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,), "object": (dict,), "array": (list,)}
    for key, field in fields.items():
        if key not in values:
            if field.required:
                raise ValueError(f"缺少流程输入：{field.name}")
        elif type(values[key]) not in types[field.type]:
            raise ValueError(f"流程输入类型不正确：{field.name}")
    return values


def resolve(binding, context):
    if binding.source == "literal":
        return binding.value
    value = context[binding.source]
    for part in binding.path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError(f"取值来源尚无结果：{binding.source}.{binding.path}")
    return value


def matches(condition, context):
    left = resolve(condition.left, context)
    if condition.op in ("isNull", "notNull"):
        return (left is None) == (condition.op == "isNull")
    right = resolve(condition.right, context)
    if condition.op in ("gt", "gte", "lt", "lte") and (
        type(left) not in (int, float) or type(right) not in (int, float)
    ):
        raise ValueError("有序比较仅支持数字；请先用函数明确转换")
    if condition.op in ("in", "notIn"):
        if not isinstance(right, list):
            raise ValueError("包含比较的右侧必须是列表")
        return (left in right) == (condition.op == "in")
    if condition.op in ("eq", "ne"):
        numeric = type(left) in (int, float) and type(right) in (int, float)
        equal = (type(left) is type(right) or numeric) and left == right
        return equal if condition.op == "eq" else not equal
    return {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}[condition.op](left, right)


def next_step(plan, step, decision=True):
    if step.kind == "branch" and not decision:
        return None if step.otherwise == "__end__" else step.otherwise
    if step.next:
        return None if step.next == "__end__" else step.next
    index = next(i for i, item in enumerate(plan.steps) if item.id == step.id)
    return plan.steps[index + 1].id if index + 1 < len(plan.steps) else None
