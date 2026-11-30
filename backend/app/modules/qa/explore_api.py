"""通用对象搜索 / 详情（「使用」区通用化，设计见 backend/docs/backend/generic-object-explorer.md）：
按对象类型 + 筛选 + 关键词 + 排序 + 分页取行，行按属性 api 名给值。
挂在 qa router 上（router.py 末尾 include）。

- 元数据只读静态的 object_type / property（不写）。属性标志（searchable / filterable / sortable）读静态
  property 列（static_0004），见 `flags`；真实接口失败不回退演示数据。
- 分面归静态 `GET /object-types/{id}/facets`。静态上线前，搜索结果里顺带给一份同形状的
  `facets`（过渡，[推断]），前端优先读静态的；静态上线后删掉这里的 `_facets`。
- 物理绑定：seeds/extra/qa/objects/{本体}/bindings.json（按本体分目录；对象类型 → 表 + 属性 → 列）。
  演示数据在 biz 表，不是
  object_type.source_table [推断]。没有绑定的对象类型返回 bound=false、空结果，前端显示「未接入数据」。
- 没有绑定文件的本体一律 bound=false；
  其他来源须按 object-read-adapter.md 显式登记工作空间/对象/源表白名单与专用只读连接。
- 行级范围：绑定里写了 rowFilter 的，走骨架 apply_row_filter + biz/governance.py 的登记列；没写的按 row_filter
  是否限制决定：限制（含 DENY_ALL）时一律不返回（宁严勿宽）[推断]。
"""

import asyncio
import csv
import inspect
import io
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from functools import lru_cache
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, ConfigDict, Field
from sqlalchemy import Select, String, asc, cast, desc, false, func, or_, select

from app.common.audit import audit
from app.common.auth import CurrentUser, CurrentUserDep, check_func, require_func, row_filter
from app.common.context import ViewContextDep, readonly_extra
from app.common.ontology import require_ontology_id
from app.common.pagination import MAX_PAGE_SIZE
from app.common.row_filter import apply_row_filter
from app.core.config import get_settings
from app.core.errors import AppError, ExportForbidden, NotFound
from app.core.schema import ApiModel, _tz, display_time
from app.db.base import Base
from app.db.session import SessionDep
from app.modules.admin.exports import csv_cell
from app.modules.biz.governance import ORDER_COLUMNS, ORDER_LINKS, PRODUCT_COLUMNS, STORE_COLUMNS
from app.modules.qa import service as svc
from app.modules.qa.object_source import (
    can_export_object,
    check_object_read,
    configured_bindings,
    object_definition,
    primary_property,
    require_object_read,
    resolve_source,
)
from app.modules.static.explorer import bad_filter, facet_kind, facetable, scalar_filter
from app.modules.static.models import ObjectType, Property


class ValidationFailed(AppError):
    status_code, code, message = 422, "VALIDATION_FAILED", "参数不合法"


explore = APIRouter(dependencies=[Depends(require_object_read)])

# 行级范围登记（biz/governance.py）：绑定里的 rowFilter → (列, 跨对象路径)
_GOV: dict[str, tuple[dict, dict | None]] = {
    "store": (STORE_COLUMNS, None),
    "product": (PRODUCT_COLUMNS, None),
    "order": (ORDER_COLUMNS, ORDER_LINKS),
}
NUMERIC = {"decimal", "integer", "int"}
TIME = {"date", "timestamp"}
FACET_VALUES = 50  # 单个枚举分面最多给多少个取值（按计数降序）


@lru_cache
def bindings(ontology_id: int) -> dict[str, dict]:
    """本体的对象物理绑定：seeds/extra/qa/objects/{本体}/bindings.json；没有文件 = 未接入（空）。"""
    path = get_settings().seeds_extra_dir / "qa" / "objects" / str(ontology_id) / "bindings.json"
    if type(ontology_id) is not int or ontology_id <= 0 or not path.exists():
        return {}
    return {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items() if not k.startswith("_")}


def visible(p: Property) -> bool:
    """能对外给值：不敏感、不隐藏（搜索结果 / 详情 / 导出 / 排序都按这个裁）。"""
    return not p.is_sensitive and p.visibility != "hidden"


def flags(p: Property) -> dict[str, bool]:
    """属性标志读静态 property 上的 searchable / filterable / sortable（static_0004）。

    可筛选口径与静态 meta / facets 一致：facetable 已排除敏感、隐藏属性。"""
    return {
        "searchable": bool(p.searchable) and visible(p),
        "filterable": facetable(p),
        "sortable": bool(p.sortable) and visible(p),
    }


class ExploreIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    as_of: AwareDatetime | None = None
    include_pending_overlay: bool = False
    kw: str = Field("", max_length=100, pattern=r"^[^\x00]*$")
    # 属性 api 名 → 取值列表（enum / 字符串 / 布尔）或 {min,max}（数值 / 时间，闭区间；只给日期时含当天）
    # 值的形状按属性逐个校验（Bound.cond，同静态 /facets）：不合法一律 422，不让数据库报 500
    filters: dict[str, Any] = Field(default_factory=dict)
    sort: str | None = Field(None, description="属性 api 名，前缀 - 表示倒序")
    page: int = Field(1, ge=1)
    size: int = Field(10, ge=1, le=MAX_PAGE_SIZE)
    with_facets: bool = Field(True, description="顺带返回过渡分面（静态 /facets 上线后去掉）")


def _out(v: Any, kind: str | None = None) -> Any:
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, Decimal):
        return float(v)
    return display_time(v, kind)


def _bound(v: Any, dt: str, upper: bool, key: str = "") -> tuple[Any, bool]:
    """区间端点 → (值, 是否开区间)。空 = 不限；timestamp 只给日期时，下界取当天 0 点，
    上界取次日 0 点（开）。"""
    if v is None or v == "":
        return None, False
    s = str(v)
    if "\x00" in s:
        bad_filter(key, "不能包含 NUL 字符")
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        bad_filter(key, "含无效 Unicode 字符")
    if dt in TIME and (not isinstance(v, str) or len(s) > 64):
        bad_filter(key, "日期应为 ISO 字符串，如 2026-10-01")
    try:
        if dt == "date":
            return date.fromisoformat(s), False
        if dt == "timestamp":
            if len(s) <= 10:
                d = datetime.combine(date.fromisoformat(s), datetime.min.time(), _tz())
                return (d + timedelta(days=1), True) if upper else (d, False)
            d = datetime.fromisoformat(s)
            return (d if d.tzinfo else d.replace(tzinfo=_tz())), False
        if dt in NUMERIC:
            return Decimal(s), False
    except (ValueError, InvalidOperation, OverflowError):
        bad_filter(key, "日期 / 数值格式不对")
    return v, False


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _type(session: Any, code: str) -> ObjectType:
    t = (await session.execute(select(ObjectType).where(ObjectType.code == code))).scalar_one_or_none()
    if t is None:
        raise NotFound("对象类型不存在", details={"objectType": code})
    return t


