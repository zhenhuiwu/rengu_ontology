"""Shared paged discovery. The index contains pointers; each result is authorized from its live definition."""

import base64
import hashlib
import json
import re

from sqlalchemy import func, or_, select, text

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, NotFound
from app.modules.governance.catalog import filter_catalog, visible_roots
from app.modules.qa.resource_models import ResourceIndex
from app.modules.static import capabilities as cap

PAGES = dict(cap.SECTIONS) | {"relations": "link-types", "automations": "rules", "conditions": "rules"}
KINDS = tuple(PAGES)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


async def ready(session):
    if "resource_index_ready" not in session.info:
        session.info["resource_index_ready"] = bool(await session.scalar(text("SELECT to_regclass('public.ontology_resource_index') IS NOT NULL")))
    if not session.info["resource_index_ready"]:
        raise AppError(
            "资源发现索引尚未安装，请应用0073迁移", code="RESOURCE_INDEX_NOT_READY", status_code=503
        )


async def _interface(session, user, code, *, object_codes=None):
    from app.modules.interfaces.inheritance import graph, members, slots
    from app.modules.interfaces.models import ObjectInterface, SharedProperty
    from app.modules.interfaces.service import canonical_type
    from app.modules.qa.interface_query import InterfaceSearch

    row = await session.scalar(select(ObjectInterface).where(ObjectInterface.code == code))
    if row is None:
        return None
    definitions = await graph(session, root=code)
    implementations = members(code, definitions)
    if object_codes is not None:
        implementations = [item for item in implementations if item["objectType"] in object_codes]
    declared = slots(code, definitions)
    shared = {
        p.code: p
        for p in await session.scalars(
            select(SharedProperty).where(SharedProperty.code.in_([s["propertyId"] for s in declared]))
        )
    }
    objects, _ = await cap._objects(session, user, {}, True, [m["objectType"] for m in implementations])
    objects = (await filter_catalog(session, user, {"objects": objects}))["objects"]
    by_code = {o["id"]: o for o in objects}
    properties = [
        {
            "id": p.code,
            "name": p.name,
            "type": canonical_type(p.type),
            "unit": p.unit or "",
            "description": p.description or "",
            "required": bool(s.get("required")),
        }
        for s in declared
        if (p := shared.get(s["propertyId"])) is not None
    ]
    required = {p["id"] for p in properties if p["required"]}
    visible = []
    for item in implementations:
        obj = by_code.get(item["objectType"])
        if obj is None:
            continue
        fields = {p["api"] for p in obj["properties"] if p.get("governanceMask", "none") == "none"}
        mapping = {k: v for k, v in item.get("mapping", {}).items() if k in shared and v in fields}
        if required <= mapping.keys():
            visible.append({"objectType": obj["id"], "name": obj["name"], "mapping": mapping})
    if not visible:
        return None
    return {
        "id": code,
        "name": row.name,
        "version": row.lock_version,
        "parents": row.parents or [],
        "properties": properties,
        "implementations": visible,
        "query": {
            "method": "POST",
            "path": f"/api/qa/v1/interfaces/{code}/search",
            "inputSchema": InterfaceSearch.model_json_schema(by_alias=True),
        },
    }


