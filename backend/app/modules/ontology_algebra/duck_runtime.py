"""Request-local DuckDB staging for authorized, bounded source batches."""

import asyncio
import json
import logging
from contextlib import aclosing, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from enum import Enum
from tempfile import TemporaryDirectory

import duckdb

from app.core.errors import AppError

log = logging.getLogger(__name__)
FETCH_SIZE = 1024
DEEP_PAGE_OFFSET = 32768
_REVERSE_DIGITS = str.maketrans("0123456789", "9876543210")


async def _call(fn, *args, interrupt=None):
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if interrupt is not None:
            interrupt()
        with suppress(duckdb.Error):
            await task
        raise


def number_key(value: str) -> str:
    number = Decimal(value)
    if not number:
        return "1"
    digits = ''.join(map(str, number.as_tuple().digits)).rstrip('0')
    magnitude = f"{number.adjusted() + 10_000_000:08d}{digits}"
    return "0" + magnitude.translate(_REVERSE_DIGITS) + "~" if number.is_signed() else "2" + magnitude


def exact_average(total: str, count: int) -> str:
    value = Decimal(total)
    with localcontext() as context:
        context.prec = max(34, len(value.as_tuple().digits) + 20)
        return str(value / count)


def _open(path):
    db = duckdb.connect(":memory:", config={
        "temp_directory": path,
        "memory_limit": "192MB",
        "threads": "2",
        "preserve_insertion_order": "false",
        "autoload_known_extensions": "false",
        "autoinstall_known_extensions": "false",
    })
    try:
        db.create_function("fed_numeric", number_key, ["VARCHAR"], "VARCHAR")
        db.create_function("fed_average", exact_average, ["VARCHAR", "BIGINT"], "VARCHAR")
        # Apply the swap limit to the running buffer manager and allow only this request's spill directory.
        spill = path.replace("'", "''")
        db.execute(f"SET allowed_directories = ['{spill}']")
        db.execute("SET max_temp_directory_size = '2GB'")
        db.execute("SET enable_external_access = false")
        db.execute("SET lock_configuration = true")
    except BaseException:
        db.close()
        raise
    return db


@asynccontextmanager
async def federation():
    engine = None
    try:
        with TemporaryDirectory(prefix="rengu-federation-") as path:
            # BE-4: Open DuckDB off the event loop so connection setup never stalls FastAPI workers.
            db = await _call(_open, path)
            engine = Federation(db)
            try:
                yield engine
            finally:
                await _call(db.close)
    except duckdb.OutOfMemoryException:
        raise AppError("联邦查询超过临时执行内存配额，请缩小查询范围", code="FEDERATED_MEMORY_LIMIT", status_code=409) from None
    except duckdb.OutOfRangeException:
        raise AppError("联邦聚合超出精确十进制范围，请调整数值口径", code="FEDERATED_NUMERIC_RANGE", status_code=409) from None
    except duckdb.Error as error:
        log.warning("DuckDB federated query failed at %s (%s)", engine.operation if engine else "setup",
                    type(error).__name__)
        raise AppError("联邦查询未能完成，请核对来源与字段类型", code="FEDERATED_QUERY_FAILED", status_code=503) from None


async def source_batches(reader, statement):
    if hasattr(reader, "stream_rows"):
        async with aclosing(reader.stream_rows(statement, FETCH_SIZE)) as chunks:
            async for rows in chunks:
                yield rows
    else:
        offset = 0
        while True:
            rows = (await reader.execute(statement.offset(offset).limit(FETCH_SIZE))).mappings().all()
            offset += len(rows)
            if rows:
                yield rows
            if len(rows) < FETCH_SIZE:
                break


def encode(value, kind):
    if value is None:
        return None
    if kind == "number":
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            number = Decimal("NaN")
        if not number.is_finite() or abs(number.adjusted()) >= 10_000_000:
            raise AppError("来源返回了不可精确处理的数值", code="FEDERATED_NUMERIC_RANGE", status_code=409)
        if not number:
            return "0"
        # Drop only insignificant trailing zeroes. Decimal.normalize() uses the active precision.
        sign, digits, exponent = number.as_tuple()
        end = len(digits)
        while digits[end - 1] == 0:
            end -= 1
        canonical = Decimal((sign, digits[:end], exponent + len(digits) - end))
        width = max(0, canonical.adjusted() + 1) + max(0, -canonical.as_tuple().exponent)
        return format(canonical, "f") if width <= 38 else str(canonical)
    if kind == "datetime":
        instant = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if instant.tzinfo is None:
            from app.core.schema import _tz

            instant = instant.replace(tzinfo=_tz())
        return instant.astimezone(UTC).isoformat(timespec="microseconds")
    if kind == "date":
        if isinstance(value, datetime):
            return value.date().isoformat()
        return value.isoformat() if isinstance(value, date) else date.fromisoformat(str(value)).isoformat()
    if kind == "boolean":
        return "1" if value is True or str(value).lower() in ("true", "1") else "0"
    if kind in ("json", "array"):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return str(value.value if isinstance(value, Enum) else value)


def decode(value, kind, *, integral_numbers=False):
    if value is None:
        return None
    if kind == "number":
        number = Decimal(value)
        return int(number) if integral_numbers and number == number.to_integral_value() else format(number, "f")
    if kind == "boolean":
        return value == "1"
    if kind in ("json", "array"):
        return json.loads(value)
    return value


@dataclass
class StagedRows:
    id: str
    kinds: dict[str, str]
    columns: dict[str, str]
    numbers: dict[str, tuple[int, int]] = field(default_factory=dict)


