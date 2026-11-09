"""Resolve explicit rule mappings without guessing the type of historical text literals."""

import math

from app.core.errors import AppError


def mapping_sources(fields=()) -> set[str]:
    from app.modules.event.payload_schema import field_paths

    sources = {"告警.对象", "告警.ID", "命中.对象", "规则.命中说明", "固定值"}
    for path, label in field_paths(fields).items():
        sources.update((f"事件.{path}", f"事件.{label}"))
    return sources


def mapping_value(item: dict, sources: dict):
    source = item.get("from")
    if source == "固定值" and "value" in item:
        value = item["value"]
        if type(value) not in (str, int, float, bool, type(None)) or (
            type(value) is float and not math.isfinite(value)
        ):
            raise AppError("固定值必须是有限的JSON标量", code="VALIDATION_FAILED", status_code=422)
        return value
    if isinstance(source, str) and source.startswith("固定值："):
        return source.removeprefix("固定值：")
    if isinstance(source, str) and source in sources:
        return sources[source]
    raise AppError("规则动作参数来源不可计算", code="RULE_EXECUTION_UNAVAILABLE", status_code=503)
