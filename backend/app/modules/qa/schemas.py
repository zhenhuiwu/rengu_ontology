"""问数对外 Schema（字段对齐前端 mock：mock/qa.ts、qa-pages.ts、qa-tuning.ts、objects-qa.ts）。

时间按 qa-api §9.3 逐字段格式化，所以这里的时间字段都是已经格式化好的 str（service 里转）。
卡片、语义计划、轮次快照、刷新计划这些前端整体使用的结构用 dict 原样透传。
"""

from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, ConfigDict, Field, field_validator, model_validator

from app.common.pagination import Page
from app.core.schema import ApiModel
from app.modules.ontology_algebra.ast import ObjectSetExpr, ObjectSetEvaluateIn

# ---------------------------------------------------------------- 工作台


class SessionOut(ApiModel):
    """W1 · QaSession{id,title,date}。"""

    id: str
    title: str
    date: str  # YYYY-MM-DD


class SessionDetailOut(SessionOut):
    """W3：会话 + 全部轮次（快照，一次返回）。"""

    scope: str | None = None
    caliber: str | None = None  # 口径变体标签，null = 不限
    owner_id: str
    turns: list[dict[str, Any]]


def _strip_or_none(v: Any) -> Any:
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


# 会话口径：指标口径变体标签（静态 metrics[].variants[].label）；strip，空 → null；
# 是否认识由 router 按静态变体校验
CaliberLabel = Annotated[Annotated[str, Field(max_length=32)] | None, BeforeValidator(_strip_or_none)]


class SessionCreateIn(ApiModel):
    """W2 请求体：{scope?, caliber?}；不传 = 不限。范围/口径只来自当前本体的维度与口径变体。"""

    scope: str | None = Field(default=None, max_length=60)
    caliber: CaliberLabel = None


class SessionPatchIn(ApiModel):
    """W4 请求体：{title?} / {scope?, caliber?}。"""

    title: str | None = Field(default=None, min_length=1, max_length=60)
    scope: str | None = Field(default=None, max_length=60)
    caliber: CaliberLabel = None  # 不传 = 不改；传空串 = 清空（按 model_fields_set 区分）


class PermRequestIn(ApiModel):
    """W16 请求体。duration：前端单选文字「30 天」转成天数整数后提交。"""

    scope: str = Field(min_length=1, max_length=60)
    object: str = Field(min_length=1, max_length=60)
    reason: str = Field(min_length=1, max_length=200)
    duration: Literal[30, 90, 180]
    source_turn_id: str | None = None

    @field_validator("scope", "object", "reason", "source_turn_id", mode="before")
    @classmethod
    def valid_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("文本不能包含NUL字符")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError("文本包含无效Unicode字符") from exc
            return value.strip()
        return value


class PermRequestOut(ApiModel):
    id: str
    status: str
    approver: str | None = None


class VoteIn(ApiModel):
    """W12：跟 QaAnswer.vote 一致，'' = 取消；踩时可附带原因与纠错类型直通问数调优反馈。"""

    vote: Literal["up", "down", ""]
    reason: str | None = Field(default=None, max_length=300)
    fix_kind: Literal["synonym", "cert"] | None = None


class VoteOut(ApiModel):
    id: str
    vote: str


class RecalcIn(ApiModel):
    """W9：澄清条单选（ex 不含税 / in 含税 / both 两者对比）。"""

    caliber: Literal["ex", "in", "both"]


class ResultColumnOut(ApiModel):
    key: str
    title: str
    align: str | None = None


class TurnResultOut(Page[dict[str, Any]]):
    """W10：结果表一页 + 列 + 按全部数据算的合计。"""

    columns: list[ResultColumnOut]
    summary: dict[str, Any]


class FavoriteOut(ApiModel):
    """W13 · QaFavorite。"""

    id: str
    question: str
    uses: int
    last_used: str | None = None  # MM-DD


