"""Versioned ontology goal contracts. No SQL, URLs, code, or executable expressions."""

from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, ConfigDict, Field, TypeAdapter, model_serializer, model_validator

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
    "fetch_connector",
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
    "list_goal_triggers",
    "save_goal_trigger",
    "list_trigger_receipts",
    "retire_goal_trigger",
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
    dynamic: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def unique(self):
        if bool(self.object_ids) == bool(self.collection):
            raise ValueError("请选择对象编号或保存的对象集合其中一种范围")
        if self.dynamic and not self.collection:
            raise ValueError("动态范围须绑定对象集合及其版本")
        if len(set(self.object_ids)) != len(self.object_ids):
            raise ValueError("目标对象不能重复")
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if not self.dynamic:
            value.pop("dynamic", None)
        return value


class Acceptance(Input):
    kind: Literal[
        "object",
        "metric",
        "collection",
        "all",
        "any",
        "sustained",
        "office_ticket",
        "condition",
        "connector",
        "function",
        "trigger",
    ]
    condition_id: Code | None = None
    condition_version: int | None = Field(None, ge=1, le=2147483647, strict=True)
    object_type: Code | None = None
    object_id: Code | None = None
    field: Code | None = None
    metric: Code | None = None
    version: str | None = Field(None, min_length=1, max_length=32)
    function_id: Code | None = Field(
        default=None,
        description="仅 kind=function 时必填：已发布的同步纯计算函数编码（runtimeMode != remote_job）。",
    )
    function_version: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description="仅 kind=function 时必填：函数固定版本号（如 v1）。",
    )
    trigger_code: Code | None = Field(
        default=None,
        description="仅 kind=trigger 时使用：目标触发绑定编号（GT-...）；与 triggerName 至少填一项。",
    )
    trigger_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="仅 kind=trigger 时使用：目标触发绑定名称；与 triggerCode 至少填一项。",
    )
    sys_code: Code | None = Field(
        default=None,
        description="仅 kind=connector 时必填：已注册的外部系统/连接器编码（如 EXT-...）。",
    )
    op_code: Code | None = Field(
        default=None,
        description="仅 kind=connector 时必填：该连接器下已启用的只读操作编码（purpose=fetch）。",
    )
    inputs: dict[str, Any] = Field(
        default_factory=dict,
        description="仅 kind=connector 或 kind=function 时使用：传给只读连接器或同步函数的入参对象；kind=function 的参数值支持字面量或 {\"$connector\":{\"sysCode\":\"...\",\"opCode\":\"...\",\"inputs\":{...},\"extractPath\":[...],\"connectorMeasure\":\"value|count|exists|list\",\"fields\":[\"...\"]}} 实时连接器引用（connectorMeasure=list 时可将筛选后的实体列表及投影字段直接传入纯函数）。",
    )
    extract_path: list[str | int | dict[str, Any]] = Field(
        default_factory=list,
        max_length=12,
        description="kind=connector 时必填、kind=function 时可选：从返回 data/output 中定位目标字段或列表的路径数组，每段为字段名字符串、非负数组下标、{\"where\":{\"字段\":标量}} 唯一匹配器，或 {\"filter\":{\"字段\":标量或{\"op\":...,\"value\":...}}} 列表筛选器。",
    )
    connector_measure: Literal["value", "count", "exists"] = Field(
        default="value",
        description="仅 kind=connector 时使用：value 提取唯一标量值（默认）；count 统计路径定位到的列表条目数；exists 判断列表是否非空。",
    )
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

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if self.kind != "connector":
            for key in (
                "sysCode", "opCode", "connectorMeasure",
                "sys_code", "op_code", "connector_measure",
            ):
                value.pop(key, None)
        elif self.connector_measure == "value":
            for key in ("connectorMeasure", "connector_measure"):
                value.pop(key, None)
        if self.kind not in ("connector", "function"):
            for key in ("inputs", "extractPath", "extract_path"):
                value.pop(key, None)
        if self.kind != "function":
            for key in ("functionId", "functionVersion", "function_id", "function_version"):
                value.pop(key, None)
        if self.kind != "trigger":
            for key in ("triggerCode", "triggerName", "trigger_code", "trigger_name"):
                value.pop(key, None)
        return value

    @model_validator(mode="after")
    def shape(self):
        import math

        def _valid_scalar(v: Any) -> bool:
            if v is None or type(v) is bool or type(v) is int:
                return True
            if type(v) is float:
                return math.isfinite(v)
            return isinstance(v, str) and len(v) <= 200 and "\x00" not in v

        def _valid_filter_cond(v: Any) -> bool:
            if _valid_scalar(v):
                return True
            if not isinstance(v, dict):
                return False
            op = v.get("op")
            allowed_ops = ("eq", "ne", "gt", "gte", "lt", "lte", "between", "in", "notIn", "isNull", "notNull")
            if op not in allowed_ops or not set(v) <= {"op", "value"}:
                return False
            if op in ("isNull", "notNull"):
                return v.get("value") is None
            val = v.get("value")
            if op == "between":
                return isinstance(val, list) and len(val) == 2 and all(_valid_scalar(x) and x is not None for x in val)
            if op in ("in", "notIn"):
                return isinstance(val, list) and 1 <= len(val) <= 32 and all(_valid_scalar(x) for x in val)
            return _valid_scalar(val)

        def _validate_extract_path(path: list[Any], *, required: bool) -> None:
            if required and not path:
                raise ValueError("外部连接器验收需要非空提取路径")
            if not isinstance(path, list) or len(path) > 12:
                raise ValueError("提取路径须为最多 12 段的数组")
            for seg in path:
                if isinstance(seg, str):
                    if not seg or len(seg) > 128 or "\x00" in seg:
                        raise ValueError("外部连接器验收路径字段名无效")
                elif type(seg) is int:
                    if seg < 0 or seg > 10000:
                        raise ValueError("外部连接器验收路径数组下标须为 0..10000 的非负整数")
                elif isinstance(seg, dict):
                    if set(seg) == {"where"}:
                        where = seg.get("where")
                        if (
                            not isinstance(where, dict)
                            or not 1 <= len(where) <= 5
                            or any(
                                not isinstance(k, str) or not k or len(k) > 64 or "\x00" in k or not _valid_scalar(v)
                                for k, v in where.items()
                            )
                        ):
                            raise ValueError("外部连接器验收路径匹配器仅接受 {\"where\":{\"字段\":标量}}")
                    elif set(seg) == {"filter"}:
                        flt = seg.get("filter")
                        if (
                            not isinstance(flt, dict)
                            or not 1 <= len(flt) <= 8
                            or any(
                                not isinstance(k, str) or not k or len(k) > 64 or "\x00" in k or not _valid_filter_cond(v)
                                for k, v in flt.items()
                            )
                        ):
                            raise ValueError("外部连接器列表筛选器仅接受 {\"filter\":{\"字段\":标量或{\"op\":...,\"value\":...}}}")
                    else:
                        raise ValueError("外部连接器验收路径匹配器仅接受 {\"where\":{...}} 或 {\"filter\":{...}}")
                else:
                    raise ValueError("外部连接器验收路径段仅支持字段名、非负下标或 where/filter 匹配器")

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
        if self.kind == "trigger":
            if not self.trigger_code and not self.trigger_name:
                raise ValueError("触发器验收需要指定 triggerCode 或 triggerName")
            if self.op not in ("eq", "ne") or (self.expected is not None and type(self.expected) is not bool):
                raise ValueError("触发器验收仅支持布尔 eq/ne 比较")
        if self.kind == "function":
            if not self.function_id or not self.function_version:
                raise ValueError("纯计算函数验收需要固定函数编码与版本号")
            if self.extract_path:
                _validate_extract_path(self.extract_path, required=False)
            ref_count = 0

            def _check_fn_inputs(val: Any, depth: int = 0) -> None:
                nonlocal ref_count
                if depth > 6:
                    raise ValueError("函数验收输入嵌套不能超过 6 层")
                if isinstance(val, dict):
                    if "$connector" in val:
                        if set(val) != {"$connector"} or not isinstance(val["$connector"], dict):
                            raise ValueError("连接器参数引用格式须为 {\"$connector\":{...}}")
                        ref_count += 1
                        if ref_count > 12:
                            raise ValueError("单个函数验收最多引用 12 处连接器路径")
                        ref = val["$connector"]
                        if not set(ref) <= {"sysCode", "opCode", "inputs", "extractPath", "connectorMeasure", "fields"}:
                            raise ValueError("连接器参数引用仅允许 sysCode/opCode/inputs/extractPath/connectorMeasure/fields")
                        sc, oc = ref.get("sysCode"), ref.get("opCode")
                        if (
                            not isinstance(sc, str) or not 1 <= len(sc) <= 64 or "\x00" in sc
                            or not isinstance(oc, str) or not 1 <= len(oc) <= 64 or "\x00" in oc
                        ):
                            raise ValueError("连接器参数引用需要有效的 sysCode 与 opCode")
                        if "inputs" in ref and not isinstance(ref["inputs"], dict):
                            raise ValueError("连接器参数引用的 inputs 须为对象")
                        measure = ref.get("connectorMeasure", "value")
                        if measure not in ("value", "count", "exists", "list"):
                            raise ValueError("连接器参数引用的 connectorMeasure 须为 value/count/exists/list")
                        if "fields" in ref:
                            flds = ref["fields"]
                            if measure != "list":
                                raise ValueError("连接器参数引用的 fields 仅可用于 connectorMeasure=list")
                            if (
                                not isinstance(flds, list)
                                or not 1 <= len(flds) <= 16
                                or any(not isinstance(f, str) or not 1 <= len(f) <= 64 or "\x00" in f for f in flds)
                            ):
                                raise ValueError("连接器参数引用的 fields 须为 1..16 个有效字段名")
                        _validate_extract_path(ref.get("extractPath"), required=True)
                        return
                    for item in val.values():
                        _check_fn_inputs(item, depth + 1)
                elif isinstance(val, list):
                    for item in val:
                        _check_fn_inputs(item, depth + 1)

            _check_fn_inputs(self.inputs)
        if self.kind == "connector":
            if not self.sys_code or not self.op_code or not self.extract_path:
                raise ValueError("外部连接器验收需要固定连接器编码、只读操作编码及提取路径")
            _validate_extract_path(self.extract_path, required=True)
            if self.connector_measure == "exists":
                if self.op not in ("eq", "ne") or (self.expected is not None and type(self.expected) is not bool):
                    raise ValueError("外部连接器 exists 验收仅支持布尔 eq/ne 比较")
            elif self.connector_measure == "count" and self.op not in ("isNull", "notNull"):
                values = self.expected if self.op == "between" else [self.expected]
                if any(
                    type(val) not in (int, float) or (type(val) is float and not math.isfinite(val))
                    for val in values
                ):
                    raise ValueError("外部连接器 count 验收阈值须为有限数值")
        if self.op == "between" and (not isinstance(self.expected, list) or len(self.expected) != 2):
            raise ValueError("区间验收需要两个边界")
        if (
            self.kind in ("metric", "collection")
            and self.measure != "all"
            and self.op not in ("isNull", "notNull")
        ):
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
    expected_version: int | None = Field(None, ge=0)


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


