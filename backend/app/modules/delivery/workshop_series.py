"""Bind portable chart settings to an IoTDB connection or published target definition."""
import math
from copy import deepcopy
from urllib.parse import quote

from pydantic import ConfigDict, Field
from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel
from app.modules.data import dynamic_pointer as pointers
from app.modules.data import iotdb_source as iotdb
from app.modules.data.models import Datasource, DatasourceTable, DsType
from app.modules.governance.policy import enforce
from app.modules.qa import page_execution
from app.modules.static.lineage import identity
from app.modules.static.models import LinkType


class SeriesBinding(ApiModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)
    source: str = Field(min_length=1, max_length=512)
    path_or_table: str | None = Field(default=None, min_length=1, max_length=255)
    measurements: list[str] | None = Field(default=None, max_length=32)
    tag_filters: dict[str, str | bool | int | float] = Field(default_factory=dict, max_length=32)
    object_id: str | None = Field(default=None, min_length=1, max_length=512)


def invalid(message):
    return AppError(message, code="PACKAGE_SERIES_BINDING_INVALID", status_code=422)


def _key(*parts):
    return "/".join(quote(part, safe="") for part in parts)


def _property_spec(raw, prop):
    code = raw.get("datasourceCode") or raw.get("datasource_code") or raw.get("datasourceId") or raw.get("datasource_id")
    path = raw.get("pathOrTable") or raw.get("devicePathTemplate") or raw.get("pathTemplate") or raw.get("table") or raw.get("path")
    if raw.get("enabled") is False or not isinstance(code, str) or not isinstance(path, str) or not path.strip():
        return None
    measures = raw.get("measurements")
    if not isinstance(measures, list):
        measures = [raw.get("measurement") or prop]
    return {"datasource": code, "path": path, "measurements": measures}


async def _definitions(session, user, selected=None, operation="read"):
    from app.modules.qa.workshop_config import load_catalog

    oid = require_ontology_id(session)
    rows = await session.scalars(select(Datasource).where(Datasource.ontology_id == oid,
        Datasource.type == DsType.iotdb, Datasource.internal.is_(False)).order_by(Datasource.code))
    sources = {ds.code: ds for ds in rows}
    if not sources:
        return {}
    defs = {}
    if user.func.get("connections") in ("view", "manage"):
        for ds in sources.values():
            defs[_key("datasource", ds.code)] = {"kind": "datasource", "label": ds.name, "datasource": ds.code}
    catalog = ({"objects": [], "relations": []} if selected and selected.startswith("datasource/")
               else await load_catalog(session, user, launch=False))
    objects = {o["id"]: o for o in catalog["objects"]}
    for obj in objects.values():
        for prop in obj["properties"]:
            raw = prop.get("timeseriesSpec")
            if not isinstance(raw, dict) or prop.get("governanceMask", "none") != "none":
                continue
            spec = _property_spec(raw, prop["api"])
            if spec:
                defs[_key("property", obj["id"], prop["api"])] = {
                    **spec, "kind": "property", "objectType": obj["id"], "prop": prop["api"],
                    "label": f"{obj['name']} · {prop['name']}",
                    "needsObject": "{" in spec["path"] or obj.get("rowAccess") != "all"}
    accessible = {r["id"]: r for r in catalog["relations"] if r.get("linkMode") == "dynamic_iotdb_path"}
    if accessible:
        links = await session.execute(select(LinkType.code, LinkType.pointer_spec_json)
            .where(LinkType.ontology_id == oid, LinkType.code.in_(accessible)))
        for code, raw_spec in links:
            try:
                spec = pointers.DynamicPointerSpec.model_validate(raw_spec)
            except ValueError:
                continue
            if spec.pointer_kind not in ("iotdb_device", "iotdb_series", "iotdb_table"):
                continue
            link = accessible[code]
            defs[_key("relation", code)] = {"kind": "relation", "objectType": link["from"], "relation": code,
                "label": f"{objects[link['from']]['name']} · {link['name']}", "needsObject": True,
                "datasource": spec.target_datasource_code, "pointer": spec, "measurements": spec.measurements}
    result = {}
    for key, source in defs.items():
        ds = sources.get(source["datasource"])
        if ds is None or selected is not None and key != selected:
            continue
        resources = [identity("datasource", ds.code)]
        if source["kind"] == "property":
            resources.append(identity("property", source["objectType"], source["prop"]))
        if source["kind"] == "relation":
            resources.append(identity("relation", source["relation"]))
        try:
            await enforce(session, user, resources, operation, unmasked=True)
        except Forbidden:
            if selected is not None:
                raise
            continue
        result[key] = {**source, "connection": ds}
    return result


