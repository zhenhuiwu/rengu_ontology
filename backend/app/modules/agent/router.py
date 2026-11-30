"""No-auth public QA endpoints. All ordinary APIs retain their original guards."""

import secrets
import time
from collections import OrderedDict, deque
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import ConfigDict, Field, field_validator

from app.core import clock
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.db.dialects import get_adapter
from app.modules.agent import service
from app.modules.qa import service as qa_service
from app.modules.qa.models import QaSession
from app.modules.qa.schemas import AskIn as QaAskIn

router = APIRouter(tags=["public-agent"])
OntologyId = Annotated[int, Field(gt=0, strict=True)]

PUBLIC_CREATE_PER_MIN = 10
PUBLIC_ASK_PER_MIN = 20
PUBLIC_MAX_TURNS_PER_SESSION = service.PUBLIC_MAX_TURNS_PER_SESSION
PUBLIC_RATE_WINDOW_S = 60.0
PUBLIC_RATE_MAX_BUCKETS = 4096


class _SlidingWindowLimiter:
    """Bounded in-memory sliding-window limiter keyed by (action, client_ip, ontology_id)."""

    def __init__(self, *, max_buckets: int = PUBLIC_RATE_MAX_BUCKETS) -> None:
        self._max_buckets = max_buckets
        self._buckets: OrderedDict[tuple[str, str, int], deque[float]] = OrderedDict()

    def check(
        self,
        key: tuple[str, str, int],
        *,
        limit: int,
        window_s: float = PUBLIC_RATE_WINDOW_S,
        now: float | None = None,
    ) -> None:
        current = time.monotonic() if now is None else now
        cutoff = current - window_s
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self._max_buckets:
                self._evict(cutoff)
            bucket = deque()
            self._buckets[key] = bucket
        else:
            self._buckets.move_to_end(key)
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
        if len(bucket) >= limit:
            raise AppError(
                "公开问数请求过于频繁，请稍后再试",
                code="RATE_LIMITED",
                status_code=429,
                details={"limit": limit, "windowSeconds": int(window_s)},
            )
        bucket.append(current)

    def _evict(self, cutoff: float) -> None:
        stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            self._buckets.pop(k, None)
        while len(self._buckets) >= self._max_buckets:
            self._buckets.popitem(last=False)

    def clear(self) -> None:
        self._buckets.clear()


_PUBLIC_LIMITER = _SlidingWindowLimiter()


def clear_public_rate_limits() -> None:
    """Reset in-memory public agent rate-limit buckets (used by unit tests)."""
    _PUBLIC_LIMITER.clear()


def _client_ip(request: Request | None) -> str:
    if request is not None and request.client and request.client.host:
        return request.client.host
    return "unknown"


class CreateIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    ontology_id: OntologyId
    caliber: str | None = Field(default=None, max_length=32)


class AskIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    ontology_id: OntologyId
    question: str = Field(min_length=1, max_length=500)
    refs: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    expected_head: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("question")
    @classmethod
    def valid_question(cls, value):
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("问题不能为空或包含无效字符")
        value.encode("utf-8")
        return value


@router.get("/config")
async def config(ontology_id: Annotated[int | None, Query(alias="ontologyId", gt=0)] = None):
    result = {"workspaces": await service.directory(), "selected": None, "metrics": [], "calibers": []}
    if ontology_id is not None:
        async with service.public_db(ontology_id) as (session, workspace, release):
            result["selected"] = {"id": ontology_id, "label": workspace.name, "version": release.ver}
            for value in ((release.snapshot or {}).get("metrics") or {}).values():
                if (
                    isinstance(value, dict)
                    and value.get("id")
                    and value.get("name")
                    and value.get("status") == "已发布"
                ):
                    result["metrics"].append(
                        {"id": value["id"], "label": value["name"], "version": value.get("version")}
                    )
            result["calibers"] = [
                {"value": label, "label": label}
                for label in sorted(await qa_service.variant_index(session, None))
            ]
    return result


@router.post("/sessions", status_code=201)
async def create(body: CreateIn, request: Request = None):
    _PUBLIC_LIMITER.check(
        ("create", _client_ip(request), body.ontology_id),
        limit=PUBLIC_CREATE_PER_MIN,
    )
    async with service.public_db(body.ontology_id) as (session, _workspace, _release):
        public_owner = await service.owner(session, create=True)
        caliber = qa_service.check_caliber(body.caliber, await qa_service.variant_index(session, None))
        row = QaSession(
            code="P_" + secrets.token_urlsafe(32),
            owner_id=public_owner.id,
            title="新会话",
            scope=None,
            caliber=caliber,
            last_at=clock.now(),
            created_by=service.MARKER,
        )
        session.add(row)
        await session.flush()
        return {
            "id": row.code,
            "ontologyId": body.ontology_id,
            "title": row.title,
            "caliber": caliber,
            "turns": [],
        }


@router.get("/sessions/{sid}")
async def detail(sid: str, ontology_id: Annotated[int, Query(alias="ontologyId", gt=0)],
                 settled: bool = False):
    async with service.public_db(ontology_id) as (session, _workspace, _release):
        row = await service.own_session(session, ontology_id, sid, await service.owner(session), settled=settled)
        return await service.session_out(session, row, await service.actor(session, ontology_id))


@router.post("/sessions/{sid}/ask")
async def ask(sid: str, body: AskIn, request: Request = None):
    _PUBLIC_LIMITER.check(
        ("ask", _client_ip(request), body.ontology_id),
        limit=PUBLIC_ASK_PER_MIN,
    )
    async with service.public_db(body.ontology_id) as (session, _workspace, _release):
        await get_adapter(session).xact_lock(session, f"qa.session.ask.{sid}")
        row = await service.own_session(session, body.ontology_id, sid, await service.owner(session))
        if len(getattr(row, "turns", ()) or ()) >= PUBLIC_MAX_TURNS_PER_SESSION:
            raise AppError(
                f"单次公开会话最多支持 {PUBLIC_MAX_TURNS_PER_SESSION} 轮问答，请新建会话继续",
                code="RATE_LIMITED",
                status_code=429,
                details={"maxTurns": PUBLIC_MAX_TURNS_PER_SESSION},
            )
        qa_request = QaAskIn.model_validate(body.model_dump(exclude={"ontology_id"}, exclude_unset=True))
        return await service.ask(session, body.ontology_id, row, qa_request)