async def object_definitions(session, user, codes):
    if not codes:
        return {}
    check_func(user, PAGES["objects"], "view")
    # 行级拒绝只限制取数。已发布定义仍要出现在业务条件和问数目录里。
    values, models = await cap._objects(session, user, {}, False, codes)
    from app.modules.qa.object_source import primary_property

    for value in values:
        model = models[value["id"]]
        properties = {p.api_name: p for p in model.properties}
        for prop in value["properties"]:
            raw = properties[prop["api"]]
            prop.update(
                description=raw.description,
                bindingVersion=digest(
                    [raw.data_type, raw.source_column, raw.backing_column, raw.transform, raw.unit]
                ),
            )
        primary = primary_property(model)
        value["primaryKey"] = primary.api_name if primary else None
        value["identityVersion"] = digest(
            [
                model.api_name,
                model.pk_property,
                model.datasource_name,
                model.source_table,
                [
                    primary.api_name,
                    primary.data_type,
                    primary.source_column,
                    primary.backing_column,
                    primary.transform,
                ]
                if primary
                else None,
            ]
        )
    filtered = await filter_catalog(session, user, {"objects": values})
    output = {}
    for item in filtered["objects"]:
        item = {**item, "properties": [p for p in item["properties"] if p.get("governanceMask", "none") == "none"]}
        output[item["id"]] = {**item, "resourceKind": "objects", "resourceVersion": digest(item)}
    from app.modules.data.object_composition import composition_stamps

    stamps = await composition_stamps(session, list(output))
    for code, item in output.items():
        item["compositionStamp"] = stamps.get(code, "0")
    return output