class OptionOut(ApiModel):
    value: str
    label: str


class MetricRefOut(ApiModel):
    id: str
    name: str
    version: str


class SessionOptionsOut(ApiModel):
    """W17。metric 的 in 是 Python 关键字，用 dict。"""

    scopes: list[OptionOut]
    calibers: list[OptionOut]
    metric: dict[str, MetricRefOut]


# ---------------------------------------------------------------- 页面与模板

WorkshopId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
Widget = Literal["object_table", "linked_detail", "action_bar", "report_cards"]
WorkshopWidgets = Annotated[list[Widget], Field(min_length=1, max_length=4)]


def check_workshop_widgets(widgets: list[Widget]):
    if len(widgets) != len(set(widgets)):
        raise ValueError("组件不能重复")
    if "object_table" not in widgets and any(w in widgets for w in ("linked_detail", "action_bar")):
        raise ValueError("关联明细和动作栏需要同页对象表格提供选中对象")


class WorkshopConfig(ApiModel):
    model_config = ConfigDict(extra="forbid")

    object_type: WorkshopId
    collection_id: WorkshopId | None = None
    filters: dict[str, Any] = Field(default_factory=dict, max_length=64)
    object_ids: list[Annotated[str, Field(min_length=1, max_length=512)]] = Field(default_factory=list, max_length=10000)
    kw: str = Field(default="", max_length=100)
    expression: ObjectSetExpr | None = None
    widgets: WorkshopWidgets = Field(default_factory=lambda: ["object_table", "linked_detail", "action_bar", "report_cards"])
    relation_ids: list[WorkshopId] = Field(default_factory=list, max_length=100)
    action_ids: list[WorkshopId] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def valid_workshop(self):
        from app.modules.automation.plan import bounded_json
        from app.modules.qa.task_service import contains_credentials

        check_workshop_widgets(self.widgets)
        for items in (self.relation_ids, self.action_ids, self.object_ids):
            if len(items) != len(set(items)):
                raise ValueError("关系、动作或对象编号不能重复")
        if self.expression is not None:
            if self.collection_id:
                raise ValueError("请选择对象集合或对象集表达式作为来源")
            ObjectSetEvaluateIn(expression=self.expression)
        data = self.model_dump(mode="json", by_alias=True)
        bounded_json(data)
        if contains_credentials(data):
            raise ValueError("页面配置不能包含访问凭据")
        return self


class PageBriefOut(ApiModel):
    """QaPage（左栏 / 固定到页面用的简版）。"""

    id: str
    name: str
    cards: int
    updated_at: str  # MM-DD
    shared: bool
    page_type: Literal["workshop"] | None = None


class ShareMemberOut(ApiModel):
    user_id: str
    name: str
    dept: str | None = None
    perm: str


class ShareOut(ApiModel):
    mode: str
    members: list[ShareMemberOut]
    link: bool
    allow_export: bool


class SubOut(ApiModel):
    on: bool
    channel: str
    receivers: list[str]
    when: str
    only_changed: bool


class CaliberTagOut(ApiModel):
    label: str
    pending: str | None = None


class PageFullOut(ApiModel):
    """QaPageFull（P1 view=full / P3）。"""

    id: str
    name: str
    owner: str
    owner_id: str
    owner_dept: str | None = None
    page_type: Literal["report", "workshop"] = "report"
    workshop: WorkshopConfig | None = None
    workshop_widgets: list[Widget] | None = None
    workshop_scope_hidden: bool | None = None
    workshop_component_count: int | None = None
    workshop_reads_on_open: bool | None = None
    scope: str | None = None
    source: str | None = None
    source_kind: str
    cards: list[dict[str, Any]]
    data_as_of: str | None = None
    last_refresh: str | None = None
    updated_at: str
    refresh: dict[str, Any]
    sub: SubOut | None = None
    share: ShareOut
    status: str
    status_note: str | None = None
    views: int
    calibers: list[CaliberTagOut] | None = None
    lock_version: int = 1
    can_edit: bool = False
    can_share: bool = False
    can_refresh: bool = False
    refresh_unavailable_reason: str | None = None
    schedule_active: bool = False
    subscription_active: bool = False
    subscription_dispatch: dict[str, Any] | None = None
    can_schedule: bool = False
    next_run: str | None = None
    schedule_timezone: str = "Asia/Shanghai"


