"""Versioned ontology goal contracts. No SQL, URLs, code, or executable expressions."""

from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, ConfigDict, Field, TypeAdapter, model_validator

from app.core.schema import ApiModel

ResourceKind = Literal[
    "objects",
    "relations",
    "metrics",
    "functions",
    "actions",
    "rules",
    "events",
    "interfaces",
    "sharedProperties",
    "automations",
    "conditions",
]
ToolName = Literal[
    "search_resources",
    "explore_ontology",
    "inspect_readiness",
    "read_definition",
    "read_evidence",
    "read_scope",
    "search_members",
    "query_objects",
    "query_interface",
    "query_metric",
    "invoke_function",
    "submit_function",
    "query_relation",
    "evaluate_rule",
    "run_rule",
    "execute_action",
    "start_automation",
    "read_office",
    "office_operation",
    "inspect_state",
    "inspect_operation",
    "evaluate_condition",
    "read_condition_facts",
]
CompareOp = Literal["eq", "ne", "gt", "gte", "lt", "lte", "isNull", "notNull", "between"]
Code = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]


class Input(ApiModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def bounded(self):
        from app.modules.automation.plan import bounded_json
        from app.modules.qa.task_service import contains_credentials

        value = self.model_dump(mode="json", by_alias=True)
        bounded_json(value)
        if contains_credentials(value):
            raise ValueError("目标参数不能包含访问凭据")
        return self


class CollectionRef(Input):
    id: Code
    version: int = Field(ge=1, strict=True)


class ObjectScope(Input):
    object_type: Code
    object_ids: list[Code] = Field(default_factory=list, max_length=2000)
    collection: CollectionRef | None = None

    @model_validator(mode="after")
    def unique(self):
        if bool(self.object_ids) == bool(self.collection):
            raise ValueError("请选择对象编号或保存的对象集合其中一种范围")
        if len(set(self.object_ids)) != len(self.object_ids):
            raise ValueError("目标对象不能重复")
        return self


class Acceptance(Input):
    kind: Literal["object", "metric", "collection", "all", "any", "sustained", "office_ticket", "condition"]
    condition_id: Code | None = None
    condition_version: int | None = Field(None, ge=1, le=2147483647, strict=True)
    object_type: Code | None = None
    object_id: Code | None = None
    field: Code | None = None
    metric: Code | None = None
    version: str | None = Field(None, min_length=1, max_length=32)
    query: dict[str, Any] = Field(default_factory=dict)
    match: dict[str, Any] = Field(default_factory=dict)
    measure: Literal["count", "ratio", "all"] = "count"
    op: CompareOp = "eq"
    expected: Any = None
    children: list["Acceptance"] = Field(default_factory=list, max_length=20)
    duration_seconds: int = Field(default=60, ge=1, le=604800, strict=True)
    interval_seconds: int = Field(default=60, ge=1, le=3600, strict=True)
    max_gap_seconds: int = Field(default=120, ge=1, le=7200, strict=True,
        description="相邻实际观测的最大间隔，须大于intervalSeconds以容纳读取和调度；不得等于检查间隔。")
    freshness_seconds: int = Field(default=300, ge=1, le=86400, strict=True)
    asset_ids: list[Code] = Field(default_factory=list, max_length=100)
    outcome: Literal["exists", "assigned", "closed"] = "closed"
    priority: Literal["low", "normal", "high"] = "normal"
    assignee: Code | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.kind == "condition" and (not self.condition_id or not self.condition_version or not self.object_id):
            raise ValueError("业务条件验收需要固定条件编号、版本和对象编号")
        if self.kind == "condition" and (self.op not in ("eq", "ne") or self.expected is not None and type(self.expected) is not bool):
            raise ValueError("业务条件验收只比较明确的真假结果")
        if self.kind in ("all", "any") and not self.children:
            raise ValueError("组合条件至少包含一项条件")
        if self.kind == "sustained" and (
            len(self.children) != 1 or self.max_gap_seconds < self.interval_seconds
        ):
            raise ValueError("持续条件须包含一个条件，允许缺口不能短于采样间隔")
        if self.kind not in ("all", "any", "sustained") and self.children:
            raise ValueError("叶子条件不能包含子条件")
        if self.kind == "object" and not all((self.object_type, self.object_id, self.field)):
            raise ValueError("对象验收需要对象类型、对象编号和字段")
        if self.kind == "metric" and not all((self.metric, self.version)):
            raise ValueError("指标验收必须固定指标和版本")
        if self.kind == "collection" and not self.object_type:
            raise ValueError("集合验收需要对象类型和筛选范围")
        if self.kind == "office_ticket" and not self.asset_ids:
            raise ValueError("维修验收需要设备范围")
        if self.op == "between" and (not isinstance(self.expected, list) or len(self.expected) != 2):
            raise ValueError("区间验收需要两个边界")
        if (
            self.kind in ("metric", "collection")
            and self.measure != "all"
            and self.op not in ("isNull", "notNull")
        ):
            import math

            values = self.expected if self.op == "between" else [self.expected]
            if any(
                type(value) not in (int, float) or (type(value) is float and not math.isfinite(value))
                for value in values
            ):
                raise ValueError("指标和集合验收阈值须为有限数值")

        def size(node, depth=0):
            if depth > 6:
                raise ValueError("验收条件最多嵌套6层")
            return 1 + sum(size(child, depth + 1) for child in node.children)

        if size(self) > 50:
            raise ValueError("验收条件最多50项")
        return self


class OfficeRequirement(Input):
    outcome: Literal["assigned", "closed"] = "closed"
    assignee: Code | None = None


class RequiredWork(Input):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    request_text: str = Field(min_length=1, max_length=300)
    kind: Literal["metrics", "functions", "automations"]
    resource_id: Code
    version: str | Annotated[int, Field(strict=True)]
    input_constraints: dict[str, Any] = Field(default_factory=dict)


class GoalInput(Input):
    goal: str = Field(min_length=1, max_length=4000)
    mode: Literal["plan", "auto"] = "plan"
    deliverable: Literal["business", "report"] = "business"
    scope: list[ObjectScope] = Field(default_factory=list, max_length=20)
    acceptance: Acceptance | None = None
    office_requirement: OfficeRequirement | None = None
    required_work: list[RequiredWork] | None = Field(default=None, max_length=32)
    deadline: AwareDatetime | None = None


class PlanStep(Input):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    name: str = Field(min_length=1, max_length=150)
    tool: ToolName
    arguments: dict[str, Any]
    depends_on: list[str] = Field(default_factory=list, max_length=32)


class Plan(Input):
    summary: str = Field(min_length=1, max_length=3000)
    steps: list[PlanStep] = Field(max_length=32)
    acceptance: Acceptance

    @model_validator(mode="after")
    def dependencies(self):
        seen, ancestors = set(), {}
        for step in self.steps:
            if step.id in seen or not set(step.depends_on) <= seen:
                raise ValueError("步骤编号须唯一，依赖必须指向前面的步骤")
            inherited = set(step.depends_on)
            for dependency in step.depends_on:
                inherited.update(ancestors[dependency])
            pending = [step.arguments]
            while pending:
                value = pending.pop()
                if isinstance(value, dict):
                    if set(value) == {"$plan"}:
                        reference = value["$plan"]
                        if (not isinstance(reference, dict) or not isinstance(reference.get("stepId"), str)
                            or reference["stepId"] not in inherited or set(reference) - {"stepId", "path"}
                            or not isinstance(reference.get("path", []), list) or len(reference.get("path", [])) > 12):
                            raise ValueError("方案结果引用必须声明前序步骤依赖")
                    pending.extend(value.values())
                elif isinstance(value, list):
                    pending.extend(value)
            ancestors[step.id] = inherited
            seen.add(step.id)
        return self


class ProfileInput(Input):
    domain: str = Field(default="ontology", min_length=1, max_length=32, pattern=r"^[^\x00]+$")
    enabled: bool = True
    actions: list[Code] = Field(default_factory=list, max_length=1000)
    automations: list[Code] = Field(default_factory=list, max_length=1000)
    rules: list[Code] = Field(default_factory=list, max_length=1000)
    writable_objects: list[Code] = Field(default_factory=list, max_length=1000)
    expected_version: int | None = Field(None, ge=1)


def discovery_schema(schema, *, legacy_office=False):
    """The model sees the active contract, while stored contracts keep their old decoder."""
    if legacy_office:
        return schema
    for definition in schema.get("$defs", {}).values():
        properties = definition.get("properties", {})
        tool = properties.get("tool", {})
        if "enum" in tool:
            tool["enum"] = [name for name in tool["enum"] if name not in ("read_office", "office_operation")]
        kind = properties.get("kind", {})
        if "office_ticket" in kind.get("enum", []):
            kind["enum"].remove("office_ticket")
            for name in ("assetIds", "outcome", "priority", "assignee"):
                properties.pop(name, None)
    return schema


class ToolDecision(Input):
    kind: Literal["tool"]
    tool: ToolName
    arguments: dict[str, Any]


class RequirementsDecision(Input):
    kind: Literal["requirements"]
    required_work: list[RequiredWork] = Field(max_length=32)


class PlanDecision(Input):
    kind: Literal["plan"]
    plan: Plan


class AskDecision(Input):
    kind: Literal["ask"]
    question: str = Field(min_length=1, max_length=1000)
    input_kind: Literal["fact", "scope"] = "fact"


class FinishDecision(Input):
    kind: Literal["finish"]
    summary: str = Field(min_length=1, max_length=3000)
    evidence_step_ids: list[Code] = Field(default_factory=list, max_length=30)


class WaitDecision(Input):
    kind: Literal["wait"]
    reason: str = Field(min_length=1,max_length=1000)
    criteria: Acceptance | None = None


DECISION = TypeAdapter(
    Annotated[ToolDecision | PlanDecision | AskDecision | FinishDecision | WaitDecision, Field(discriminator="kind")]
)
REPORT_DECISION = TypeAdapter(
    Annotated[ToolDecision | AskDecision | FinishDecision, Field(discriminator="kind")]
)
REQUIREMENTS_DECISION = TypeAdapter(
    Annotated[ToolDecision | AskDecision | RequirementsDecision, Field(discriminator="kind")]
)


class TriggerInput(Input):
    name: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    event_type: Code
    filters: dict[str, Any] = Field(default_factory=dict)
    watch_fields: list[Code] = Field(default_factory=list, max_length=20)
    max_starts_per_window: int = Field(100, ge=1, le=10000, strict=True)
    window_seconds: int = Field(600, ge=60, le=86400, strict=True)
    business_key: str = Field(
        default="objectId", pattern=r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*){0,5}$"
    )
    template: GoalInput
    expected_version: int | None = Field(None, ge=1)