class Bound:
    """一个对象类型的绑定：FROM 子句、属性 → 列、行 id 列。表 / 列名都来自绑定文件，不来自请求。"""

    def __init__(self, t: ObjectType, b: dict, source=None, *, links=None) -> None:
        self.source = source
        self.links = links or {}
        tables = {b["table"]: source.table} if source is not None else Base.metadata.tables
        base = tables[b["table"]]
        alias: dict[str, Any] = {"": base}
        frm: Any = base
        for j in b.get("joins") or []:
            a = tables[j["table"]].alias(j["alias"])
            alias[j["alias"]] = a
            frm = frm.outerjoin(a, base.c[j["on"][0]] == a.c[j["on"][1]])

        def col(ref: str) -> Any:
            a, _, c = ref.rpartition(".")
            return alias[a].c[c]

        self.props = {p.api_name: p for p in t.properties}
        primary = primary_property(t)
        pk = primary.api_name if primary is not None else None
        self.title = next((p.api_name for p in t.properties if p.is_title), pk)
        self.cols = {k: col(v) for k, v in b["columns"].items() if k in self.props}  # 只认静态里有的属性
        self.authoritative_cols = self.cols
        self.pending_cols: dict[str, Any] = {}
        self.pending_loaded = False
        self.composition_viewer = None
        # 对外给值的属性：敏感 / 隐藏的只在后台用（行级范围、id），不出现在结果、详情、导出里
        self.out = [k for k in self.cols if visible(self.props[k])]
        self.id_col = col(b["id"])
        if pk not in self.cols or not visible(self.props[pk]) or not self.cols[pk].compare(self.id_col):
            raise AppError(
                "对象主键未配置公开的可读取映射，当前无法读取实例",
                code="OBJECT_IDENTIFIER_UNAVAILABLE",
                status_code=503,
            )
        self.frm, self.base, self.b, self.code = frm, base, b, t.code

    @asynccontextmanager
    async def read(self, session):
        if reserve := session.info.get("task_reserve_read"):
            await reserve()
        if self.source is None or getattr(self.source, "storage_kind", None) in ("local", "mirror", "history"):
            from app.modules.data.external_mirror import validate_read_snapshot
            from app.modules.qa.readonly import LocalReader, local_read
            from app.common.sql_guard import governed_tables

            metadata = getattr(self.source, "mirror_metadata", None) or getattr(self.source, "source_metadata", None)
            historical = getattr(self.source, "storage_kind", None) == "history"
            sources = [] if historical else [g.source_metadata for g in governed_tables(require_ontology_id(session), session).values()
                       if g.source_metadata]
            if metadata and not historical:
                sources.append(metadata)
            try:
                async with local_read(session) as conn:
                    if self.source is not None:
                        await validate_read_snapshot(session, sources)
                    actual_sources = [metadata] if metadata else None
                    yield LocalReader(session, conn, sources, actual_sources=actual_sources)
            except AppError:
                raise
            except Exception as exc:
                if self.source is None:
                    raise
                from app.modules.qa.object_source import unavailable

                if getattr(getattr(exc, "orig", None), "sqlstate", None) == "42501":
                    raise unavailable("对象只读账号无源表读取权限，请管理员为该表授予 SELECT 后重试") from None
                raise unavailable() from None
        else:
            async with self.source.read() as conn:
                if getattr(self.source, "is_elasticsearch", False):
                    yield conn
                else:
                    from app.modules.qa.readonly import LocalReader

                    metadata = getattr(self.source, "source_metadata", None)
                    yield LocalReader(session, conn, actual_sources=[metadata] if metadata else [])
        if self.source is not None:
            observed = next((source for source in session.info.get("last_guarded_sources", [])
                             if source.get("objectType") == self.code), None)
            if observed:
                self.source.source_metadata = dict(observed)
                if hasattr(self.source, "mirror_metadata"):
                    self.source.mirror_metadata = dict(observed)

    def id_value(self, value):
        return scalar_filter(self.id_col, value, "id")

    async def use_pending(self, session, viewer):
        if not self.pending_loaded:
            from app.modules.ontology_algebra.pending_overlay import apply

            await apply(session, viewer, self)
            self.pending_loaded = True

    def pending_projections(self, fields):
        return [column for field, column in self.pending_cols.items() if field in fields]

    def pending_fields(self, row):
        return [field for field, column in self.pending_cols.items() if row.get(column.name)]

    async def stmt(self, viewer: CurrentUser, *, metric_read=False) -> Select:
        if metric_read:
            check_func(viewer, "metrics", "view")
        else:
            check_object_read(viewer)
        stmt: Select = select(self.id_col.label("__id"), *[self.cols[k].label(k) for k in self.out],
                              *self.pending_projections(self.out))
        stmt = stmt.execution_options(governance_masked=True)
        stmt = stmt.select_from(self.frm)
        for k, v in (self.b.get("where") or {}).items():
            stmt = stmt.where(self.base.c[k] == v)
        if self.source is not None:
            # Unsupported cross-object predicates are rejected by the shared compiler.
            physical = {column.name: column for column in self.authoritative_cols.values()}
            links = {code: replace(link, local=physical[link.local.name]) for code, link in self.links.items()
                     if link.local.name in physical}
            # Role scopes are compiled to approved physical names; output keys stay property APIs.
            return await apply_row_filter(stmt, viewer, self.code, physical, links)
        gov = self.b.get("rowFilter")
        if gov in _GOV:
            return await apply_row_filter(stmt, viewer, gov, *_GOV[gov])
        if await row_filter(viewer, self.code) is not None:
            return stmt.where(false())
        return stmt

    def check(self, keys: Any, what: str) -> None:
        """查询字段须为公开已绑定属性；筛选键须可筛选（或主键）；排序键须可排序（或主键）。"""
        if what == "查询字段":
            for k in keys:
                if k not in self.out:
                    msg = f"属性 {k} 不存在、未接入数据或不可读取"
                    raise ValidationFailed(
                        f"{what}属性不合法", details={"fields": [{"field": f"fields.{k}", "message": msg}]}
                    )
            return
        flag = "filterable" if what == "筛选" else "sortable"
        field = "filters" if what == "筛选" else "sort"
        for k in keys:
            is_pk = k in self.cols and self.cols[k].compare(self.id_col)
            if k not in self.cols or (not is_pk and not flags(self.props[k])[flag]):
                f_ = f"filters.{k}" if field == "filters" else "sort"
                msg = f"属性 {k} 不存在、未接入数据或不可{what}"
                raise ValidationFailed(
                    f"{what}属性不合法", details={"fields": [{"field": f_, "message": msg}]}
                )

    def cond(self, k: str, v: Any) -> list[Any]:
        """一个筛选 → SQL 条件，校验同静态 explorer._cond：枚举类只收标量数组（未知枚举值 422），
        区间类只收 {min, max}；timestamp 只给日期时上界含当天。"""
        p, c = self.props[k], self.cols[k]
        if facet_kind(p) == "enum":
            if not isinstance(v, list) or any(isinstance(x, list | dict) or x is None for x in v):
                bad_filter(k, '枚举类筛选应为取值数组，如 ["营业中"]')
            return [c.in_([scalar_filter(c, x, k) for x in v])] if v else []
        if not isinstance(v, dict) or not v or set(v) - {"min", "max"}:
            bad_filter(k, "区间类筛选应为 {min, max}")
        for x in v.values():
            if x is not None and (isinstance(x, bool) or not isinstance(x, str | int | float)):
                bad_filter(k, "min / max 应为数字或日期字符串")
        out: list[Any] = []
        for end in ("min", "max"):
            x = v.get(end)
            if x is None or x == "":
                continue
            if p.data_type in TIME:
                val, open_hi = _bound(x, p.data_type, end == "max", k)
            else:
                val, open_hi = scalar_filter(c, x, k), False
            out.append(c >= val if end == "min" else (c < val if open_hi else c <= val))
        return out

    def where(self, stmt: Select, body: ExploreIn, skip: str | None = None, *, keyword_fields=None) -> Select:
        kw = body.kw.strip()
        if kw:
            # 没有可搜索属性就忽略关键词（不拿别的列兜底匹配，免得按敏感 / 隐藏列命中）
            keys = keyword_fields if keyword_fields is not None else [k for k in self.out if flags(self.props[k])["searchable"]]
            pat = f"%{_esc(kw)}%"
        if kw and keys:
            stmt = stmt.where(or_(*[
                self.id_col == kw if getattr(self.source, 'is_elasticsearch', False) and self.cols[k].compare(self.id_col)
                else cast(self.cols[k], String).ilike(pat, escape="\\") for k in keys]))
        for k, v in body.filters.items():
            if k == skip:
                continue
            for w in self.cond(k, v):
                stmt = stmt.where(w)
        return stmt


async def _bind(session: Any, code: str, ver: str | None = None, *, allow_dm: bool = False, as_of=None) -> tuple[ObjectType, Bound | None]:
    t = await object_definition(session, code, ver)
    if ver:
        raise AppError("历史版本的对象绑定尚不支持安全重放，请切换当前版本读取实例", code="HISTORICAL_BINDING_UNAVAILABLE", status_code=422)
    if as_of is not None:
        from app.common.sql_guard import ensure_governed_tables, governed_tables

        await ensure_governed_tables(session)
        oid = require_ontology_id(session)
        local_hist = next(
            (g for g in governed_tables(oid, session).values() if g.object_type == code and g.projection is not None),
            None,
        )
        if local_hist is not None and local_hist.storage_kind == "local" and not local_hist.source_sql:
            from app.modules.ontology_algebra.bitemporal import bitemporal_historical_source

            source = await bitemporal_historical_source(session, t, local_hist, as_of)
            where_scope = {local_hist.scope_column: oid} if local_hist.scope_column else {}
            return t, Bound(
                t,
                {"table": source.table.name, "id": source.id_column, "columns": source.columns, "where": where_scope},
                source,
                links=local_hist.links,
            )
        from app.modules.data.mirror_history import historical_source

        source = await historical_source(session, t, as_of)
        return t, Bound(
            t,
            {"table": source.table.name, "id": source.id_column, "columns": source.columns},
            source,
            links=local_hist.links if local_hist is not None else None,
        )
    if not ver:
        from app.common.sql_guard import ensure_governed_tables, governed_tables
        from app.core.config import get_settings
        from app.modules.qa.object_source import ObjectSource

        await ensure_governed_tables(session)
        local = next((g for g in governed_tables(require_ontology_id(session), session).values() if g.object_type == code and g.projection is not None), None)
        if local is not None:
            if local.storage_kind == 'elasticsearch':
                from app.modules.data.elasticsearch_native import NativeSource
                cols = {p.api_name: p.source_column for p in t.properties if p.source_column in local.projection
                        and not p.is_sensitive and p.visibility != 'hidden' and not p.transform}
                source = NativeSource(session, local, cols)
                return t, Bound(t, {'table': local.name, 'id': '_id', 'columns': cols}, source, links=local.links)
            from app.common.object_identity import row_source

            def mapped_column(prop):
                from app.common.object_identity import property_binding
                return property_binding(prop, local)
            cols = {p.api_name: mapped_column(p) for p in t.properties if mapped_column(p) in local.projection and not p.is_sensitive and p.visibility != "hidden" and not p.transform}
            # 外部镜像没有 public.<对象名>，行在 source_sql 指向的同步结果里。
            main = row_source(local)
            source_table = main
            supplementary = session.info.get("supplementary_bindings", {}).get(code)
            if supplementary:
                from sqlalchemy import and_
                spec, child = supplementary
                child_from = row_source(child)
                extra_cols = []
                for index, (api, column) in enumerate(spec["fields"].items()):
                    label = f"__supp_{index}"
                    cols[api] = label
                    extra_cols.append(child_from.c[column].label(label))
                source_table = select(*main.c, *extra_cols).select_from(
                    main.outerjoin(child_from, and_(
                        main.c[spec["mainKey"]] == child_from.c[spec["joinKey"]],
                        main.c[local.scope_column] == child_from.c[child.scope_column],
                    ))
                ).subquery()
            primary = primary_property(t)
            url = get_settings().qa_readonly_database_url
            if primary is None or primary.api_name not in cols or not url:
                return t, None
            source = ObjectSource(source_table, cols, cols[primary.api_name], url, t.datasource_name or "", require_ontology_id(session),
                                  storage_kind=local.storage_kind,
                                  source_metadata=dict(local.source_metadata or {
                                      "objectType": t.code, "table": local.name,
                                      "sourceType": "PostgreSQL", "readMode": "sql",
                                  }))
            if local.source_sql:
                if local.source_metadata:
                    source.mirror_metadata = dict(local.source_metadata)
                    source.mirror_completeness = source.mirror_metadata['mirrorCompleteness']
            return t, Bound(t, {"table": local.name, "id": source.id_column, "columns": cols, "where": {local.scope_column: require_ontology_id(session)}}, source, links=local.links)
        if code in session.info.get("governed_dynamic_blocked", set()):
            return t, None
    from app.modules.data.external_mirror import mirror_source
    if allow_dm:
        from app.modules.qa.object_source import require_external_schema_scope
        await require_external_schema_scope(session, t)
    source = await mirror_source(session, t) if allow_dm else None
    if source is None:
        source = await resolve_source(session, t, allow_dm=allow_dm)
    if source is not None:
        return t, Bound(
            t, {"table": source.table.name, "id": source.id_column, "columns": source.columns}, source
        )
    b = bindings(require_ontology_id(session)).get(code)
    # An explicitly configured but incomplete source must never silently borrow the retail binding.
    if any(
        row["ontologyId"] == require_ontology_id(session) and row["objectType"] == code
        for row in configured_bindings(require_ontology_id(session))
    ):
        return t, None
    return t, Bound(t, b) if b else None


