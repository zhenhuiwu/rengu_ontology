"""Plan and execute joins, set operations and aggregation over governed source snapshots."""

from __future__ import annotations

from contextlib import aclosing
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy import String, cast, or_

from app.common import source_read
from app.core.errors import AppError
from app.modules.data.external_mirror import mirror_sources
from app.modules.qa.explore_api import Bound, _esc, _out
from app.modules.qa.goal_reads import provenance
from app.modules.qa.readonly import shared_local_reads
from app.modules.static.explorer import scalar_filter

if TYPE_CHECKING:
    from app.modules.ontology_algebra.compiler import CompiledObjectSet

@dataclass(frozen=True)
class EngineProfile:
    kind: str  # postgresql | dm8 | elasticsearch | local | mirror | history
    label: str
    signature: str | None
    supports_in_subquery: bool
    supports_recursive_cte: bool
    supports_agg_subquery_count: bool


def engine_profile(bound: Bound) -> EngineProfile:
    src = bound.source
    if src is None:
        return EngineProfile(
            kind="local",
            label="PostgreSQL（本地库）",
            signature="session_default",
            supports_in_subquery=True,
            supports_recursive_cte=True,
            supports_agg_subquery_count=True,
        )
    if getattr(src, "is_elasticsearch", False):
        return EngineProfile(
            kind="elasticsearch",
            label="Elasticsearch",
            signature=None,
            supports_in_subquery=False,
            supports_recursive_cte=False,
            supports_agg_subquery_count=False,
        )
    if getattr(src, "is_dm", False):
        url = getattr(src, "url", None)
        dm_sig = (
            f"dm:{getattr(src, 'datasource', '')}:{getattr(url, 'host', '')}:"
            f"{getattr(url, 'port', 5236)}:{getattr(url, 'database', '')}"
        )
        return EngineProfile(
            kind="dm8",
            label="达梦 DM8",
            signature=dm_sig,
            supports_in_subquery=True,
            supports_recursive_cte=False,
            supports_agg_subquery_count=True,
        )
    storage_kind = getattr(src, "storage_kind", "external")
    meta = getattr(src, "source_metadata", None) or getattr(src, "mirror_metadata", None) or {}
    source_type = str(meta.get("sourceType") or "PostgreSQL")
    if storage_kind == "mirror":
        label = f"{source_type}（镜像）"
    elif storage_kind == "local":
        label = "PostgreSQL（本体存储）"
    elif storage_kind == "history":
        label = "PostgreSQL（历史快照）"
    else:
        label = source_type
    return EngineProfile(
        kind="mirror" if storage_kind == "mirror" else "postgresql",
        label=label,
        signature=str(getattr(src, "url", "session_default")),
        supports_in_subquery=True,
        supports_recursive_cte=True,
        supports_agg_subquery_count=True,
    )


def same_sql_engine(*bounds: Bound) -> bool:
    profiles = [engine_profile(b) for b in bounds]
    return (
        all(p.signature is not None and p.supports_in_subquery for p in profiles)
        and len({p.signature for p in profiles}) == 1
    )


@dataclass(frozen=True)
class RelationPlan:
    source: CompiledObjectSet
    left: str
    right: str
    bridge: tuple[Bound, Any, str, str] | None = None
    recursive: tuple[Any, int, bool] | None = None


@dataclass(frozen=True)
class SetPlan:
    left: CompiledObjectSet
    right: CompiledObjectSet
    operation: str


def field_kind(bound, key):
    from app.modules.interfaces.service import canonical_type

    return canonical_type(bound.props[key].data_type)


def bound_kinds(bound, keys):
    return {key: field_kind(bound, key) for key in dict.fromkeys(keys)}


async def _stage_bound(engine, session, user, bound, statement, kinds, *, plain=(), operation="read", markers=()):
    from app.modules.governance.policy import enforce
    from app.modules.ontology_algebra.duck_runtime import source_batches
    from app.modules.static.lineage import identity

    keys = {key: identity("property", bound.code, key) for key in kinds}
    await enforce(session, user, [identity("object", bound.code)], operation)
    await enforce(session, user, [keys[key] for key in plain], operation, unmasked=True)
    decisions = await enforce(session, user, keys.values(), operation)
    masks = {key: decisions[resource]["mask"] for key, resource in keys.items()}
    readable = [key for key, mask in masks.items() if mask == "none"]
    masked = {key: "已脱敏" if mask == "redact" and kinds[key] == "string" else None
              for key, mask in masks.items() if mask != "none"}
    visible_markers = {marker.name for marker in bound.pending_projections(readable)} if markers else set()
    statement = statement.with_only_columns(
        *[bound.cols[key].label(key) for key in readable],
        *(marker for marker in markers if marker.name in visible_markers), maintain_column_froms=True,
    ).order_by(None)
    table = await engine.stage({**kinds, **{marker.name: "boolean" for marker in markers}})
    marker_access = {marker.name: marker.name in visible_markers for marker in markers}
    async with bound.read(session) as reader, aclosing(source_batches(reader, statement)) as batches:
        async for batch in batches:
            rows = ({**masked, **{key: row[key] for key in readable},
                     **{name: row[name] if visible else False for name, visible in marker_access.items()}}
                    for row in batch)
            await engine.append(table, rows)
    return table