class PageListOut(Page[PageBriefOut | PageFullOut]):
    from_workbench_count: int


class TemplateOut(ApiModel):
    """QaTemplate（P11 / P12）。"""

    id: str
    name: str
    scene: str
    page_type: Literal["report", "workshop"] = "report"
    cards: list[dict[str, Any]]
    provider: str
    uses: int
    updated_at: str  # YYYY-MM-DD
    official: bool
    desc: str
    can_create: bool = False
    unavailable_reason: str | None = None
    can_manage: bool = False
    lock_version: int = 1


# ---------------------------------------------------------------- 对象类型


class ObjectTypeOut(ApiModel):
    kind: str
    label: str
    unit: str | None = None
    kw_placeholder: str | None = None
    facets: list[dict[str, Any]]
    columns: list[dict[str, Any]]


# ---------------------------------------------------------------- 调优


class TuningSummaryOut(ApiModel):
    version: str
    data_as_of: str
    recert_count: int
    open_feedback: int
    uncert_freq: int
    eval_total: int


class TMetricOut(ApiModel):
    code: str
    key: str
    name: str
    version: str
    cr: str | None = None


class PlanOptionsOut(ApiModel):
    metrics: list[TMetricOut]
    dims: list[str]
    times: list[str]


class CertOut(ApiModel):
    id: str
    question: str
    variants: list[str]
    plan: dict[str, Any]
    plan_text: str
    status: str
    cr: str | None = None
    certifier: str | None = None
    certified_at: str | None = None
    hits: int
    source: str
    note: str | None = None


class EvalRunOut(ApiModel):
    id: str
    time: str
    trigger: str
    version: str | None = None
    scope: str
    total: int
    passed: int
    pass_rate: float  # passed / total（0–1），total=0 时 0，跟 mock passRate 一致
    fail_count: int
    awaiting_execution: bool = False
    status: str
    operator: str
    cr: str | None = None
    crs: list[str] | None = None
    note: str | None = None
    evaluation_summary: dict[str, Any] | None = None


class FailCaseOut(ApiModel):
    qid: str
    question: str
    expect: str
    actual: str
    kind: str
    expected_digest: str | None = None


class KindStatOut(ApiModel):
    kind: str
    n: int


class EvalQOut(ApiModel):
    id: str
    question: str
    group: str | None = None
    expect: dict[str, Any] | None = None
    expect_text: str
    last: str | None = None
    cr: str | None = None
    evaluation: dict[str, Any] | None = None


class EvalRunDetailOut(EvalRunOut):
    fails: Page[FailCaseOut]
    kind_stats: list[KindStatOut]
    replay_questions: list[EvalQOut] = []
    replay_hints: dict[str, str] = {}


class GroupCountOut(ApiModel):
    group: str
    n: int


class EvalQListOut(Page[EvalQOut]):
    group_counts: list[GroupCountOut]


class FixOut(ApiModel):
    kind: str
    text: str
    target: str | None = None


class FeedbackOut(ApiModel):
    id: str
    time: str
    user: str
    user_id: str | None = None
    dept: str | None = None
    question: str
    answer: str
    reason: str
    fix: FixOut
    status: str
    resolved_by: str | None = None
    handler: str | None = None