async def definition(session, user, kind, code, request=None):
    if (
        not isinstance(kind, str)
        or kind not in PAGES
        or not isinstance(code, str)
        or not 1 <= len(code) <= 64
    ):
        raise NotFound("资源类别不存在")
    check_func(user, PAGES[kind], "view")
    access, item = {}, None
    key = getattr(request.state, "api_key", None) if request is not None else None
    if kind == "objects":
        values = await object_definitions(session, user, [code])
        if code not in values:
            raise NotFound("资源不存在或当前不可见")
        return values[code]
    if kind == "metrics":
        values = await cap._metrics(session, user, [code])
        if values:
            from app.modules.qa.metric_query import MetricQueryIn
            from app.modules.static.metric_versions import definition as metric_definition
            from app.modules.static.models import Metric

            metric = await session.scalar(select(Metric).where(Metric.code == code))
            values = [
                {
                    **value,
                    "definition": metric_definition(metric),
                    "query": {
                        **value["query"],
                        "inputSchema": MetricQueryIn.model_json_schema(by_alias=True),
                    },
                }
                for value in values
            ]
    elif kind == "functions":
        values = await cap._functions(session, [code])
        if user.function_allowlist is not None and code not in user.function_allowlist:
            values = []
    elif kind == "actions":
        values = await cap._actions(session, user, {}, access, key, [code])
    elif kind == "conditions":
        from app.modules.semantics import service
        row = await service.row_for(session, code)
        if not row.enabled or row.retired:
            raise NotFound("业务条件未启用")
        value = await service.snapshot(session, user, code)
        await service.compile_definition(session, user, value, root=code, inactive_refs=True)
        values = [{"id": code, "version": row.published_version, **value,
                   "semanticsVersion": 2, "effect": "read_only"}]
    elif kind == "rules":
        values = await cap._rules(session, user, access, [code])
    elif kind == "events":
        values = await cap._events(session, user, access, key, [code])
    elif kind == "relations":
        from app.modules.static.models import DefStatus, LinkType

        row = await session.scalar(
            select(LinkType).where(LinkType.code == code, LinkType.status == DefStatus.published)
        )
        if row:
            involved = list(dict.fromkeys([c for c in (row.from_code, row.to_code, row.via) if c]))
            objects, _ = await cap._objects(session, user, access, True, involved)
            visible = {o["id"]: o for o in (await filter_catalog(session, user, {"objects": objects}))["objects"]}
            fields = {
                oid: {p["api"] for p in o["properties"] if p.get("governanceMask", "none") == "none"}
                for oid, o in visible.items()
            }
            pks = {
                oid: next((p["api"] for p in o["properties"] if p.get("pk")), None)
                for oid, o in visible.items()
            }
            link_mode = str(getattr(row, "link_mode", None) or "value_join")
            pointer_spec = getattr(row, "pointer_spec_json", None)
            if link_mode in ("dynamic_es_index", "dynamic_iotdb_path") and isinstance(pointer_spec, dict):
                src_prop = pointer_spec.get("sourcePointerProp") or row.from_prop
                if src_prop and src_prop in fields.get(row.from_code, set()):
                    item = {
                        "id": code,
                        "name": row.display_name,
                        "description": row.description or "",
                        "from": row.from_code,
                        "to": row.to_code or str(pointer_spec.get("datasourceCode") or ""),
                        "fromProp": src_prop,
                        "toProp": str(pointer_spec.get("pointerTemplate") or pointer_spec.get("pointerKind") or ""),
                        "cardinality": row.cardinality.value,
                        "nullable": row.nullable,
                        "linkMode": link_mode,
                        "pointerSpec": {
                            "datasourceCode": pointer_spec.get("datasourceCode"),
                            "pointerKind": pointer_spec.get("pointerKind"),
                            "pointerTemplate": pointer_spec.get("pointerTemplate"),
                            "sourcePointerProp": src_prop,
                            "timeField": pointer_spec.get("timeField"),
                        },
                    }
            elif row.via:
                via_obj = visible.get(row.via)
                src_pk = row.from_prop or pks.get(row.from_code)
                dst_pk = row.to_prop or pks.get(row.to_code)
                via_fields = fields.get(row.via, set())
                via_from = next((c for c in (row.from_prop, src_pk, f"{row.from_code}_id") if c and c in via_fields), None)
                via_to = next((c for c in (row.to_prop, dst_pk, f"{row.to_code}_id") if c and c in via_fields and c != via_from), None)
                if via_obj and src_pk in fields.get(row.from_code, set()) and dst_pk in fields.get(row.to_code, set()) and via_from and via_to:
                    item = {
                        "id": code,
                        "name": row.display_name,
                        "description": row.description or "",
                        "from": row.from_code,
                        "to": row.to_code,
                        "fromProp": src_pk,
                        "toProp": dst_pk,
                        "via": row.via,
                        "viaFromProp": via_from,
                        "viaToProp": via_to,
                        "cardinality": row.cardinality.value,
                        "nullable": row.nullable,
                    }
            elif row.from_prop in fields.get(row.from_code, set()) and row.to_prop in fields.get(
                row.to_code, set()
            ):
                item = {
                    "id": code,
                    "name": row.display_name,
                    "description": row.description or "",
                    "from": row.from_code,
                    "to": row.to_code,
                    "fromProp": row.from_prop,
                    "toProp": row.to_prop,
                    "cardinality": row.cardinality.value,
                    "nullable": row.nullable,
                }
        values = [item] if item else []
    elif kind == "interfaces":
        item = await _interface(session, user, code)
        values = [item] if item else []
    elif kind == "sharedProperties":
        from app.modules.interfaces.models import SharedProperty
        from app.modules.interfaces.service import shared_property_detail

        row = await session.scalar(select(SharedProperty).where(SharedProperty.code == code))
        values = [shared_property_detail(row)] if row else []
    else:
        from app.modules.automation import service

        row = await service.definition(session, code)
        if not row.enabled:
            raise NotFound("流程未启用")
        await service.authorize_read(session, user, row.definition)
        values = [{"id": row.code, "name": row.name, "version": row.version, "definition": row.definition}]
    filtered = await filter_catalog(session, user, {kind: values})
    values = [v for v in filtered[kind] if v.get("rowAccess") != "none"]
    if not values:
        raise NotFound("资源不存在或当前不可见")
    item = values[0]
    value = {**item, "resourceKind": kind, "resourceVersion": digest(item)}
    if kind == "automations":
        references = []
        for step in item["definition"].get("steps", []):
            if step.get("kind") in ("action", "function"):
                references.append({"kind": "actions" if step["kind"] == "action" else "functions",
                                   "id": step["target"], "version": step["version"]})
            references.extend({"kind": "automations", "id": child["target"], "version": child["version"]}
                              for child in step.get("calls", []))
        value["referencedResources"] = list({(r["kind"], r["id"], str(r["version"])): r for r in references}.values())
    return value