class ReportRead(Input):
    tool: Literal["query_objects", "query_relation", "query_interface", "query_metric"]
    arguments: dict[str, Any]


class ReadBatchDecision(Input):
    kind: Literal["read_batch"]
    calls: list[ReportRead] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def distinct_reads(self):
        for index, call in enumerate(self.calls):
            if call in self.calls[:index]:
                raise ValueError("同一批次包含重复查询")
        return self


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
    watch_criteria: Acceptance | None = Field(
        default=None,
        description="可选：非只读目标等待前置条件整体满足后再唤醒规划执行后续动作时填写，与最终验收 criteria 独立，避免多条件局部翻转或抖动误唤醒。",
    )
    poll_interval_seconds: int | None = Field(default=None, ge=15, le=300, strict=True)


DECISION = TypeAdapter(
    Annotated[ToolDecision | PlanDecision | AskDecision | FinishDecision | WaitDecision, Field(discriminator="kind")]
)
REPORT_DECISION = TypeAdapter(
    Annotated[ToolDecision | ReadBatchDecision | AskDecision | FinishDecision, Field(discriminator="kind")]
)
REQUIREMENTS_DECISION = TypeAdapter(
    Annotated[ToolDecision | AskDecision | RequirementsDecision, Field(discriminator="kind")]
)


