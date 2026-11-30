"""Shared-snapshot PostgreSQL pushdown and DuckDB federation for interfaces."""

import asyncio
from contextlib import aclosing
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, Text, cast, func, literal, null, select, union_all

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




def _pg_type(kind: str):
    if kind == "number":
        return Numeric()
    if kind == "datetime":
        return DateTime(timezone=True)
    if kind == "date":
        return Date()
    if kind == "boolean":
        return Boolean()
    return Text()


def _can_pushdown_pg(segments, fields, used) -> bool:
    if not segments:
        return False
    from app.modules.qa.readonly import LocalReader

    first_conn = getattr(segments[0][4], "connection", None)
    if first_conn is None or getattr(getattr(first_conn, "dialect", None), "name", "") != "postgresql":
        return False
    for _, mapping, bound, _, reader in segments:
        if not isinstance(reader, LocalReader) or reader.connection is not first_conn:
            return False
        if bound.source is not None and getattr(bound.source, "storage_kind", None) not in ("local", "mirror", "history"):
            return False
        for key in used:
            api = mapping.get(key)
            if api is not None and fields[key]["type"] == "datetime":
                if getattr(bound.cols[api].type, "timezone", False) is not True:
                    return False
    return True


def _decoded_pg(value, kind: str):
    if value is None:
        return None
    if kind == "boolean":
        return bool(value)
    if kind == "number":
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        if not number.is_finite():
            invalid("来源返回了非有限数值")
        return int(number) if number == number.to_integral_value() else str(number)
    if kind == "datetime":
        if isinstance(value, datetime):
            if value.tzinfo is None:
                invalid("跨来源时间排序需要带时区的日期时间")
            return value.astimezone(timezone.utc).isoformat()
        return scalar(value, "datetime")
    if kind == "date":
        return value.isoformat() if isinstance(value, date) else date.fromisoformat(str(value)).isoformat()
    return str(value)


def _exact_avg_pg(sum_val, count_val):
    if not count_val or sum_val is None:
        return None
    total = sum_val if isinstance(sum_val, Decimal) else Decimal(str(sum_val))
    if not total.is_finite():
        invalid("来源返回了非有限数值")
    with localcontext() as context:
        context.prec = max(34, len(total.as_tuple().digits) + 20)
        avg_val = total / int(count_val)
        return int(avg_val) if avg_val == avg_val.to_integral_value() else str(avg_val)