class FeedbackDetailOut(FeedbackOut):
    cert_block: str
    existing_cert: str | None = None
    covered_by: str | None = None
    related_eval_count: int
    # [推断] 联调补充（前端确认卡 / 抽屉要用，mock 里是前端自己查 tuning.*）
    existing_cert_question: str | None = None
    existing_cert_status: str | None = None
    plan: dict[str, Any] | None = None  # 转认证问答用的语义计划（高频问题 / 评测题 / 已有认证问答）
    plan_text: str | None = None
    covered_cr_status: str | None = None  # covered_by 那张变更单的状态（已通过 → 关联后「待发布生效」）


class FreqOut(ApiModel):
    id: str
    rank: int
    question: str
    hits7: int
    hits30: int
    users: int
    plan: dict[str, Any]
    plan_text: str
    consistency: float
    last_asked: str | None = None
    cert_id: str | None = None
    cert_status: str | None = None


class SynonymOut(ApiModel):
    word: str
    target: str
    cr: str | None = None


class TurnActionStageIn(ApiModel):
    """W7a 建议动作暂存：可补 / 改目标对象和参数（其余取这一轮回答里的动作卡）。"""

    obj_id: str | None = Field(default=None, max_length=64)
    obj_label: str | None = Field(default=None, max_length=200)
    params: str | None = Field(default=None, max_length=2000)


class TurnRuleRunIn(ApiModel):
    event_id: str | None = Field(default=None, min_length=1, max_length=64)


class AskIn(ApiModel):
    """W6：expectedHead 省略兼容旧客户端，显式 null 只接受空会话。"""

    question: str = Field(min_length=1, max_length=500)
    refs: list[dict[str, Any]] = Field(default_factory=list)
    client_id: str | None = None
    expected_head: str | None = Field(default=None, min_length=1, max_length=100)
    correction_context: dict[str, Any] | None = Field(default=None)

    @field_validator("correction_context")
    @classmethod
    def _validate_correction_context(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("纠偏上下文必须为对象")
        import json

        try:
            raw = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("纠偏上下文包含不支持的数据类型") from exc
        if len(raw) > 4096 or "\x00" in raw:
            raise ValueError("纠偏上下文超长或包含非法字符")
        try:
            raw.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("纠偏上下文包含无效Unicode字符") from exc
        from app.modules.qa.task_service import contains_credentials

        if contains_credentials(value):
            raise ValueError("纠偏上下文不能包含敏感凭据")
        return value


class AskOut(ApiModel):
    """W6 响应（202）。[推断] 本期同步跑完链路，直接带回轮次 turn；streamUrl 留给 W7 SSE（未实现）。"""

    turn_id: str
    stream_url: str
    turn: dict[str, Any]


class CertPlanIn(ApiModel):
    """T5：语义计划（同前端 SemPlan）。"""

    metric: str
    dims: list[str] = Field(default_factory=list)
    time: str
    filter: str | None = None
    sort: str | None = None


class CertCreateIn(ApiModel):
    question: str = Field(min_length=1, max_length=40)
    plan: CertPlanIn


class CertToggleIn(ApiModel):
    """T7：停用 / 启用。"""

    enabled: bool


class CertVariantsIn(ApiModel):
    """T8：整组替换同问法。"""

    variants: list[str]


# ---------------------------------------------------------------- T11 / T15–T17 写接口


class EvalRunIn(ApiModel):
    group: str = "all"  # all | 全部 | 销售 | 退款 | 履约 | 毛利 | 复购 | 订单
    session_id: str = Field(min_length=1, max_length=64)

    @field_validator("session_id", mode="before")
    @classmethod
    def valid_session(cls, value: Any) -> Any:
        return PermRequestIn.valid_text(value)


class FbSynonymIn(ApiModel):
    join: str | None = None
    title: str | None = None


class FbSynonymOut(ApiModel):
    cr_id: str
    affected: list[str]
    feedback: FeedbackDetailOut


class FbCertOut(ApiModel):
    cert_id: str
    mode: Literal["new", "variant"]
    feedback: FeedbackDetailOut