class TriggerInput(Input):
    kind: Literal["event", "schedule"] = "event"
    name: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    event_type: Code | None = None
    cron: str | None = Field(default=None, max_length=100)
    interval_seconds: int | None = Field(
        default=None,
        ge=15,
        le=3600,
        strict=True,
        description="仅 kind=schedule 可选：秒级重复周期（15–3600 秒），与 cron 二选一；适用于亚分钟级持续巡检哨兵。",
    )
    timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=64)
    catchup_minutes: int = Field(default=0, ge=0, le=1440, strict=True)
    overlap: Literal["skip", "allow"] = "skip"
    deadline_minutes: int | None = Field(default=None, ge=5, le=10080, strict=True)
    filters: dict[str, Any] = Field(
        default_factory=dict,
        description="仅 kind=event 可选：过滤条件字典；事件载荷字段键必须加 payload. 前缀（如 payload.platform_side），当前对象字段加 object. 前缀（如 object.status），或用 objectId/objectType；值为标量或 {\"op\":\"eq|ne|gt|gte|lt|lte|between|isNull|notNull\",\"value\":...}。",
    )
    watch_fields: list[Code] = Field(default_factory=list, max_length=20)
    max_starts_per_window: int = Field(100, ge=1, le=10000, strict=True)
    window_seconds: int = Field(600, ge=60, le=86400, strict=True)
    business_key: str = Field(
        default="objectId",
        pattern=r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*){0,5}$",
        description="去重与任务归并标识字段：默认 objectId，或已声明的 payload.<字段名>。",
    )
    template: GoalInput
    expected_version: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def trigger_shape(self):
        if self.kind == "event":
            if not self.event_type:
                raise ValueError("事件触发必须选择业务事件")
            if self.cron is not None:
                raise ValueError("事件触发不能设置定时表达式")
            if self.interval_seconds is not None:
                raise ValueError("事件触发不能设置秒级周期")
            if self.deadline_minutes is not None:
                raise ValueError("单轮时限仅用于定时触发")
            return self
        has_cron = bool(self.cron and self.cron.strip())
        has_interval = self.interval_seconds is not None
        if has_cron == has_interval:
            raise ValueError("定时/周期触发须二选一：填写五段 cron 表达式，或设置 intervalSeconds（15–3600 秒）")
        if self.filters or self.watch_fields:
            raise ValueError("定时触发不支持事件载荷过滤或变更字段监听")
        if self.template.deadline is not None:
            raise ValueError("定时触发请使用单轮时限，不要固定单一截止日期")
        return self
