"""Persist actual token request results without storing headers, query strings or bodies.

BE-2: Uses a bounded in-memory async batch flusher in dev/prod (flush every 50 rows or 1s)
so API Key / MCP requests never block their response headers waiting for a synchronous DB commit.
In `env == "test"`, writes directly so unit tests asserting immediate audit visibility stay deterministic.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from time import perf_counter
from typing import Any
from weakref import WeakKeyDictionary

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.modules.admin.api_keys import security_now
from app.modules.admin.models import ApiKeyCall

log = logging.getLogger(__name__)

_MAX_BUFFER = 2000
_BATCH_SIZE = 50
_FLUSH_INTERVAL_S = 1.0


class _LoopFlusher:
    def __init__(self) -> None:
        self.buffer: deque[dict[str, Any]] = deque(maxlen=_MAX_BUFFER)
        self.task: asyncio.Task | None = None

    def enqueue(self, item: dict[str, Any]) -> None:
        self.buffer.append(item)
        if len(self.buffer) >= _BATCH_SIZE or self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run_flush(immediate=len(self.buffer) >= _BATCH_SIZE))

    async def _run_flush(self, *, immediate: bool = False) -> None:
        if not immediate:
            await asyncio.sleep(_FLUSH_INTERVAL_S)
        await self.flush_now()

    async def flush_now(self) -> None:
        while self.buffer:
            batch: list[dict[str, Any]] = []
            while self.buffer and len(batch) < _BATCH_SIZE:
                batch.append(self.buffer.popleft())
            if not batch:
                return
            try:
                async with get_sessionmaker()() as session, session.begin():
                    session.add_all([ApiKeyCall(**row) for row in batch])
            except Exception:
                log.error("API key call batch record unavailable; count=%s", len(batch))
                return


_FLUSHERS: WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopFlusher] = WeakKeyDictionary()


def _flusher() -> _LoopFlusher:
    loop = asyncio.get_running_loop()
    inst = _FLUSHERS.get(loop)
    if inst is None:
        inst = _LoopFlusher()
        _FLUSHERS[loop] = inst
    return inst


async def flush_api_key_calls() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    inst = _FLUSHERS.get(loop)
    if inst is not None:
        await inst.flush_now()


class ApiKeyCallsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = perf_counter()

        async def record(message: Message) -> None:
            key_id = scope.get("state", {}).get("api_key_id")
            if message["type"] == "http.response.start" and key_id is not None:
                route = getattr(scope.get("route"), "path", "unknown")
                payload = {
                    "key_id": key_id,
                    "api": f"{scope['method']} {route}",
                    "ip": (scope.get("client") or ("",))[0],
                    "status_code": message["status"],
                    "duration_ms": max(0, round((perf_counter() - started) * 1000)),
                    "created_at": security_now(),
                }
                if get_settings().env == "test":
                    try:
                        async with get_sessionmaker()() as session, session.begin():
                            session.add(ApiKeyCall(**payload))
                    except Exception:
                        log.error("API key call record unavailable; key_id=%s", key_id)
                else:
                    _flusher().enqueue(payload)
            await send(message)

        await self.app(scope, receive, record)