async def _selection(engine, session, user, compiled, kinds, *, plain=(), operation="read", markers=()):
    plan = compiled.federated
    if plan is None:
        return await _stage_bound(engine, session, user, compiled.bound, compiled.stmt, kinds,
                                  plain=plain, operation=operation, markers=markers)

    primary = compiled.primary_key
    keys = engine.name()
    if isinstance(plan, SetPlan):
        left = await _selection(engine, session, user, plan.left, bound_kinds(plan.left.bound, [primary]), plain=[primary])
        right = await _selection(engine, session, user, plan.right, bound_kinds(plan.right.bound, [primary]), plain=[primary])
        operator = {"union": "UNION", "intersect": "INTERSECT", "subtract": "EXCEPT"}[plan.operation]
        await engine.execute(f"CREATE TEMP TABLE {keys} AS SELECT {left.columns[primary]} AS k FROM {left.id} "
                             f"{operator} SELECT {right.columns[primary]} FROM {right.id}")
        await engine.drop(left.id, right.id)
        right_key = primary
    else:
        seed_fields = [plan.left, plan.source.primary_key] if plan.recursive else [plan.left]
        source = await _selection(engine, session, user, plan.source, bound_kinds(plan.source.bound, seed_fields), plain=seed_fields)
        left_key, right_key = source.columns[plan.left], plan.right
        if plan.recursive:
            base, max_hops, include_self = plan.recursive
            edge_fields = [primary, plan.left, plan.right]
            edges = await _stage_bound(engine, session, user, compiled.bound, base,
                                       bound_kinds(compiled.bound, edge_fields), plain=edge_fields)
            edge_id, edge_left, edge_right = [edges.columns[key] for key in edge_fields]
            source_id = source.columns[plan.source.primary_key]
            await engine.execute(
                f"CREATE TEMP TABLE {keys} AS WITH RECURSIVE walk(id, link_key, hop) AS ("
                f"SELECT {source_id}, {left_key}, 0 FROM {source.id} UNION "
                f"SELECT e.{edge_id}, e.{edge_left}, w.hop+1 FROM {edges.id} e JOIN walk w "
                f"ON e.{edge_right}=w.link_key WHERE w.hop<?) SELECT DISTINCT id AS k FROM walk WHERE hop>=?",
                (max_hops, 0 if include_self else 1),
            )
            await engine.drop(edges.id)
            right_key = primary
        elif plan.bridge:
            bound, statement, incoming, outgoing = plan.bridge
            bridge = await _stage_bound(engine, session, user, bound, statement,
                                       bound_kinds(bound, [incoming, outgoing]), plain=[incoming, outgoing])
            await engine.execute(f"CREATE TEMP TABLE {keys} AS SELECT DISTINCT b.{bridge.columns[outgoing]} AS k "
                                 f"FROM {bridge.id} b SEMI JOIN {source.id} s ON b.{bridge.columns[incoming]}=s.{left_key}")
            await engine.drop(bridge.id)
        else:
            await engine.execute(f"CREATE TEMP TABLE {keys} AS SELECT DISTINCT {left_key} AS k FROM {source.id}")
        await engine.drop(source.id)

    # Filters added above a Traverse or SetOp stay on its authoritative output source scan.
    projected = {**kinds, right_key: field_kind(compiled.bound, right_key)}
    target = await _stage_bound(engine, session, user, compiled.bound, compiled.stmt, projected,
                                plain=[*plain, right_key], operation=operation, markers=markers)
    output = engine.name()
    await engine.execute(f"CREATE TEMP TABLE {output} AS SELECT t.* FROM {target.id} t SEMI JOIN {keys} k "
                         f"ON t.{target.columns[right_key]}=k.k")
    await engine.drop(target.id, keys)
    target.id = output
    return target