async def _pushdown_postgres(session, viewer, body, fields, used, segments):
    from app.common.source_read import record as record_source_read, statement_sources
    from app.core.clock import now
    from app.core.schema import _fmt_dt_seconds
    from app.modules.data.external_mirror import validate_read_snapshot
    from app.modules.governance.query_guard import check_orm_read

    used_keys = [key for key in fields if key in used]
    names = {key: f"c{idx}" for idx, key in enumerate(used_keys)}
    conn = segments[0][4].connection
    branches = []
    read_at = _fmt_dt_seconds(now())
    recorded_sources = []

    for seg_idx, (code, mapping, bound, stmt, reader) in enumerate(segments):
        proj = [
            literal(seg_idx, type_=Integer()).label("__seg"),
            cast(literal(code, type_=Text()), Text()).collate("C").label("__obj_type"),
            cast(bound.id_col, Text()).collate("C").label("__obj_id"),
            func.row_number().over(order_by=bound.id_col).label("__seq"),
        ]
        for key in used_keys:
            kind = fields[key]["type"]
            pg_t = _pg_type(kind)
            api = mapping.get(key)
            expr = cast(bound.cols[api], pg_t) if api is not None else cast(null(), pg_t)
            if kind == "string":
                expr = expr.collate("C")
            proj.append(expr.label(names[key]))
        branch = stmt.order_by(None).with_only_columns(*proj)
        await check_orm_read(session, branch)
        if reader.sources:
            await validate_read_snapshot(session, reader.sources)
        srcs = reader.actual_sources if reader.actual_sources is not None else statement_sources(session, branch)
        recorded_sources.extend({**src, "readAt": read_at} for src in srcs)
        branches.append(branch)

    if recorded_sources:
        record_source_read(session, recorded_sources)

    union_sub = union_all(*branches).subquery("iface_union")
    base_cols = [
        {"key": key, "title": field["name"], "type": field["type"], "filterable": True}
        for key, field in fields.items()
    ]

    if not body.aggregates:
        total = int((await conn.execute(select(func.count()).select_from(union_sub))).scalar_one())
        page = min(body.page, max(1, -(-total // body.size)))
        if total == 0:
            return {"items": [], "total": 0, "page": 1, "size": body.size, "columns": base_cols, "grouped": False}
        orders = [
            (
                union_sub.c[names[item.property_id]].desc()
                if item.direction == "desc"
                else union_sub.c[names[item.property_id]].asc()
            ).nulls_last()
            for item in body.sort
        ]
        orders.extend([union_sub.c.__obj_type.asc(), union_sub.c.__obj_id.asc(), union_sub.c.__seq.asc()])
        win_stmt = (
            select(union_sub.c.__seg, union_sub.c.__obj_type, union_sub.c.__obj_id)
            .order_by(*orders)
            .limit(body.size)
            .offset((page - 1) * body.size)
        )
        winners = (await conn.execute(win_stmt)).all()
        items = await _load_page(session, viewer, fields, segments, [(int(index), id_) for index, _, id_ in winners])
        return {"items": items, "total": total, "page": page, "size": body.size, "columns": base_cols, "grouped": False}

    columns = [col for key in body.group_by for col in base_cols if col["key"] == key]
    select_exprs = []
    sort_aliases: dict[str, str] = {}
    out_specs: list[tuple[str, str, str, str | tuple[str, str]]] = []

    for g_idx, key in enumerate(body.group_by):
        g_alias = f"g{g_idx}"
        select_exprs.append(union_sub.c[names[key]].label(g_alias))
        sort_aliases[key] = g_alias
        out_specs.append(("group", key, fields[key]["type"], g_alias))

    for a_idx, item in enumerate(body.aggregates):
        a_alias = f"a{a_idx}"
        kind = fields[item.property_id]["type"] if item.op in ("min", "max") else "number"
        title = {"count": "数量", "sum": "合计", "avg": "平均值", "min": "最小值", "max": "最大值"}[item.op]
        columns.append({
            "key": item.id,
            "title": f"{fields[item.property_id]['name']} · {title}" if item.property_id else title,
            "type": kind,
            "filterable": False,
        })
        src_col = union_sub.c[names[item.property_id]] if item.property_id else None
        if item.op == "count":
            expr = func.count() if src_col is None else func.count(src_col)
            select_exprs.append(expr.label(a_alias))
            sort_aliases[item.id] = a_alias
            out_specs.append(("agg", item.id, kind, a_alias))
        elif item.op in ("sum", "min", "max"):
            if kind == "boolean" and item.op in ("min", "max"):
                agg_fn = func.bool_and if item.op == "min" else func.bool_or
            else:
                agg_fn = {"sum": func.sum, "min": func.min, "max": func.max}[item.op]
            select_exprs.append(agg_fn(src_col).label(a_alias))
            sort_aliases[item.id] = a_alias
            out_specs.append(("agg", item.id, kind, a_alias))
        else:
            sum_alias, cnt_alias = f"{a_alias}_sum", f"{a_alias}_cnt"
            select_exprs.append(func.sum(src_col).label(sum_alias))
            select_exprs.append(func.count(src_col).label(cnt_alias))
            avg_order = (func.sum(src_col) * Decimal("1." + "0" * 40)) / func.nullif(func.count(src_col), 0)
            select_exprs.append(avg_order.label(a_alias))
            sort_aliases[item.id] = a_alias
            out_specs.append(("avg", item.id, kind, (sum_alias, cnt_alias)))

    grouped_stmt = select(*select_exprs).select_from(union_sub)
    if body.group_by:
        grouped_stmt = grouped_stmt.group_by(*(union_sub.c[names[key]] for key in body.group_by))
    grouped_sub = grouped_stmt.subquery("iface_grouped")
    total = int((await conn.execute(select(func.count()).select_from(grouped_sub))).scalar_one())
    page = min(body.page, max(1, -(-total // body.size)))
    orders = [
        (
            grouped_sub.c[sort_aliases[item.property_id]].desc()
            if item.direction == "desc"
            else grouped_sub.c[sort_aliases[item.property_id]].asc()
        ).nulls_last()
        for item in body.sort
    ]
    orders.extend(grouped_sub.c[sort_aliases[key]].asc().nulls_last() for key in body.group_by)
    fetch_stmt = select(grouped_sub)
    if orders:
        fetch_stmt = fetch_stmt.order_by(*orders)
    fetch_stmt = fetch_stmt.limit(body.size).offset((page - 1) * body.size)
    rows = (await conn.execute(fetch_stmt)).mappings().all()
    items = []
    for index, row in enumerate(rows):
        values = {}
        for spec_kind, col_key, val_type, ref in out_specs:
            if spec_kind == "avg":
                sum_key, cnt_key = ref
                values[col_key] = _exact_avg_pg(row[sum_key], row[cnt_key])
            else:
                values[col_key] = _decoded_pg(row[ref], val_type)
        items.append({"objectType": "", "id": f"group:{(page - 1) * body.size + index}", "values": values})
    return {"items": items, "total": total, "page": page, "size": body.size, "columns": columns, "grouped": True}


async def _load_page(session, viewer, fields, segments, winners):
    from app.modules.qa.explore_api import _safe_item

    by_segment: dict[int, list[str]] = {}
    for index, id_ in winners:
        by_segment.setdefault(index, []).append(id_)
    loaded: dict[tuple[int, str], dict] = {}
    for index, ids in by_segment.items():
        code, mapping, bound, statement, reader = segments[index]
        typed_ids = [bound.id_value(id_) for id_ in dict.fromkeys(ids)]
        page_statement = statement.order_by(None).where(bound.id_col.in_(typed_ids)).limit(len(typed_ids))
        records = (await reader.execute(page_statement)).mappings().all()
        for record in records:
            item = await _safe_item(session, viewer, bound, record)
            loaded[index, str(item["id"])] = {"objectType": code, "id": item["id"],
                "values": {key: item["values"].get(mapping.get(key)) for key in fields}}
    if any(key not in loaded for key in winners):
        raise AppError("来源数据在分页期间已变化，请刷新后重试", code="INTERFACE_DATA_CHANGED", status_code=409)
    return [loaded[key] for key in winners]


async def materialize(session, viewer, body, fields, segments):
    from app.modules.ontology_algebra.duck_runtime import decode, federation, source_batches

    used = validate_query(body, fields)
    if _can_pushdown_pg(segments, fields, used):
        return await _pushdown_postgres(session, viewer, body, fields, used, segments)

    keys = [key for key in fields if key in used]
    columns = [{"key": key, "title": field["name"], "type": field["type"], "filterable": True}
               for key, field in fields.items()]
    kinds = {key: fields[key]["type"] for key in keys}
    sort = [(item.property_id, item.direction) for item in body.sort]
    aggregates = [(item.id, item.op, item.property_id) for item in body.aggregates]
    if not aggregates:
        kinds.update(__type="string", __identity="string")
    async with federation() as engine:
        table = await engine.stage(kinds or {"__identity": "string"})
        for code, mapping, bound, stmt, reader in segments:
            selected_apis = list(dict.fromkeys(mapping[key] for key in keys if key in mapping))
            projection = stmt.with_only_columns(bound.id_col.label("__id"),
                *[bound.cols[api].label(api) for api in selected_apis], maintain_column_froms=True).order_by(None)
            async with aclosing(source_batches(reader, projection)) as batches:
                async for records in batches:
                    await engine.append(table, ({"__type": code, "__identity": str(record["__id"]),
                        **{key: record.get(mapping.get(key)) for key in keys}} for record in records))
        rows, total, page, output_kinds = await engine.select(table, fields=("__type", "__identity"), groups=body.group_by,
            aggregates=aggregates, sort=sort, ties=("__type", "__identity"), page=body.page, size=body.size, clamp=True)
    if aggregates:
        columns = [column for key in body.group_by for column in columns if column["key"] == key]
        for key, op, prop in aggregates:
            title = {"count": "数量", "sum": "合计", "avg": "平均值", "min": "最小值", "max": "最大值"}[op]
            columns.append({"key": key, "title": f"{fields[prop]['name']} · {title}" if prop else title,
                            "type": output_kinds[key], "filterable": False})
        items = [{"objectType": "", "id": f"group:{(page - 1) * body.size + index}",
                  "values": {key: decode(value, output_kinds[key], integral_numbers=True) for key, value in row.items()}}
                 for index, row in enumerate(rows)]
    else:
        indices = {segment[0]: index for index, segment in enumerate(segments)}
        items = await _load_page(session, viewer, fields, segments,
                                 [(indices[row["__type"]], row["__identity"]) for row in rows])
    return {"items": items, "total": total, "page": page, "size": body.size, "columns": columns,
            "grouped": bool(aggregates), "executionEngine": "duckdb"}
