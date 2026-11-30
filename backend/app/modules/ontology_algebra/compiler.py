"""OBDA / ObjectSet Relational Algebra Compiler & SQL Unfolding Engine.

Implements Ontop-style Virtual Knowledge Graph (VKG) query rewriting & duplicate-free SQL
unfolding (Calvanese et al., SWJ 2017; Xiao et al., ISWC 2020):
- Compiles composable ObjectSet ASTs (`Base`, `Interface`, `Filter`, `Traverse`, `Union/Intersect/Subtract`)
  into single pushed-down SQL queries whenever bindings share a database engine;
- Enforces Row-Level Security (`apply_row_filter`) and Column Governance (`_governance_access`) at EVERY hop;
- Supports bounded `WITH RECURSIVE` transitive closure for hierarchical self-links;
- Streams cross-engine projections into a request-local DuckDB plan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import time
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Numeric, String, and_, asc, cast, desc, func, literal, or_, select, union_all
from sqlalchemy.sql import Select

from app.common import source_read
from app.common.auth import check_func, row_filter
from app.common.context import ViewContext
from app.common.row_filter import is_deny_all
from app.core.errors import AppError, Forbidden
from app.modules.data.external_mirror import mirror_sources
from app.modules.ontology_algebra.ast import (
    BaseObjectSet,
    FilterObjectSet,
    InterfaceObjectSet,
    ObjectSetEvaluateIn,
    ObjectSetExpr,
    SetOpObjectSet,
    TraverseObjectSet,
)
from app.modules.ontology_algebra.federated import (
    RelationPlan,
    SetPlan,
    engine_profile,
    evaluate_heterogeneous_interface,
    execute_es_grouped_aggregate,
    execute_federated_object_set,
    plan_bounds,
    sources_complete,
    same_sql_engine as _same_sql_engine,
)
from app.modules.qa import resource_catalog
from app.modules.qa.explore_api import (
    NUMERIC,
    Bound,
    ExploreIn,
    _bind,
    _esc,
    _governance_access,
    _object_order,
    _out,
    keyword_fallback,
)
from app.modules.qa.goal_reads import predicates, provenance, split_filters
from app.modules.qa.object_source import primary_property
from app.modules.qa.readonly import shared_local_reads
from app.modules.static.models import ObjectType


@dataclass
class CompiledObjectSet:
    object_type: str
    object_name: str
    primary_key: str
    bound: Bound
    stmt: Select
    pushdown: bool = True
    steps: list[str] = field(default_factory=list)
    traversed_relations: list[dict[str, str]] = field(default_factory=list)
    collected_sources: list[dict[str, Any]] = field(default_factory=list)
    complete: bool = True
    federated: RelationPlan | SetPlan | None = None
    engines: list[str] = field(default_factory=list)


def _engine_signature(bound: Bound) -> str | None:
    return engine_profile(bound).signature


def _merge_engines(*lists: list[str]) -> list[str]:
    seen: list[str] = []
    for lst in lists:
        for item in lst:
            if item and item not in seen:
                seen.append(item)
    return seen


def _source_meta(bound: Bound) -> list[dict[str, Any]]:
    meta = getattr(bound.source, "source_metadata", None) or getattr(bound.source, "mirror_metadata", None)
    return [dict(meta)] if isinstance(meta, dict) else []


def _types_compatible(prop_a, prop_b) -> bool:
    if prop_a is None or prop_b is None:
        return True
    num_a = prop_a.data_type in NUMERIC
    num_b = prop_b.data_type in NUMERIC
    return num_a == num_b


async def _load_bound_object(session, user, code: str, *, as_of=None, history=None,
                             scope_fields=False) -> tuple[ObjectType, Bound, str]:
    check_func(user, "object-search", "view")
    if history is not None:
        obj, bound = await history.bind(session, user, code)
    else:
        obj, bound = await _bind(session, code, allow_dm=True, as_of=as_of)
    if bound is None:
        raise AppError(f"对象「{code}」尚未绑定可读取的数据源", code="DATA_NOT_CONFIGURED", status_code=422)
    pk = primary_property(obj)
    if pk is None:
        raise AppError(f"对象「{obj.display_name}」缺少明确主键", code="OBJECT_PRIMARY_KEY_REQUIRED", status_code=422)
    if scope_fields:
        from app.modules.governance.catalog import filter_catalog

        visible = await filter_catalog(session, user, {"objects": [
            {"id": code, "properties": [{"api": key} for key in bound.out]},
        ]})
        properties = [prop for item in visible["objects"] for prop in item["properties"]]
        if not any(prop["api"] == pk.api_name and prop.get("governanceMask", "none") == "none"
                   for prop in properties):
            raise Forbidden("当前身份无法读取对象集主键")
        bound.out = [prop["api"] for prop in properties]
    return obj, bound, pk.api_name


async def compile_expr(
    session,
    user,
    expr: ObjectSetExpr,
    *,
    as_of=None,
    history=None,
    scope_fields=False,
    include_pending_overlay=False,
) -> CompiledObjectSet:
    pending = include_pending_overlay and as_of is None and history is None
    if isinstance(expr, BaseObjectSet):
        obj, bound, pk_api = await _load_bound_object(session, user, expr.object_type, as_of=as_of,
                                                    history=history, scope_fields=scope_fields)
        await _governance_access(
            session,
            user,
            bound,
            ExploreIn(with_facets=False, as_of=as_of),
            operation="read",
            property_keys=bound.out if scope_fields else None,
        )
        if pending:
            await bound.use_pending(session, user)
        stmt = await bound.stmt(user)
        return CompiledObjectSet(
            object_type=obj.code,
            object_name=obj.display_name,
            primary_key=pk_api,
            bound=bound,
            stmt=stmt,
            pushdown=True,
            steps=[f"定位基础对象集「{obj.display_name}」（{engine_profile(bound).label}）"],
            collected_sources=_source_meta(bound),
            complete=True,
            engines=[engine_profile(bound).label],
        )

    if isinstance(expr, FilterObjectSet):
        inner = await compile_expr(session, user, expr.source, as_of=as_of, history=history, scope_fields=scope_fields,
                                   include_pending_overlay=pending)
        bound = inner.bound
        ordinary, advanced = split_filters(expr.filters)
        if expr.filters:
            bound.check(expr.filters, "筛选")
        req = ExploreIn(kw=expr.kw, filters=ordinary, with_facets=False, as_of=as_of)
        await _governance_access(
            session,
            user,
            bound,
            req,
            operation="read",
            property_keys=bound.out if scope_fields else None,
        )
        stmt = bound.where(inner.stmt, req)
        stmt = await keyword_fallback(session, user, stmt, bound, inner.primary_key, req.kw)
        if advanced:
            stmt = stmt.where(*await predicates(session, user, bound, advanced))
        if expr.object_ids:
            stmt = stmt.where(bound.id_col.in_([bound.id_value(v) for v in expr.object_ids]))
        desc_parts = []
        if expr.object_ids:
            desc_parts.append(f"指定主键 {len(expr.object_ids)} 项")
        if expr.filters:
            prop_names = [bound.props[k].display_name if k in bound.props else k for k in expr.filters]
            desc_parts.append("筛选「" + "、".join(prop_names[:4]) + "」")
        if expr.kw.strip():
            desc_parts.append(f"关键词「{expr.kw.strip()}」")
        step_text = "收敛对象集（" + " · ".join(desc_parts) + "）" if desc_parts else "保持原对象集筛选"
        return CompiledObjectSet(
            object_type=inner.object_type,
            object_name=inner.object_name,
            primary_key=inner.primary_key,
            bound=bound,
            stmt=stmt,
            pushdown=inner.pushdown,
            steps=[*inner.steps, step_text],
            traversed_relations=list(inner.traversed_relations),
            collected_sources=list(inner.collected_sources),
            complete=inner.complete,
            federated=inner.federated,
            engines=list(inner.engines),
        )

    if isinstance(expr, TraverseObjectSet):
        src = await compile_expr(session, user, expr.source, as_of=as_of, history=history, scope_fields=scope_fields,
                                 include_pending_overlay=pending)
        rel_def = (await history.relation(session, user, expr.relation_id) if history is not None else
                   await resource_catalog.definition(session, user, "relations", expr.relation_id))
        same_endpoint = rel_def["from"] == rel_def["to"]
        if same_endpoint and src.object_type == rel_def["from"]:
            forward = expr.direction != "reverse"
        elif src.object_type == rel_def["from"]:
            forward = True
        elif src.object_type == rel_def["to"]:
            forward = False
        else:
            raise AppError(
                f"关系「{rel_def.get('name') or expr.relation_id}」不能从对象「{src.object_name}」出发遍历",
                code="VALIDATION_FAILED",
                status_code=422,
            )

        target_code = rel_def["to"] if forward else rel_def["from"]
        left = rel_def["fromProp"] if forward else rel_def["toProp"]
        right = rel_def["toProp"] if forward else rel_def["fromProp"]

        dst_obj, dst_bound, dst_pk = await _load_bound_object(session, user, target_code, as_of=as_of,
                                                            history=history, scope_fields=scope_fields)
        src.bound.check([left], "查询字段")
        dst_bound.check([right], "查询字段")
        await _governance_access(
            session, user, src.bound, ExploreIn(with_facets=False, as_of=as_of), operation="read",
            property_keys=src.bound.out if scope_fields else None,
        )
        await _governance_access(
            session,
            user,
            dst_bound,
            ExploreIn(with_facets=False, as_of=as_of),
            operation="read",
            property_keys=dst_bound.out if scope_fields else None,
        )
        if pending:
            await dst_bound.use_pending(session, user)
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity

        await enforce(session, user, [identity("property", src.bound.code, left),
                                     identity("property", dst_bound.code, right)], "read", unmasked=True)

        if not _types_compatible(src.bound.props.get(left), dst_bound.props.get(right)):
            raise AppError(
                "关系两端关联键数据类型不一致，无法可靠下推",
                code="FEDERATED_RELATION_TYPE_MISMATCH",
                status_code=422,
            )

        rel_name = rel_def.get("name") or expr.relation_id
        dir_text = "正向" if forward else "反向"

        dst_prof = engine_profile(dst_bound)
        merged_engines = _merge_engines(src.engines, [dst_prof.label])

        # Case A: Recursive Transitive Closure (WITH RECURSIVE on PG/Kingbase, Iterative BFS on DM8/ES)
        if expr.recursive or expr.max_hops > 1:
            if not same_endpoint or rel_def.get("via"):
                raise AppError(
                    "多级递归闭包仅适用于同一对象类型上的自关联层级关系",
                    code="VALIDATION_FAILED",
                    status_code=422,
                )
            if _same_sql_engine(src.bound, dst_bound) and dst_prof.supports_recursive_cte and src.federated is None:
                seed_sub = src.stmt.order_by(None).subquery()
                cte_name = f"os_rec_{len(src.steps)}"
                cte = (
                    select(
                        seed_sub.c["__id"].label("node_id"),
                        seed_sub.c[left].label("join_key"),
                        literal(0).label("hop"),
                    )
                    .cte(name=cte_name, recursive=True)
                )
                step_tbl = (await dst_bound.stmt(user)).order_by(None).subquery()
                rec_term = (
                    select(
                        step_tbl.c["__id"].label("node_id"),
                        step_tbl.c[left].label("join_key"),
                        (cte.c.hop + 1).label("hop"),
                    )
                    .select_from(step_tbl.join(cte, step_tbl.c[right] == cte.c.join_key))
                    .where(cte.c.hop < expr.max_hops)
                )
                cte = cte.union_all(rec_term)
                min_hop = 0 if expr.include_self else 1
                id_subq = select(cte.c.node_id).where(cte.c.hop >= min_hop).distinct()
                dst_stmt = (await dst_bound.stmt(user)).where(dst_bound.id_col.in_(id_subq))
                return CompiledObjectSet(
                    object_type=dst_obj.code,
                    object_name=dst_obj.display_name,
                    primary_key=dst_pk,
                    bound=dst_bound,
                    stmt=dst_stmt,
                    pushdown=src.pushdown,
                    steps=[
                        *src.steps,
                        f"沿层级关系「{rel_name}」{dir_text}递归穿透（1..{expr.max_hops} 跳 · WITH RECURSIVE 原生下推）",
                    ],
                    traversed_relations=[*src.traversed_relations, {"id": expr.relation_id, "name": rel_name}],
                    collected_sources=[*src.collected_sources, *_source_meta(dst_bound)],
                    complete=src.complete,
                    engines=merged_engines,
                )
            dst_stmt = await dst_bound.stmt(user)
            return CompiledObjectSet(
                object_type=dst_obj.code,
                object_name=dst_obj.display_name,
                primary_key=dst_pk,
                bound=dst_bound,
                stmt=dst_stmt,
                pushdown=False,
                steps=[*src.steps, f"沿层级关系「{rel_name}」{dir_text}递归穿透（1..{expr.max_hops} 跳 · DuckDB）"],
                traversed_relations=[*src.traversed_relations, {"id": expr.relation_id, "name": rel_name}],
                collected_sources=[*src.collected_sources, *_source_meta(dst_bound)],
                complete=src.complete,
                federated=RelationPlan(src, left, right, recursive=(dst_stmt, expr.max_hops, expr.include_self)),
                engines=merged_engines,
            )

        # Case B: M:N LinkType with intermediate `via` object
        via_code = rel_def.get("via")
        bridge = None
        if via_code:
            via_in = rel_def["viaFromProp"] if forward else rel_def["viaToProp"]
            via_out = rel_def["viaToProp"] if forward else rel_def["viaFromProp"]
            _, via_bound, _ = await _load_bound_object(session, user, via_code, as_of=as_of,
                                                       history=history, scope_fields=scope_fields)
            via_bound.check([via_in, via_out], "查询字段")
            await _governance_access(
                session,
                user,
                via_bound,
                ExploreIn(with_facets=False, as_of=as_of),
                operation="read",
                property_keys=via_bound.out if scope_fields else None,
            )
            if pending:
                await via_bound.use_pending(session, user)
            await enforce(session, user, [identity("property", via_bound.code, key) for key in (via_in, via_out)],
                          "read", unmasked=True)
            merged_engines = _merge_engines(src.engines, [engine_profile(via_bound).label, dst_prof.label])
            via_base = await via_bound.stmt(user)
            bridge = (via_bound, via_base, via_in, via_out)
            if _same_sql_engine(src.bound, via_bound, dst_bound) and src.federated is None:
                src_sub = src.stmt.order_by(None).subquery()
                via_stmt = via_base.where(
                    via_bound.cols[via_in].in_(select(src_sub.c[left]).where(src_sub.c[left].is_not(None)))
                )
                via_sub = via_stmt.order_by(None).subquery()
                dst_stmt = (await dst_bound.stmt(user)).where(
                    dst_bound.cols[right].in_(select(via_sub.c[via_out]).where(via_sub.c[via_out].is_not(None)))
                )
                return CompiledObjectSet(
                    object_type=dst_obj.code,
                    object_name=dst_obj.display_name,
                    primary_key=dst_pk,
                    bound=dst_bound,
                    stmt=dst_stmt,
                    pushdown=src.pushdown,
                    steps=[
                        *src.steps,
                        f"沿多对多关系「{rel_name}」{dir_text}遍历至「{dst_obj.display_name}」（{dst_prof.label} 原生下推）",
                    ],
                    traversed_relations=[*src.traversed_relations, {"id": expr.relation_id, "name": rel_name}],
                    collected_sources=[
                        *src.collected_sources,
                        *_source_meta(via_bound),
                        *_source_meta(dst_bound),
                    ],
                    complete=src.complete,
                    engines=merged_engines,
                )

        # Case C: Direct 1-Hop OBDA Duplicate-Free Semi-Join SQL Pushdown (PG / Kingbase / same-DM8)
        if not via_code and _same_sql_engine(src.bound, dst_bound) and src.federated is None:
            src_sub = src.stmt.order_by(None).subquery()
            key_select = select(src_sub.c[left]).where(src_sub.c[left].is_not(None))
            dst_stmt = (await dst_bound.stmt(user)).where(dst_bound.cols[right].in_(key_select))
            return CompiledObjectSet(
                object_type=dst_obj.code,
                object_name=dst_obj.display_name,
                primary_key=dst_pk,
                bound=dst_bound,
                stmt=dst_stmt,
                pushdown=src.pushdown,
                steps=[
                    *src.steps,
                    f"沿关系「{rel_name}」{dir_text}遍历至「{dst_obj.display_name}」（{dst_prof.label} 原生下推）",
                ],
                traversed_relations=[*src.traversed_relations, {"id": expr.relation_id, "name": rel_name}],
                collected_sources=[*src.collected_sources, *_source_meta(dst_bound)],
                complete=src.complete,
                engines=merged_engines,
            )

        return CompiledObjectSet(
            object_type=dst_obj.code,
            object_name=dst_obj.display_name,
            primary_key=dst_pk,
            bound=dst_bound,
            stmt=await dst_bound.stmt(user),
            pushdown=False,
            steps=[*src.steps, f"沿关系「{rel_name}」{dir_text}遍历至「{dst_obj.display_name}」（DuckDB 联邦半连接）"],
            traversed_relations=[*src.traversed_relations, {"id": expr.relation_id, "name": rel_name}],
            collected_sources=[*src.collected_sources, *(_source_meta(bridge[0]) if bridge else []), *_source_meta(dst_bound)],
            complete=src.complete,
            federated=RelationPlan(src, left, right, bridge=bridge),
            engines=merged_engines,
        )

    if isinstance(expr, SetOpObjectSet):
        left_comp = await compile_expr(session, user, expr.left, as_of=as_of, history=history, scope_fields=scope_fields,
                                       include_pending_overlay=pending)
        right_comp = await compile_expr(session, user, expr.right, as_of=as_of, history=history, scope_fields=scope_fields,
                                        include_pending_overlay=pending)
        if history is not None and expr.kind == "subtract" and history.recorded_objects:
            raise AppError("差集需要完整的历史对象范围", code="HISTORY_UNAVAILABLE", status_code=409)
        if left_comp.object_type != right_comp.object_type:
            raise AppError(
                f"集合运算要求两侧对象类型一致（当前为「{left_comp.object_name}」与「{right_comp.object_name}」）",
                code="VALIDATION_FAILED",
                status_code=422,
            )
        bound = left_comp.bound
        prof = engine_profile(bound)
        merged_engines = _merge_engines(left_comp.engines, right_comp.engines)
        op_label = {"union": "并集", "intersect": "交集", "subtract": "差集"}[expr.kind]
        if _same_sql_engine(left_comp.bound, right_comp.bound) and left_comp.federated is None and right_comp.federated is None:
            l_ids = select(left_comp.stmt.order_by(None).subquery().c["__id"])
            r_ids = select(right_comp.stmt.order_by(None).subquery().c["__id"])
            fresh_stmt = await bound.stmt(user)
            if expr.kind == "union":
                pred = or_(bound.id_col.in_(l_ids), bound.id_col.in_(r_ids))
            elif expr.kind == "intersect":
                pred = and_(bound.id_col.in_(l_ids), bound.id_col.in_(r_ids))
            else:
                pred = and_(bound.id_col.in_(l_ids), bound.id_col.not_in(r_ids))
            return CompiledObjectSet(
                object_type=left_comp.object_type,
                object_name=left_comp.object_name,
                primary_key=left_comp.primary_key,
                bound=bound,
                stmt=fresh_stmt.where(pred),
                pushdown=left_comp.pushdown and right_comp.pushdown,
                steps=[*left_comp.steps, *right_comp.steps, f"执行集合{op_label}（{prof.label} 原生下推）"],
                traversed_relations=[*left_comp.traversed_relations, *right_comp.traversed_relations],
                collected_sources=[*left_comp.collected_sources, *right_comp.collected_sources],
                complete=left_comp.complete and right_comp.complete,
                engines=merged_engines,
            )
        return CompiledObjectSet(
            object_type=left_comp.object_type,
            object_name=left_comp.object_name,
            primary_key=left_comp.primary_key,
            bound=bound,
            stmt=await bound.stmt(user),
            pushdown=False,
            steps=[*left_comp.steps, *right_comp.steps, f"执行跨源集合{op_label}（DuckDB）"],
            traversed_relations=[*left_comp.traversed_relations, *right_comp.traversed_relations],
            collected_sources=[*left_comp.collected_sources, *right_comp.collected_sources],
            complete=left_comp.complete and right_comp.complete,
            federated=SetPlan(left_comp, right_comp, expr.kind),
            engines=merged_engines,
        )

    raise AppError("不支持的对象集代数节点类型", code="VALIDATION_FAILED", status_code=422)


def _agg_column_title(op: str, field_title: str | None, raw_name: str) -> str:
    if any("\u4e00" <= ch <= "\u9fff" for ch in (raw_name or "")):
        return raw_name
    op_cn = {
        "count": "计数",
        "countDistinct": "去重数",
        "sum": "合计",
        "avg": "均值",
        "min": "最小值",
        "max": "最大值",
    }.get(op, op)
    if op == "count" and not field_title:
        return "记录数"
    if field_title:
        return f"{field_title}（{op_cn}）"
    return "记录数" if op == "count" else op_cn


def _iface_sql_type(type_name: str):
    t = (type_name or "").lower()
    if t in ("number", "decimal", "float", "double", "int", "integer"):
        return Numeric
    if t in ("boolean", "bool"):
        return Boolean
    if t == "date":
        return Date
    if t in ("datetime", "timestamp"):
        return DateTime(timezone=True)
    return String


async def _evaluate_interface_expr(
    session,
    user,
    body: ObjectSetEvaluateIn,
    iface_id: str,
    *,
    kw: str = "",
    extra_filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """OBDA Polymorphic Interface Unfolding (`UNION ALL` SQL pushdown for rows, filters, aggregates & asOf)."""
    started = time.monotonic()
    from app.modules.governance.policy import enforce
    from app.modules.interfaces.service import interface_detail
    from app.modules.qa.goal_reads import interface as legacy_interface_read
    from app.modules.static.lineage import identity

    contract = await interface_detail(session, iface_id)
    iface_name = contract.get("name") or iface_id
    fields_meta = {p["id"]: p for p in contract.get("resolvedProperties", [])}

    member_Selects: list[Select] = []
    member_bounds: list[Bound] = []
    member_entries: list[tuple[str, str, dict[str, str], Bound]] = []
    member_sources: list[dict[str, Any]] = []
    unbound_members: list[str] = []
    selected_props = list(
        dict.fromkeys(
            [
                *(body.fields or list(fields_meta.keys())),
                *(g for g in body.group_by if g not in ("objectType", "objectName")),
                *(a.field for a in body.aggregates if a.field and a.field not in ("objectType", "objectName", "id")),
            ]
        )
    )
    markers = {}
    if body.include_pending_overlay and body.as_of is None and not body.aggregates:
        for index, key in enumerate(key for key in selected_props if key in fields_meta):
            name = f"__interface_pending_{index}"
            while name in fields_meta:
                name += "_"
            markers[key] = name

    for impl in sorted(contract.get("implementations", []), key=lambda x: x["objectType"]):
        code, mapping = impl["objectType"], impl["mapping"]
        impl_name = impl.get("name") or code
        if is_deny_all(await row_filter(user, code)):
            continue
        _, bound = await _bind(session, code, allow_dm=True, as_of=body.as_of)
        if bound is None:
            unbound_members.append(code)
            continue
        mapped_apis = [mapping[k] for k in fields_meta if k in mapping and mapping[k] in bound.out]
        await _governance_access(
            session,
            user,
            bound,
            ExploreIn(with_facets=False, as_of=body.as_of),
            operation="aggregate" if body.aggregates else "read",
            property_keys=mapped_apis,
        )
        if body.aggregates:
            resources = [
                identity("object", code),
                *[
                    identity("property", code, mapping[a.field])
                    for a in body.aggregates
                    if a.field and a.field in mapping
                ],
            ]
            await enforce(session, user, resources, "aggregate", unmasked=True)
        if body.include_pending_overlay and body.as_of is None:
            await bound.use_pending(session, user)
        stmt = await bound.stmt(user)
        proj = [
            literal(code).label("__object_type"),
            literal(impl_name).label("__object_name"),
            cast(bound.id_col, String).label("__id"),
        ]
        for shared_key, p_meta in fields_meta.items():
            api = mapping.get(shared_key)
            target_t = _iface_sql_type(str(p_meta.get("type") or "string"))
            if api and api in bound.cols:
                proj.append(cast(bound.cols[api], target_t).label(shared_key))
            else:
                proj.append(cast(literal(None), target_t).label(shared_key))
        for key, label in markers.items():
            marker = bound.pending_cols.get(mapping.get(key))
            proj.append((marker if marker is not None else literal(0)).label(label))
        member_Selects.append(stmt.with_only_columns(*proj, maintain_column_froms=True).order_by(None))
        member_bounds.append(bound)
        member_entries.append((code, impl_name, mapping, bound))
        member_sources.extend(_source_meta(bound))

    if member_Selects and not unbound_members and _same_sql_engine(*member_bounds):
        unioned = union_all(*member_Selects).subquery("iface_union")
        col_lookup: dict[str, Any] = {
            "objectType": unioned.c["__object_type"],
            "objectName": unioned.c["__object_name"],
            "id": unioned.c["__id"],
            **{k: unioned.c[k] for k in fields_meta},
        }
        col_titles: dict[str, str] = {
            "objectType": "实现对象编码",
            "objectName": "实现业务对象",
            "id": "对象主键",
            **{k: fields_meta[k]["name"] for k in fields_meta},
        }

        base_q = select(unioned)
        steps_list = [f"多态展开共享接口「{iface_name}」（合并 {len(member_Selects)} 个实现对象 · UNION ALL 原生下推）"]
        bitemporal_display: str | None = None
        if body.as_of is not None:
            from app.core.schema import display_time

            bitemporal_display = display_time(body.as_of, "timestamp")
            steps_list.insert(0, f"双时态时间旅行锚点：{bitemporal_display}")

        if kw.strip():
            pat = f"%{_esc(kw.strip())}%"
            str_cols = [
                unioned.c["__id"],
                unioned.c["__object_name"],
                *(cast(unioned.c[k], String) for k in fields_meta),
            ]
            base_q = base_q.where(or_(*(c.ilike(pat, escape="\\") for c in str_cols)))
            steps_list.append(f"多态对象集关键词收敛「{kw.strip()}」")

        for fk, fv in (extra_filters or {}).items():
            if fk in col_lookup and fv is not None:
                if isinstance(fv, list):
                    base_q = base_q.where(col_lookup[fk].in_(fv))
                else:
                    base_q = base_q.where(col_lookup[fk] == fv)

        filtered_sub = base_q.subquery("iface_filtered")
        f_cols: dict[str, Any] = {
            "objectType": filtered_sub.c["__object_type"],
            "objectName": filtered_sub.c["__object_name"],
            "id": filtered_sub.c["__id"],
            **{k: filtered_sub.c[k] for k in fields_meta},
        }

        if body.aggregates:
            grp_keys = ["objectName" if g == "objectType" else g for g in body.group_by]
            for gk in grp_keys:
                if gk not in f_cols:
                    raise AppError(f"共享接口分组字段「{gk}」不存在", code="VALIDATION_FAILED", status_code=422)
            exprs = [f_cols[gk].label(gk) for gk in grp_keys]
            agg_labels = []
            for agg in body.aggregates:
                if agg.op != "count" and (not agg.field or agg.field not in f_cols):
                    raise AppError("接口数值聚合须指定有效的共享属性", code="VALIDATION_FAILED", status_code=422)
                c_ref = f_cols[agg.field] if agg.field and agg.field in f_cols else None
                if agg.op == "countDistinct":
                    a_sql = func.count((c_ref if c_ref is not None else f_cols["id"]).distinct())
                elif agg.op == "count" and c_ref is None:
                    a_sql = func.count()
                else:
                    a_sql = getattr(func, agg.op)(c_ref)
                exprs.append(a_sql.label(agg.name))
                agg_labels.append(f"{agg.op}({col_titles.get(agg.field or '', '记录数')})")

            agg_stmt = select(*exprs).select_from(filtered_sub)
            if grp_keys:
                agg_stmt = agg_stmt.group_by(*(f_cols[gk] for gk in grp_keys)).order_by(*(f_cols[gk] for gk in grp_keys))
                steps_list.append(
                    f"按「{'、'.join(col_titles.get(gk, gk) for gk in grp_keys)}」多态分组下推聚合（{'、'.join(agg_labels)}）"
                )
            else:
                steps_list.append(f"跨实现对象全集下推聚合（{'、'.join(agg_labels)}）")

            with source_read.capture(session):
                async with shared_local_reads(session), member_bounds[0].read(session) as reader:
                    total = int((await reader.execute(select(func.count()).select_from(agg_stmt.order_by(None).subquery()))).scalar_one())
                    raw_rows = (
                        await reader.execute(agg_stmt.offset((body.page - 1) * body.size).limit(body.size))
                    ).mappings().all()
                    proof = provenance(session, complete=(body.page * body.size >= total and body.page == 1))

            out_rows = [
                {k: str(v) if isinstance(v, Decimal) else _out(v) for k, v in r.items()}
                for r in raw_rows
            ]
            out_cols = [
                *[{"key": gk, "title": col_titles.get(gk, gk)} for gk in grp_keys],
                *[
                    {
                        "key": a.name,
                        "title": _agg_column_title(
                            a.op,
                            col_titles.get(a.field) if a.field else None,
                            a.name,
                        ),
                    }
                    for a in body.aggregates
                ],
            ]
            return {
                "interfaceId": iface_id,
                "objectName": iface_name,
                "primaryKey": grp_keys[0] if grp_keys else "value",
                "columns": out_cols,
                "rows": out_rows,
                "total": total,
                "totalExact": True,
                "page": body.page,
                "size": body.size,
                "nextPage": body.page + 1 if body.page * body.size < total else None,
                "sqlPushdown": True,
                "bitemporalAsOf": body.as_of.isoformat() if body.as_of is not None else None,
                "bitemporalDisplay": bitemporal_display,
                "executionMs": int((time.monotonic() - started) * 1000),
                "algebraSteps": steps_list,
                **proof,
                "sources": proof["sources"] or member_sources,
            }

        count_q = select(func.count()).select_from(filtered_sub)
        data_q = (
            select(filtered_sub)
            .order_by(filtered_sub.c["__object_type"], filtered_sub.c["__id"])
            .offset((body.page - 1) * body.size)
            .limit(body.size)
        )
        with source_read.capture(session):
            async with shared_local_reads(session), member_bounds[0].read(session) as reader:
                total = int((await reader.execute(count_q)).scalar_one())
                raw_rows = (await reader.execute(data_q)).mappings().all()
                proof = provenance(session, complete=(body.page * body.size >= total and body.page == 1))
        out_rows = [
            {
                "objectName": r["__object_name"],
                "id": r["__id"],
                **{
                    k: str(r[k]) if isinstance(r[k], Decimal) else _out(r[k])
                    for k in selected_props
                    if k in r
                },
            }
            for r in raw_rows
        ]
        pending_rows = [[key for key, label in markers.items() if row[label]] for row in raw_rows] if markers else []
        return {
            "interfaceId": iface_id,
            "objectName": iface_name,
            "primaryKey": "id",
            "columns": [
                {"key": "objectName", "title": "实现业务对象"},
                {"key": "id", "title": "对象主键"},
                *[{"key": k, "title": fields_meta[k]["name"]} for k in selected_props if k in fields_meta],
            ],
            "rows": out_rows,
            **({"rowPendingFields": pending_rows} if any(pending_rows) else {}),
            "total": total,
            "totalExact": True,
            "page": body.page,
            "size": body.size,
            "nextPage": body.page + 1 if body.page * body.size < total else None,
            "sqlPushdown": True,
            "bitemporalAsOf": body.as_of.isoformat() if body.as_of is not None else None,
            "bitemporalDisplay": bitemporal_display,
            "executionMs": int((time.monotonic() - started) * 1000),
            "algebraSteps": steps_list,
            **proof,
            "sources": proof["sources"] or member_sources,
        }

    if member_entries:
        result = await evaluate_heterogeneous_interface(
            session,
            user,
            iface_id=iface_id,
            iface_name=iface_name,
            fields_meta=fields_meta,
            members=member_entries,
            selected_props=selected_props,
            group_by=body.group_by,
            aggregates=body.aggregates,
            sort=body.sort,
            page=body.page,
            size=body.size,
            kw=kw,
            extra_filters=extra_filters,
            as_of=body.as_of,
            started=started,
            agg_title_fn=_agg_column_title,
            pending_markers=markers,
        )
        if unbound_members:
            result.update(sourceComplete=False, totalExact=False, complete=False,
                          unavailableSources=[{"objectType": code, "code": "INTERFACE_BINDING_UNAVAILABLE"}
                                              for code in unbound_members])
        return result

    # Fallback to existing interface reader when no members are directly bound
    legacy = await legacy_interface_read(
        session,
        user,
        iface_id,
        {
            "page": body.page,
            "size": body.size,
            "groupBy": body.group_by,
            "aggregates": [
                {"id": a.name, "op": "count" if a.op == "countDistinct" else a.op, "propertyId": a.field}
                for a in body.aggregates
            ],
        },
    )
    return {
        **legacy,
        "objectName": iface_name,
        "rows": legacy.get("items", legacy.get("rows", [])),
        "sqlPushdown": False,
        "executionMs": int((time.monotonic() - started) * 1000),
        "algebraSteps": [f"展开共享接口「{iface_name}」跨异构引擎多态聚合查询"],
    }


async def evaluate_object_set(session, user, payload: dict[str, Any] | ObjectSetEvaluateIn, *,
                              projection_fields=None, selection_filters=(), history=None) -> dict[str, Any]:
    """Compile and execute an ObjectSet algebraic expression with OBDA SQL pushdown."""
    started = time.monotonic()
    body = payload if isinstance(payload, ObjectSetEvaluateIn) else ObjectSetEvaluateIn.model_validate(payload)
    if history is not None and (isinstance(body.expression, InterfaceObjectSet) or (
        isinstance(body.expression, FilterObjectSet) and isinstance(body.expression.source, InterfaceObjectSet)
    )):
        raise AppError("该接口暂无可回放的历史实现", code="HISTORY_UNAVAILABLE", status_code=409)

    if isinstance(body.expression, InterfaceObjectSet):
        return await _evaluate_interface_expr(session, user, body, body.expression.interface_id)
    if isinstance(body.expression, FilterObjectSet) and isinstance(body.expression.source, InterfaceObjectSet):
        return await _evaluate_interface_expr(
            session,
            user,
            body,
            body.expression.source.interface_id,
            kw=body.expression.kw,
            extra_filters=body.expression.filters,
        )

    expression = body.expression
    for selection in selection_filters:
        expression = FilterObjectSet(source=expression, **selection)
    compiled = await compile_expr(session, user, expression, as_of=body.as_of, history=history, scope_fields=True,
                                  include_pending_overlay=body.include_pending_overlay)
    bound = compiled.bound
    primary = compiled.primary_key
    projection = projection_fields if projection_fields is not None else body.fields
    default_fields = [bound.title] if bound.title in bound.out else []
    effective_fields = [primary] if body.aggregates else list(dict.fromkeys([primary, *(projection or default_fields)]))
    fields = [f for f in effective_fields if f]
    selected = list(dict.fromkeys([*fields, *body.group_by, *(a.field for a in body.aggregates if a.field)]))
    bound.check(selected, "查询字段")
    detail_sort = body.sort if not body.aggregates else None
    if detail_sort:
        bound.check([detail_sort.removeprefix("-")], "排序")

    await _governance_access(
        session,
        user,
        bound,
        ExploreIn(sort=detail_sort, with_facets=False, as_of=body.as_of),
        operation="aggregate" if body.aggregates else "read",
        property_keys=selected,
    )
    from app.modules.governance.policy import enforce, mask_properties
    from app.modules.static.lineage import identity

    if body.aggregates:
        await enforce(session, user, [identity("property", bound.code, key) for key in selected],
                      "aggregate", unmasked=True)

    statement = compiled.stmt
    algebra_steps = list(compiled.steps)
    bitemporal_display: str | None = None
    if body.as_of is not None:
        from app.core.schema import display_time

        bitemporal_display = display_time(body.as_of, "timestamp")
        algebra_steps.insert(0, f"双时态时间旅行锚点：{bitemporal_display}")

    if body.aggregates:
        if len({a.name for a in body.aggregates}) != len(body.aggregates) or set(body.group_by) & {
            a.name for a in body.aggregates
        }:
            raise AppError("聚合结果列名不能重复", code="VALIDATION_FAILED", status_code=422)
        expressions = [bound.cols[f].label(f) for f in body.group_by]
        agg_expr_map: dict[str, Any] = {}
        agg_labels = []
        for agg in body.aggregates:
            if agg.op != "count" and not agg.field:
                raise AppError("除计数外的聚合项必须指定属性字段", code="VALIDATION_FAILED", status_code=422)
            col = bound.cols[agg.field] if agg.field else None
            if agg.op == "countDistinct":
                expr_sql = func.count(col.distinct())
            elif agg.op == "count" and col is None:
                expr_sql = func.count()
            else:
                expr_sql = getattr(func, agg.op)(col)
            labeled = expr_sql.label(agg.name)
            expressions.append(labeled)
            agg_expr_map[agg.name] = expr_sql
            field_cn = bound.props[agg.field].display_name if agg.field and agg.field in bound.props else "记录数"
            agg_labels.append(f"{agg.op}({field_cn})")
        statement = statement.with_only_columns(*expressions, maintain_column_froms=True).order_by(None)
        if body.group_by:
            statement = statement.group_by(*(bound.cols[f] for f in body.group_by))
            if body.sort:
                sort_key = body.sort.removeprefix("-")
                sort_dir = desc if body.sort.startswith("-") else asc
                if sort_key in agg_expr_map:
                    statement = statement.order_by(sort_dir(agg_expr_map[sort_key]))
                elif sort_key in body.group_by:
                    statement = statement.order_by(sort_dir(bound.cols[sort_key]))
                else:
                    statement = statement.order_by(*(bound.cols[f] for f in body.group_by))
            else:
                statement = statement.order_by(*(bound.cols[f] for f in body.group_by))
            grp_cn = "、".join(bound.props[g].display_name if g in bound.props else g for g in body.group_by)
            algebra_steps.append(f"按「{grp_cn}」分组下推聚合（{'、'.join(agg_labels)}）")
        else:
            algebra_steps.append(f"全集下推聚合（{'、'.join(agg_labels)}）")
    else:
        statement = _object_order(
            statement.with_only_columns(*[bound.cols[f].label(f) for f in fields],
                                        *bound.pending_projections(fields), maintain_column_froms=True),
            bound,
            detail_sort,
        )
        algebra_steps.append(f"投影输出「{compiled.object_name}」属性（{len(fields)} 列）")

    target_prof = engine_profile(bound)
    pending_rows = []
    federation_stats = {"chunkBatches": 1}
    with source_read.capture(session):
        # A pushed-down traversal reads every compiled input inside one SQL statement.
        # Keep the origin objects in the receipt even when the result projects only the destination.
        source_read.record(session, compiled.collected_sources)
        if compiled.federated is not None:
            values, total, federation_stats = await execute_federated_object_set(
                session, user, compiled, body, fields, pending_rows=pending_rows,
            )
            more = body.page * body.size < total
            proof = provenance(session, complete=compiled.complete and not more and body.page == 1)
            source_complete = sources_complete(proof["sources"] or compiled.collected_sources, plan_bounds(compiled))
            proof["complete"] = proof["complete"] and source_complete
        elif target_prof.kind == "elasticsearch" and body.aggregates:
            values, total = await execute_es_grouped_aggregate(
                session,
                bound,
                statement,
                body.group_by,
                body.aggregates,
                sort=body.sort,
                page=body.page,
                size=body.size,
            )
            more = body.page * body.size < total
            proof = provenance(session, complete=compiled.complete and not more and body.page == 1)
            source_complete = True
        else:
            async with shared_local_reads(session), bound.read(session) as reader:
                if target_prof.supports_agg_subquery_count:
                    total = int(
                        (
                            await reader.execute(
                                select(func.count()).select_from(statement.order_by(None).subquery())
                            )
                        ).scalar_one()
                    )
                else:
                    cnt_q = compiled.stmt.with_only_columns(
                        func.count().label("__cnt"), maintain_column_froms=True
                    ).order_by(None)
                    total = int((await reader.execute(cnt_q)).scalar_one() or 0)
                rows = (
                    (await reader.execute(statement.offset((body.page - 1) * body.size).limit(body.size)))
                    .mappings()
                    .all()
                )
                more = body.page * body.size < total
                proof = provenance(session, complete=compiled.complete and not more and body.page == 1)
                from app.modules.qa.task_checks import _complete

                try:
                    all_sources = proof["sources"] or compiled.collected_sources or _source_meta(bound)
                    if getattr(bound.source, "storage_kind", None) == "mirror" and not list(mirror_sources(all_sources)):
                        raise AppError("镜像来源缺少完整发布依据", code="QA_TASK_SOURCE_INCOMPLETE", status_code=409)
                    if all_sources:
                        _complete(all_sources)
                    source_complete = True
                except AppError:
                    source_complete = False
                proof["complete"] = proof["complete"] and source_complete

            if not body.aggregates and bound.pending_cols:
                pending_rows = [bound.pending_fields(row) for row in rows]
            values = [
                {
                    key: str(val)
                    if isinstance(val, Decimal)
                    else _out(val, bound.props[key].data_type if key in bound.props else None)
                    for key, val in row.items() if body.aggregates or key in fields
                }
                for row in rows
            ]
            if not body.aggregates:
                values = [await mask_properties(session, user, bound.code, row) for row in values]
    col_keys = (
        list(values[0])
        if values
        else [*body.group_by, *(a.name for a in body.aggregates)]
        if body.aggregates
        else fields
    )
    from app.modules.qa.service import humanize_prop_label

    agg_title_map = {
        a.name: _agg_column_title(
            a.op,
            humanize_prop_label(a.field, bound.props[a.field].display_name)
            if a.field and a.field in bound.props
            else None,
            a.name,
        )
        for a in body.aggregates
    }
    elapsed_ms = int((time.monotonic() - started) * 1000)
    merged_sources = proof["sources"] or compiled.collected_sources
    return {
        "objectType": compiled.object_type,
        "objectName": compiled.object_name,
        "primaryKey": primary,
        "fieldTypes": {k: prop.data_type for k, prop in bound.props.items() if k in selected},
        "columns": [
            {
                "key": k,
                "title": humanize_prop_label(k, bound.props[k].display_name)
                if k in bound.props
                else agg_title_map.get(k, k),
            }
            for k in col_keys
        ],
        "rows": values,
        **({"rowPendingFields": pending_rows} if any(pending_rows) else {}),
        "total": total,
        "totalExact": source_complete,
        "sourceComplete": source_complete,
        "page": body.page,
        "size": body.size,
        "nextPage": body.page + 1 if more else None,
        "sqlPushdown": compiled.pushdown and compiled.federated is None,
        "federatedPlan": {
            "strategy": (
                "duckdb_stream"
                if compiled.federated is not None
                else "single_engine_pushdown"
                if compiled.pushdown
                else "heterogeneous_federated_semijoin"
            ),
            "engines": compiled.engines or [target_prof.label],
            **federation_stats,
            "partialAggMerged": False,
            "executionEngine": "duckdb" if compiled.federated is not None else "source",
        },
        "bitemporalAsOf": body.as_of.isoformat() if body.as_of is not None else None,
        "bitemporalDisplay": bitemporal_display,
        "executionMs": elapsed_ms,
        "algebraSteps": algebra_steps,
        "traversedRelations": compiled.traversed_relations,
        "queryExecution": {
            "complete": proof["complete"],
            "consistency": proof["consistency"],
            "relations": compiled.traversed_relations,
            "steps": [
                {
                    "id": f"alg_{idx + 1}",
                    "object": compiled.object_type,
                    "name": step_desc,
                    "rows": total if idx == len(algebra_steps) - 1 else None,
                    "elapsedMs": elapsed_ms if idx == len(algebra_steps) - 1 else 0,
                }
                for idx, step_desc in enumerate(algebra_steps)
            ],
        },
        **proof,
        "sources": merged_sources,
    }
