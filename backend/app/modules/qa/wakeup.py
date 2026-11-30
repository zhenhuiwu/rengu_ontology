"""Event-driven wakeup + 4-track live streaming hub for assistant queue, authoring jobs, goal worker, and SSE.

Upgrades (QA-2, BA-1, BE-5, AgentTrace v1):
- 0ms wakeup for `queue`, `task`, and `authoring` workers;
- Per-conversation bounded stream queue delivering 60-80ms incremental SSE events
  (`answer_delta`, `reasoning_delta`, `trace_step`, `build_job_progress`, `progress`)
  with ZERO DB JSONB write-read roundtrips during LLM token generation;
- Optional PostgreSQL `NOTIFY` helper for cross-process multi-worker wakeups (BE-5).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import text

log = logging.getLogger(__name__)

_MAX_STREAM_QUEUE = 256
_MAX_CANCEL_TRACKED = 1024
_CANCELLED_CODES: OrderedDict[str, bool] = OrderedDict()


@dataclass
class _LoopState:
    queue_event: asyncio.Event = field(default_factory=asyncio.Event)
    task_event: asyncio.Event = field(default_factory=asyncio.Event)
    authoring_event: asyncio.Event = field(default_factory=asyncio.Event)
    pending_task_ontologies: set[int] = field(default_factory=set)
    pending_authoring_ontologies: set[int] = field(default_factory=set)
    conversation_waiters: dict[tuple[int, str], set[asyncio.Event]] = field(default_factory=dict)
    stream_subscribers: dict[tuple[int, str], set[asyncio.Queue[dict[str, Any]]]] = field(default_factory=dict)
    cancel_events: dict[str, asyncio.Event] = field(default_factory=dict)


_STATES: WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopState] = WeakKeyDictionary()


def _current_state() -> _LoopState | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    state = _STATES.get(loop)
    if state is None:
        state = _LoopState()
        _STATES[loop] = state
    return state


_PG_CHANNEL = "rengu_wakeup"
_PG_BRIDGE_ACTIVE = False


def _schedule_pg_notify(payload: dict[str, Any]) -> None:
    """Fire-and-forget cross-process PG NOTIFY when PG bridge is enabled (never blocks hot path)."""
    if not _PG_BRIDGE_ACTIVE:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            from app.db.session import get_aux_sessionmaker
            async with get_aux_sessionmaker()() as sess:
                await publish_pg_notify(sess, _PG_CHANNEL, payload)
                await sess.commit()
        except Exception:
            pass

    loop.create_task(_send())


def request_cancel(
    message_code: str,
    *,
    ontology_id: int | None = None,
    conversation_id: str | None = None,
    _from_pg: bool = False,
) -> None:
    """Signal cooperative cancellation for an active queued/running assistant message."""
    if not message_code:
        return
    _CANCELLED_CODES[message_code] = True
    _CANCELLED_CODES.move_to_end(message_code)
    while len(_CANCELLED_CODES) > _MAX_CANCEL_TRACKED:
        _CANCELLED_CODES.popitem(last=False)
    state = _current_state()
    if state is not None:
        ev = state.cancel_events.get(message_code)
        if ev is None:
            ev = asyncio.Event()
            state.cancel_events[message_code] = ev
        ev.set()
        if len(state.cancel_events) > _MAX_CANCEL_TRACKED:
            for stale_key in list(state.cancel_events.keys())[: len(state.cancel_events) - _MAX_CANCEL_TRACKED]:
                state.cancel_events.pop(stale_key, None)
        state.queue_event.set()
    if ontology_id is not None and conversation_id:
        emit_stream_event(
            ontology_id,
            conversation_id,
            "cancelled",
            {"messageId": message_code},
            _from_pg=True,
        )
        notify_conversation(ontology_id, conversation_id)
    if not _from_pg:
        _schedule_pg_notify(
            {"kind": "cancel", "code": message_code, "oid": ontology_id, "cid": conversation_id}
        )


def is_cancelled(message_code: str | None) -> bool:
    """Return True if cooperative cancellation has been requested for `message_code`."""
    if not message_code:
        return False
    if message_code in _CANCELLED_CODES:
        return True
    state = _current_state()
    if state is not None:
        ev = state.cancel_events.get(message_code)
        if ev is not None and ev.is_set():
            return True
    return False


def clear_cancel(message_code: str | None) -> None:
    """Clear cancellation state when a message is retried or cleaned up."""
    if not message_code:
        return
    _CANCELLED_CODES.pop(message_code, None)
    state = _current_state()
    if state is not None:
        state.cancel_events.pop(message_code, None)


def get_cancel_event(message_code: str) -> asyncio.Event:
    """Return an asyncio.Event that becomes set when `request_cancel(message_code)` fires."""
    state = _current_state()
    if state is None:
        ev = asyncio.Event()
        if message_code in _CANCELLED_CODES:
            ev.set()
        return ev
    ev = state.cancel_events.get(message_code)
    if ev is None:
        ev = asyncio.Event()
        if message_code in _CANCELLED_CODES:
            ev.set()
        state.cancel_events[message_code] = ev
    return ev


def notify_queue(ontology_id: int | None = None, conversation_id: str | None = None, *, _from_pg: bool = False) -> None:
    """Wake the assistant queue worker and any live SSE stream subscribed to this conversation."""
    state = _current_state()
    if state is None:
        return
    state.queue_event.set()
    if ontology_id is not None and conversation_id:
        notify_conversation(ontology_id, conversation_id)
    if not _from_pg:
        _schedule_pg_notify({"kind": "queue", "oid": ontology_id, "cid": conversation_id})


def notify_conversation(ontology_id: int, conversation_id: str) -> None:
    """Wake live SSE subscribers for a specific conversation without waking unrelated workers."""
    state = _current_state()
    if state is None or not conversation_id:
        return
    key = (ontology_id, conversation_id)
    waiters = state.conversation_waiters.get(key)
    if waiters:
        for waiter in list(waiters):
            waiter.set()
    subs = state.stream_subscribers.get(key)
    if subs:
        evt = {"event": "refresh", "data": {"conversationId": conversation_id}}
        for q in list(subs):
            _put_drop_oldest(q, evt)


def emit_stream_event(
    ontology_id: int,
    conversation_id: str,
    event_type: str,
    data: dict[str, Any],
    *,
    _from_pg: bool = False,
) -> None:
    """Push a real-time incremental event (`answer_delta`, `reasoning_delta`, `trace_step`, `build_job_progress`) to live SSE clients."""
    state = _current_state()
    if state is None or not conversation_id:
        return
    key = (ontology_id, conversation_id)
    subs = state.stream_subscribers.get(key)
    if subs:
        packet = {"event": event_type, "data": data}
        for q in list(subs):
            _put_drop_oldest(q, packet)
    # Also nudge event-only waiters if any legacy listener is waiting
    waiters = state.conversation_waiters.get(key)
    if waiters and event_type in ("snapshot", "refresh", "build_job_progress"):
        for waiter in list(waiters):
            waiter.set()
    if not _from_pg and event_type in ("trace_step", "build_job_progress", "snapshot", "refresh"):
        _schedule_pg_notify({"kind": "stream", "oid": ontology_id, "cid": conversation_id, "event": event_type, "data": data})


def _put_drop_oldest(q: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        pass


def notify_authoring(ontology_id: int | None = None, conversation_id: str | None = None, *, _from_pg: bool = False) -> None:
    """Wake the authoring build-job worker immediately (0ms delay instead of 3s sleep)."""
    state = _current_state()
    if state is None:
        return
    if type(ontology_id) is int and ontology_id > 0:
        state.pending_authoring_ontologies.add(ontology_id)
    state.authoring_event.set()
    if ontology_id is not None and conversation_id:
        notify_conversation(ontology_id, conversation_id)
    if not _from_pg:
        _schedule_pg_notify({"kind": "authoring", "oid": ontology_id, "cid": conversation_id})


def pop_pending_authoring_ontologies() -> list[int]:
    state = _current_state()
    if state is None or not state.pending_authoring_ontologies:
        return []
    items = sorted(state.pending_authoring_ontologies)
    state.pending_authoring_ontologies.clear()
    return items


def notify_task(ontology_id: int | None = None, *, _from_pg: bool = False) -> None:
    """Wake the embedded/background task worker immediately when a task step is queued."""
    state = _current_state()
    if state is None:
        return
    if type(ontology_id) is int and ontology_id > 0:
        state.pending_task_ontologies.add(ontology_id)
    state.task_event.set()
    if not _from_pg:
        _schedule_pg_notify({"kind": "task", "oid": ontology_id})


def notify_catalog_invalidated(ontology_id: int | None = None, *, _from_pg: bool = False) -> None:
    """Broadcast workspace catalog cache invalidation across processes."""
    if not _from_pg:
        _schedule_pg_notify({"kind": "catalog_invalidate", "oid": ontology_id})


async def pg_listen_loop() -> None:
    """Maintain a single lightweight PostgreSQL LISTEN connection bridging cross-process wakeups, SSE & cache invalidation."""
    global _PG_BRIDGE_ACTIVE
    from app.core.config import get_settings

    settings = get_settings()
    if settings.env == "test" or "postgresql" not in (settings.database_url or ""):
        return
    try:
        import asyncpg
        from sqlalchemy.engine import make_url
    except Exception:
        return

    url = make_url(settings.database_url)
    dsn_kwargs: dict[str, Any] = {
        "host": url.host or "127.0.0.1",
        "port": url.port or 5432,
        "user": url.username,
        "password": url.password,
        "database": url.database,
    }
    _PG_BRIDGE_ACTIVE = True

    def _on_notify(_conn, _pid, _channel, raw_payload: str) -> None:
        try:
            msg = json.loads(raw_payload)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        oid = msg.get("oid")
        cid = msg.get("cid")
        if kind == "queue":
            notify_queue(oid, cid, _from_pg=True)
        elif kind == "authoring":
            notify_authoring(oid, cid, _from_pg=True)
        elif kind == "task":
            notify_task(oid, _from_pg=True)
        elif kind == "stream" and isinstance(oid, int) and isinstance(cid, str):
            if msg.get("truncated"):
                notify_conversation(oid, cid)
            else:
                emit_stream_event(oid, cid, str(msg.get("event") or "refresh"), msg.get("data") or {}, _from_pg=True)
        elif kind == "cancel" and isinstance(msg.get("code"), str):
            request_cancel(msg["code"], ontology_id=oid, conversation_id=cid, _from_pg=True)
        elif kind == "catalog_invalidate":
            try:
                from app.modules.static.catalog_cache import invalidate_ontology_catalog
                invalidate_ontology_catalog(oid, broadcast=False)
            except Exception:
                pass

    try:
        while True:
            conn = None
            try:
                conn = await asyncpg.connect(**dsn_kwargs)
                await conn.add_listener(_PG_CHANNEL, _on_notify)
                while not conn.is_closed():
                    await asyncio.sleep(30.0)
                    await conn.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.debug("PG LISTEN bridge reconnecting (%s)", type(exc).__name__)
                await asyncio.sleep(3.0)
            finally:
                if conn is not None and not conn.is_closed():
                    try:
                        await conn.close()
                    except Exception:
                        pass
    finally:
        _PG_BRIDGE_ACTIVE = False


def pop_pending_task_ontologies() -> list[int]:
    """Drain specific ontology IDs woken since the last check for targeted 0ms fast-sweep."""
    state = _current_state()
    if state is None or not state.pending_task_ontologies:
        return []
    items = sorted(state.pending_task_ontologies)
    state.pending_task_ontologies.clear()
    return items


async def publish_pg_notify(session, channel: str, payload: dict[str, Any]) -> None:
    """Emit a lightweight metadata-only PG NOTIFY (for cross-process API/Worker coordination, zero business data)."""
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(body.encode("utf-8")) > 7500:
            raw_cid = payload.get("cid")
            raw_event = payload.get("event") or "refresh"
            compact: dict[str, Any] = {
                "kind": payload.get("kind"),
                "oid": payload.get("oid"),
                "cid": raw_cid[:256] if isinstance(raw_cid, str) else raw_cid,
                "event": raw_event[:128] if isinstance(raw_event, str) else "refresh",
                "truncated": True,
            }
            if payload.get("code") is not None:
                raw_code = payload.get("code")
                compact["code"] = raw_code[:128] if isinstance(raw_code, str) else raw_code
            body = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), default=str)
        await session.execute(
            text("SELECT pg_notify(:ch, :payload)"),
            {"ch": channel, "payload": body},
        )
    except Exception:
        # Non-fatal: in-process events and bounded fallback polling always cover delivery.
        pass


async def _wait_event(ev: asyncio.Event, timeout: float) -> bool:
    if ev.is_set():
        ev.clear()
        return True
    try:
        await asyncio.wait_for(ev.wait(), timeout=timeout)
        ev.clear()
        return True
    except TimeoutError:
        return False


async def wait_queue(timeout: float = 2.0) -> bool:
    state = _current_state()
    if state is None:
        await asyncio.sleep(timeout)
        return False
    return await _wait_event(state.queue_event, timeout)


async def wait_authoring(timeout: float = 3.0) -> bool:
    state = _current_state()
    if state is None:
        await asyncio.sleep(timeout)
        return False
    return await _wait_event(state.authoring_event, timeout)


async def wait_task(timeout: float = 1.0) -> bool:
    state = _current_state()
    if state is None:
        await asyncio.sleep(timeout)
        return False
    return await _wait_event(state.task_event, timeout)


@asynccontextmanager
async def subscribe_conversation(ontology_id: int, conversation_id: str) -> AsyncIterator[asyncio.Event]:
    """Subscribe to live progress/state notifications for a single conversation."""
    state = _current_state()
    event = asyncio.Event()
    if state is None or not conversation_id:
        yield event
        return
    key = (ontology_id, conversation_id)
    bucket = state.conversation_waiters.setdefault(key, set())
    bucket.add(event)
    try:
        yield event
    finally:
        bucket.discard(event)
        if not bucket:
            state.conversation_waiters.pop(key, None)


@asynccontextmanager
async def subscribe_stream(ontology_id: int, conversation_id: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
    """Subscribe to 4-track incremental SSE events (`answer_delta`, `reasoning_delta`, `trace_step`, `refresh`)."""
    state = _current_state()
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_MAX_STREAM_QUEUE)
    if state is None or not conversation_id:
        yield q
        return
    key = (ontology_id, conversation_id)
    bucket = state.stream_subscribers.setdefault(key, set())
    bucket.add(q)
    try:
        yield q
    finally:
        bucket.discard(q)
        if not bucket:
            state.stream_subscribers.pop(key, None)
