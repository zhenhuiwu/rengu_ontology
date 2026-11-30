"""Persistent goal operation rates, serialized by the caller's task row lock."""

from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.errors import AppError

WINDOW_SECONDS = 60
COUNTERS = {"read": "reads_used", "model": "model_calls_used", "tool": "tool_calls_used"}
LIMITS = {"model": 64, "tool": 256}


@dataclass(frozen=True, slots=True)
class Usage:
    used: int
    remaining: int
    retry_at: datetime | None


class GoalWindowFull(AppError):
    status_code, code, message = 429, "QA_GOAL_RATE_LIMITED", "窗口内操作额度已用满，释放后继续"

    def __init__(self, kind: str, retry_at: datetime, needed: int):
        self.kind, self.retry_at, self.needed = kind, retry_at, needed
        super().__init__(details={"kind": kind, "retryAt": retry_at.isoformat(), "needed": needed})


def _active(task, second: int, kind: str):
    # shortcut: second buckets may delay expiry by up to one second. Use finer buckets if that matters.
    windows = getattr(task, "operation_windows", None) or {}
    return [[start, count] for start, count in windows.get(kind, ())
            if start >= second - WINDOW_SECONDS]


def _available_at(buckets, to_release: int) -> datetime:
    for start, count in buckets:
        to_release -= count
        if to_release <= 0:
            return datetime.fromtimestamp(start + WINDOW_SECONDS + 1, UTC)
    raise ValueError("Cannot release more operations than the current window contains")


def limit_for(kind: str) -> int:
    return get_settings().goal_read_limit if kind == "read" else LIMITS[kind]


def usage(task, at: datetime, *, kind: str = "read", limit: int | None = None) -> Usage:
    limit = limit_for(kind) if limit is None else limit
    buckets = _active(task, int(at.timestamp()), kind)
    used = sum(count for _, count in buckets)
    retry_at = _available_at(buckets, used + 1 - limit) if used >= limit else None
    return Usage(used, max(0, limit - used), retry_at)


def _check(buckets, needed: int, limit: int, kind: str) -> None:
    if needed <= 0:
        return
    if needed > limit:
        raise AppError("本次操作所需次数超过整个滑动窗口额度",
                       status_code=409, code="QA_GOAL_WINDOW_TOO_LARGE",
                       details={"kind": kind, "requested": needed, "limit": limit})
    shortage = sum(count for _, count in buckets) + needed - limit
    if shortage > 0:
        raise GoalWindowFull(kind, _available_at(buckets, shortage), needed)


def check(task, at: datetime, *, kind: str = "read", needed: int = 1, limit: int | None = None) -> None:
    _check(_active(task, int(at.timestamp()), kind), needed, limit_for(kind) if limit is None else limit, kind)


def reserve(task, at: datetime, *, kind: str = "read", count: int = 1, limit: int | None = None) -> None:
    """Charge only after admission. Reassign the JSON value for SQLAlchemy change tracking."""
    if count <= 0:
        raise ValueError("Operation reservation must be positive")
    second = int(at.timestamp())
    buckets = _active(task, second, kind)
    _check(buckets, count, limit_for(kind) if limit is None else limit, kind)
    if buckets and buckets[-1][0] >= second:
        buckets[-1][1] += count
    else:
        buckets.append([second, count])
    task.operation_windows = {**(getattr(task, "operation_windows", None) or {}), kind: buckets}
    counter = COUNTERS[kind]
    setattr(task, counter, getattr(task, counter) + count)
