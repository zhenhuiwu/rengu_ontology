"""Read saved metric revisions through the same evaluator used by QA and rules."""

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from pydantic import AwareDatetime, ConfigDict, Field, JsonValue, model_validator

from app.common.auth import CurrentUserDep, check_func, resolve_user
from app.common.context import ViewContextDep, readonly_extra
from app.common.pagination import MAX_PAGE_SIZE
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.static.metric_trial import evaluate_metric

router = APIRouter(tags=["metric-query"])


class MetricQueryIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    metric_version: str | None = Field(None, pattern=r"^v[1-9][0-9]{0,14}$")
    release_version: str | None = Field(None, min_length=1, max_length=64)
    snapshot: bool = Field(True, strict=True)
    days: int = Field(30, strict=True, ge=1, le=93)
    period: Literal["none", "day", "week", "month"] = "none"
    at: AwareDatetime | None = None
    as_of: AwareDatetime | None = None
    group_by: list[str] | None = Field(None, max_length=6)
    filters: dict[str, list[JsonValue]] | None = None
    page: int = Field(1, strict=True, ge=1)
    size: int = Field(10, strict=True, ge=1, le=MAX_PAGE_SIZE)

    @model_validator(mode="after")
    def validate_query(self):
        if self.snapshot and (self.at is not None or self.period != "none" or "days" in self.model_fields_set):
            raise ValueError("当前快照不能指定时间截止、日期范围或时序粒度")
        if self.group_by is not None and (len(set(self.group_by)) != len(self.group_by)
                                         or any(not key or len(key) > 64 for key in self.group_by)):
            raise ValueError("分组维度须为不重复的有效编号")
        if self.filters is not None and (len(self.filters) > 6 or any(
            not key or len(key) > 64 or not 1 <= len(values) <= 100
            or any(isinstance(value, (list, dict)) for value in values)
            for key, values in self.filters.items()
        )):
            raise ValueError("维度筛选最多6项，每项1至100个标量")
        return self


def public_metric_rows(rows):
    return jsonable_encoder(rows, custom_encoder={Decimal: str})


@router.post(
    "/metrics/{id}/query",
    dependencies=[Depends(require_api_scope("meta:read")), Depends(require_api_scope("objects:read"))],
    openapi_extra=readonly_extra("history", "preview"),
)
async def query_metric(id: str, body: MetricQueryIn, request: Request, session: SessionDep,
                       user: CurrentUserDep, ctx: ViewContextDep):
    check_func(user, "metrics", "view")
    if ctx.ver and body.release_version and ctx.ver != body.release_version:
        raise AppError("页面历史版本与查询发布版本不一致", code="METRIC_QUERY_INVALID", status_code=422)
    session.info["data_purpose"] = request.headers.get("X-Data-Purpose") or None
    viewer = await resolve_user(session, ctx.preview_as) if ctx.preview_as else user
    session.info["metric_read_as_of"] = body.as_of
    try:
        result = await evaluate_metric(session, viewer, id, ver=body.release_version or ctx.ver,
                                       metric_version=body.metric_version, days=body.days, period=body.period,
                                       at=body.at, snapshot=body.snapshot, group_by=body.group_by, filters=body.filters)
    finally:
        session.info.pop("metric_read_as_of", None)
    rows = result["rows"]
    start = (body.page - 1) * body.size
    return {**result, "rows": public_metric_rows(rows[start:start + body.size]),
            "total": len(rows), "page": body.page, "size": body.size}