async def destination_choices(session, user):
    sources = await _definitions(session, user)
    direct = {s["connection"].id: s for s in sources.values() if s["kind"] == "datasource"}
    if direct:
        tables = await session.execute(select(DatasourceTable.datasource_id, DatasourceTable.name).where(
            DatasourceTable.ontology_id == require_ontology_id(session), DatasourceTable.datasource_id.in_(direct))
            .order_by(DatasourceTable.datasource_id, DatasourceTable.name).limit(2000))
        for ds_id, name in tables:
            src = direct[ds_id]
            model = (src["connection"].tsdb_config_json or {}).get("iotdbModel", "tree")
            kind = "iotdb_table" if model == "table" else "iotdb_device"
            ceilings = pointers._datasource_ceilings(src["connection"], kind)
            if "*" not in name and all(pointers._glob_within_pattern(name, c, iotdb_tree=model != "table") for c in ceilings):
                src.setdefault("paths", []).append(name)
    return {"workshopSeries": [
        {"value": key, **{k: src[k] for k in ("label", "objectType", "needsObject", "kind", "measurements", "paths") if k in src},
         "model": (src["connection"].tsdb_config_json or {}).get("iotdbModel", "tree")}
        for key, src in sources.items()]}


async def _row(session, user, source, object_id, required, operation):
    from app.modules.functions.ontology_sdk import OntologySdk
    if not object_id:
        if source.get("needsObject") or required:
            raise invalid("请选择有权读取的目标对象")
        return {}
    code = source["objectType"]
    await enforce(session, user, [identity("object", code),
        *(identity("property", code, key) for key in sorted(required))], operation, unmasked=True)
    row = await OntologySdk(session, user).get_object(code, object_id, properties=sorted(required) or None)
    if row is None or not required.issubset(row):
        raise NotFound("所选对象或该对象的时序指针不可读取")
    return row


async def _locations(session, user, source, binding, operation):
    from app.modules.qa.explore_api import _TS_PLACEHOLDER_RE, _interpolate_ts_path
    if source["kind"] == "datasource":
        if binding.object_id or not binding.path_or_table:
            raise invalid("现场连接须指定目标设备路径或表")
        return [binding.path_or_table], {}
    if source["kind"] == "property":
        path = source["path"]
        fields = set(_TS_PLACEHOLDER_RE.findall(path)) - {"id", "pk"}
        values = await _row(session, user, source, binding.object_id, fields, operation)
        return [_interpolate_ts_path(path, binding.object_id or "", values)], {}
    spec = source["pointer"]
    via = spec.via_pointer_table
    via_key = (via.get("sourceKeyProp") or via.get("sourceKeyCol")) if via else None
    required = {x["sourceProp"] for x in spec.extra_filter_bindings if x.get("sourceProp") and x.get("targetField")}
    if not via:
        required.add(spec.source_pointer_prop)
    elif via_key:
        required.add(via_key)
    values = await _row(session, user, source, binding.object_id, required, operation)
    values["__id__"] = binding.object_id
    if via:
        bridge = via.get("objectType") or via.get("table")
        bridge_field = via.get("pointerProp") or via.get("pointerCol")
        if not isinstance(via.get("mapping"), dict) and bridge and bridge_field:
            await enforce(session, user, [identity("object", bridge), identity("property", bridge, bridge_field)],
                          operation, unmasked=True)
        mappings = await pointers._resolve_via_pointer_table(session, user, via, [values], "__id__")
        raw_values = mappings.get(str(values[via_key or "__id__"]), [])
    else:
        raw_values = pointers.extract_row_pointers(values, spec.source_pointer_prop, multi_value=spec.source_multi_value)
    tags = {}
    for entry in spec.extra_filter_bindings:
        src, target = entry.get("sourceProp"), entry.get("targetField")
        if src and target:
            if values.get(src) is None:
                raise invalid("指针关系的标签条件缺少目标行取值")
            tags[target] = values[src]
    ds = source["connection"]
    ceilings = pointers._datasource_ceilings(ds, spec.pointer_kind)
    pointers._enforce_allowed_pattern_within_ceilings(spec.allowed_pattern, ceilings, spec.pointer_kind)
    paths = [pointers.expand_and_validate_pointer(raw, pointer_kind=spec.pointer_kind,
        pointer_template=spec.pointer_template, allowed_pattern=spec.allowed_pattern, datasource_ceilings=ceilings)
        for raw in raw_values]
    return paths, tags