def sources_complete(sources, bounds):
    from app.modules.qa.task_checks import _complete

    try:
        mirrors = list(mirror_sources(sources))
        if any(getattr(bound.source, "storage_kind", None) == "mirror"
               and not any(item.get("objectType") == bound.code for item in mirrors) for bound in bounds):
            return False
        _complete(sources)
    except AppError as error:
        if error.code != "QA_TASK_SOURCE_INCOMPLETE":
            raise
        return False
    return True


def plan_bounds(compiled):
    yield compiled.bound
    plan = compiled.federated
    if isinstance(plan, SetPlan):
        yield from plan_bounds(plan.left)
        yield from plan_bounds(plan.right)
    elif isinstance(plan, RelationPlan):
        yield from plan_bounds(plan.source)
        if plan.bridge:
            yield plan.bridge[0]


async def execute_federated_object_set(session, user, compiled, body, fields, *, pending_rows=None):
    from app.modules.ontology_algebra.duck_runtime import decode, federation

    group_by = body.group_by
    aggregates = [(item.name, item.op, item.field) for item in body.aggregates]
    sorts = []
    if body.sort:
        key = body.sort.removeprefix("-")
        if not aggregates or key in group_by or key in [item[0] for item in aggregates]:
            sorts = [(key, "desc" if body.sort.startswith("-") else "asc")]
    selected = list(dict.fromkeys([
        *(group_by if aggregates else fields), *(item[2] for item in aggregates if item[2]),
        *(key for key, _ in sorts if not aggregates), compiled.primary_key,
    ]))
    plain = [compiled.primary_key, *group_by, *(item[2] for item in aggregates if item[2]),
             *(key for key, _ in sorts if not aggregates)]
    for _, op, key in aggregates:
        if op in ("sum", "avg") and field_kind(compiled.bound, key) != "number":
            raise AppError("求和、平均值须使用数值属性", code="VALIDATION_FAILED", status_code=422)
    markers = compiled.bound.pending_projections(fields) if pending_rows is not None and not aggregates else ()
    async with federation() as engine, shared_local_reads(session):
        table = await _selection(engine, session, user, compiled, bound_kinds(compiled.bound, selected),
                                 plain=plain, operation="aggregate" if aggregates else "read", markers=markers)
        rows, total, _, output_kinds = await engine.select(table, fields=[*fields, *(marker.name for marker in markers)], groups=group_by,
            aggregates=aggregates, sort=sorts, ties=[compiled.primary_key], page=body.page, size=body.size)
    integer_keys = {item.name for item in body.aggregates if item.op in ("count", "countDistinct")}
    integer_keys.update(key for key in selected if compiled.bound.props[key].data_type in ("int", "integer"))
    values = []
    for row in rows:
        value = {key: _out(decode(cell, output_kinds[key], integral_numbers=key in integer_keys),
                           "timestamp" if output_kinds[key] == "datetime" else output_kinds[key])
                 for key, cell in row.items() if aggregates or key in fields}
        values.append(value)
        if markers:
            pending_rows.append(compiled.bound.pending_fields({marker.name: decode(row[marker.name], "boolean")
                                                               for marker in markers}))
    return values, total, {"chunkBatches": engine.source_batches}


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _sort_dict_rows(rows: list[dict[str, Any]], sort_spec: str | None, default_keys: list[str]) -> list[dict[str, Any]]:
    keys = [sort_spec] if sort_spec else default_keys
    out = list(rows)
    for spec in reversed(keys):
        if not spec:
            continue
        descending = spec.startswith("-")
        col = spec.removeprefix("-")
        populated = [r for r in out if r.get(col) is not None]
        missing = [r for r in out if r.get(col) is None]

        def sort_key(row: dict[str, Any]):
            val = row.get(col)
            dec = _to_decimal(val)
            if dec is not None:
                return (0, dec, "")
            return (1, Decimal(0), str(val))

        populated.sort(key=sort_key, reverse=descending)
        out = populated + missing
    return out


