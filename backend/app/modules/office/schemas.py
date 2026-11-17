from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from app.core.schema import ApiModel

Priority = Literal["low", "normal", "high"]
Operation = Literal["open_ticket", "assign_ticket", "raise_priority", "close_ticket"]


class Input(ApiModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="after")
    def safe_text(self):
        from app.modules.qa.task_service import contains_credentials
        from app.modules.static.schemas import ItemIn

        ItemIn.jsonb_text(self.model_dump())
        if contains_credentials(self.model_dump()):
            raise ValueError("请勿填写密码或API凭据")
        return self


class AssetIn(Input):
    name: str = Field(min_length=1, max_length=128)
    kind: Literal["printer", "laptop", "projector", "meeting_panel"]
    location: str = Field(default="", max_length=200)
    health: Literal["unknown", "normal", "fault"] = "unknown"
    note: str = Field(default="", max_length=1000)
    archived: bool = False
    lock_version: int | None = Field(default=None, ge=1)


class GoalIn(Input):
    goal: str = Field(min_length=1, max_length=1000)
    mode: Literal["plan", "auto"] = "plan"
    asset_ids: list[str] = Field(min_length=1, max_length=3)
    outcome: Literal["assigned", "closed"] = "closed"
    preferred_assignee: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def scoped(self):
        if len(set(self.asset_ids)) != len(self.asset_ids) or any(
            not 1 <= len(code) <= 64 for code in self.asset_ids
        ):
            raise ValueError("请选择1至3个不重复的办公设备")
        if not self.goal.strip():
            raise ValueError("请说明维修目标")
        return self


class PlanStep(Input):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    operation: Operation
    asset_id: str = Field(min_length=1, max_length=64)
    depends_on: list[str] = Field(default_factory=list, max_length=9)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    priority: Priority | None = None
    assignee: str | None = Field(default=None, min_length=1, max_length=64)


class Plan(Input):
    summary: str = Field(min_length=1, max_length=2000)
    priority: Priority = "normal"
    steps: list[PlanStep] = Field(max_length=9)


class TicketFeedback(Input):
    expected_version: int = Field(ge=1)
    operation: Literal["start_repair", "report_repair", "accept_repair", "reject_repair", "cancel_ticket"]
    report: str = Field(default="", max_length=2000)


class Approval(Input):
    expected_version: int = Field(ge=1)
    plan_hash: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]+$")


class Question(Input):
    question: str = Field(min_length=1, max_length=500)


class MemberSearch(Input):
    kind: Literal["search_members"]
    query: str = Field(default="", max_length=100)
    page: int = Field(default=1, ge=1, le=10000)


class Answer(Input):
    expected_version: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=1000)