async def _facets(session: Any, bd: Bound, base: Select, body: ExploreIn) -> list[dict]:
    """过渡分面 [推断]：可筛选属性；枚举类给取值计数，数值 / 时间给 min/max。
    每个分面去掉自己的筛选（联动）。"""
    out: list[dict] = []
    is_es = getattr(bd.source, "is_elasticsearch", False)
    for k in bd.cols:
        p = bd.props[k]
        if (
            not flags(p)["filterable"]
            or k not in getattr(bd, "governance_facets", bd.out)
            or (is_es and ((getattr(p, "source_column", None) or k) == "_id" or bd.cols[k].compare(bd.id_col)))
        ):
            continue
        sub = bd.where(base, body, skip=k).subquery()
        sc = sub.c[k]
        if p.data_type in NUMERIC | TIME:
            lo, hi = (await session.execute(select(func.min(sc), func.max(sc)))).one()
            if lo is not None:
                out.append({"key": k, "kind": "range", "min": _out(lo, p.data_type), "max": _out(hi, p.data_type)})
            continue
        rows = await session.execute(
            select(sc, func.count())
            .where(sc.is_not(None))
            .group_by(sc)
            .order_by(func.count().desc(), sc)
            .limit(FACET_VALUES)
        )
        from app.modules.static.explorer import ExplorerService

        out.append({"key": k, "kind": "enum", "values": ExplorerService._enum_values(sc, list(rows))})
    return out


def _item(bd: Bound, r: Any) -> dict:
    title = r[bd.title] if bd.title in bd.out else None
    return {
        "id": str(r["__id"]),
        "title": str(_out(title, bd.props[bd.title].data_type)) if title is not None else str(r["__id"]),
        "values": {k: _out(r[k], bd.props[k].data_type) for k in bd.out},
    }


def _object_order(stmt, bd, sort):
    if sort:
        column = bd.cols[sort.removeprefix("-")]
        stmt = stmt.order_by((desc if sort.startswith("-") else asc)(column).nulls_last())
    # Native ES adds its PIT-local _shard_doc tie-breaker instead of sorting document _id.
    return stmt if getattr(bd.source, "is_elasticsearch", False) else stmt.order_by(bd.id_col)


def _read_consistency(bd):
    from app.modules.data.external_mirror import read_consistency

    metadata = getattr(bd.source, "source_metadata", None) or getattr(bd.source, "mirror_metadata", None)
    return read_consistency([metadata] if metadata else [])


def _read_source_metadata(bd):
    from app.modules.data.external_mirror import display_source_metadata

    metadata = getattr(bd.source, "source_metadata", None) or getattr(bd.source, "mirror_metadata", None)
    return display_source_metadata(metadata) if metadata else None


async def _governance_access(session, viewer, bd, body=None, operation="read", *, property_keys=None):
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    if (bd.code in session.info.get("object_compositions", {}) and bd.composition_viewer is not viewer
            and getattr(bd.source, "storage_kind", None) != "history"):
        from app.modules.data.object_composition import scope_compositions
        session.info["composition_viewer"] = viewer
        await scope_compositions(session, viewer)
        _, refreshed = await _bind(session, bd.code)
        if refreshed is None:
            raise AppError("对象组合来源已不可用", code="BINDING_UNAVAILABLE", status_code=422)
        bd.__dict__.update(refreshed.__dict__)
        bd.composition_viewer = viewer
        from app.modules.data.object_composition import enforce_sources
        await enforce_sources(session, viewer, [bd.code])

    if property_keys is not None:
        bd.out = [key for key in bd.out if key in property_keys]
    await enforce(session, viewer, [identity("object", bd.code)], operation)
    decisions = await enforce(session, viewer, [identity("property", bd.code, k) for k in bd.out], operation)
    for key in bd.out:
        if bd.cols[key].compare(bd.id_col) and decisions[identity("property", bd.code, key)]["mask"] != "none":
            raise AppError("对象主键需要明文读取授权", code="GOVERNANCE_MASK_REQUIRED", status_code=403)
    if body is not None:
        keys = set(body.filters)
        if body.sort:
            keys.add(body.sort.removeprefix("-"))
        if body.kw:
            keys.update(k for k in bd.out if flags(bd.props[k])["searchable"])
        await enforce(session, viewer, [identity("property", bd.code, k) for k in keys], "filter", unmasked=True)
    bd.governance_facets = set()
    from app.core.errors import Forbidden
    for key in bd.out:
        if flags(bd.props[key])["filterable"]:
            try:
                await enforce(session, viewer, [identity("property", bd.code, key)], "filter", unmasked=True)
                bd.governance_facets.add(key)
            except Forbidden as exc:
                if exc.code != "GOVERNANCE_DENIED":
                    raise


async def keyword_fallback(session, viewer, statement, binding, primary, keyword):
    """Search identity/title only when the definition has no designated search fields."""
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    if not keyword.strip() or any(flags(binding.props[k])["searchable"] for k in binding.out):
        return statement
    keys = [k for k in dict.fromkeys((primary, binding.title)) if k in binding.out]
    if not keys:
        return statement.where(false())
    await enforce(session, viewer, [identity("property", binding.code, k) for k in keys], "filter", unmasked=True)
    pattern = f"%{_esc(keyword.strip())}%"
    native_es = getattr(binding.source, "is_elasticsearch", False)
    comparisons = []
    for k in keys:
        column = binding.cols[k]
        if native_es and column.compare(binding.id_col):
            comparisons.append(column == keyword.strip())
        else:
            searchable = column if native_es else cast(column, String)
            comparisons.append(searchable.ilike(pattern, escape="\\"))
    return statement.where(or_(*comparisons))


async def _safe_item(session, viewer, bd, row):
    from app.modules.governance.policy import mask_properties
    item = _item(bd, row)
    original = item["values"]
    item["values"] = await mask_properties(session, viewer, bd.code, original)
    if bd.title in original and item["values"][bd.title] != original[bd.title]:
        value = item["values"][bd.title]
        item["title"] = str(value) if value is not None else "已脱敏"
    if pending := bd.pending_fields(row):
        item["pendingFields"] = pending
    return item


