"""Controlled Ontology Context SDK (`ont`) injected into Python Functions on Objects."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from app.common import source_read
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Forbidden, NotFound

MAX_SDK_QUERIES = 24
MAX_SDK_ROWS = 200
MAX_BATCH_EDITS = 32
MAX_FN_COMPOSE_DEPTH = 4
MAX_MODEL_BATCH_ITEMS = 20

_OP_TO_OPERATION = {
    "新建": "create",
    "修改": "modify",
    "删除": "delete",
    "关联": "link",
    "解绑": "unlink",
}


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

    __slots__ = ("_recorder", "_seen_ids")

    def __init__(self, recorder: list[dict[str, Any]] | None = None) -> None:
        self._recorder = recorder
        self._seen_ids: set[int] = set()

    def _record(self, desc: dict[str, Any]) -> dict[str, Any]:
        if self._recorder is not None and id(desc) not in self._seen_ids:
            self._seen_ids.add(id(desc))
            self._recorder.append(dict(desc))
        return desc

    def __call__(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Allow direct `ont.edit(...)` calls (e.g. `ont.edit("Asset", "A1", {...})` or `ont.edit("create", ...)`)."""
        if len(args) == 1 and not kwargs and isinstance(args[0], dict):
            desc = dict(args[0])
            if desc.get("op") not in _OP_TO_OPERATION:
                raise _sdk_error("无效的本体编辑操作描述符")
            return self._record(desc)
        op_arg = kwargs.pop("operation", None) or kwargs.pop("op", None)
        if op_arg is None and args and isinstance(args[0], str) and args[0].lower() in (
            "create", "modify", "delete", "link", "unlink", "新建", "修改", "删除", "关联", "解绑",
        ):
            op_arg = args[0]
            args = args[1:]
        norm_op = str(op_arg or "modify").lower()
        if norm_op in ("create", "新建"):
            return self.create(*args, **kwargs)
        if norm_op in ("modify", "修改"):
            return self.modify(*args, **kwargs)
        if norm_op in ("delete", "删除"):
            return self.delete(*args, **kwargs)
        if norm_op in ("link", "关联"):
            return self.link(*args, **kwargs)
        if norm_op in ("unlink", "解绑"):
            return self.unlink(*args, **kwargs)
        raise _sdk_error(f"不支持的本体编辑操作类型：{op_arg}")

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
        return self._record(out)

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
        return self._record(out)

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
        return self._record(out)

    def link(self, link_type: str, from_id: str | int, to_id: str | int) -> dict[str, Any]:
        rel = _require_nonempty_str(link_type, "关联关系类型")
        src = _require_nonempty_str(from_id, "关联发起对象编号")
        dst = _require_nonempty_str(to_id, "关联目标对象编号")
        return self._record({"op": "关联", "obj": rel, "from": src, "to": dst})

    def unlink(self, link_type: str, from_id: str | int, to_id: str | int) -> dict[str, Any]:
        rel = _require_nonempty_str(link_type, "解绑关系类型")
        src = _require_nonempty_str(from_id, "解绑发起对象编号")
        dst = _require_nonempty_str(to_id, "解绑目标对象编号")
        return self._record({"op": "解绑", "obj": rel, "from": src, "to": dst})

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
            self._record(item)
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
        call_stack: tuple[str, ...] = (),
        query_budget: list[int] | None = None,
        dry_run_edits: bool = False,
    ) -> None:
        self._session = session
        self._user = user
        self._max_queries = max_queries
        self._max_rows = max_rows
        self._query_budget = query_budget if query_budget is not None else [0, max_queries]
        self._call_stack = tuple(call_stack)
        self._dry_run_edits = bool(dry_run_edits)
        self._proposed_edits_raw: list[dict[str, Any]] = []
        self.edit = OntologyEditBuilder(self._proposed_edits_raw if self._dry_run_edits else None)

    @property
    def user(self) -> Any:
        return self._user

    @property
    def dry_run_edits(self) -> bool:
        return self._dry_run_edits

    @property
    def proposed_edits_raw(self) -> list[dict[str, Any]]:
        return list(self._proposed_edits_raw)

    @property
    def _queries(self) -> int:
        return self._query_budget[0]

    @_queries.setter
    def _queries(self, value: int) -> None:
        self._query_budget[0] = value

    def _require_sdk_context(self, *, require_object_read: bool = False) -> tuple[Any, Any]:
        if self._session is None or self._user is None:
            raise _sdk_error(
                "当前上下文未绑定本体数据会话，无法在纯预演中读取本体实例",
                code="FUNCTION_ONTOLOGY_CONTEXT_UNAVAILABLE",
            )
        if require_object_read:
            from app.modules.qa.object_source import check_object_read

            check_object_read(self._user)
        limit = min(self._max_queries, self._query_budget[1]) if len(self._query_budget) >= 2 else self._max_queries
        if self._query_budget[0] >= limit:
            raise _sdk_error(
                f"单次函数最多执行 {limit} 次本体读取查询",
                code="FUNCTION_SDK_LIMIT",
            )
        self._query_budget[0] += 1
        return self._session, self._user

    def _require_db(self) -> tuple[Any, Any]:
        return self._require_sdk_context(require_object_read=True)

    async def _enforce_external_egress(self, session: Any, user: Any, target_label: str) -> None:
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity

        resource_id = self._call_stack[-1] if self._call_stack else target_label
        await enforce(session, user, [identity("function", resource_id)], "external", unmasked=True)

    async def _safe_dry_run_read(self, object_type: str | None, object_id: Any) -> dict[str, Any] | None:
        if self._session is None or self._user is None or not object_type or object_id is None:
            return None
        try:
            from app.modules.qa.explore_api import _bind, _governance_access
            from app.modules.static.explorer import scalar_filter

            code = await self._resolve_object_code(str(object_type))
            pk_val = _require_nonempty_str(object_id, "对象主键值")
            _, bd = await _bind(self._session, code, None)
            if bd is None:
                return None
            await _governance_access(self._session, self._user, bd)
            pk_name = self._pk_name(bd)
            stmt = (await bd.stmt(self._user)).where(
                bd.id_col == scalar_filter(bd.id_col, pk_val, pk_name)
            ).limit(1)
            async with bd.read(self._session) as reader:
                row = (await reader.execute(stmt)).mappings().first()
            if row is None:
                return None
            return await self._format_row(bd, row, None)
        except Exception:
            return None

    async def collect_proposed_edits(self, output: Any = None) -> list[dict[str, Any]]:
        """Build structured `[{objectType, objectId, operation, before, after}]` dry-run preview without committing."""
        raw_items: list[dict[str, Any]] = list(self._proposed_edits_raw)
        if not raw_items and isinstance(output, dict):
            if isinstance(output.get("edits"), list):
                raw_items = [
                    dict(item) for item in output["edits"]
                    if isinstance(item, dict) and item.get("op") in _OP_TO_OPERATION
                ]
            elif output.get("op") in _OP_TO_OPERATION:
                raw_items = [dict(output)]

        previews: list[dict[str, Any]] = []
        for desc in raw_items[:MAX_BATCH_EDITS]:
            raw_op = str(desc.get("op") or "")
            operation = _OP_TO_OPERATION.get(raw_op)
            if not operation:
                continue
            obj_type = desc.get("obj")
            if operation == "create":
                obj_id = desc.get("target")
                before = None
                after: Any = dict(desc.get("values") or {})
            elif operation == "modify":
                obj_id = desc.get("target")
                before = await self._safe_dry_run_read(obj_type, obj_id)
                patch = dict(desc.get("values") or {})
                after = {**(before or {}), **patch}
            elif operation == "delete":
                obj_id = desc.get("target")
                before = await self._safe_dry_run_read(obj_type, obj_id)
                after = None
            elif operation == "link":
                obj_id = f"{desc.get('from')}->{desc.get('to')}"
                before = None
                after = {"from": desc.get("from"), "to": desc.get("to")}
            else:  # unlink
                obj_id = f"{desc.get('from')}->{desc.get('to')}"
                before = {"from": desc.get("from"), "to": desc.get("to")}
                after = None
            entry: dict[str, Any] = {
                "objectType": obj_type,
                "objectId": obj_id,
                "operation": operation,
                "before": before,
                "after": after,
            }
            if "lockVersion" in desc:
                entry["lockVersion"] = desc["lockVersion"]
            previews.append(entry)
        return previews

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
        pk_name = self._pk_name(bd)
        stmt = (await bd.stmt(user)).where(
            bd.id_col == scalar_filter(bd.id_col, pk_val, pk_name)
        ).limit(1)
        async with bd.read(session) as reader:
            row = (await reader.execute(stmt)).mappings().first()
        self._record_read(bd)
        if row is None:
            return None
        return await self._format_row(bd, row, properties)

    @staticmethod
    def _pk_name(bd: Any) -> str:
        return next((k for k, c in bd.cols.items() if c.compare(bd.id_col)), "id")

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
        origin_pk = self._pk_name(source_bd)
        origin_stmt = (await source_bd.stmt(user)).where(
            source_bd.id_col == scalar_filter(source_bd.id_col, pk_val, origin_pk)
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

                link_mode = str(getattr(rel, "link_mode", "value_join") or "value_join").lower()
                if link_mode in ("dynamic_es_index", "dynamic_iotdb_path"):
                    if not forward:
                        continue
                    raw_spec = getattr(rel, "pointer_spec_json", None)
                    if not isinstance(raw_spec, dict) or not raw_spec:
                        continue
                    from app.modules.data.dynamic_pointer import DynamicPointerSpec, resolve_dynamic_pointer_link
                    from app.modules.data.models import Datasource

                    ds_code = raw_spec.get("targetDatasourceCode") or raw_spec.get("target_datasource_code")
                    if not ds_code:
                        ds_ref = raw_spec.get("targetDatasourceId") or raw_spec.get("target_datasource_id")
                        if isinstance(ds_ref, int) and not isinstance(ds_ref, bool):
                            ds_code = await session.scalar(
                                select(Datasource.code).where(
                                    Datasource.ontology_id == oid,
                                    Datasource.id == ds_ref,
                                )
                            )
                        elif isinstance(ds_ref, str) and ds_ref.strip():
                            if ds_ref.strip().isdigit():
                                ds_code = await session.scalar(
                                    select(Datasource.code).where(
                                        Datasource.ontology_id == oid,
                                        Datasource.id == int(ds_ref.strip()),
                                    )
                                ) or ds_ref.strip()
                            else:
                                ds_code = ds_ref.strip()
                    if not ds_code:
                        continue
                    allowed_pat = raw_spec.get("allowedPattern") or raw_spec.get("allowed_pattern")
                    if not allowed_pat:
                        pats = raw_spec.get("allowedPatterns") or raw_spec.get("allowed_patterns")
                        if isinstance(pats, list) and pats:
                            allowed_pat = str(pats[0])
                    if not allowed_pat:
                        continue
                    ptr_kind = (
                        raw_spec.get("pointerKind")
                        or raw_spec.get("pointer_kind")
                        or ("es_index" if link_mode == "dynamic_es_index" else "iotdb_device")
                    )
                    src_ptr_prop = (
                        raw_spec.get("sourcePointerProp")
                        or raw_spec.get("source_pointer_prop")
                        or rel.from_prop
                    )
                    if not src_ptr_prop:
                        continue
                    spec_payload: dict[str, Any] = {
                        "targetDatasourceCode": str(ds_code),
                        "pointerKind": str(ptr_kind),
                        "sourcePointerProp": str(src_ptr_prop),
                        "allowedPattern": str(allowed_pat),
                    }
                    for opt_key in (
                        "sourceMultiValue",
                        "source_multi_value",
                        "pointerTemplate",
                        "pointer_template",
                        "extraFilterBindings",
                        "extra_filter_bindings",
                        "measurements",
                        "timeField",
                        "time_field",
                        "defaultTimeWindow",
                        "default_time_window",
                        "maxTargetsPerQuery",
                        "max_targets_per_query",
                        "onTargetMissing",
                        "on_target_missing",
                    ):
                        if opt_key in raw_spec and raw_spec[opt_key] is not None:
                            spec_payload[opt_key] = raw_spec[opt_key]
                    spec_obj = DynamicPointerSpec.model_validate(spec_payload)
                    formatted_origin = await self._format_row(source_bd, origin, None)
                    source_row = {**dict(origin), **formatted_origin}
                    ptr_res = await resolve_dynamic_pointer_link(
                        session,
                        user,
                        spec_obj,
                        [source_row],
                        primary_key_prop=origin_pk,
                        limit_per_target=remaining,
                    )
                    for raw_item in (ptr_res.get("items") or [])[:remaining]:
                        item = (
                            _project_fields(dict(raw_item), properties)
                            if isinstance(raw_item, dict)
                            else {"value": raw_item}
                        )
                        if link_type is not None:
                            results.append(item)
                        else:
                            results.append({
                                "link": rel.code,
                                "direction": "forward",
                                "objectType": other_code,
                                "linkMode": link_mode,
                                "object": item,
                            })
                    continue

                try:
                    _, target_bd = await _bind(session, other_code, None)
                except NotFound:
                    target_bd = None
                if target_bd is None:
                    continue
                await _governance_access(session, user, target_bd)

                if rel.via:
                    try:
                        _, via_bd = await _bind(session, rel.via, None)
                    except NotFound:
                        via_bd = None
                    src_pk = local_key or self._pk_name(source_bd)
                    dst_pk = remote_key or self._pk_name(target_bd)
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

    async def aggregate_objects(
        self,
        object_type: str,
        aggregates: list[dict[str, Any]],
        group_by: list[str] | None = None,
        filters: dict[str, Any] | list[dict[str, Any]] | None = None,
        kw: str = "",
        sort: str | None = None,
        limit: int = 200,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """OBDA / Federated pushdown aggregation across unlimited authorized rows."""
        session, user = self._require_db()
        from app.modules.ontology_algebra.compiler import evaluate_object_set

        if not isinstance(aggregates, list) or not 1 <= len(aggregates) <= 12:
            raise _sdk_error("aggregates 须为 1–12 项聚合定义列表")
        if type(limit) is not int or limit < 1:
            raise _sdk_error("limit 须为正整数")
        code = await self._resolve_object_code(object_type)
        norm_filters = _normalize_filters(filters)
        expr: dict[str, Any] = {"kind": "base", "objectType": code}
        if norm_filters or str(kw or "").strip():
            expr = {
                "kind": "filter",
                "source": expr,
                "filters": norm_filters,
                "kw": str(kw or "")[:100],
            }
        payload: dict[str, Any] = {
            "expression": expr,
            "groupBy": list(group_by or []),
            "aggregates": list(aggregates),
            "sort": sort if isinstance(sort, str) and sort.strip() else None,
            "page": 1,
            "size": min(limit, self._max_rows),
        }
        if as_of is not None:
            payload["asOf"] = str(as_of)
        res = await evaluate_object_set(session, user, payload)
        return {
            "rows": res.get("rows", []),
            "total": int(res.get("total") or 0),
            "columns": res.get("columns", []),
            "sqlPushdown": bool(res.get("sqlPushdown")),
            "federatedPlan": res.get("federatedPlan"),
        }

    async def query_object_set(
        self,
        expression: dict[str, Any],
        fields: list[str] | None = None,
        group_by: list[str] | None = None,
        aggregates: list[dict[str, Any]] | None = None,
        sort: str | None = None,
        limit: int = 200,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Execute composable ObjectSet algebra (multi-hop PG/DM8/ES federation, recursion, set ops, interfaces, asOf)."""
        session, user = self._require_db()
        from app.modules.ontology_algebra.compiler import evaluate_object_set

        if not isinstance(expression, dict) or not expression.get("kind"):
            raise _sdk_error("expression 须为合法的 ObjectSet 代数表达式字典")
        if type(limit) is not int or limit < 1:
            raise _sdk_error("limit 须为正整数")
        payload: dict[str, Any] = {
            "expression": expression,
            "fields": list(fields or []),
            "groupBy": list(group_by or []),
            "aggregates": list(aggregates or []),
            "sort": sort if isinstance(sort, str) and sort.strip() else None,
            "page": 1,
            "size": min(limit, self._max_rows),
        }
        if as_of is not None:
            payload["asOf"] = str(as_of)
        res = await evaluate_object_set(session, user, payload)
        return {
            "rows": res.get("rows", []),
            "total": int(res.get("total") or 0),
            "columns": res.get("columns", []),
            "sqlPushdown": bool(res.get("sqlPushdown")),
            "federatedPlan": res.get("federatedPlan"),
            "algebraSteps": res.get("algebraSteps", []),
        }

    async def call_function(
        self,
        function_code: str,
        inputs: dict[str, Any] | None = None,
        version: str | None = None,
    ) -> Any:
        """Compose another published local, remote_http, or llm Ontology Function with governance & cycle guard."""
        session, user = self._require_db()
        from app.common.auth import check_func
        from app.modules.functions import executor, service as fn_service
        from app.modules.functions.models import FnVersion, Function

        check_func(user, "functions", "view")
        api_scopes = getattr(user, "api_scopes", None)
        if api_scopes is not None and "functions:invoke" not in api_scopes:
            raise Forbidden("当前密钥缺少 functions:invoke 权限范围", details={"required": "functions:invoke"})
        target_name = _require_nonempty_str(function_code, "目标函数标识")
        oid = require_ontology_id(session)
        candidates = list(
            await session.scalars(
                select(Function).where(
                    Function.ontology_id == oid,
                    Function.status.in_(("published", "已发布")),
                    (Function.code == target_name)
                    | (Function.name == target_name)
                    | (Function.title == target_name),
                )
            )
        )
        if not candidates:
            raise _sdk_error(f"未找到已发布的函数：{target_name}", code="FUNCTION_NOT_FOUND", status_code=404)
        exact = (
            [c for c in candidates if c.code == target_name]
            or [c for c in candidates if c.name == target_name]
            or candidates
        )
        if len(exact) > 1:
            raise _sdk_error(f"函数标识不唯一，请使用函数编码：{target_name}", code="FUNCTION_AMBIGUOUS")
        fn = exact[0]
        allowlist = getattr(self._user, "function_allowlist", None)
        if allowlist is not None and fn.code not in allowlist:
            raise Forbidden("当前密钥无权调用此函数", details={"functionType": fn.code})
        if fn.code in self._call_stack:
            raise _sdk_error(
                f"检测到函数循环编排调用：{' -> '.join([*self._call_stack, fn.code])}",
                code="FUNCTION_CYCLE_DETECTED",
            )
        if len(self._call_stack) >= MAX_FN_COMPOSE_DEPTH:
            raise _sdk_error(
                f"跨函数编排调用深度不能超过 {MAX_FN_COMPOSE_DEPTH} 层",
                code="FUNCTION_LIMIT",
            )
        ver_q = select(FnVersion).where(FnVersion.function_id == fn.id)
        if version is not None:
            ver_str = _require_nonempty_str(version, "函数版本")
            ver_row = await session.scalar(ver_q.where(FnVersion.ver == ver_str).limit(1))
        else:
            ver_row = await session.scalar(ver_q.order_by(*fn_service.version_order()).limit(1))
        if ver_row is None or not isinstance(ver_row.snapshot, dict):
            raise _sdk_error(f"函数「{fn.code}」缺少可用的已发布版本快照", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409)
        if ver_row.snapshot.get("runtimeMode") == "remote_job":
            raise _sdk_error(
                "同步函数编排暂不支持直接阻塞等待异步远程任务（remote_job），请改调同步远程计算（remote_http）或本地/AI 函数",
                code="FUNCTION_ASYNC_REQUIRED",
                status_code=409,
            )
        call_inputs = dict(inputs) if isinstance(inputs, dict) else {}
        if inputs is not None and not isinstance(inputs, dict):
            raise _sdk_error("call_function 的 inputs 须为字典对象")
        parent_inv = session.info.get("last_function_invocation")
        parent_origin = session.info.get("function_origin")
        compose_origin: dict[str, Any] = {
            "kind": parent_origin.get("kind", "internal") if isinstance(parent_origin, dict) else "internal",
        }
        if isinstance(parent_origin, dict) and parent_origin.get("phase"):
            compose_origin["phase"] = parent_origin["phase"]
        if isinstance(parent_inv, str) and parent_inv:
            compose_origin["parentInvocationId"] = parent_inv
        try:
            return await executor.invoke_snapshot(
                ver_row.snapshot,
                call_inputs,
                ontology_id=oid,
                code=fn.code,
                version=ver_row.ver,
                session=session,
                user=user,
                origin=compose_origin,
                call_stack=(*self._call_stack, fn.code),
                query_budget=self._query_budget,
            )
        finally:
            if parent_inv is not None:
                session.info["last_function_invocation"] = parent_inv

    async def evaluate_condition(self, condition_code: str, object_id: str | int) -> dict[str, Any]:
        """Evaluate a published BusinessCondition against an object instance."""
        session, user = self._require_db()
        from app.modules.semantics.models import BusinessCondition
        from app.modules.semantics.service import evaluate

        cid = _require_nonempty_str(condition_code, "业务条件标识")
        oid_val = _require_nonempty_str(object_id, "对象主键值")
        ont_id = require_ontology_id(session)
        cond = await session.scalar(
            select(BusinessCondition)
            .where(
                BusinessCondition.ontology_id == ont_id,
                BusinessCondition.retired.is_(False),
                BusinessCondition.enabled.is_(True),
                BusinessCondition.published_version > 0,
                (BusinessCondition.code == cid) | (BusinessCondition.name == cid),
            )
            .order_by(BusinessCondition.published_version.desc())
            .limit(1)
        )
        if cond is None:
            raise _sdk_error(f"未找到已发布的业务条件：{cid}", code="CONDITION_NOT_FOUND", status_code=404)
        res = await evaluate(session, user, cond.code, cond.published_version, oid_val, retain=False)
        return {
            "condition": res.get("condition", cond.code),
            "name": res.get("conditionName", cond.name),
            "version": res.get("version", cond.published_version),
            "objectId": oid_val,
            "truth": res.get("truth"),
            "passed": res.get("truth") == "true",
            "reasons": res.get("reasons", []),
        }

    async def get_timeline(
        self,
        object_type: str,
        object_id: str | int | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Read bi-temporal change ledger & writeback overlay history for an object or instance."""
        session, user = self._require_db()
        from app.modules.ontology_algebra.bitemporal import read_object_bitemporal_ledger

        if type(limit) is not int or not 1 <= limit <= 100:
            raise _sdk_error("limit 须为 1–100 的整数")
        code = await self._resolve_object_code(object_type)
        pk_filter = _require_nonempty_str(object_id, "对象主键值") if object_id is not None else None
        ledger = await read_object_bitemporal_ledger(session, user, code, object_id=pk_filter, limit=limit)
        return {
            "objectId": ledger.get("objectId", code),
            "objectName": ledger.get("objectName", code),
            "versions": ledger.get("versions", []),
            "activeOverlays": ledger.get("activeOverlays", []),
            "checkpoints": ledger.get("checkpoints", []),
        }

    @staticmethod
    def _record_llm_usage(session: Any, usage: Any) -> None:
        if session is None or not isinstance(getattr(session, "info", None), dict) or not isinstance(usage, dict) or not usage:
            return
        prev = session.info.get("last_llm_usage")
        acc = dict(prev) if isinstance(prev, dict) else {}
        pt = int(usage.get("prompt_tokens") or usage.get("promptTokens") or usage.get("input_tokens") or 0)
        ct = int(usage.get("completion_tokens") or usage.get("completionTokens") or usage.get("output_tokens") or 0)
        tt = int(usage.get("total_tokens") or usage.get("totalTokens") or 0)
        if tt <= 0:
            tt = pt + ct
        if pt or ct or tt:
            acc["prompt_tokens"] = int(acc.get("prompt_tokens") or 0) + pt
            acc["completion_tokens"] = int(acc.get("completion_tokens") or 0) + ct
            acc["total_tokens"] = int(acc.get("total_tokens") or 0) + tt
            session.info["last_llm_usage"] = acc

    @staticmethod
    async def _resolve_model_endpoint(session: Any, oid: int, model_key: str) -> Any:
        from app.modules.models.adapters import resolve_model_chain

        chain = await resolve_model_chain(session, oid, model_key)
        return chain[0] if chain else None

    async def call_model(
        self,
        model_key: str,
        payload: dict[str, Any],
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Invoke a registered Model Hub endpoint with full route fallback chain & external-cloud governance."""
        session, user = self._require_sdk_context(require_object_read=False)
        from app.modules.models.adapters import invoke_model_with_fallback, resolve_model_chain

        mk = _require_nonempty_str(model_key, "模型标识")
        if not isinstance(payload, dict):
            raise _sdk_error("call_model 的 payload 须为字典对象")
        timeout_s: float | None = None
        if timeout_ms is not None:
            if type(timeout_ms) is not int or not 500 <= timeout_ms <= 120_000:
                raise _sdk_error("timeout_ms 须为 500–120000 的整数毫秒值")
            timeout_s = timeout_ms / 1000.0

        oid = require_ontology_id(session)
        chain = await resolve_model_chain(session, oid, mk)
        if not chain:
            raise NotFound(f"未找到可用模型：{mk}", details={"modelKey": mk})

        async def _check_egress(ep: Any) -> None:
            if getattr(ep, "data_boundary", None) == "external_cloud":
                await self._enforce_external_egress(session, user, ep.model_key)

        res = await invoke_model_with_fallback(
            chain,
            dict(payload),
            timeout_override_s=timeout_s,
            before_invoke=_check_egress,
        )
        usage = res.get("usage") or {}
        self._record_llm_usage(session, usage)
        return {
            "modelKey": res.get("modelKey") or chain[0].model_key,
            "output": res.get("output"),
            "latencyMs": int(res.get("latencyMs") or 0),
            "usage": usage,
            "fallbackUsed": bool(res.get("fallbackUsed")),
            "redactedFields": list(res.get("redactedFields") or []),
        }

    async def call_model_batch(
        self,
        model_key: str,
        items: list[dict[str, Any]],
        *,
        max_items: int = MAX_MODEL_BATCH_ITEMS,
        timeout_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Invoke a Model Hub endpoint across a bounded batch (<= 20 items) with native batch / true concurrency & fallback."""
        mk = _require_nonempty_str(model_key, "模型标识")
        if not isinstance(items, list):
            raise _sdk_error("call_model_batch 的 items 须为列表")
        if type(max_items) is not int or max_items < 1:
            raise _sdk_error("max_items 须为正整数")
        cap = min(max_items, MAX_MODEL_BATCH_ITEMS)
        if len(items) > cap:
            raise _sdk_error(f"call_model_batch 单次最多处理 {cap} 条记录", code="FUNCTION_SDK_LIMIT")
        if not items:
            return []
        for item in items:
            if not isinstance(item, dict):
                raise _sdk_error("call_model_batch 的每条记录须为字典对象")
        timeout_s: float | None = None
        if timeout_ms is not None:
            if type(timeout_ms) is not int or not 500 <= timeout_ms <= 120_000:
                raise _sdk_error("timeout_ms 须为 500–120000 的整数毫秒值")
            timeout_s = timeout_ms / 1000.0

        session, user = self._require_sdk_context(require_object_read=False)
        from app.modules.models.adapters import (
            endpoint_to_runtime_dict,
            invoke_model_batch,
            resolve_model_chain,
        )

        oid = require_ontology_id(session)
        chain = await resolve_model_chain(session, oid, mk)
        if not chain:
            raise NotFound(f"未找到可用模型：{mk}", details={"modelKey": mk})

        last_err: Exception | None = None
        for idx, ep in enumerate(chain):
            if getattr(ep, "data_boundary", None) == "external_cloud":
                await self._enforce_external_egress(session, user, ep.model_key)
            try:
                batch_res = await invoke_model_batch(
                    endpoint_to_runtime_dict(ep),
                    [dict(it) for it in items],
                    max_concurrency=8,
                    timeout_override_s=timeout_s,
                )
                normalized: list[dict[str, Any]] = []
                for res in batch_res:
                    usage = res.get("usage") or {}
                    self._record_llm_usage(session, usage)
                    normalized.append({
                        "modelKey": res.get("modelKey") or ep.model_key,
                        "output": res.get("output"),
                        "latencyMs": int(res.get("latencyMs") or 0),
                        "usage": usage,
                        "fallbackUsed": idx > 0,
                        "redactedFields": list(res.get("redactedFields") or []),
                    })
                return normalized
            except AppError as err:
                last_err = err
                if idx + 1 >= len(chain) or err.status_code < 500:
                    raise
        assert last_err is not None
        raise last_err

    @staticmethod
    def _split_connector_target(target: str) -> tuple[str, str]:
        cleaned = _require_nonempty_str(target, "连接器操作标识")
        sep = ":" if ":" in cleaned else "." if "." in cleaned else None
        if sep is None:
            raise _sdk_error("连接器操作标识须为 system_code.op_code 或 system_code:op_code 格式")
        sys_code, op_code = cleaned.split(sep, 1)
        sys_code, op_code = sys_code.strip(), op_code.strip()
        if not sys_code or not op_code:
            raise _sdk_error("连接器操作标识须包含有效的系统编码与操作编码")
        return sys_code, op_code

    async def _fetch_connector(
        self,
        target: str,
        inputs: dict[str, Any] | None = None,
        *,
        require_protocol: str | None = None,
    ) -> dict[str, Any]:
        session, user = self._require_sdk_context(require_object_read=False)
        if inputs is not None and not isinstance(inputs, dict):
            raise _sdk_error("连接器调用参数 inputs 须为字典对象")
        sys_code, op_code = self._split_connector_target(target)
        from app.modules.integration.models import ExtSystem, ExtSystemStatus
        from app.modules.integration.protocol_transports import ExtOperation, execute_connector_operation

        oid = require_ontology_id(session)
        sys_row = await session.scalar(
            select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code)
        )
        if sys_row is None:
            raise NotFound(f"外部系统/连接器不存在：{sys_code}")
        sys_status = getattr(sys_row, "status", None)
        if sys_status in (ExtSystemStatus.disabled, "停用", "disabled"):
            raise _sdk_error(f"外部系统/连接器已停用：{sys_code}", code="CONNECTOR_DISABLED", status_code=409)
        protocol = str(getattr(sys_row, "protocol", "http_rest") or "http_rest").lower()
        if require_protocol and protocol != require_protocol:
            raise _sdk_error(
                f"连接器「{sys_code}」协议为 {protocol}，不满足所需的 {require_protocol} 协议",
                code="CONNECTOR_PROTOCOL_MISMATCH",
            )
        op_row = await session.scalar(
            select(ExtOperation).where(
                ExtOperation.ontology_id == oid,
                ExtOperation.sys_id == sys_row.id,
                ExtOperation.code == op_code,
                ExtOperation.status == "active",
            )
        )
        if op_row is None:
            raise NotFound(f"外部操作不存在或已停用：{sys_code}.{op_code}")
        if op_row.purpose not in ("fetch", "probe"):
            raise Forbidden(
                f"函数 SDK 仅允许调用只读连接器操作（fetch/probe），禁止调用 {op_row.purpose} 操作",
                code="FUNCTION_SDK_READONLY",
                details={"systemCode": sys_code, "operationCode": op_code, "purpose": op_row.purpose},
            )
        if getattr(sys_row, "data_boundary", "internal_only") == "external_cloud":
            await self._enforce_external_egress(session, user, f"{sys_code}.{op_code}")
        return await execute_connector_operation(
            session,
            user,
            sys_code,
            op_code,
            dict(inputs or {}),
            caller_kind="function_sdk",
        )

    async def fetch(self, target: str, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
        """Read-only connector invocation (`fetch`/`probe` only; never `action`/`emit`)."""
        return await self._fetch_connector(target, inputs)

    async def query_kg(self, target: str, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
        """Read-only Knowledge Graph connector invocation (`protocol == 'knowledge_graph'`)."""
        return await self._fetch_connector(target, inputs, require_protocol="knowledge_graph")

    async def query_timeseries(
        self,
        datasource_code_or_id: str | int,
        *,
        device_path: str | None = None,
        table: str | None = None,
        measurements: list[str] | None = None,
        mode: str = "latest",
        start: str | None = None,
        end: str | None = None,
        interval: str | None = None,
        agg: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Controlled read-only Apache IoTDB time-series query with shared SDK budget tracking."""
        session, _user = self._require_sdk_context(require_object_read=False)
        from app.modules.data.iotdb_source import MAX_RAW_POINTS, query_iotdb_timeseries
        from app.modules.data.models import Datasource, DsType

        if type(limit) is not int or limit < 1:
            raise _sdk_error("limit 须为正整数")
        if mode not in ("latest", "aggregate", "downsample", "raw_points"):
            raise _sdk_error("mode 仅支持 latest / aggregate / downsample / raw_points")
        path_or_table = (device_path or table or "").strip()
        if not path_or_table:
            raise _sdk_error("query_timeseries 须提供 device_path 或 table")
        if measurements is not None and (
            not isinstance(measurements, list)
            or len(measurements) > 32
            or any(not isinstance(m, str) for m in measurements)
        ):
            raise _sdk_error("measurements 须为最多 32 项的字符串列表")

        oid = require_ontology_id(session)
        if isinstance(datasource_code_or_id, int) and not isinstance(datasource_code_or_id, bool):
            ds = await session.scalar(
                select(Datasource).where(Datasource.ontology_id == oid, Datasource.id == datasource_code_or_id)
            )
        else:
            ds_key = _require_nonempty_str(datasource_code_or_id, "时序数据源标识")
            ds = await session.scalar(
                select(Datasource).where(
                    Datasource.ontology_id == oid,
                    (Datasource.code == ds_key) | (Datasource.name == ds_key),
                )
            )
        if ds is None:
            raise NotFound(f"IoTDB 时序数据源不存在：{datasource_code_or_id}")
        ds_type = getattr(ds, "type", None)
        if ds_type is not None and ds_type not in (DsType.iotdb, DsType.iotdb.value, "iotdb"):
            raise _sdk_error(f"数据源「{ds.code}」不是 Apache IoTDB 时序数据源", code="DATASOURCE_TYPE_INVALID")

        return await query_iotdb_timeseries(
            session,
            ds.code,
            path_or_table=path_or_table,
            measurements=measurements,
            mode=mode,
            agg=agg or "AVG",
            start_time=start,
            end_time=end,
            interval=interval,
            limit=min(limit, MAX_RAW_POINTS),
        )

    async def semantic_search(
        self,
        namespace: str,
        query: str,
        *,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Semantic vector search over persisted workspace embeddings (gracefully returns [] if unavailable)."""
        session, _user = self._require_sdk_context(require_object_read=False)
        ns = _require_nonempty_str(namespace, "语义命名空间")[:32]
        q = str(query or "").strip()
        if not q or len(q) > 2000 or "\x00" in q:
            raise _sdk_error("语义检索查询 query 须为 1–2000 字符的非空文本")
        if type(top_k) is not int or not 1 <= top_k <= 50:
            raise _sdk_error("top_k 须为 1–50 的整数")

        oid = require_ontology_id(session)
        from app.modules.qa.embedding_store import search_namespace_vectors

        query_vec: list[float] | None = None
        model_keys: list[str] = []

        # 1. Prefer Model Hub `slot:embedding` if configured and active
        try:
            from app.modules.models.router import invoke_registered_model

            emb_res = await invoke_registered_model(session, oid, "slot:embedding", {"texts": [q]})
            vecs = ((emb_res.get("output") or {}) if isinstance(emb_res, dict) else {}).get("embeddings") or []
            if vecs and isinstance(vecs[0], list) and vecs[0]:
                query_vec = [float(v) for v in vecs[0]]
                mk = emb_res.get("modelKey")
                if isinstance(mk, str) and mk:
                    model_keys.append(mk)
                if "slot:embedding" not in model_keys:
                    model_keys.append("slot:embedding")
        except Exception:
            query_vec = None

        # 2. Fallback to admin QA embedding model configuration
        if not query_vec:
            try:
                from app.modules.qa.semantic_retrieval import (
                    _embed_texts,
                    _persist_model_key,
                    resolve_embedding_config,
                )

                client, embed_model, base_url, no_auth = await resolve_embedding_config(session)
                if client is not None and embed_model:
                    vecs = await _embed_texts(client, embed_model, base_url, [q], timeout_s=3.0, no_auth=no_auth)
                    if vecs and vecs[0]:
                        query_vec = vecs[0]
                        model_keys.append(_persist_model_key(base_url, embed_model))
            except Exception:
                return []

        if not query_vec:
            return []

        for mk in model_keys:
            try:
                hits = await search_namespace_vectors(session, oid, ns, mk, query_vec, top_k=top_k)
                if hits:
                    return hits
            except Exception:
                continue
        return []
