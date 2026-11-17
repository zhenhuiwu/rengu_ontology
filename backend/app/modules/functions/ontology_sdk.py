"""Controlled Ontology Context SDK (`ont`) injected into Python Functions on Objects."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from app.common import source_read
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, NotFound

MAX_SDK_QUERIES = 16
MAX_SDK_ROWS = 200
MAX_BATCH_EDITS = 32


def _sdk_error(message: str, code: str = "FUNCTION_SDK_INVALID", status_code: int = 422) -> AppError:
    return AppError(message, code=code, status_code=status_code)


def _require_nonempty_str(value: Any, label: str) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or "\x00" in value:
        raise _sdk_error(f"{label}须为 1–128 字符的非空文本")
    return value.strip()


def _project_fields(values: dict[str, Any], properties: list[str] | None) -> dict[str, Any]:
    if not properties:
        return values
    allowed = {str(p).strip() for p in properties if isinstance(p, str) and p.strip()}
    return {k: v for k, v in values.items() if k in allowed or k in ("__id__", "__title__", "id")}


def _normalize_filters(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        normalized: dict[str, Any] = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not key.strip():
                raise _sdk_error("筛选字段名须为非空文本")
            if isinstance(value, list):
                normalized[key] = value
            elif isinstance(value, dict) and set(value) <= {"min", "max"} and value:
                normalized[key] = value
            elif value is None or isinstance(value, str | int | float | bool):
                normalized[key] = [value]
            else:
                raise _sdk_error(f"筛选字段 {key} 取值格式不受支持")
        return normalized
    if isinstance(raw, list):
        normalized = {}
        for item in raw:
            if not isinstance(item, dict) or not isinstance(item.get("field"), str):
                raise _sdk_error("筛选条件列表项须包含 field 字段")
            field = item["field"].strip()
            op = str(item.get("op") or "eq").strip().lower()
            val = item.get("value")
            if op == "eq":
                normalized[field] = [val]
            elif op == "in" and isinstance(val, list):
                normalized[field] = val
            elif op in ("gte", "gt"):
                prev = normalized.get(field)
                normalized[field] = {**(prev if isinstance(prev, dict) else {}), "min": val}
            elif op in ("lte", "lt"):
                prev = normalized.get(field)
                normalized[field] = {**(prev if isinstance(prev, dict) else {}), "max": val}
            elif op == "between" and isinstance(val, list | tuple) and len(val) == 2:
                normalized[field] = {"min": val[0], "max": val[1]}
            else:
                raise _sdk_error(f"不支持的筛选操作符：{op}")
        return normalized
    raise _sdk_error("filters 须为字段字典或筛选条件数组")


class OntologyEditBuilder:
    """Pure, deterministic builder producing Action-compatible ontology edit descriptors."""

    __slots__ = ()

    def create(
        self,
        object_type: str,
        values: dict[str, Any],
        target_id: str | int | None = None,
    ) -> dict[str, Any]:
        obj = _require_nonempty_str(object_type, "新建对象类型")
        if not isinstance(values, dict) or not 1 <= len(values) <= 20:
            raise _sdk_error("新建对象属性映射须为 1–20 个字段的字典")
        out: dict[str, Any] = {"op": "新建", "obj": obj, "values": dict(values)}
        if target_id is not None:
            out["target"] = _require_nonempty_str(target_id, "新建模板对象编号")
        return out

    def modify(
        self,
        object_type: str,
        target_id: str | int,
        values: dict[str, Any],
        lock_version: int | None = None,
    ) -> dict[str, Any]:
        obj = _require_nonempty_str(object_type, "修改对象类型")
        tid = _require_nonempty_str(target_id, "修改目标对象编号")
        if not isinstance(values, dict) or not 1 <= len(values) <= 20:
            raise _sdk_error("修改对象属性映射须为 1–20 个字段的字典")
        out: dict[str, Any] = {"op": "修改", "obj": obj, "target": tid, "values": dict(values)}
        if lock_version is not None:
            if type(lock_version) is not int or lock_version < 1:
                raise _sdk_error("lock_version 须为正整数")
            out["lockVersion"] = lock_version
        return out

    def delete(
        self,
        object_type: str,
        target_id: str | int,
        lock_version: int | None = None,
    ) -> dict[str, Any]:
        obj = _require_nonempty_str(object_type, "删除对象类型")
        tid = _require_nonempty_str(target_id, "删除目标对象编号")
        out: dict[str, Any] = {"op": "删除", "obj": obj, "target": tid}
        if lock_version is not None:
            if type(lock_version) is not int or lock_version < 1:
                raise _sdk_error("lock_version 须为正整数")
            out["lockVersion"] = lock_version
        return out

    def link(self, link_type: str, from_id: str | int, to_id: str | int) -> dict[str, Any]:
        rel = _require_nonempty_str(link_type, "关联关系类型")
        src = _require_nonempty_str(from_id, "关联发起对象编号")
        dst = _require_nonempty_str(to_id, "关联目标对象编号")
        return {"op": "关联", "obj": rel, "from": src, "to": dst}

    def unlink(self, link_type: str, from_id: str | int, to_id: str | int) -> dict[str, Any]:
        rel = _require_nonempty_str(link_type, "解绑关系类型")
        src = _require_nonempty_str(from_id, "解绑发起对象编号")
        dst = _require_nonempty_str(to_id, "解绑目标对象编号")
        return {"op": "解绑", "obj": rel, "from": src, "to": dst}

    def batch(self, *edits: Any) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for entry in edits:
            if isinstance(entry, list | tuple):
                items.extend(entry)
            else:
                items.append(entry)
        if not 1 <= len(items) <= MAX_BATCH_EDITS:
            raise _sdk_error(f"单次编辑批须包含 1–{MAX_BATCH_EDITS} 条操作")
        for item in items:
            if not isinstance(item, dict) or item.get("op") not in ("新建", "修改", "删除", "关联", "解绑"):
                raise _sdk_error("编辑批中存在无效的操作项")
        return {"edits": items}


class OntologySdk:
    """Read-only Ontology query & edit-builder context (`ont`) scoped to workspace and user."""

    def __init__(
        self,
        session: Any = None,
        user: Any = None,
        *,
        max_queries: int = MAX_SDK_QUERIES,
        max_rows: int = MAX_SDK_ROWS,
    ) -> None:
        self._session = session
        self._user = user
        self._max_queries = max_queries
        self._max_rows = max_rows
        self._queries = 0
        self.edit = OntologyEditBuilder()

    def _require_db(self) -> tuple[Any, Any]:
        if self._session is None or self._user is None:
            raise _sdk_error(
                "当前上下文未绑定本体数据会话，无法在纯预演中读取本体实例",
                code="FUNCTION_ONTOLOGY_CONTEXT_UNAVAILABLE",
            )
        from app.modules.qa.object_source import check_object_read

        check_object_read(self._user)
        if self._queries >= self._max_queries:
            raise _sdk_error(
                f"单次函数最多执行 {self._max_queries} 次本体读取查询",
                code="FUNCTION_SDK_LIMIT",
            )
        self._queries += 1
        return self._session, self._user

    async def _resolve_object_code(self, identity: str) -> str:
        from app.modules.static.models import ObjectStatus, ObjectType

        session = self._session
        oid = require_ontology_id(session)
        name = _require_nonempty_str(identity, "对象类型")
        rows = list(
            await session.scalars(
                select(ObjectType).where(
                    ObjectType.ontology_id == oid,
                    ObjectType.status == ObjectStatus.published,
                    (ObjectType.code == name)
                    | (ObjectType.api_name == name)
                    | (ObjectType.display_name == name),
                )
            )
        )
        if not rows:
            raise _sdk_error(f"未找到已发布的对象类型：{name}", code="FUNCTION_OBJECT_NOT_FOUND")
        exact = [r for r in rows if r.code == name] or [r for r in rows if r.api_name == name] or rows
        if len(exact) > 1:
            raise _sdk_error(f"对象类型标识不唯一，请使用编码：{name}", code="FUNCTION_OBJECT_AMBIGUOUS")
        return exact[0].code

    def _record_read(self, bd: Any) -> None:
        from app.modules.qa.explore_api import _read_source_metadata

        meta = _read_source_metadata(bd)
        if meta and self._session is not None:
            source_read.record(self._session, [meta])

    async def _format_row(
        self, bd: Any, row: Any, properties: list[str] | None = None
    ) -> dict[str, Any]:
        from app.modules.qa.explore_api import _safe_item

        safe = await _safe_item(self._session, self._user, bd, row)
        merged: dict[str, Any] = dict(safe["values"])
        merged.setdefault("id", safe["id"])
        merged["__id__"] = safe["id"]
        merged["__title__"] = safe["title"]
        return _project_fields(merged, properties)

    async def get_object(
        self,
        object_type: str,
        object_id: str | int,
        properties: list[str] | None = None,
    ) -> dict[str, Any] | None:
        session, user = self._require_db()
        from app.modules.qa.explore_api import _bind, _governance_access
        from app.modules.static.explorer import scalar_filter

        code = await self._resolve_object_code(object_type)
        pk_val = _require_nonempty_str(object_id, "对象主键值")
        _, bd = await _bind(session, code, None)
        if bd is None:
            raise _sdk_error(f"对象「{code}」尚未配置数据读取绑定", code="DATA_NOT_CONFIGURED")
        await _governance_access(session, user, bd)
        stmt = (await bd.stmt(user)).where(
            bd.id_col == scalar_filter(bd.id_col, pk_val, bd.pk)
        ).limit(1)
        async with bd.read(session) as reader:
            row = (await reader.execute(stmt)).mappings().first()
        self._record_read(bd)
        if row is None:
            return None
        return await self._format_row(bd, row, properties)

    async def query_objects(
        self,
        object_type: str,
        filters: dict[str, Any] | list[dict[str, Any]] | None = None,
        kw: str = "",
        sort: str | None = None,
        limit: int = 50,
        properties: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        session, user = self._require_db()
        from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access, _object_order

        if type(limit) is not int or limit < 1:
            raise _sdk_error("查询条数 limit 须为正整数")
        capped = min(limit, self._max_rows)
        code = await self._resolve_object_code(object_type)
        _, bd = await _bind(session, code, None)
        if bd is None:
            raise _sdk_error(f"对象「{code}」尚未配置数据读取绑定", code="DATA_NOT_CONFIGURED")
        norm_filters = _normalize_filters(filters)
        body = ExploreIn(
            kw=str(kw or "")[:100],
            filters=norm_filters,
            sort=sort if isinstance(sort, str) and sort.strip() else None,
            page=1,
            size=capped,
            with_facets=False,
        )
        bd.check(body.filters, "筛选")
        if body.sort:
            bd.check([body.sort.removeprefix("-")], "排序")
        await _governance_access(session, user, bd, body)
        stmt = _object_order(bd.where(await bd.stmt(user), body), bd, body.sort).limit(capped)
        async with bd.read(session) as reader:
            rows = (await reader.execute(stmt)).mappings().all()
        self._record_read(bd)
        return [await self._format_row(bd, r, properties) for r in rows]

    async def count_objects(
        self,
        object_type: str,
        filters: dict[str, Any] | list[dict[str, Any]] | None = None,
        kw: str = "",
    ) -> int:
        session, user = self._require_db()
        from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access

        code = await self._resolve_object_code(object_type)
        _, bd = await _bind(session, code, None)
        if bd is None:
            raise _sdk_error(f"对象「{code}」尚未配置数据读取绑定", code="DATA_NOT_CONFIGURED")
        norm_filters = _normalize_filters(filters)
        body = ExploreIn(
            kw=str(kw or "")[:100],
            filters=norm_filters,
            page=1,
            size=1,
            with_facets=False,
        )
        bd.check(body.filters, "筛选")
        await _governance_access(session, user, bd, body)
        stmt = bd.where(await bd.stmt(user), body)
        async with bd.read(session) as reader:
            total = (
                await reader.execute(select(func.count()).select_from(stmt.with_only_columns(bd.id_col).order_by(None).subquery()))
            ).scalar_one()
        self._record_read(bd)
        return int(total or 0)

    async def get_links(
        self,
        object_type: str,
        object_id: str | int,
        link_type: str | None = None,
        direction: str = "both",
        limit: int = 50,
        properties: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        session, user = self._require_db()
        from app.modules.qa.explore_api import _bind, _governance_access
        from app.modules.static.explorer import scalar_filter
        from app.modules.static.models import DefStatus, LinkType

        if direction not in ("both", "forward", "reverse"):
            raise _sdk_error("direction 仅支持 both / forward / reverse")
        if type(limit) is not int or limit < 1:
            raise _sdk_error("limit 须为正整数")
        capped = min(limit, self._max_rows)
        code = await self._resolve_object_code(object_type)
        pk_val = _require_nonempty_str(object_id, "对象主键值")
        _, source_bd = await _bind(session, code, None)
        if source_bd is None:
            raise _sdk_error(f"对象「{code}」尚未配置数据读取绑定", code="DATA_NOT_CONFIGURED")
        await _governance_access(session, user, source_bd)
        origin_stmt = (await source_bd.stmt(user)).where(
            source_bd.id_col == scalar_filter(source_bd.id_col, pk_val, source_bd.pk)
        ).limit(1)
        async with source_bd.read(session) as reader:
            origin = (await reader.execute(origin_stmt)).mappings().first()
        self._record_read(source_bd)
        if origin is None:
            return []

        oid = require_ontology_id(session)
        links = list(
            await session.scalars(
                select(LinkType).where(
                    LinkType.ontology_id == oid,
                    LinkType.status == DefStatus.published,
                    (LinkType.from_code == code) | (LinkType.to_code == code),
                ).order_by(LinkType.seq, LinkType.id)
            )
        )
        if link_type is not None:
            wanted = _require_nonempty_str(link_type, "关系类型")
            links = [
                row for row in links
                if wanted in (row.code, row.api_name, row.display_name, row.reverse_name)
            ]
            if not links:
                raise _sdk_error(f"未找到与对象「{code}」相连的已发布关系：{wanted}", code="FUNCTION_LINK_NOT_FOUND")

        results: list[dict[str, Any]] = []
        for rel in links:
            if len(results) >= capped:
                break
            is_self = rel.from_code == code and rel.to_code == code
            dirs: list[bool] = []
            if is_self:
                if direction in ("both", "forward"):
                    dirs.append(True)
                if direction in ("both", "reverse") and (rel.from_prop != rel.to_prop or direction == "reverse"):
                    dirs.append(False)
            else:
                if rel.from_code == code and direction in ("both", "forward"):
                    dirs.append(True)
                if rel.to_code == code and direction in ("both", "reverse"):
                    dirs.append(False)

            for forward in dirs:
                remaining = capped - len(results)
                if remaining <= 0:
                    break
                other_code = rel.to_code if forward else rel.from_code
                local_key = rel.from_prop if forward else rel.to_prop
                remote_key = rel.to_prop if forward else rel.from_prop
                try:
                    _, target_bd = await _bind(session, other_code, None)
                except NotFound:
                    target_bd = None
                if target_bd is None:
                    continue
                await _governance_access(session, user, target_bd)

                if rel.via_table:
                    try:
                        _, via_bd = await _bind(session, rel.via_table, None)
                    except NotFound:
                        via_bd = None
                    src_pk = local_key or getattr(source_bd, "pk", None)
                    dst_pk = remote_key or getattr(target_bd, "pk", None)
                    if via_bd is None or not src_pk or not dst_pk or src_pk not in source_bd.out or dst_pk not in target_bd.out:
                        continue
                    from_side = rel.from_code if forward else rel.to_code
                    to_side = rel.to_code if forward else rel.from_code
                    via_in = next((k for k in (local_key, src_pk, f"{from_side}_id") if k and k in via_bd.out and k in via_bd.cols), None)
                    via_out = next((k for k in (remote_key, dst_pk, f"{to_side}_id") if k and k in via_bd.out and k in via_bd.cols and k != via_in), None)
                    origin_val = origin.get(src_pk)
                    if not via_in or not via_out or origin_val is None:
                        continue
                    await _governance_access(session, user, via_bd)
                    via_stmt = (await via_bd.stmt(user)).with_only_columns(via_bd.cols[via_out]).where(
                        via_bd.cols[via_in] == scalar_filter(via_bd.cols[via_in], origin_val, via_in)
                    ).distinct().limit(500)
                    async with via_bd.read(session) as via_reader:
                        bridge_vals = [v for v in (await via_reader.execute(via_stmt)).scalars().all() if v is not None]
                    self._record_read(via_bd)
                    if not bridge_vals:
                        continue
                    stmt = (await target_bd.stmt(user)).where(
                        target_bd.cols[dst_pk].in_([scalar_filter(target_bd.cols[dst_pk], v, dst_pk) for v in bridge_vals])
                    )
                else:
                    if local_key not in source_bd.out or remote_key not in target_bd.out:
                        continue
                    local_val = origin.get(local_key)
                    if local_val is None:
                        continue
                    stmt = (await target_bd.stmt(user)).where(
                        target_bd.cols[remote_key] == scalar_filter(target_bd.cols[remote_key], local_val, remote_key)
                    )

                if not getattr(target_bd.source, "is_elasticsearch", False):
                    stmt = stmt.order_by(target_bd.id_col)
                async with target_bd.read(session) as reader:
                    rows = (await reader.execute(stmt.limit(remaining))).mappings().all()
                self._record_read(target_bd)
                for r in rows:
                    item = await self._format_row(target_bd, r, properties)
                    if link_type is not None:
                        results.append(item)
                    else:
                        results.append({
                            "link": rel.code,
                            "direction": "forward" if forward else "reverse",
                            "objectType": other_code,
                            "object": item,
                        })
        return results
