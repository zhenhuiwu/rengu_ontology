"""Disk-backed global ordering and exact aggregation of authorized interface rows."""

import asyncio
import json
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from tempfile import TemporaryDirectory

from app.core.errors import AppError


def invalid(message):
    raise AppError(message, code="INTERFACE_QUERY_INVALID", status_code=422)


async def disk_call(fn, *args):
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def validate_query(body, fields):
    keys = set(body.group_by)
    aggregate_ids = [item.id for item in body.aggregates]
    if len(aggregate_ids) != len(set(aggregate_ids)) or set(aggregate_ids) & fields.keys():
        invalid("聚合结果编码须唯一且不能与共享属性重复")
    if len(keys) != len(body.group_by):
        invalid("分组属性不能重复")
    for item in body.aggregates:
        if item.property_id:
            keys.add(item.property_id)
        elif item.op != "count":
            invalid("该聚合必须指定共享属性")
        if item.op in ("sum", "avg") and fields.get(item.property_id, {}).get("type") != "number":
            invalid("求和、平均值只能使用数值共享属性")
    available = set(body.group_by) | set(aggregate_ids) if body.aggregates else fields.keys()
    for item in body.sort:
        if item.property_id not in available:
            invalid("排序字段必须是查询结果中的共享属性或聚合编码")
        if item.property_id in fields:
            keys.add(item.property_id)
    for key in keys:
        if key not in fields or fields[key]["type"] in ("json", "array"):
            invalid("排序、分组和聚合必须使用已声明的标量共享属性")
    return keys


def scalar(value, kind):
    if value is None:
        return None
    if kind == "number":
        number = Decimal(str(value))
        if not number.is_finite():
            invalid("来源返回了非有限数值")
        return format(number, "f")
    if kind == "datetime":
        value = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if not isinstance(value, datetime) else value
        if value.tzinfo is None:
            invalid("跨来源时间排序需要带时区的日期时间")
        return value.astimezone(timezone.utc).isoformat()
    if kind == "date":
        return value.isoformat() if isinstance(value, date) else date.fromisoformat(str(value)).isoformat()
    if kind == "boolean":
        return "1" if value else "0"
    return str(value)


def comparison(kind):
    def compare(left, right):
        if kind == "number":
            left, right = Decimal(left), Decimal(right)
        return (left > right) - (left < right)
    return compare


class ExactSum:
    def __init__(self):
        self.total, self.count = Decimal(0), 0

    def step(self, value):
        if value is not None:
            number = Decimal(value)
            with localcontext() as context:
                context.prec = max(self.total.adjusted(), number.adjusted()) - min(self.total.as_tuple().exponent, number.as_tuple().exponent) + 2
                self.total += number
            self.count += 1

    def finalize(self):
        return str(self.total) if self.count else None


class ExactAverage(ExactSum):
    def finalize(self):
        if not self.count:
            return None
        with localcontext() as context:
            # Non-terminating decimal averages retain at least 34 significant digits.
            context.prec = max(34, len(self.total.as_tuple().digits) + 20)
            return str(self.total / self.count)


def decoded(value, kind):
    if value is None:
        return None
    if kind == "boolean":
        return value == "1"
    if kind == "number":
        number = Decimal(value)
        return int(number) if number == number.to_integral_value() else str(number)
    return value


