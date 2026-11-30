"""Typed application acceptance fixtures. Operational cases only inspect existing runs."""
from typing import Annotated, Literal, Union

from pydantic import Field, JsonValue, model_validator

from app.modules.ontology_algebra.ast import ObjectSetEvaluateIn
from app.modules.qa.eval.contracts import ExpectedResult, StrictModel
from app.modules.qa.metric_query import MetricQueryIn

Code = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^/\x00]+$")]


class Case(StrictModel):
    id: Code
    name: str = Field(min_length=1, max_length=120)
    max_latency_ms: int | None = Field(default=None, gt=0, le=86400000, strict=True)


class MetricCase(Case):
    kind: Literal["metric"]
    metric_id: Code
    query: MetricQueryIn
    expected: ExpectedResult


class ObjectSetCase(Case):
    kind: Literal["objectSet"]
    query: ObjectSetEvaluateIn
    expected: ExpectedResult
    expected_total: int | None = Field(default=None, ge=0)


class CrossSourceCase(Case):
    kind: Literal["crossSource"]
    aggregate_query: ObjectSetEvaluateIn
    page_query: ObjectSetEvaluateIn
    aggregate_expected: ExpectedResult
    page_expected: ExpectedResult
    expected_total: int = Field(ge=1)

    @model_validator(mode="after")
    def same_scope(self):
        a, p = self.aggregate_query, self.page_query
        if (not a.aggregates or p.aggregates or p.page < 2 or not p.sort or not self.page_expected.rows
                or a.expression != p.expression or a.as_of != p.as_of
                or a.include_pending_overlay != p.include_pending_overlay):
            raise ValueError("聚合与深分页须采用同一对象集和读取时间，分页须有排序以及第2页或之后的已知行")
        return self


class WritebackCase(Case):
    kind: Literal["writebackCdc"]
    action_id: Code
    object_type: Code
    expected_fields: dict[Code, JsonValue] = Field(min_length=1, max_length=30)


class TimeoutCase(Case):
    kind: Literal["timeout"]
    action_id: Code
    reconciliation_owner: str = Field(min_length=1, max_length=120, pattern=r"\S")


class SagaCase(Case):
    kind: Literal["sagaCompensation"]
    automation_id: Code
    expected_outcome: Literal["compensated", "compensation_incomplete"] = "compensated"


class QuestionCase(Case):
    kind: Literal["qaQuestion"]
    question_id: Code


AnyCase = Annotated[Union[MetricCase, ObjectSetCase, CrossSourceCase, WritebackCase, TimeoutCase, SagaCase, QuestionCase],
                    Field(discriminator="kind")]


class BaselineIn(StrictModel):
    code: Code
    name: str = Field(min_length=1, max_length=120)
    expected_version: int = Field(ge=0, strict=True)
    cases: list[AnyCase] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({c.id for c in self.cases}) != len(self.cases):
            raise ValueError("验收用例编号须唯一")
        return self


class EvidenceRef(StrictModel):
    run_id: Code


class ReleaseReview(StrictModel):
    lock_version: int = Field(ge=0)
    branch_id: Code | None = None
    review_digest: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    choices: dict[str, dict[str, Literal["ours", "theirs"]]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def branch_fields(self):
        if bool(self.branch_id) != bool(self.review_digest) or self.choices and not self.branch_id:
            raise ValueError("分支候选需要完整比较结果")
        return self


class BaselineRunIn(StrictModel):
    version: int = Field(ge=1, strict=True)
    evidence: dict[Code, EvidenceRef] = Field(default_factory=dict, max_length=30)
    release_review: ReleaseReview | None = None