def _cursor(value, context):
    if not value:
        return 0
    try:
        data = json.loads(base64.urlsafe_b64decode(value.encode()).decode())
        if set(data) != {"after", "context"} or data["context"] != context or type(data["after"]) is not int:
            raise ValueError
        if data["after"] < 0:
            raise ValueError
        return data["after"]
    except (ValueError, TypeError, UnicodeError):
        raise AppError(
            "资源分页上下文已变化，请重新搜索", code="RESOURCE_CURSOR_INVALID", status_code=422
        ) from None


async def search(session, user, query="", *, kind=None, cursor=None, size=10, request=None, object_type=None):
    from app.modules.qa.catalog_revision import current as catalog_revision
    await ready(session)
    if (
        not isinstance(query, str)
        or len(query) > 200
        or type(size) is not int
        or not 1 <= size <= 50
        or (kind is not None and (not isinstance(kind, str) or kind not in PAGES))
        or (cursor is not None and (not isinstance(cursor, str) or len(cursor) > 1024))
    ):
        raise AppError("资源搜索参数无效", code="VALIDATION_FAILED", status_code=422)
    allowed = [
        k for k, p in PAGES.items() if user.func.get(p) in ("view", "manage") and (kind is None or k == kind)
    ]
    neighborhood = None
    if object_type is not None:
        from app.modules.qa.ontology_exploration import neighbors
        await definition(session, user, "objects", object_type, request)
        neighborhood = neighbors(object_type)
        if kind is not None and kind not in neighborhood:
            raise AppError("该资源类型尚无可遍历的显式对象关联", code="RESOURCE_EDGE_UNSUPPORTED", status_code=422)
        allowed = [key for key in allowed if key in neighborhood]
    context = digest(
        [
            require_ontology_id(session),
            user.id,
            getattr(user, "tenant_id", None), getattr(user, "roles", ()), getattr(user, "ontology_role", None),
            query,
            kind,
            object_type,
            user.func,
            user.row_filters,
            user.attrs,
            user.api_scopes,
            user.function_allowlist,
            user.action_allowlist,
            user.event_allowlist,
            session.info.get("data_purpose"),
            await catalog_revision(session),
        ]
    )
    after = _cursor(cursor, context)
    statement = select(ResourceIndex).where(ResourceIndex.retired.is_(False), ResourceIndex.kind.in_(allowed))
    if neighborhood is not None:
        statement = statement.where(or_(*(
            (ResourceIndex.kind == key) & ResourceIndex.code.in_(select(model.code).where(predicate))
            for key, (model, predicate) in neighborhood.items()
        )))
    # 对象类型按已发布定义检索。取数仍走行级范围和数据绑定，不在这里把未绑定类型滤掉。
    visible = await visible_roots(session, user, allowed)
    if visible is not None:
        for section, codes in visible.items():
            statement = statement.where(or_(ResourceIndex.kind != section, ResourceIndex.code.in_(codes)))
    for section, attribute in (("functions", "function_allowlist"), ("actions", "action_allowlist"), ("events", "event_allowlist")):
        codes = getattr(user, attribute, None)
        if codes is not None:
            statement = statement.where(or_(ResourceIndex.kind != section, ResourceIndex.code.in_(codes)))
    words = re.findall(r"[a-z0-9_-]+|[\u4e00-\u9fff]+", query.casefold())
    terms = set(words)
    terms.update(
        w[i : i + 2] for w in words if re.fullmatch(r"[\u4e00-\u9fff]+", w) for i in range(len(w) - 1)
    )
    if terms:
        statement = statement.where(
            or_(*(func.lower(ResourceIndex.search_text).contains(w, autoescape=True) for w in terms))
        )
    items, scanned, more = [], 0, False
    while len(items) < size and scanned < 1000:
        rows = list(
            await session.scalars(
                statement.where(ResourceIndex.id > after).order_by(ResourceIndex.id).limit(50)
            )
        )
        if not rows:
            more = False
            break
        try:
            objects = await object_definitions(session, user, [r.code for r in rows if r.kind == "objects"])
        except AppError as error:
            if error.status_code not in (403, 404):
                raise
            objects = None
        for row in rows:
            after, scanned = row.id, scanned + 1
            try:
                if row.kind == "objects" and objects is not None:
                    current = objects.get(row.code)
                    if current is None:
                        continue
                else:
                    current = await definition(session, user, row.kind, row.code, request)
            except AppError as error:
                if error.status_code not in (403, 404):
                    raise
                continue
            # Indexed hidden properties may narrow the scan, but cannot produce a visible hit.
            if terms and not any(
                term in json.dumps(current, ensure_ascii=False, default=str).casefold() for term in terms
            ):
                continue
            items.append(
                {
                    "kind": row.kind,
                    "id": row.code,
                    "name": current.get("title") or current.get("name") or row.label,
                    "version": current.get("version"),
                    "resourceVersion": current["resourceVersion"],
                    **({"endpoints": {key: current[key] for key in ("from", "to", "fromProp", "toProp") if key in current}}
                       if row.kind == "relations" else {}),
                }
            )
            if len(items) == size:
                break
        more = bool(
            await session.scalar(
                statement.with_only_columns(ResourceIndex.id).where(ResourceIndex.id > after).limit(1)
            )
        )
        if not more:
            break
    token = (
        base64.urlsafe_b64encode(json.dumps({"after": after, "context": context}).encode()).decode()
        if more
        else None
    )
    return {
        "items": items,
        "nextCursor": token,
        "complete": not more,
        "query": query,
        "visibility": "authorized",
        "omitted": [
            {"kind": k, "page": p, "reason": "NO_PERMISSION"}
            for k, p in PAGES.items()
            if user.func.get(p) not in ("view", "manage") and (kind is None or k == kind)
        ],
    }