def select_result(db, body, fields, names):
    columns = [{"key": key, "title": field["name"], "type": field["type"], "filterable": True}
               for key, field in fields.items()]
    if body.aggregates:
        expressions = [names[key] for key in body.group_by]
        columns = [column for key in body.group_by for column in columns if column["key"] == key]
        aliases = {key: names[key] for key in body.group_by}
        for index, item in enumerate(body.aggregates):
            name = names.get(item.property_id, "*")
            operation = {"sum": "exact_sum", "avg": "exact_avg"}.get(item.op, item.op)
            alias = f"a{index}"
            expressions.append(f"{operation}({name}) AS {alias}")
            aliases[item.id] = alias
            kind = fields[item.property_id]["type"] if item.op in ("min", "max") else "number"
            title = {"count": "数量", "sum": "合计", "avg": "平均值", "min": "最小值", "max": "最大值"}[item.op]
            columns.append({"key": item.id, "title": f"{fields[item.property_id]['name']} · {title}" if item.property_id else title,
                            "type": kind, "filterable": False})
            db.create_collation(alias, comparison(kind))
        grouped = f"SELECT {','.join(expressions)} FROM rows"
        if body.group_by:
            grouped += " GROUP BY " + ",".join(names[key] for key in body.group_by)
        db.execute(f"CREATE TEMP TABLE result AS {grouped}")
        order = [f"{aliases[item.property_id]} IS NULL, {aliases[item.property_id]} COLLATE {aliases[item.property_id]} {item.direction}"
                 for item in body.sort]
        order.extend(aliases[key] + " COLLATE " + aliases[key] for key in body.group_by)
        table = "result"
    else:
        table = "rows"
        order = [f"{names[item.property_id]} IS NULL, {names[item.property_id]} COLLATE {names[item.property_id]} {item.direction}"
                 for item in body.sort]
        order.extend(["object_type", "object_id", "rowid"])
    total = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    page = min(body.page, max(1, -(-total // body.size)))
    suffix = " ORDER BY " + ",".join(order) if order else ""
    records = db.execute(f"SELECT * FROM {table}{suffix} LIMIT ? OFFSET ?", (body.size, (page - 1) * body.size)).fetchall()
    items = []
    for index, row in enumerate(records):
        if body.aggregates:
            values = {column["key"]: decoded(row[pos], column["type"]) for pos, column in enumerate(columns)}
            items.append({"objectType": "", "id": f"group:{(page-1)*body.size+index}", "values": values})
        else:
            items.append(json.loads(row[2]))
    return {"items": items, "total": total, "page": page, "size": body.size, "columns": columns, "grouped": bool(body.aggregates)}


async def materialize(session, viewer, body, fields, segments):
    from app.modules.qa.explore_api import _safe_item

    # Sort only projected authorized values; the temporary database is removed on success, error or cancellation.
    with TemporaryDirectory(prefix="rengu-interface-") as directory:
        db = sqlite3.connect(f"{directory}/query.sqlite", check_same_thread=False)
        try:
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA cache_size=-4096")
            db.create_aggregate("exact_sum", 1, ExactSum)
            db.create_aggregate("exact_avg", 1, ExactAverage)
            keys = [key for key, field in fields.items() if field["type"] not in ("json", "array")]
            used = validate_query(body, fields)
            names = {key: f"c{i}" for i, key in enumerate(keys)}
            for key in keys:
                db.create_collation(names[key], comparison(fields[key]["type"]))
            cols = ",".join(f"{name} TEXT COLLATE {name}" for name in names.values())
            db.execute(f"CREATE TABLE rows(object_type TEXT,object_id TEXT,payload TEXT{','+cols if cols else ''})")
            insert = "INSERT INTO rows VALUES(" + ",".join("?" for _ in range(3 + len(keys))) + ")"
            for code, mapping, bound, stmt, _, reader in segments:
                offset = 0
                while True:
                    records = (await reader.execute(stmt.offset(offset).limit(500))).mappings().all()
                    values = []
                    for record in records:
                        item = await _safe_item(session, viewer, bound, record)
                        data = {"objectType": code, "id": item["id"], "values": {key: item["values"].get(mapping.get(key)) for key in fields}}
                        values.append((code, str(item["id"]), json.dumps(data, ensure_ascii=False, default=str),
                                       *(scalar(record.get(mapping.get(key)), fields[key]["type"]) if key in used else None for key in keys)))
                    if values:
                        await disk_call(db.executemany, insert, values)
                    offset += len(records)
                    if len(records) < 500:
                        break
            return await disk_call(select_result, db, body, fields, names)
        finally:
            db.close()