async def execute_es_grouped_aggregate(
    session,
    bound: Bound,
    stmt: Any,
    group_by: list[str],
    aggregates: list[Any],
    *,
    sort: str | None = None,
    page: int = 1,
    size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    """Execute GROUP BY / aggregate on Elasticsearch without wrapping in SELECT count(*) FROM (subquery)."""
    async with shared_local_reads(session), bound.read(session) as reader:
        raw_rows = (await reader.execute(stmt)).mappings().all()
    all_rows = [
        {
            k: str(v) if isinstance(v, Decimal) else _out(v, bound.props[k].data_type if k in bound.props else None)
            for k, v in r.items()
        }
        for r in raw_rows
    ]
    sorted_rows = _sort_dict_rows(all_rows, sort, list(group_by))
    total = len(sorted_rows)
    start = (page - 1) * size
    return sorted_rows[start : start + size], total


async def evaluate_heterogeneous_interface(
    session,
    user,
    *,
    iface_id: str,
    iface_name: str,
    fields_meta: dict[str, dict[str, Any]],
    members: list[tuple[str, str, dict[str, str], Bound]],
    selected_props: list[str],
    group_by: list[str],
    aggregates: list[Any],
    sort: str | None,
    page: int,
    size: int,
    kw: str,
    extra_filters: dict[str, Any] | None,
    as_of: Any,
    started: float,
    agg_title_fn: Any,
    pending_markers=None,
) -> dict[str, Any]:
    """Apply shared filters at each implementation and materialize exact cross-source results."""
    from app.core.schema import display_time
    from app.modules.governance.policy import enforce
    from app.modules.ontology_algebra.duck_runtime import decode, federation, source_batches
    from app.modules.interfaces.service import canonical_type
    from app.modules.static.lineage import identity

    bounds = []
    names = {"id": "对象主键", "objectName": "实现业务对象", "objectType": "实现对象编码",
             **{key: field["name"] for key, field in fields_meta.items()}}
    groups = ["objectName" if key == "objectType" else key for key in group_by]
    aggs = [(item.name, item.op, item.field or ("id" if item.op == "countDistinct" else None))
            for item in aggregates]
    if len({name for name, _, _ in aggs}) != len(aggs) or set(groups) & {name for name, _, _ in aggs}:
        raise AppError("共享接口聚合字段重复", code="VALIDATION_FAILED", status_code=422)
    sort_key = sort.removeprefix("-") if sort else None
    if sort_key == "objectType" and aggregates:
        sort_key = "objectName"
    detail = ["objectName", "id", *selected_props]
    selected = list(dict.fromkeys([*(groups if aggregates else ["objectType", *detail]),
                                   *(key for _, _, key in aggs if key)]))
    possible_sort = {*groups, *(name for name, _, _ in aggs)} if aggregates else names.keys()
    sorts = [(sort_key, "desc" if sort.startswith("-") else "asc")] if sort_key in possible_sort else []
    if sorts and not aggregates:
        selected = list(dict.fromkeys([*selected, sort_key]))
    if any(key not in names for key in selected):
        raise AppError("共享接口字段不存在", code="VALIDATION_FAILED", status_code=422)
    kinds = {key: canonical_type(fields_meta[key]["type"]) if key in fields_meta else "string" for key in selected}
    pending_markers = pending_markers or {}
    for _, op, key in aggs:
        if op in ("sum", "avg") and kinds[key] != "number":
            raise AppError("共享接口数值聚合须选择数值属性", code="VALIDATION_FAILED", status_code=422)

    with source_read.capture(session):
        async with federation() as engine, shared_local_reads(session):
            table = await engine.stage({**(kinds or {"id": "string"}), **dict.fromkeys(pending_markers.values(), "boolean")})
            for code, impl_name, mapping, bound in members:
                labels = {"objectType": code, "objectName": impl_name}
                if any(key in labels and labels[key] not in (value if isinstance(value, list) else [value])
                       for key, value in (extra_filters or {}).items() if value is not None):
                    continue
                statement = await bound.stmt(user)
                mappings = {key: api for key, api in mapping.items() if key in fields_meta and api in bound.out}
                operation = "aggregate" if aggregates else "read"
                resources = {key: identity("property", code, api) for key, api in mappings.items() if key in selected}
                plain = set(groups) | {key for _, _, key in aggs if key} | ({sort_key} if not aggregates and sorts else set())
                primary = next((key for key, col in bound.cols.items() if col.compare(bound.id_col)), None)
                if primary is None:
                    raise AppError("共享接口实现缺少公开主键", code="OBJECT_PRIMARY_KEY_REQUIRED", status_code=409)
                identity_resource = identity("property", code, primary)
                await enforce(session, user, [identity_resource], "read", unmasked=True)
                await enforce(session, user, [resources[key] for key in plain if key in resources], operation, unmasked=True)
                decisions = await enforce(session, user, resources.values(), operation)
                filter_keys = [key for key, value in (extra_filters or {}).items()
                               if value is not None and key not in labels]
                filter_resources = {identity("property", code, mappings[key]) for key in filter_keys if key in mappings}
                if "id" in filter_keys or kw.strip():
                    filter_resources.add(identity_resource)
                await enforce(session, user, filter_resources, "filter", unmasked=True)
                if any(key not in mappings and key != "id" for key in filter_keys):
                    continue
                for key in filter_keys:
                    value = extra_filters[key]
                    column = bound.id_col if key == "id" else bound.cols[mappings[key]]
                    if isinstance(value, list):
                        statement = statement.where(column.in_([scalar_filter(column, item, key) for item in value]))
                    else:
                        statement = statement.where(column == scalar_filter(column, value, key))
                if kw.strip():
                    escaped = f"%{_esc(kw.strip())}%"
                    keywords = [api for key, api in mappings.items() if kinds.get(key) == "string"
                                or fields_meta[key]["type"] in ("string", "enum", "text")]
                    await enforce(session, user, [identity("property", code, api) for api in keywords],
                                  "filter", unmasked=True)
                    es = getattr(bound.source, "is_elasticsearch", False)
                    terms = [((bound.cols[api] if es else cast(bound.cols[api], String)).ilike(escaped, escape="\\"))
                             for api in keywords]
                    terms.append(bound.id_col == kw.strip() if es else cast(bound.id_col, String).ilike(escaped, escape="\\"))
                    statement = statement.where(or_(*terms))
                readable = [key for key, resource in resources.items() if decisions[resource]["mask"] == "none"]
                masked = {key: "已脱敏" if decisions[resource]["mask"] == "redact" and kinds[key] == "string" else None
                          for key, resource in resources.items() if key not in readable}
                apis = list(dict.fromkeys(mappings[key] for key in readable))
                available_markers = {key: bound.pending_cols[mappings[key]] for key in pending_markers if key in resources
                                     and mappings[key] in bound.pending_cols and decisions[resources[key]]["mask"] == "none"}
                statement = statement.with_only_columns(bound.id_col.label("__id"),
                    *[bound.cols[api].label(api) for api in apis],
                    *[column.label(pending_markers[key]) for key, column in available_markers.items()],
                    maintain_column_froms=True).order_by(None)
                bounds.append(bound)
                async with bound.read(session) as reader, aclosing(source_batches(reader, statement)) as batches:
                    async for batch in batches:
                        values = ({"id": str(record["__id"]), **labels, **masked,
                                   **{key: record[mappings[key]] for key in readable},
                                   **{pending_markers[key]: record[pending_markers[key]] for key in available_markers}}
                                  for record in batch)
                        await engine.append(table, values)
            rows, total, _, output_kinds = await engine.select(table, fields=[*detail, *pending_markers.values()], groups=groups,
                aggregates=aggs, sort=sorts, ties=("objectType", "id"), page=page, size=size)
        proof = provenance(session, complete=(page == 1 and size >= total))

    engines = sorted({engine_profile(bound).label for bound in bounds})
    complete = sources_complete(proof["sources"], bounds)
    proof["complete"] &= complete
    output = [{key: _out(decode(value, output_kinds[key], integral_numbers=any(
                         a.name == key and a.op in ("count", "countDistinct") for a in aggregates)),
                         ("timestamp" if output_kinds[key] == "datetime" else output_kinds[key]))
              for key, value in row.items() if key not in pending_markers.values()} for row in rows]
    pending_rows = [[key for key, label in pending_markers.items() if decode(row[label], "boolean")]
                    for row in rows] if pending_markers else []
    columns = [{"key": key, "title": names[key]} for key in (groups if aggregates else detail)]
    columns.extend({"key": item.name, "title": agg_title_fn(item.op, names.get(item.field), item.name)}
                   for item in aggregates)
    return {
        "interfaceId": iface_id,
        "objectName": iface_name,
        "primaryKey": (groups[0] if groups else "value") if aggregates else "id",
        "columns": columns,
        "rows": output,
        **({"rowPendingFields": pending_rows} if any(pending_rows) else {}),
        "total": total,
        "totalExact": complete,
        "sourceComplete": complete,
        "page": page,
        "size": size,
        "nextPage": page + 1 if page * size < total else None,
        "sqlPushdown": False,
        "bitemporalAsOf": as_of.isoformat() if as_of is not None else None,
        "bitemporalDisplay": display_time(as_of, "timestamp") if as_of is not None else None,
        "executionMs": int((time.monotonic() - started) * 1000),
        "algebraSteps": [f"共享接口「{iface_name}」跨源分页与聚合（DuckDB · {' / '.join(engines)}）"],
        "federatedPlan": {"strategy": "heterogeneous_federated_interface", "executionEngine": "duckdb",
                          "engines": engines, "chunkBatches": engine.source_batches, "partialAggMerged": False},
        **proof,
    }