def _location(source, binding, paths, required_tags, card):
    ds = source["connection"]
    model = (ds.tsdb_config_json or {}).get("iotdbModel", "tree").lower()
    pointer_kind = "iotdb_table" if model == "table" else "iotdb_device"
    if source.get("pointer") and (source["pointer"].pointer_kind == "iotdb_table") != (model == "table"):
        raise invalid("指针关系与现场 IoTDB 模型不一致")
    paths = list(dict.fromkeys(paths))
    path = binding.path_or_table or (paths[0] if len(paths) == 1 else None)
    if not path or path not in paths or "*" in path:
        raise invalid("请选择已登记范围内的一个具体设备路径或表")
    path = pointers.expand_and_validate_pointer(path, pointer_kind=pointer_kind, pointer_template="{value}",
        allowed_pattern="*", datasource_ceilings=pointers._datasource_ceilings(ds, pointer_kind))
    available = source.get("measurements", [])
    measurements = binding.measurements if binding.measurements is not None else list(available)
    if ((available or card.get("requiresMeasurements")) and not measurements
            or any(not isinstance(m, str) or not iotdb._MEASUREMENT_RE.fullmatch(m) or "*" in m for m in measurements)
            or available and set(measurements) - set(available)):
        raise invalid("请选择时序定义中明确的目标测点")
    tags = {**binding.tag_filters, **required_tags}
    if (model != "table" and tags or card.get("requiresTags") and not tags
            or any(k in binding.tag_filters and binding.tag_filters[k] != v for k, v in required_tags.items())
            or any(type(v) not in (int, float, bool, str) or isinstance(v, str) and len(v) > 512
                   or isinstance(v, float) and not math.isfinite(v) for v in tags.values())):
        raise invalid("请使用表模型的有效目标标签，保留原范围及所选对象的关系条件")
    return {"datasourceCode": ds.code, "pathOrTable": path, "measurements": measurements, "tagFilters": tags}


async def _resolve_location(session, user, mapping, card, operation):
    binding = SeriesBinding.model_validate(mapping)
    sources = await _definitions(session, user, selected=binding.source, operation=operation)
    source = sources.get(binding.source)
    if source is None:
        raise NotFound("目标时序连接、已发布属性或指针关系不可访问")
    paths, tags = await _locations(session, user, source, binding, operation)
    location = _location(source, binding, paths, tags, card)
    return binding, source["connection"], location


async def resolve(session, user, mapping, card):
    binding, ds, location = await _resolve_location(session, user, mapping, card, "read")
    plan = {"kind": page_execution.TIMESERIES_PLAN_KIND, "query": {**location, **deepcopy(card["series"])}}
    q = page_execution.timeseries_query(plan)
    iotdb.build_iotdb_sql(model=(ds.tsdb_config_json or {}).get("iotdbModel", "tree"), path_or_table=q["pathOrTable"],
        measurements=q["measurements"], mode=q["mode"], agg=q["agg"], start_ms=0, end_ms=1, interval=q["interval"],
        tag_filters=q["tagFilters"], limit=q["limit"], time_column=iotdb._resolve_time_column(ds.tsdb_config_json))
    await page_execution.authorize_timeseries_access(session, user, plan)
    plan["seriesBinding"] = binding.model_dump(by_alias=True, mode="json", exclude_none=True)
    return {"sem_plan": {"execution": plan}}, {"binding": plan["seriesBinding"], "connectionVersion": ds.lock_version,
        "location": location}


async def authorize_saved(session, user, plan, *, operation="read"):
    _, _, location = await _resolve_location(session, user, plan["seriesBinding"], {}, operation)
    query = page_execution.timeseries_query(plan)
    if any(query[key] != value for key, value in location.items()):
        raise invalid("目标对象或时序来源已变化，请重新映射卡片")
