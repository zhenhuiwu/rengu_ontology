"""Lossless JSON presentation of integers outside JavaScript's safe numeric range."""

from typing import Any

MAX_SAFE_INTEGER = 2 ** 53 - 1


def safe_values(value: Any) -> Any:
    if type(value) is int and abs(value) > MAX_SAFE_INTEGER:
        return str(value)
    if isinstance(value, dict):
        return {key: safe_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [safe_values(item) for item in value]
    if isinstance(value, tuple):
        return tuple(safe_values(item) for item in value)
    return value