class Federation:
    def __init__(self, db):
        self.db = db
        self.tables = 0
        self.source_batches = 0
        self.operation = "setup"

    def name(self):
        self.tables += 1
        return f"fed_{self.tables}"

    def _fetch(self, sql, params):
        return self.db.execute(sql, params).fetchall()

    async def fetch(self, sql, params=()):
        self.operation = "fetch"
        return await _call(self._fetch, sql, params, interrupt=self.db.interrupt)

    async def execute(self, sql, params=()):
        self.operation = sql.split(" ", 1)[0].lower()
        await _call(self.db.execute, sql, params, interrupt=self.db.interrupt)

    async def drop(self, *names):
        for name in names:
            await self.execute(f"DROP TABLE {name}")

    async def stage(self, kinds):
        columns = {key: f"c{index}" for index, key in enumerate(kinds)}
        table = StagedRows(self.name(), kinds, columns)
        await self.execute(f"CREATE TEMP TABLE {table.id} ({','.join(f'{alias} VARCHAR' for alias in columns.values())})")
        return table

    async def append(self, table, rows):
        columns = [[] for _ in table.columns]
        for row in rows:
            for values, (key, kind) in zip(columns, table.kinds.items(), strict=True):
                value = encode(row.get(key), kind)
                values.append(value)
                if value is not None and kind == "number":
                    number = Decimal(value)
                    integer, fraction = table.numbers.get(key, (0, 0))
                    table.numbers[key] = max(integer, number.adjusted() + 1), max(fraction, -number.as_tuple().exponent)
        if not columns[0]:
            return
        sql = ",".join("unnest(?::VARCHAR[])" for _ in columns)
        await self.execute(f"INSERT INTO {table.id} SELECT {sql}", columns)
        self.source_batches += 1

    @staticmethod
    def numeric_order(column, precision):
        if precision is not None:
            integer, scale = precision
            if integer + scale <= 38:
                return f"CAST({column} AS DECIMAL({max(1, integer + scale)},{scale}))"
        return f"fed_numeric({column})"

    async def select(self, table, *, fields, groups=(), aggregates=(), sort=(), ties=(), page, size, clamp=False):
        """Run set-sized aggregation and sorting; fetch only the requested result page."""
        column = table.columns.__getitem__
        result = table.id
        precisions = table.numbers
        if aggregates:
            expressions = [column(key) for key in groups]
            kinds = {key: table.kinds[key] for key in groups}
            aliases = {key: column(key) for key in groups}
            precisions = {key: table.numbers[key] for key in groups if key in table.numbers}
            for index, (name, op, key) in enumerate(aggregates):
                source = column(key) if key is not None else "*"
                kind = table.kinds.get(key, "number")
                if op == "countDistinct":
                    expr = f"count(DISTINCT {source})"
                elif op in ("sum", "avg"):
                    integer, scale = table.numbers.get(key, (0, 0))
                    if integer + scale > 38:
                        raise AppError("数值超过联邦精确聚合的 38 位十进制范围", code="FEDERATED_NUMERIC_RANGE", status_code=409)
                    subtotal = f"sum(CAST({source} AS DECIMAL(38,{scale})))"
                    expr = f"fed_average(CAST({subtotal} AS VARCHAR),count({source}))" if op == "avg" else subtotal
                elif op in ("min", "max") and kind == "number":
                    precision = table.numbers.get(key, (0, 0))
                    expr = f"arg_{op}({source},{self.numeric_order(source, precision)})"
                else:
                    expr = f"{op}({source})"
                alias = f"a{index}"
                expressions.append(f"CAST({expr} AS VARCHAR) AS {alias}")
                aliases[name] = alias
                kinds[name] = kind if op in ("min", "max") else "number"
                if op in ("count", "countDistinct"):
                    precisions[name] = (19, 0)
                elif op == "sum":
                    precisions[name] = (38 - scale, scale)
                elif op in ("min", "max") and kind == "number":
                    precisions[name] = precision
            fields = [*groups, *(name for name, _, _ in aggregates)]
            group_sql = " GROUP BY " + ",".join(column(key) for key in groups) if groups else ""
            result = self.name()
            await self.execute(f"CREATE TEMP TABLE {result} AS SELECT {','.join(expressions)} FROM {table.id}{group_sql}")
            ties = groups
        else:
            aliases, kinds = table.columns, table.kinds
        order = []
        for key, direction in [*sort, *((key, "asc") for key in ties)]:
            alias = aliases[key]
            expr = self.numeric_order(alias, precisions.get(key)) if kinds[key] == "number" else alias
            order.append(f"{expr} {'DESC' if direction == 'desc' else 'ASC'} NULLS LAST")
        total = (await self.fetch(f"SELECT COUNT(*) FROM {result}"))[0][0]
        if clamp:
            page = min(page, max(1, -(-total // size)))
        order_sql = " ORDER BY " + ",".join(order) if order else ""
        select_fields = ",".join(aliases[key] for key in fields)
        offset = (page - 1) * size
        raw = []
        if offset < total and order and offset >= DEEP_PAGE_OFFSET:
            # A deep OFFSET can make DuckDB's TopN heap much larger than the returned page.
            raw = await self.fetch(
                f"SELECT {select_fields} FROM (SELECT {select_fields}, row_number() OVER ({order_sql}) AS page_row "
                f"FROM {result}) ranked WHERE page_row > ? AND page_row <= ? ORDER BY page_row",
                (offset, offset + size),
            )
        elif offset < total:
            raw = await self.fetch(f"SELECT {select_fields} FROM {result}{order_sql} LIMIT ? OFFSET ?", (size, offset))
        return [dict(zip(fields, row, strict=True)) for row in raw], total, page, kinds
