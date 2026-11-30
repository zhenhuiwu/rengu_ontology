"""Single natural-language entry; dispatch is the only submission made by the client."""

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request, Response
from pydantic import ConfigDict, Field, field_validator

from app.common.auth import CurrentUserDep
from app.common.context import ViewContextDep
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.qa import workbench_service as service
from app.modules.qa.task_router import valid_unicode

router = APIRouter(prefix="/workbench", tags=["qa-workbench"])
Code = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class DispatchIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    goal_mode: Literal["plan","auto"] = "plan"
    revision_mode: Literal["plan", "auto"] | None = None
    thinking_enabled: bool | None = Field(default=None, strict=True)
    session_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1, max_length=500, pattern=r"^[^\x00]+$")
    client_message_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    expected_head: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    task_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    expected_task_version: int | None = Field(default=None, ge=1, strict=True)
    question_id: str | None = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    correction_context: dict[str, Any] | None = Field(default=None)
    _valid_unicode = field_validator("message")(valid_unicode)

    @field_validator("correction_context")
    @classmethod
    def _validate_correction_context(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("纠偏上下文必须为对象")
        try:
            raw = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("纠偏上下文包含不支持的数据类型") from exc
        if len(raw) > 4096 or "\x00" in raw:
            raise ValueError("纠偏上下文超长或包含非法字符")
        valid_unicode(raw)
        if service.tasks.contains_credentials(value):
            raise ValueError("纠偏上下文不能包含敏感凭据")
        return value


@router.post("/dispatch")
async def dispatch(
    body: DispatchIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    request: Request,
):
    from app.modules.governance.query_guard import bind_request_context

    bind_request_context(session, user, request)
    return await service.dispatch(session, user, ctx, body)


@router.get("/requests/{nonce}")
async def recover(nonce: Code, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    return await service.recover(session, user, ctx, nonce)


@router.get("/sessions/{sid}")
async def detail(sid: Code, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    return await service.detail(session, user, ctx, sid)


@router.get("/history")
async def history(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=50),
):
    return await service.history(session, user, ctx, page, size)


@router.delete("/history/tasks/{tid}", status_code=204)
async def delete_task_history(tid: Code, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    service.human(user)
    row = await service.tasks.own(session, user, tid, lock=True)
    row.context = {**(row.context or {}), "historyHidden": True}
    await session.flush()
    return Response(status_code=204)
