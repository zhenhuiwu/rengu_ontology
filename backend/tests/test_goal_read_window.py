from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.qa.goal_read_window import GoalWindowFull, check, reserve, usage


def test_sliding_window_expires_in_buckets_without_resetting_cumulative_reads():
    start = datetime(2026, 11, 20, tzinfo=UTC)
    task = SimpleNamespace(operation_windows={}, reads_used=9000)
    reserve(task, start + timedelta(milliseconds=800), count=2, limit=3)
    reserve(task, start + timedelta(seconds=20), limit=3)

    with pytest.raises(GoalWindowFull) as full:
        reserve(task, start + timedelta(seconds=60, milliseconds=500), limit=3)
    assert full.value.retry_at == start + timedelta(seconds=61)
    assert task.reads_used == 9003

    released = start + timedelta(seconds=61)
    assert usage(task, released, limit=3).remaining == 2
    reserve(task, released, count=2, limit=3)
    assert task.reads_used == 9005
    assert usage(task, released, limit=3).retry_at == start + timedelta(seconds=81)
    assert len(task.operation_windows["read"]) == 2


def test_headroom_waits_for_enough_released_reads_and_keeps_budget_uncharged():
    start = datetime(2026, 11, 20, tzinfo=UTC)
    task = SimpleNamespace(operation_windows={}, reads_used=0)
    reserve(task, start, limit=4)
    reserve(task, start + timedelta(seconds=15), count=3, limit=4)

    with pytest.raises(GoalWindowFull) as full:
        check(task, start + timedelta(seconds=20), needed=2, limit=4)
    assert full.value.retry_at == start + timedelta(seconds=76)
    assert (full.value.kind, full.value.needed) == ("read", 2)
    assert task.reads_used == 4

    with pytest.raises(AppError) as impossible:
        check(task, start, needed=5, limit=4)
    assert impossible.value.code == "QA_GOAL_WINDOW_TOO_LARGE"


def test_tool_and_model_windows_are_independent_and_keep_legacy_limit_as_rate():
    start = datetime(2026, 11, 20, tzinfo=UTC)
    task = SimpleNamespace(operation_windows={}, model_calls_used=64, tool_calls_used=256, reads_used=0)
    reserve(task, start, kind="model", count=64)
    reserve(task, start, kind="tool", count=256)
    reserve(task, start, limit=1)

    for kind in ("model", "tool"):
        with pytest.raises(GoalWindowFull) as full:
            reserve(task, start, kind=kind)
        assert (full.value.kind, full.value.retry_at) == (kind, start + timedelta(seconds=61))

    reserve(task, start + timedelta(seconds=61), kind="model")
    assert task.model_calls_used == 129 and task.tool_calls_used == 512 and task.reads_used == 1