async def read(session, user, kind, code, *, path=(), offset=0, request=None, version=None):
    from app.modules.qa.resource_discovery import read as page

    if (
        not isinstance(path, (list, tuple))
        or len(path) > 12
        or any(not isinstance(key, str) or len(key) > 128 for key in path)
        or type(offset) is not int
        or offset < 0
    ):
        raise AppError("定义分页路径或起始位置无效", code="QA_RESOURCE_PATH_INVALID", status_code=422)

    if kind == "conditions" and version is not None:
        from app.modules.semantics import service
        if type(version) is not int or not 1 <= version <= 2147483647:
            raise AppError("业务条件版本须为正整数", code="CONDITION_INVALID", status_code=422)
        value = await service.snapshot(session, user, code, version)
        await service.compile_definition(session, user, value, root=code, inactive_refs=True)
        current = {"id": code, "version": version, **value, "semanticsVersion": 2, "effect": "read_only"}
        current["resourceVersion"] = digest(current)
    else:
        current = await definition(session, user, kind, code, request)
    if version is not None and str(current.get("version")) != str(version):
        raise AppError("当前定义版本与指定版本不一致，请核对已发布定义", code="GOAL_RESOURCE_CHANGED", status_code=409)
    if not path and offset == 0 and len(json.dumps(current, ensure_ascii=False, default=str)) <= 12000:
        return {
            "section": kind,
            "id": code,
            "path": [],
            "fingerprint": current["resourceVersion"],
            "definitionVersion": current.get("version"),
            "data": current,
            "total": len(current),
            "nextOffset": None,
        }
    catalog = {"fingerprint": current["resourceVersion"], kind: [current]}
    return {**page(catalog, kind, code, path=path, offset=offset), "definitionVersion": current.get("version")}