@explore.get("/object-types", summary="使用区已发布对象类型目录")
async def explore_types(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=MAX_PAGE_SIZE),
):
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    check_object_read(viewer)
    if ctx.ver:
        from app.modules.versioning.repo import ReleaseRepo

        release = await ReleaseRepo(session).by_ver_or_404(ctx.ver)
        rows = [
            obj
            for obj in ((release.snapshot or {}).get("objectTypes") or {}).values()
            if obj.get("status") == "已发布"
        ]
        total = len(rows)
        actual = min(page, max(1, -(-total // size)))
        items = [
            {"id": obj["id"], "name": obj["name"], "group": obj["group"], "status": "已发布"}
            for obj in rows[(actual - 1) * size : actual * size]
        ]
    else:
        from app.modules.static.models import ObjectStatus

        stmt = select(ObjectType.code, ObjectType.display_name, ObjectType.obj_group).where(
            ObjectType.status == ObjectStatus.published
        )
        total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        actual = min(page, max(1, -(-total // size)))
        items = [
            {"id": code, "name": name, "group": group, "status": "已发布"}
            for code, name, group in await session.execute(
                stmt.order_by(ObjectType.seq, ObjectType.code).offset((actual - 1) * size).limit(size)
            )
        ]
    return {"items": items, "total": total, "page": actual, "size": size}


@explore.get("/object-types/{code}/meta", summary="使用区对象属性与能力元数据")
async def explore_meta(code: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.static.explorer import ExplorerService

    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    check_object_read(viewer)
    return await ExplorerService(session).meta(code, ctx.ver)


@explore.post(
    "/object-types/{code}/search",
    dependencies=[Depends(require_func("object-search", "view"))],
    summary="通用对象搜索：按属性 api 名返回行（元数据驱动，物理绑定见 seeds/extra/qa/objects）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def explore_search(
    code: str, body: ExploreIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    check_func(viewer, "object-search", "view")
    session.info["governance_user"] = viewer
    history_fields = None
    if ctx.ver:
        from app.modules.governance.catalog import filter_catalog
        from app.modules.qa.workshop_history import WorkshopHistory
        from app.modules.versioning.repo import ReleaseRepo

        history = WorkshopHistory(await ReleaseRepo(session).by_ver_or_404(ctx.ver))
        t, bd = await history.bind(session, viewer, code)
        scoped = await filter_catalog(session, viewer, {"objects": [
            {"id": code, "properties": [{"api": key} for key in bd.out]},
        ]})
        props = [prop for item in scoped["objects"] for prop in item["properties"]]
        primary = primary_property(t)
        if not primary or not any(prop["api"] == primary.api_name and prop.get("governanceMask", "none") == "none"
                                  for prop in props):
            raise AppError("当前身份无法读取对象主键", code="GOVERNANCE_DENIED", status_code=403)
        history_fields = [prop["api"] for prop in props]
    else:
        t, bd = await _bind(session, code, allow_dm=True, as_of=body.as_of)
    title = next((p.api_name for p in t.properties if p.is_title), t.pk_property)
    empty = {
        "items": [],
        "total": 0,
        "page": 1,
        "size": body.size,
        "titleProp": title,
        "bound": False,
        "boundProps": [],
        "facets": [],
        "canExport": False,
        "dataVersion": "current",
    }
    if bd is None:
        return empty
    bd.check(body.filters, "筛选")
    if body.sort:
        bd.check([body.sort.removeprefix("-")], "排序")
    await _governance_access(session, viewer, bd, body, property_keys=history_fields)
    if body.include_pending_overlay and not ctx.ver and body.as_of is None:
        await bd.use_pending(session, viewer)
    empty["canExport"] = not ctx.read_only and await can_export_object(session, viewer, code)
    base = await bd.stmt(viewer)
    stmt = bd.where(base, body)
    stmt = _object_order(stmt, bd, body.sort)
    async with bd.read(session) as reader:
        total = (await reader.execute(select(func.count()).select_from(stmt.with_only_columns(bd.id_col).order_by(None).subquery()))).scalar_one()
        page = min(body.page, max(1, -(-total // body.size)))
        rows = (await reader.execute(stmt.offset((page - 1) * body.size).limit(body.size))).mappings().all()
        facets = await _facets(reader, bd, base, body) if body.with_facets else []
    data_source = _read_source_metadata(bd)
    history_version = (data_source.get("historySnapshotId") or data_source.get("historyAsOf")) if data_source else None
    return {
        **empty,
        "items": [await _safe_item(session, viewer, bd, r) for r in rows],
        "total": total,
        "page": page,
        "bound": True,
        "boundProps": bd.out,
        "facets": facets,
        "mirrorCompleteness": getattr(bd.source, "mirror_completeness", None),
        "dataSource": data_source,
        "consistency": _read_consistency(bd),
        "dataVersion": f"history:{history_version}" if history_version else "current",
    }


_TS_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def _interpolate_ts_path(template: str, instance_id: str, values: dict[str, Any]) -> str:
    """Safely substitute `{id}` / `{prop_api}` placeholders into an IoTDB path/table template."""
    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        raw = instance_id if key in ("id", "pk") else values.get(key)
        if raw is None or raw == "":
            return match.group(0)
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw).strip())[:64]
        return cleaned or match.group(0)

    return _TS_PLACEHOLDER_RE.sub(_sub, str(template or "").strip())


_TS_AGG_ALIASES = {
    "last": "LAST_VALUE",
    "first": "FIRST_VALUE",
    "avg": "AVG",
    "max": "MAX_VALUE",
    "min": "MIN_VALUE",
    "sum": "SUM",
    "count": "COUNT",
}


def _normalize_ts_agg(raw: Any) -> str:
    val = str(raw or "").strip()
    if not val:
        return "AVG"
    return _TS_AGG_ALIASES.get(val.lower(), val.upper())


async def _enrich_derived_and_timeseries(
    session: Any,
    viewer: CurrentUser,
    t: ObjectType,
    bd: Bound,
    safe_item: dict[str, Any],
    *,
    include_timeseries: bool = False,
) -> dict[str, Any]:
    """Enrich object detail with derived property values (computed/cached) and timeseries specs (+ optional latest snapshot)."""
    from app.core import clock
    from app.core.errors import Forbidden
    from app.core.schema_probe import relation_exists
    from app.modules.functions.derived_props import (
        _normalize_dt,
        compute_or_load_derived_values,
        is_shared_cache_eligible,
        parse_derivation_spec,
        unpack_cached_value,
    )
    from app.modules.governance.policy import enforce, mask_properties
    from app.modules.static.lineage import identity

    extra: dict[str, Any] = {}
    visible_props = [p for p in (t.properties or []) if visible(p)]
    derived_props = [
        p for p in visible_props
        if parse_derivation_spec(getattr(p, "derivation_json", None)) is not None
    ]
    ts_props = [
        p for p in visible_props
        if isinstance(getattr(p, "timeseries_spec_json", None), dict)
        and p.timeseries_spec_json
        and p.timeseries_spec_json.get("enabled") is not False
    ]

    # 1. Derived properties (G3 compute_or_load_derived_values -> unrestricted-only ObjectDerivedValue cache fallback)
    if derived_props:
        allowed_derived: list[Property] = []
        for prop in derived_props:
            try:
                await enforce(session, viewer, [identity("property", bd.code, prop.api_name)], "read")
                allowed_derived.append(prop)
            except Forbidden:
                continue
        if allowed_derived:
            derived_raw: dict[str, Any] = {}
            derived_meta: dict[str, dict[str, Any]] = {}
            computed_by_g3 = False
            obj_id_str = str(safe_item["id"])
            allowed_apis = [p.api_name for p in allowed_derived]
            try:
                row_payload = {
                    **safe_item["values"],
                    "__id__": obj_id_str,
                    "id": obj_id_str,
                    "values": safe_item["values"],
                }
                derived_map = await compute_or_load_derived_values(
                    session,
                    viewer,
                    t,
                    [row_payload],
                    force_refresh=False,
                    persist_cache=False,
                    property_apis=allowed_apis,
                )
                obj_values = derived_map.get(obj_id_str) if isinstance(derived_map, dict) else None
                if isinstance(obj_values, dict):
                    computed_by_g3 = True
                    allowed_set = set(allowed_apis)
                    for k, v in obj_values.items():
                        if k not in allowed_set:
                            continue
                        unpacked_v, _ = unpack_cached_value(v)
                        if isinstance(unpacked_v, dict) and "__derived_v1__" in unpacked_v:
                            unpacked_v, _ = unpack_cached_value(unpacked_v)
                        derived_raw[k] = unpacked_v
                        derived_meta[k] = {"value": unpacked_v}
            except Exception:
                computed_by_g3 = False

            if (
                not computed_by_g3
                and is_shared_cache_eligible(session, viewer)
                and await relation_exists(session, "public.object_derived_value")
            ):
                try:
                    from app.modules.models.models import ObjectDerivedValue

                    oid = require_ontology_id(session)
                    now_ts = clock.now()
                    rows = list(
                        await session.scalars(
                            select(ObjectDerivedValue).where(
                                ObjectDerivedValue.ontology_id == oid,
                                ObjectDerivedValue.object_type_code == t.code,
                                ObjectDerivedValue.object_pk == obj_id_str,
                                ObjectDerivedValue.property_api.in_(allowed_apis),
                            )
                        )
                    )
                    for row in rows:
                        unpacked_val, _ = unpack_cached_value(row.value_json)
                        derived_raw[row.property_api] = unpacked_val
                        exp_dt = _normalize_dt(row.expires_at, now_ts)
                        stale = bool(exp_dt is not None and exp_dt <= now_ts)
                        derived_meta[row.property_api] = {
                            "value": unpacked_val,
                            "fnCode": row.fn_code,
                            "fnVersion": row.fn_version,
                            "computedAt": display_time(row.computed_at, "timestamp"),
                            "stale": stale,
                        }
                except Exception:
                    pass

            if derived_raw:
                masked_derived = await mask_properties(session, viewer, bd.code, derived_raw)
                for k, v in masked_derived.items():
                    safe_item["values"][k] = v
                    if k in derived_meta:
                        derived_meta[k]["value"] = v
                extra["derivedValues"] = derived_meta

    # 2. Timeseries properties (expose metadata specs always + lazy/eager latest snapshot)
    if ts_props:
        specs_out: list[dict[str, Any]] = []
        latest_out: dict[str, Any] = {}
        can_read_ts = False
        for page_key in ("connections", "object-search", "object-detail"):
            try:
                check_func(viewer, page_key, "view")
                can_read_ts = True
                break
            except Forbidden:
                continue

        for prop in ts_props:
            try:
                await enforce(session, viewer, [identity("property", bd.code, prop.api_name)], "read")
            except Forbidden:
                continue
            spec = dict(prop.timeseries_spec_json or {})
            if spec.get("enabled") is False:
                continue
            ds_code = str(
                spec.get("datasourceCode")
                or spec.get("datasource_code")
                or spec.get("datasourceId")
                or spec.get("datasource_id")
                or ""
            ).strip()
            raw_path = str(
                spec.get("pathOrTable")
                or spec.get("devicePathTemplate")
                or spec.get("pathTemplate")
                or spec.get("table")
                or spec.get("path")
                or ""
            ).strip()
            resolved_path = _interpolate_ts_path(raw_path, safe_item["id"], safe_item["values"]) if raw_path else ""
            raw_meas = spec.get("measurements")
            if isinstance(raw_meas, list):
                measurements = [str(m).strip() for m in raw_meas if str(m).strip()]
            elif spec.get("measurement"):
                measurements = [str(spec["measurement"]).strip()]
            else:
                measurements = [prop.api_name]
            norm_agg = _normalize_ts_agg(spec.get("agg") or spec.get("defaultAgg") or spec.get("default_agg"))
            spec_entry = {
                "property": prop.api_name,
                "label": prop.display_name or prop.api_name,
                "unit": prop.unit or spec.get("unit") or "",
                "datasourceCode": ds_code,
                "pathOrTable": resolved_path,
                "devicePathTemplate": raw_path,
                "measurements": measurements,
                "agg": norm_agg,
                "defaultAgg": norm_agg,
                "defaultWindow": str(spec.get("defaultWindow") or spec.get("window") or "24h"),
                "eagerLatest": bool(spec.get("eagerLatest")),
            }
            specs_out.append(spec_entry)
            if (include_timeseries or spec_entry["eagerLatest"]) and can_read_ts and ds_code and resolved_path and "{" not in resolved_path:
                try:
                    from app.modules.data.iotdb_source import query_iotdb_timeseries

                    async with asyncio.timeout(2.0):
                        # Omit start_time on mode="latest" so IoTDB 2.0 Table model returns the latest point even if >24h old.
                        ts_res = await query_iotdb_timeseries(
                            session,
                            ds_code,
                            path_or_table=resolved_path,
                            measurements=measurements,
                            mode="latest",
                            agg=norm_agg,
                            start_time=None,
                            end_time=None,
                            limit=10,
                        )
                    rows = ts_res.get("rows") or []
                    latest_out[prop.api_name] = {
                        "datasourceCode": ds_code,
                        "pathOrTable": resolved_path,
                        "unit": spec_entry["unit"],
                        "latest": rows[0] if rows else None,
                        "rows": rows[:10],
                    }
                except Exception:
                    latest_out[prop.api_name] = {
                        "datasourceCode": ds_code,
                        "pathOrTable": resolved_path,
                        "unit": spec_entry["unit"],
                        "latest": None,
                        "unavailable": True,
                    }

        if specs_out:
            extra["timeseriesSpecs"] = specs_out
        if latest_out:
            extra["timeseriesLatest"] = latest_out

    return extra


@explore.get(
    "/object-types/{code}/objects/{id}",
    summary="通用对象详情：单个对象的属性值（同一套绑定和行级范围）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def explore_get(
    code: str,
    id: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    include_timeseries: bool = Query(default=False, alias="includeTimeseries"),
):
    t, bd = await _bind(session, code, ctx.ver, allow_dm=True)
    if bd is None:
        raise NotFound("该对象类型未接入数据", details={"objectType": code, "id": id})
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    await _governance_access(session, viewer, bd)
    stmt = (await bd.stmt(viewer)).where(bd.id_col == bd.id_value(id))
    async with bd.read(session) as reader:
        r = (await reader.execute(stmt.limit(1))).mappings().first()
    if r is None:
        # Do not query outside the authorized predicate merely to distinguish existence.
        raise NotFound("对象不存在", details={"objectType": code, "id": id})
    safe_item = await _safe_item(session, viewer, bd, r)
    had_preview = "preview_as" in session.info
    prev_preview = session.info.get("preview_as")
    if ctx.preview_as:
        session.info["preview_as"] = ctx.preview_as
    try:
        enrichment = await _enrich_derived_and_timeseries(
            session, viewer, t, bd, safe_item, include_timeseries=include_timeseries
        )
    finally:
        if had_preview:
            session.info["preview_as"] = prev_preview
        else:
            session.info.pop("preview_as", None)
    return {
        **safe_item,
        **enrichment,
        "titleProp": bd.title,
        "bound": True,
        "boundProps": bd.out,
        "dataVersion": "current",
        "mirrorCompleteness": getattr(bd.source, "mirror_completeness", None),
        "dataSource": _read_source_metadata(bd),
        "consistency": _read_consistency(bd),
    }


class ExportIn(ExploreIn):
    ids: list[str] | None = Field(None, max_length=5000, description="只导出选中的对象（仍按范围和筛选裁剪）")
    props: list[str] | None = Field(
        None, description="导出哪些属性（默认全部已接入属性）；敏感属性一律不导出"
    )


EXPORT_MAX = 10000


@explore.post(
    "/object-types/{code}/export",
    dependencies=[Depends(require_func("object-search", "view"))],
    summary="通用对象导出（CSV，UTF-8 BOM；首列标题属性，敏感属性不导出）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def explore_export(
    code: str, body: ExportIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    t, bd = await _bind(session, code, ctx.ver, as_of=body.as_of)
    if ctx.preview_as:
        raise ExportForbidden(details={"reason": "预览中不能导出"})
    if bd is None:
        raise NotFound("该对象类型未接入数据", details={"objectType": code})
    bd.check(body.filters, "筛选")
    keys = [k for k in (body.props or bd.out) if k in bd.out]  # 敏感、隐藏属性一律不导出
    keys = [k for k in keys if k != bd.title]
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    check_func(viewer, "object-search", "view")
    if not await can_export_object(session, viewer, code):
        raise ExportForbidden("没有此对象类型的导出权限")
    await _governance_access(session, viewer, bd, body, "export")
    stmt = bd.where(await bd.stmt(viewer), body)
    if body.ids is not None:
        stmt = stmt.where(bd.id_col.in_([bd.id_value(value) for value in body.ids]))
    if not getattr(bd.source, 'is_elasticsearch', False):
        stmt = stmt.order_by(bd.id_col)
    async with bd.read(session) as reader:
        rows = (await reader.execute(stmt.limit(EXPORT_MAX + 1))).mappings().all()
    if len(rows) > EXPORT_MAX:
        raise ValidationFailed(f"单次最多导出 {EXPORT_MAX} 条，请缩小筛选范围")
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n")
    headers = [
        bd.props[bd.title].display_name if bd.title in bd.out else "ID",
        *[bd.props[k].display_name for k in keys],
    ]
    w.writerow([csv_cell(str(value)) for value in headers])
    for r in rows:
        it = _item(bd, r)
        w.writerow(
            [
                csv_cell(str(value))
                for value in [
                    it["title"],
                    *["" if it["values"][k] is None else it["values"][k] for k in keys],
                ]
            ]
        )
    name = f"{t.display_name}_{len(rows)}.csv"
    detail = {"objectType": code, "rows": len(rows), "selected": bool(body.ids)}
    await audit(session, user, action="qa.objects.export", target=code, detail=detail)
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


async def explore_ids(
    session: Any, viewer: CurrentUser, code: str, body: ExploreIn, limit: int = 5000
) -> list[str]:
    """按同一套筛选取范围内的对象 id（O4「用这批对象提问」用），最多 limit 个。"""
    _, bd = await _bind(session, code, as_of=body.as_of)
    if bd is None:
        return []
    bd.check(body.filters, "筛选")
    await _governance_access(session, viewer, bd, body)
    stmt = bd.where(await bd.stmt(viewer), body).limit(limit + 1)
    if not getattr(bd.source, 'is_elasticsearch', False):
        stmt = stmt.order_by(bd.id_col)
    async with bd.read(session) as reader:
        ids = [str(r["__id"]) for r in (await reader.execute(stmt)).mappings().all()]
    if len(ids) > limit:
        raise ValidationFailed("此问题的对象范围过大，请缩小筛选范围或使用对象数量汇总")
    return ids


@explore.get("/object-types/{code}/objects/{id}/related", summary="按已发布关系和两端权限读取关联对象")
async def explore_related(
    code: str,
    id: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    link: str | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=MAX_PAGE_SIZE),
):
    from app.modules.static.models import DefStatus, LinkType
    from app.modules.static.shapes import link as link_shape
    from app.modules.versioning.repo import ReleaseRepo

    _, source = await _bind(session, code, ctx.ver)
    if source is None:
        raise NotFound("该对象类型未接入数据")
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    await _governance_access(session, viewer, source)
    origin_stmt = (await source.stmt(viewer)).where(source.id_col == source.id_value(id))
    async with source.read(session) as reader:
        origin = (await reader.execute(origin_stmt.limit(1))).mappings().first()
    if origin is None:
        raise NotFound("对象不存在或不在可见范围内")
    if ctx.ver:
        release = await ReleaseRepo(session).by_ver_or_404(ctx.ver)
        links = list(((release.snapshot or {}).get("links") or {}).values())
    else:
        links = [
            link_shape(row, with_runtime=False)
            for row in await session.scalars(
                select(LinkType)
                .where(LinkType.status == DefStatus.published)
                .order_by(LinkType.seq, LinkType.id)
            )
        ]
    out = []
    for definition in links:
        if definition.get("status") != "已发布" or code not in (definition.get("from"), definition.get("to")):
            continue
        is_self = definition.get("from") == code and definition.get("to") == code
        if link:
            base_link_id, sep, suffix = link.partition("#")
            if definition["id"] != base_link_id:
                continue
            directions = [suffix != "reverse"] if sep else [definition["from"] == code]
        elif is_self and definition.get("fromProp") != definition.get("toProp") and not definition.get("via"):
            directions = [True, False]
        else:
            directions = [definition["from"] == code]

        for forward in directions:
            other = definition["to"] if forward else definition["from"]
            local_key = definition["fromProp"] if forward else definition["toProp"]
            remote_key = definition["toProp"] if forward else definition["fromProp"]
            group_link_id = f"{definition['id']}#reverse" if is_self and not forward else definition["id"]
            group = {
                "linkId": group_link_id,
                "label": definition["name"] if forward else definition.get("reverse") or definition["name"],
                "other": other,
                "thisProp": "" if definition.get("via") else (local_key or ""),
                "otherProp": "" if definition.get("via") else (remote_key or ""),
                "otherFilterable": False,
                "items": [],
                "total": 0,
                "page": 1,
                "size": size,
                "state": "ok",
                "dataVersion": "current",
            }
            try:
                _, target = await _bind(session, other, ctx.ver)
            except NotFound:
                target = None
            if target is None:
                out.append({**group, "state": "unbound"})
                continue

            if definition.get("via"):
                try:
                    _, via_target = await _bind(session, definition["via"], ctx.ver)
                except NotFound:
                    via_target = None
                src_pk = local_key or getattr(source, "pk", None)
                dst_pk = remote_key or getattr(target, "pk", None)
                if via_target is None or not src_pk or not dst_pk or src_pk not in source.out or dst_pk not in target.out:
                    out.append({**group, "state": "unsupported"})
                    continue
                from_code = definition["from"] if forward else definition["to"]
                to_code = definition["to"] if forward else definition["from"]
                via_in = next((k for k in (local_key, src_pk, f"{from_code}_id") if k and k in via_target.out and k in via_target.cols), None)
                via_out = next((k for k in (remote_key, dst_pk, f"{to_code}_id") if k and k in via_target.out and k in via_target.cols and k != via_in), None)
                if not via_in or not via_out or getattr(via_target.source, "is_elasticsearch", False) or getattr(target.source, "is_elasticsearch", False):
                    out.append({**group, "state": "unsupported"})
                    continue
                await _governance_access(session, viewer, via_target)
                await _governance_access(session, viewer, target)
                origin_val = origin.get(src_pk)
                if origin_val is None:
                    out.append(group)
                    continue
                via_stmt = (await via_target.stmt(viewer)).with_only_columns(via_target.cols[via_out]).where(
                    via_target.cols[via_in] == scalar_filter(via_target.cols[via_in], origin_val, via_in)
                ).distinct().limit(500)
                async with via_target.read(session) as via_reader:
                    bridge_vals = [v for v in (await via_reader.execute(via_stmt)).scalars().all() if v is not None]
                if not bridge_vals:
                    out.append(group)
                    continue
                stmt = (await target.stmt(viewer)).where(
                    target.cols[dst_pk].in_([scalar_filter(target.cols[dst_pk], v, dst_pk) for v in bridge_vals])
                ).order_by(target.id_col)
                async with target.read(session) as reader:
                    total = (await reader.execute(select(func.count()).select_from(stmt.with_only_columns(target.id_col).order_by(None).subquery()))).scalar_one()
                    actual_page = min(page, max(1, -(-total // size)))
                    rows = (await reader.execute(stmt.offset((actual_page - 1) * size).limit(size))).mappings().all()
                out.append(
                    {**group, "items": [await _safe_item(session, viewer, target, row) for row in rows], "total": total, "page": actual_page}
                )
                continue

            if local_key not in source.out or remote_key not in target.out:
                out.append({**group, "state": "unsupported"})
                continue
            group["otherFilterable"] = bool(
                remote_key in target.props and flags(target.props[remote_key])["filterable"]
            )
            await _governance_access(session, viewer, target)
            from app.modules.governance.policy import enforce
            from app.modules.static.lineage import identity
            await enforce(session, viewer, [identity("property", source.code, local_key),
                                          identity("property", target.code, remote_key)], "filter", unmasked=True)
            value = origin[local_key]
            if value is None:
                out.append(group)
                continue
            stmt = (await target.stmt(viewer)).where(
                target.cols[remote_key] == scalar_filter(target.cols[remote_key], value, remote_key)
            )
            if not getattr(target.source, 'is_elasticsearch', False):
                stmt = stmt.order_by(target.id_col)
            async with target.read(session) as reader:
                total = (await reader.execute(select(func.count()).select_from(stmt.with_only_columns(target.id_col).order_by(None).subquery()))).scalar_one()
                actual_page = min(page, max(1, -(-total // size)))
                rows = (
                    (
                        await reader.execute(
                            stmt.offset((actual_page - 1) * size).limit(size)
                        )
                    )
                    .mappings()
                    .all()
                )
            out.append(
                {**group, "items": [await _safe_item(session, viewer, target, row) for row in rows], "total": total, "page": actual_page}
            )
    if link and not out:
        raise NotFound("该版本中对象关系不存在")
    return out


def scope_operation(question, properties):
    """Only explicit count/property aggregate labels; this is not a natural-language SQL parser."""
    q = (question or "").strip().rstrip("？?。！")
    if q in ("对象数量", "数量", "有多少个对象", "共多少个对象", "有多少条", "共多少条", "一共多少个", "记录数"):
        return "count", None
    operations = {
        "合计": "sum",
        "总和": "sum",
        "平均值": "avg",
        "均值": "avg",
        "最小值": "min",
        "最大值": "max",
    }
    matches = list(
        dict.fromkeys(
            (operation, prop.api_name)
            for suffix, operation in operations.items()
            for prop in properties
            if visible(prop)
            and prop.data_type in NUMERIC
            and q
            in (
                f"{prop.display_name}{suffix}",
                f"{prop.display_name}的{suffix}",
                f"{prop.api_name}{suffix}",
                f"{prop.api_name}的{suffix}",
            )
        )
    )
    return matches[0] if len(matches) == 1 else None


def scoped_questions(binding, properties):
    if binding is None:
        return []
    questions = ["对象数量"]
    numeric = sorted(
        (p for p in properties if p.api_name in binding.out and p.data_type in NUMERIC),
        key=lambda p: (not bool(p.list_visible), p.seq, p.api_name),
    )
    for prop in numeric:
        for suffix, operation in (("合计", "sum"), ("平均值", "avg")):
            question = f"{prop.display_name}{suffix}"
            if scope_operation(question, properties) != (operation, prop.api_name):
                question = f"{prop.api_name}{suffix}"
            if scope_operation(question, properties) == (operation, prop.api_name):
                questions.append(question)
        if len(questions) > 1:
            break
    return questions[:3]


async def scoped_summary(session, viewer, ctx, scope, question):
    code = scope.single.kind if scope.single else scope.kind
    if scope.single and scope.single.kind != scope.kind:
        raise ValidationFailed("单个对象与提问范围的对象类型不一致")
    obj, binding = await _bind(session, code, ctx.ver)
    operation = scope_operation(question, obj.properties)
    if operation is None:
        return None
    if binding is None:
        raise NotFound("该对象类型未接入数据")
    op, prop = operation
    if prop is not None and prop not in binding.out:
        raise ValidationFailed("该属性未配置可读取的数值映射")
    body = ExploreIn(**(scope.query or {}))
    binding.check(body.filters, "筛选")
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    await _governance_access(session, viewer, binding, body)
    await enforce(session, viewer, [identity("object", code)] + ([identity("property", code, prop)] if prop else []), "aggregate", unmasked=True)
    stmt = binding.where(await binding.stmt(viewer), body)
    if scope.single:
        stmt = stmt.where(binding.id_col == binding.id_value(scope.single.id))
    elif scope.ids is not None:
        stmt = stmt.where(binding.id_col.in_([binding.id_value(value) for value in scope.ids]))
    elif scope.filter is not None and not scope.query:
        raise ValidationFailed("通用对象范围请使用属性筛选条件")
    rows = stmt.subquery()
    value = (
        func.count()
        if op == "count"
        else {"sum": func.sum, "avg": func.avg, "min": func.min, "max": func.max}[op](rows.c[prop])
    )
    async with binding.read(session) as reader:
        count, result = (await reader.execute(select(func.count(), value).select_from(rows))).one()
    label = "对象数量" if op == "count" else question
    text = (
        f"当前可见的{obj.display_name}共 {count} 个。"
        if op == "count"
        else (
            f"当前可见的{obj.display_name}共 {count} 个，{label}："
            f"{_out(result) if result is not None else '暂无数据'}。"
        )
    )
    return {
        "text": text,
        "basis": "当前授权实例范围的直接汇总"
        + (f" · 定义版本 {ctx.ver}" if ctx.ver else "")
        + " · 未套用指标口径",
        "rows": [],
    }


_SCOPED_AI_PROMPT = """你是仁谷本体原生范围问答助手。请严格基于提供的「当前授权对象范围实测数据」回答用户问题。
要求：
1. 只输出一个合法 JSON 对象，格式严格为：
{"text": "直接清晰的中文回答（引用真实数值、状态或关联对象，严禁编造数据）", "rowsTitle": "重点关联或样本对象", "rows": [{"kind": "对象类型id", "id": "对象主键值", "name": "对象标题", "note": "中文简注", "value": "关键数值或状态"}]}
2. text 必须使用纯粹自然的业务中文（对象中文名、属性中文名），严禁暴露底层英文 API 编码或 snake_case 字段名（业务单号正常保留）。
3. rows 最多返回 6 条与回答最相关的真实对象，其 kind 与 id 必须严格来自输入上下文中的 candidateRefs，严禁自造编号；无需列举对象时 rows 传 []。"""


async def scoped_ai_answer(session, user, viewer, ctx, scope, question: str) -> dict[str, Any] | None:
    """Ontology-grounded natural-language scoped Q&A when QA LLM runtime is active."""
    if not question or ctx.ver:
        return None
    from app.modules.admin.model_settings import load_model_runtime
    from app.modules.qa.llm import DashScopeLLM

    try:
        runtime = await load_model_runtime(session, "qa")
    except AppError:
        return None
    if (
        not runtime
        or not runtime.value.enabled
        or not runtime.api_key
        or not runtime.api_key.get_secret_value()
    ):
        return None

    code = scope.single.kind if scope.single else scope.kind
    if scope.single and scope.single.kind != scope.kind:
        raise ValidationFailed("单个对象与提问范围的对象类型不一致")
    obj, binding = await _bind(session, code, ctx.ver)
    if binding is None:
        return None

    if scope.query is not None:
        body = ExploreIn(**scope.query)
    elif scope.filter is not None and not scope.single and scope.ids is None:
        body = ExploreIn(kw=scope.filter.kw, filters=scope.filter.facets)
    else:
        body = ExploreIn()

    binding.check(body.filters, "筛选")
    await _governance_access(session, viewer, binding, body, operation="read")
    stmt = binding.where(await binding.stmt(viewer), body)
    if scope.single:
        stmt = stmt.where(binding.id_col == binding.id_value(scope.single.id))
    elif scope.ids is not None:
        uniq = list(dict.fromkeys(scope.ids))
        stmt = stmt.where(binding.id_col.in_([binding.id_value(v) for v in uniq]) if uniq else false())

    ordered = stmt if getattr(binding.source, "is_elasticsearch", False) else stmt.order_by(binding.id_col)
    sub = stmt.order_by(None).subquery()

    numeric_props = [
        p for k, p in binding.props.items() if k in binding.out and p.data_type in NUMERIC
    ][:5]
    enum_props = [
        p
        for k, p in binding.props.items()
        if k in binding.out and p.data_type == "string" and flags(p)["filterable"]
    ][:4]

    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    allowed_num = []
    for p in numeric_props:
        try:
            await enforce(session, viewer, [identity("object", code), identity("property", code, p.api_name)], "aggregate", unmasked=True)
            allowed_num.append(p)
        except AppError:
            continue

    agg_stats: dict[str, dict[str, Any]] = {}
    enum_dist: dict[str, list[dict[str, Any]]] = {}
    async with binding.read(session) as reader:
        total_count = int((await reader.execute(select(func.count()).select_from(sub))).scalar_one())
        if total_count == 0:
            return {
                "text": f"当前筛选与数据权限范围内暂无匹配的「{obj.display_name}」记录。",
                "basis": f"范围：{scope.label or obj.display_name} · 已按行级权限过滤（0 条可见记录）",
                "rows": [],
            }
        sample_mappings = (await reader.execute(ordered.limit(20))).mappings().all()
        if total_count > 1 and allowed_num:
            agg_cols = []
            for p in allowed_num:
                c = sub.c[p.api_name]
                agg_cols.extend([func.sum(c), func.avg(c), func.min(c), func.max(c)])
            agg_row = (await reader.execute(select(*agg_cols).select_from(sub))).one()
            for idx, p in enumerate(allowed_num):
                s_val, a_val, min_v, max_v = agg_row[idx * 4 : (idx + 1) * 4]
                agg_stats[p.display_name] = {
                    "合计": _out(s_val, p.data_type),
                    "均值": _out(a_val, p.data_type),
                    "最小值": _out(min_v, p.data_type),
                    "最大值": _out(max_v, p.data_type),
                }
        if total_count > 1 and enum_props and not getattr(binding.source, "is_elasticsearch", False):
            for p in enum_props:
                c = sub.c[p.api_name]
                dist_rows = (
                    await reader.execute(
                        select(c, func.count().label("cnt"))
                        .select_from(sub)
                        .where(c.is_not(None))
                        .group_by(c)
                        .order_by(func.count().desc())
                        .limit(8)
                    )
                ).all()
                if dist_rows:
                    enum_dist[p.display_name] = [
                        {"取值": str(_out(val, p.data_type)), "数量": int(cnt)} for val, cnt in dist_rows
                    ]

    safe_samples = [await _safe_item(session, viewer, binding, r) for r in sample_mappings]
    valid_refs: dict[tuple[str, str], str] = {}
    labeled_samples = []
    for item in safe_samples:
        valid_refs[(code, str(item["id"]))] = str(item["title"])
        labeled_samples.append(
            {
                "主键": item["id"],
                "标题": item["title"],
                "属性": {
                    svc.humanize_prop_label(k, binding.props[k].display_name) if k in binding.props else k: v
                    for k, v in (item.get("values") or {}).items()
                    if v is not None and v != ""
                },
            }
        )

    related_summary = []
    single_target_id = (
        scope.single.id
        if scope.single
        else (str(safe_samples[0]["id"]) if total_count == 1 and safe_samples else None)
    )
    if single_target_id:
        try:
            rel_groups = await explore_related(
                code, single_target_id, session, user, ctx, link=None, page=1, size=6
            )
            for g in rel_groups:
                if g.get("items"):
                    for ri in g["items"]:
                        valid_refs[(g["other"], str(ri["id"]))] = str(ri["title"])
                related_summary.append(
                    {
                        "关系名称": g["label"],
                        "关联对象类型": g["other"],
                        "关联总数": g["total"],
                        "状态": g["state"],
                        "前几项实例": [
                            {
                                "kind": g["other"],
                                "id": ri["id"],
                                "标题": ri["title"],
                                "属性": {
                                    svc.humanize_prop_label(rk, rk): rv
                                    for rk, rv in (ri.get("values") or {}).items()
                                    if rv is not None and rv != ""
                                },
                            }
                            for ri in (g.get("items") or [])[:6]
                        ],
                    }
                )
        except Exception:
            pass

    import json

    context_payload = {
        "question": question,
        "objectType": {"id": code, "name": obj.display_name, "description": obj.description or ""},
        "scopeLabel": scope.label or obj.display_name,
        "conditions": list(scope.conds or []),
        "totalAuthorizedCount": total_count,
        "numericAggregates": agg_stats,
        "categoryDistributions": enum_dist,
        "instances": labeled_samples,
        "relatedObjects": related_summary,
        "candidateRefs": [
            {"kind": rk, "id": rid, "name": rname} for (rk, rid), rname in list(valid_refs.items())[:24]
        ],
    }

    llm = DashScopeLLM(
        runtime.api_key.get_secret_value(),
        runtime.value.model,
        runtime.value.base_url,
        min(float(runtime.value.timeout_sec or 30), 25.0),
    )
    try:
        raw_reply = await llm.generate_json(
            [
                {"role": "system", "content": _SCOPED_AI_PROMPT},
                {"role": "user", "content": json.dumps(context_payload, ensure_ascii=False, default=str)},
            ]
        )
        cleaned = str(raw_reply or "").strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3].strip()
        parsed = json.loads(cleaned)
    except Exception:
        return None
    finally:
        await llm._client.close()

    if not isinstance(parsed, dict) or not str(parsed.get("text") or "").strip():
        return None

    out_rows = []
    for r_item in parsed.get("rows") or []:
        if not isinstance(r_item, dict):
            continue
        rk = str(r_item.get("kind") or code).strip()
        rid = str(r_item.get("id") or "").strip()
        if (rk, rid) not in valid_refs:
            continue
        out_rows.append(
            {
                "kind": rk,
                "id": rid,
                "name": str(r_item.get("name") or valid_refs[(rk, rid)]),
                "note": str(r_item.get("note") or ""),
                "value": str(r_item.get("value") or ""),
            }
        )
        if len(out_rows) >= 6:
            break

    cond_suffix = f" · {'、'.join(scope.conds)}" if scope.conds else ""
    basis = (
        f"范围：{scope.label or obj.display_name}{cond_suffix} · 共 {total_count} 个可见对象"
        + ("（含已发布关联关系实测）" if related_summary else "")
        + " · 已按当前账号行级与字段权限核验"
    )
    return {
        "text": str(parsed["text"]).strip(),
        "basis": basis,
        "rowsTitle": str(parsed.get("rowsTitle") or "相关对象") if out_rows else None,
        "rows": out_rows,
    }


@explore.get("/search/global", summary="BE-3 全局语义聚合搜索（1次HTTP覆盖定义与实例）")
async def global_search(
    q: str = Query("", max_length=100),
    limit: int = Query(12, ge=1, le=40),
    session: SessionDep = None,  # type: ignore[assignment]
    user: CurrentUserDep = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Single-request global search across authorized ontology definitions (objects, metrics, actions, functions, relations, pages)."""
    from app.modules.static.capabilities import capabilities

    term = (q or "").strip().casefold()
    cap = await capabilities(session, user)
    hits: list[dict[str, Any]] = []

    def _score(name: str, code: str, desc: str, kind_hints: str = "") -> int:
        if not term:
            return 10
        nl, cl, dl, kl = name.casefold(), code.casefold(), desc.casefold(), kind_hints.casefold()
        if term == nl or term == cl:
            return 100
        if nl.startswith(term) or cl.startswith(term):
            return 80
        if term in nl or term in cl:
            return 60
        if kl and term in kl:
            return 45
        if term in dl:
            return 30
        return 0

    for obj in cap.get("objects") or []:
        sc = _score(
            obj.get("name", ""),
            obj.get("id", "") + " " + obj.get("api", ""),
            obj.get("description", ""),
            "对象 对象类型 实体 object",
        )
        if sc:
            hits.append({
                "kind": "object",
                "kindLabel": "对象类型",
                "id": obj["id"],
                "title": obj.get("name") or obj["id"],
                "subtitle": obj.get("api") or "",
                "route": {"path": "/build/ontology/object-types", "query": {"type": obj["id"]}},
                "score": sc,
            })
    for m in cap.get("metrics") or []:
        sc = _score(m.get("name", ""), m.get("id", ""), m.get("description", ""), "指标 业务指标 口径 指标体系 metric kpi")
        if sc:
            hits.append({
                "kind": "metric",
                "kindLabel": "业务指标",
                "id": m["id"],
                "title": m.get("name") or m["id"],
                "subtitle": m.get("version") or "",
                "route": {"path": "/build/ontology/metrics", "query": {"metric": m["id"]}},
                "score": sc,
            })
    for a in cap.get("actions") or []:
        sc = _score(
            a.get("name", ""),
            a.get("id", "") + " " + (a.get("api") or ""),
            a.get("description", ""),
            "动作 动作类型 操作 action",
        )
        if sc:
            hits.append({
                "kind": "action",
                "kindLabel": "动作类型",
                "id": a["id"],
                "title": a.get("name") or a["id"],
                "subtitle": a.get("object") or "",
                "route": {"path": "/build/ontology/action-types", "query": {"action": a["id"]}},
                "score": sc,
            })
    for fn in cap.get("functions") or []:
        sc = _score(
            fn.get("title") or fn.get("name", ""),
            fn.get("id", ""),
            fn.get("description", "") + " " + (fn.get("aiUsageHint") or ""),
            "函数 计算函数 逻辑流 模型函数 function",
        )
        if sc:
            hits.append({
                "kind": "function",
                "kindLabel": "计算函数",
                "id": fn["id"],
                "title": fn.get("title") or fn.get("name") or fn["id"],
                "subtitle": fn.get("runtimeMode") or "local",
                "route": {"path": "/build/ontology/functions", "query": {"fn": fn["id"]}},
                "score": sc,
            })
    for rel in cap.get("relations") or []:
        sc = _score(rel.get("name", ""), rel.get("id", ""), rel.get("description", ""), "关系 关系类型 关联 指针 relation link")
        if sc:
            hits.append({
                "kind": "relation",
                "kindLabel": "关系类型",
                "id": rel["id"],
                "title": rel.get("name") or rel["id"],
                "subtitle": f"{rel.get('from', '')} → {rel.get('to', '')}",
                "route": {"path": "/build/ontology/link-types", "query": {"link": rel["id"]}},
                "score": sc,
            })
    for conn in cap.get("connectors") or []:
        sc = _score(
            conn.get("name") or conn.get("operationCode") or "",
            f"{conn.get('systemCode', '')} {conn.get('operationCode', '')} {conn.get('protocol', '')}",
            conn.get("aiUsageHint") or conn.get("description") or "",
            "连接器 外部系统 协议 mcp 知识图谱 消息队列 connector external",
        )
        if sc:
            cid = f"{conn.get('systemCode', '')}:{conn.get('operationCode', '')}"
            hits.append({
                "kind": "connector",
                "kindLabel": "外部连接器",
                "id": cid,
                "title": conn.get("name") or cid,
                "subtitle": f"{conn.get('protocol', 'http_rest')} · {conn.get('systemCode', '')}",
                "route": {"path": "/build/data/external", "query": {"sys": conn.get("systemCode") or ""}},
                "score": sc,
            })

    # Search authorized published/owned QaPage titles (intersection of owner + shared pages)
    try:
        from app.core.schema_probe import relation_exists
        from app.modules.admin.models import SysUser
        from app.modules.qa.models import QaPage, ShareMode
        from app.modules.qa.repo import PageRepo

        check_func(user, "qa-pages", "view")
        if await relation_exists(session, "public.qa_page"):
            async with session.begin_nested():
                viewer_row = await session.scalar(select(SysUser).where(SysUser.code == user.id))
                if viewer_row is not None:
                    repo = PageRepo(session)
                    vis = repo.visible_clause(viewer_row.id, getattr(viewer_row, "dept", None), include_shared=True)
                    page_stmt = select(QaPage).where(vis).order_by(QaPage.updated_at.desc()).limit(50)
                    for pg in (await session.scalars(page_stmt)).all():
                        sc = _score(
                            pg.name or "",
                            pg.code or "",
                            f"{pg.scope or ''} {pg.source_ref or ''}",
                            "页面 报告 看板 操作页 page workshop",
                        )
                        if sc:
                            hits.append({
                                "kind": "page",
                                "kindLabel": "分析页面" if not pg.workshop else "操作页面",
                                "id": pg.code,
                                "title": pg.name or pg.code,
                                "subtitle": (
                                    "共享页面" if pg.share_mode != ShareMode.private and pg.owner_id != viewer_row.id else "我的页面"
                                ),
                                "route": {
                                    "path": "/use/qa/pages",
                                    "query": {"workshop": pg.code} if pg.workshop else {"page_id": pg.code},
                                },
                                "score": sc,
                            })
    except Exception:
        pass

    # Search Top-N matching business object instances when len(term) >= 2 (strictly under RLS + governance masking, fail-soft)
    raw_q = (q or "").strip()
    if len(term) >= 2:
        try:
            check_func(user, "object-search", "view")
            can_search_instances = True
        except AppError:
            can_search_instances = False
        if can_search_instances:
            obj_candidates = list(cap.get("objects") or [])
            obj_candidates.sort(key=lambda o: (0 if o.get("dataReady") else 1, str(o.get("id") or "")))
            queried_types = 0
            search_deadline = time.monotonic() + 2.0
            for obj_meta in obj_candidates:
                if queried_types >= 3 or time.monotonic() >= search_deadline:
                    break
                obj_code = str(obj_meta.get("id") or "").strip()
                obj_name = str(obj_meta.get("name") or obj_code)
                if not obj_code:
                    continue
                try:
                    rem = max(0.15, min(0.8, search_deadline - time.monotonic()))
                    async with asyncio.timeout(rem):
                        async with session.begin_nested():
                            t_obj, bd = await _bind(session, obj_code, allow_dm=True)
                            if bd is None:
                                continue
                            await _governance_access(session, user, bd)
                            queried_types += 1
                            mini = ExploreIn(kw=raw_q, size=3, page=1, with_facets=False)
                            base_stmt = await bd.stmt(user)
                            if any(flags(bd.props[k])["searchable"] for k in bd.out):
                                q_stmt = bd.where(base_stmt, mini)
                            else:
                                primary = primary_property(t_obj)
                                q_stmt = await keyword_fallback(
                                    session,
                                    user,
                                    base_stmt,
                                    bd,
                                    primary.api_name if primary is not None else "",
                                    raw_q,
                                )
                            async with bd.read(session) as reader:
                                rows = (await reader.execute(q_stmt.limit(3))).mappings().all()
                            for row in rows:
                                safe = await _safe_item(session, user, bd, row)
                                title_l = str(safe["title"]).casefold()
                                id_l = str(safe["id"]).casefold()
                                inst_score = 72 if (term == title_l or term == id_l) else 55
                                inst_query: dict[str, str] = {"type": obj_code, "id": str(safe["id"])}
                                oid_val = getattr(user, "ontology_id", None) or (
                                    session.info.get("ontology_id") if session is not None else None
                                )
                                if oid_val:
                                    inst_query["ontology"] = str(oid_val)
                                hits.append({
                                    "kind": "instance",
                                    "kindLabel": f"实例 · {obj_name}",
                                    "id": f"{obj_code}:{safe['id']}",
                                    "objectType": obj_code,
                                    "instanceId": safe["id"],
                                    "title": safe["title"],
                                    "subtitle": f"{obj_name} · {safe['id']}",
                                    "route": {
                                        "path": "/use/objects/detail",
                                        "query": inst_query,
                                    },
                                    "score": inst_score,
                                })
                except Exception:
                    continue

    hits.sort(key=lambda item: (-item["score"], item["title"]))
    for h in hits:
        h.pop("score", None)
    return {"query": q, "items": hits[:limit], "total": len(hits)}
