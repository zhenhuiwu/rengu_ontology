"""接口 Schema 基类与共用类型。

约定：
- 对外 JSON 字段一律 camelCase（和前端 mock 的 TS interface 一模一样），Python 里写 snake_case；
- 枚举对外输出中文取值（和 mock 一致），数据库里存英文 code，见 app/core/enums.py；
- 展示日期时间统一到秒（"YYYY-MM-DD HH:mm:ss"），`DateTimeMin` 保留旧名称与分钟输入兼容；
  只有日期的 `DisplayDate` 仍输出 "YYYY-MM-DD"；
  业务时区 Asia/Shanghai。
  库里一律存 timestamptz。入参三种都接受：分钟格式、秒格式、ISO 8601（带时区）。
"""

import re
from datetime import date, datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer
from pydantic.alias_generators import to_camel

from app.core.config import get_settings


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
        use_enum_values=False,
    )


def _tz() -> ZoneInfo:
    return ZoneInfo(get_settings().display_tz)


DATETIME_FORMAT = "%Y-%m-%d %H:%M"
DATETIME_SEC_FORMAT = "%Y-%m-%d %H:%M:%S"


def _display_time_text(value: str) -> str:
    offset = r"(?:Z|[+-]\d{2}:?\d{2})?"
    tail = r"(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?" + offset + r")?"
    match = re.fullmatch(r"(\d{4})([/\.])(\d{1,2})\2(\d{1,2})(" + tail + r")", value)
    if match:
        year, _, month, day, time = match.groups()
        return f"{year}-{month.zfill(2)}-{day.zfill(2)}{time}"
    match = re.fullmatch(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日(?: ?(\d{1,2})时(\d{1,2})分"
        r"(?:(\d{1,2})(\.\d{1,9})?秒)?(" + offset + r"))?", value,
    )
    if match:
        year, month, day, hour, minute, second, fraction, zone = match.groups()
        result = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
        if hour is not None:
            result += f"T{hour.zfill(2)}:{minute.zfill(2)}:{(second or '00').zfill(2)}{fraction or ''}{zone or ''}"
        return result
    return value


def display_time(value: Any, kind: str | None = None) -> Any:
    """Display only: parse strings with a declared temporal type, never identifiers or epochs."""
    if isinstance(value, str) and kind in ("date", "timestamp"):
        text = _display_time_text(value)
        try:
            if len(text) == 10:
                value = date.fromisoformat(text)
            elif len(text) > 10 and text[10] in ("T", " "):
                value = datetime.fromisoformat(text)
        except ValueError:
            return value
    if isinstance(value, datetime):
        local = value.astimezone(_tz()) if value.tzinfo is not None else value
        return local.date().isoformat() if kind == "date" else local.strftime(DATETIME_SEC_FORMAT)
    if isinstance(value, date):
        return value.isoformat()
    return value


def temporal_columns(rows) -> dict[int, str]:
    """Carry result types across formatting; text and mixed temporal columns cannot use ISO fallback."""
    if not rows:
        return {}
    result = {}
    for index in range(len(rows[0])):
        values = [row[index] for row in rows if row[index] is not None]
        if values and all(isinstance(value, datetime) for value in values):
            result[index] = "timestamp"
        elif values and all(isinstance(value, date) and not isinstance(value, datetime) for value in values):
            result[index] = "date"
        elif any(isinstance(value, str | date) for value in values):
            result[index] = "text"
    return result


def display_time_fields(record: dict, fields) -> dict:
    """Copy an output record's declared timestamp fields without changing its stored source."""
    return {key: display_time(value, "timestamp") if key in fields else value for key, value in record.items()}


def _parse_dt(v: Any) -> Any:
    if isinstance(v, str) and len(v) in (16, 19) and v[10] == " ":  # "2026-10-24 21:17" / "…:06"
        return parse_display_dt(v)
    return v


def _fmt_dt(v: datetime) -> str:
    # Existing release/snapshot writers use this legacy representation; display DTOs use seconds.
    if v.tzinfo is None:
        v = v.replace(tzinfo=_tz())
    return v.astimezone(_tz()).strftime("%Y-%m-%d %H:%M")


def _fmt_dt_seconds(v: datetime) -> str:
    return display_time(v)


# 旧类型名仍接受分钟输入；展示统一到秒，不改变内部 datetime 值。
DateTimeMin = Annotated[
    datetime, BeforeValidator(_parse_dt), PlainSerializer(_fmt_dt_seconds, return_type=str, when_used="json")
]
# mock 里带秒的字段（例如执行记录 runsOf 的 at "2026-10-25 13:32:06"、审计、事件流）
DateTimeSec = Annotated[
    datetime, BeforeValidator(_parse_dt), PlainSerializer(_fmt_dt_seconds, return_type=str, when_used="json")
]
DisplayDate = Annotated[date, PlainSerializer(lambda d: d.isoformat(), return_type=str, when_used="json")]

# 旧名（团队 master 6bb9c84），保留兼容
DisplayDateTime = DateTimeMin
DisplayDateTimeSec = DateTimeSec

# 接口里前端看到的 id = 业务编号（库里是 code 列，代理主键 id 不出接口）。
# 输出模型写 `id: CodeId`，从 ORM 读 code 属性；入参 JSON 里仍叫 "id"。
CodeId = Annotated[str, Field(validation_alias=AliasChoices("code", "id"))]


def parse_display_dt(s: str) -> datetime:
    """seed 和导入用：把 mock 里的 "YYYY-MM-DD HH:mm" 或 "YYYY-MM-DD HH:mm:ss" 转成带时区的 datetime。"""
    fmt = DATETIME_SEC_FORMAT if len(s) == 19 else DATETIME_FORMAT
    return datetime.strptime(s, fmt).replace(tzinfo=_tz())
