"""The reasoning preference of the assistant turn currently being processed."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_preference = ContextVar[bool | None]("qa_thinking_enabled", default=None)


def current_thinking_preference() -> bool | None:
    return _preference.get()


@contextmanager
def use_thinking_preference(enabled: bool | None) -> Iterator[None]:
    token = _preference.set(enabled)
    try:
        yield
    finally:
        _preference.reset(token)
