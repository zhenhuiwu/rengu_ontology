"""Portable definitions for private Workshop pages and the collections they use."""

import hashlib
import hmac
import json
from copy import deepcopy

from sqlalchemy import select

from app.common.auth import check_func
from app.common.context import ViewContext
from app.core.errors import AppError, NotFound
from app.db.dialects import get_adapter
from app.modules.auto_ontology.assistant_contracts import clean_json
from app.modules.delivery.models import ObjectCollection
from app.modules.delivery import workshop_sql
from app.modules.qa import page_execution as execution
from app.modules.qa.models import CardViz, QaPage, QaPageCard
from app.modules.qa.repo import PageRepo
from app.modules.qa.schemas import WorkshopConfig
from app.modules.qa.service import effective_user
from app.modules.qa.workshop_config import check_filters, expression_type, load_catalog, validate_config


PAGES = {"workshop": "qa-pages", "collection": "object-types"}
KINDS = frozenset(PAGES)
_IDS_PREFIX = "$destinationObjectSelection:"
_BOUND_CARD = "destinationCard"
_BOUND_SERIES = "destinationSeries"
_REPLACEMENT_PLAN = "destination-query-v1"


def invalid(message):
    return AppError(message, code="PACKAGE_WORKSHOP_INVALID", status_code=422)


def _json(model, **options):
    return model.model_dump(mode="json", by_alias=True, exclude_none=True, **options)


async def _owner(session, user):
    actor = await execution.current_viewer(session, user)
    pk, _ = await effective_user(session, actor, ViewContext())
    return pk


async def inventory(session, user):
    queries = []
    if user.func.get(PAGES["workshop"]) in ("view", "manage") and not user.is_service_account and user.ontology_ids is None:
        pk = await _owner(session, user)
        queries.append(("workshop", select(QaPage.code, QaPage.name).where(
            QaPage.ontology_id == user.ontology_id, QaPage.owner_id == pk, QaPage.workshop.is_not(None))))
    if user.func.get(PAGES["collection"]) in ("view", "manage"):
        queries.append(("collection", select(ObjectCollection.code, ObjectCollection.name).where(
            ObjectCollection.ontology_id == user.ontology_id)))
    items = []
    for target, query in queries:
        rows = (await session.execute(query.order_by(query.selected_columns.code).limit(1001))).all()
        if len(rows) > 1000:
            raise invalid("单模块超过1000项，请先缩小交付范围")
        items.extend({"key": f"{target}/{code}", "target": target, "id": code, "name": name, "api": code}
                     for code, name in rows)
    return items


async def _page(session, user, code, *, workshop=True):
    pk = await _owner(session, user)
    page = await PageRepo(session).detail(code)
    if page is None or page.ontology_id != user.ontology_id or page.owner_id != pk or workshop and not page.workshop:
        raise NotFound("当前本体中找不到自己拥有的页面")
    return page


async def lock(session, user, target, code):
    if target == "collection":
        await session.scalar(select(ObjectCollection.id).where(
            ObjectCollection.ontology_id == user.ontology_id, ObjectCollection.code == code).with_for_update())


def _expressions(node, path=()):
    if node:
        yield path, node
        for key in ("source", "left", "right"):
            if key in node:
                yield from _expressions(node[key], (*path, key))


def _is_reference(prop):
    kind = str(prop.get("type", "")).lower()
    return prop.get("pk") or kind in {"ref", "reference"} or kind.startswith("对象引用")


def _identity_fields(catalog, object_type):
    objects = {obj["id"]: obj for obj in catalog["objects"]}
    obj = objects.get(object_type)
    if obj is None:
        raise invalid("交付范围引用了当前不可见的主对象")
    ids = {}
    for prop in obj["properties"]:
        if _is_reference(prop):
            declared = str(prop.get("type", "")).partition("·")[2].strip()
            matches = [o["id"] for o in objects.values() if declared and declared in (o["id"], o.get("api"), o.get("name"))]
            ids[prop["api"]] = matches[0] if len(matches) == 1 else None
    ids[obj.get("primaryKey")] = object_type
    for rel in catalog["relations"]:
        for end, other in (("from", "to"), ("to", "from")):
            code = rel.get(end)
            if code in objects and objects[code].get("primaryKey") == rel.get(end + "Prop"):
                if rel.get("via") == object_type:
                    ids[rel.get("via" + end.title() + "Prop")] = code
                elif not rel.get("via") and rel.get(other) == object_type:
                    ids.setdefault(rel.get(other + "Prop"), code)
    return ids


def _masked(value, object_type=None):
    if value is None or value == []:
        return value
    if isinstance(value, dict):
        if "$target" in value:
            return {k: v for k, v in value.items() if k != "objectType"} | ({"objectType": object_type} if object_type else {})
        return {k: v if k == "op" else _masked(v, object_type) for k, v in value.items()}
    sample = value[0] if isinstance(value, list) else value
    family = "number" if type(sample) in (float, int) else "boolean" if type(sample) is bool else None
    return {"$target": "list" if isinstance(value, list) else "scalar",
            **({"objectType": object_type} if object_type else {}), **({"valueType": family} if family else {})}


def _mask_source(node, catalog, code):
    if node.get("objectIds"):
        node["objectIds"] = [_IDS_PREFIX + code]
    fields = _identity_fields(catalog, code)
    filters = node.get("filters") or {}
    for field in fields.keys() & filters:
        filters[field] = _masked(filters[field], fields[field])


def _protect_scopes(target, draft, catalog):
    if target == "collection":
        _mask_source(draft["query"], catalog, draft["objectType"])
        return
    cfg = draft["workshop"]
    model = WorkshopConfig.model_validate(cfg)
    _mask_source(cfg, catalog, cfg["objectType"])
    for path, node in _expressions(cfg.get("expression")):
        if node["kind"] == "filter":
            parsed = model.expression
            for part in path:
                parsed = getattr(parsed, part)
            code = expression_type(parsed.source, catalog, check_predicates=False)
            _mask_source(node, catalog, code)


def _card_definition(card):
    fallback = {"title": card.title, "viz": card.viz.value, "kind": _REPLACEMENT_PLAN, _BOUND_CARD: True}
    if card.pending_cr:
        return fallback
    try:
        plan = execution.execution(card)
    except AppError as exc:
        if exc.code != "PAGE_EXECUTION_UNAVAILABLE":
            raise
        return fallback
    kind = plan["kind"]
    result = {"title": card.title, "viz": card.viz.value, "kind": kind}
    if kind == execution.METRIC_PLAN_KIND:
        metric, query = execution.metric_query(plan)
        result.update(metricId=metric, query=_json(query, exclude_unset=True, exclude={"release_version"}))
    elif kind == execution.METRIC_SYSTEM_PLAN_KIND:
        query = execution.metric_system_query(plan)
        result["query"] = _json(query, exclude={"container_codes"})
        if query.container_codes:
            result[_BOUND_CARD] = True
    elif kind == execution.TIMESERIES_PLAN_KIND:
        raw = plan.get("query") or plan
        query = execution.timeseries_query(plan)
        result["series"] = {k: query[k] for k in ("mode", "agg", "window", "interval", "limit", "unit") if query.get(k) is not None}
        # Keep relative windows relative; timeseries_query resolves them to wall-clock times for execution.
        for key, alternate in (("startTime", "start_time"), ("endTime", "end_time")):
            if raw.get(key) or raw.get(alternate):
                result["series"][key] = raw.get(key) or raw[alternate]
        result["requiresTags"] = bool(query["tagFilters"])
        result["requiresMeasurements"] = bool(query["measurements"])
        result[_BOUND_SERIES] = True
    else:
        result[_BOUND_CARD] = True
    return result


async def read(session, user, target, code):
    from app.modules.data.secrets import signing_key_material
    from app.modules.delivery.contracts import digest

    check_func(user, PAGES[target], "view")
    if target == "collection":
        row = await session.scalar(select(ObjectCollection).where(
            ObjectCollection.ontology_id == user.ontology_id, ObjectCollection.code == code))
        if row is None:
            raise NotFound("对象集合不存在")
        draft = {"name": row.name, "objectType": row.object_type, "mode": row.definition["mode"],
                 "query": deepcopy(row.definition["query"])}
        state = [draft, row.definition.get("ids")]
    else:
        row = await _page(session, user, code)
        draft = {"name": row.name, "workshop": deepcopy(row.workshop), "cards": [_card_definition(c) for c in row.cards]}
        state = [row.name, row.workshop, [(c.title, c.viz.value, c.sem_plan, c.pending_cr) for c in row.cards]]
    # Fingerprint definitions only; source IDs and SQL never enter the manifest or the public digest input.
    revision = hmac.new(signing_key_material(), f"rengu:delivery:{user.ontology_id}:{target}:{code}:{digest(state)}".encode(),
                        hashlib.sha256).hexdigest()
    catalog = await load_catalog(session, user, launch=False)
    if target == "workshop":
        validate_config(WorkshopConfig.model_validate(draft["workshop"]), catalog)
        candidates = [(stored, spec) for stored, spec in zip(row.cards, draft["cards"], strict=True)
                      if spec["kind"] == execution.PLAN_KIND]
        if candidates:
            release = await execution.ReleaseRepo(session).latest()
            for stored, spec in candidates:
                try:
                    logical = await workshop_sql.extract(session, user, stored, release, catalog)
                except (workshop_sql.NotPortable, ValueError):
                    continue
                except AppError as exc:
                    if exc.status_code not in (403, 404, 409, 422):
                        raise
                    continue
                spec.pop(_BOUND_CARD)
                spec["logicalQuery"] = logical
        await _protect_metric_filters(session, user, draft, catalog)
    else:
        obj = next((o for o in catalog["objects"] if o["id"] == draft["objectType"]), None)
        if obj is None:
            raise invalid("集合引用了当前不可见的对象")
        check_filters(draft["query"].get("filters", {}), obj)
    _protect_scopes(target, draft, catalog)
    return {"target": target, "id": code, "definitionVersion": str(row.lock_version) if target == "collection" else revision,
            "draft": clean(target, draft), "edit": {}}


def visit(target, draft, identity, version):
    result = deepcopy(draft)
    for parent, field, _, kind, _ in _inputs(target, result):
        if kind == "ids" and field == "objectIds":
            selected_type = parent[field][0][len(_IDS_PREFIX):]
            parent[field] = [_IDS_PREFIX + identity("object", selected_type, True)]
        elif kind in ("list", "scalar") and parent[field].get("objectType"):
            parent[field]["objectType"] = identity("object", parent[field]["objectType"], True)
    if target == "collection":
        result["objectType"] = identity("object", result["objectType"], True)
        return result
    cfg = result["workshop"]
    cfg["objectType"] = identity("object", cfg["objectType"], True)
    if cfg.get("collectionId"):
        cfg["collectionId"] = identity("collection", cfg["collectionId"], True)
    for field, kind in (("relationIds", "relation"), ("actionIds", "action")):
        cfg[field] = [identity(kind, code, True) for code in cfg.get(field, [])]
    for _, node in _expressions(cfg.get("expression")):
        for field, kind in (("objectType", "object"), ("relationId", "relation")):
            if field in node:
                node[field] = identity(kind, node[field], True)
    for card in result["cards"]:
        if "logicalQuery" in card:
            for source in card["logicalQuery"]["sources"]:
                source["objectType"] = identity("object", source["objectType"], True)
        if "metricId" in card:
            metric, query = card["metricId"], card["query"]
            card["metricId"] = identity("metric", metric, True)
            query["metricVersion"] = version("metric", metric, query["metricVersion"])
        elif (query := card.get("query")) and query.get("rootMetricCode"):
            query["rootMetricCode"] = identity("metric", query["rootMetricCode"], True)
    return result


async def _protect_metric_filters(session, user, draft, catalog):
    from app.modules.static.metric_execution_contract import resolve_metric_revision
    from app.modules.static.metric_relation import _field

    def portable_dimensions(contract):
        # A composed metric groups only by dimensions common to all of its children.
        children = contract.get("dependencies") or []
        if children:
            return set.intersection(*(portable_dimensions(c["executionContract"]) for c in children))
        plan = (contract.get("normalizedDefinition", {}).get("execDef") or {}).get("relationPlan") or {}
        if not plan:
            return set()
        objects = {plan["root"]["alias"]: plan["root"]["objectType"]}
        relations = {r["id"]: r for r in contract["relations"]}
        for join in plan["joins"]:
            objects[join["alias"]] = relations[join["relation"]]["to" if join["direction"] == "forward" else "from"]
        portable_fields = set()
        for dim in plan["dimensions"]:
            column = _field(dim["field"])
            if column.name not in _identity_fields(catalog, objects[column.table]):
                portable_fields.add(dim["id"])
        return portable_fields

    for card in draft["cards"]:
        query = card.get("query") or {}
        filters = query.get("filters") or {}
        if not filters:
            continue
        safe = set()
        if card["kind"] == execution.METRIC_PLAN_KIND:
            metric = await resolve_metric_revision(session, user, card["metricId"], query["metricVersion"])
            safe = portable_dimensions(metric.get("executionContract") or {})
        for key in filters.keys() - safe:
            filters[key] = _masked(filters[key])


def _filter_inputs(filters, prefix):
    for key, value in sorted(filters.items()):
        fields = [(filters, key, value, (*prefix, key))]
        if isinstance(value, dict) and "$target" not in value:
            fields = [(value, k, v, (*prefix, key, k)) for k, v in sorted(value.items()) if k != "op"]
        for parent, field, item, path in fields:
            if isinstance(item, dict) and "$target" in item:
                if (set(item) - {"$target", "objectType", "valueType"} or item["$target"] not in ("list", "scalar")
                        or item.get("valueType") not in (None, "number", "boolean")
                        or "objectType" in item and (not isinstance(item["objectType"], str) or not 1 <= len(item["objectType"]) <= 64)):
                    raise invalid("筛选映射须声明标量或值列表")
                yield parent, field, path, item["$target"], f"{key} 的目标筛选值"


def _inputs(target, draft):
    if target == "collection":
        if draft["mode"] == "fixed":
            yield draft, "ids", ("ids",), "ids", "目标集合的固定对象编号"
        yield from _filter_inputs(draft["query"].get("filters") or {}, ("query", "filters"))
        return
    cfg = draft["workshop"]
    nodes = [(("workshop",), cfg)]
    nodes.extend((("workshop", "expression", *path), node)
                 for path, node in _expressions(cfg.get("expression")) if node["kind"] == "filter")
    for path, node in nodes:
        if node.get("objectIds"):
            ids = node["objectIds"]
            if len(ids) != 1 or not ids[0].startswith(_IDS_PREFIX) or not 1 <= len(ids[0][len(_IDS_PREFIX):]) <= 64:
                raise invalid("页面固定对象须在目标本体选择")
            yield node, "objectIds", (*path, "objectIds"), "ids", "页面范围的目标对象编号"
        yield from _filter_inputs(node.get("filters") or {}, (*path, "filters"))
    for index, card in enumerate(draft["cards"]):
        if not isinstance(card, dict) or not isinstance(card.get("title"), str) or "viz" not in card or "kind" not in card:
            raise invalid("卡片须提供标题、展示方式和查询类型")
        if card.get(_BOUND_CARD):
            yield card, _BOUND_CARD, ("cards", str(index)), "card", f"「{card['title']}」的目标查询卡片"
        elif card.get(_BOUND_SERIES):
            yield card, _BOUND_SERIES, ("cards", str(index)), "series", f"「{card['title']}」的目标时序来源"
        if "query" in card:
            if not isinstance(card["query"], dict) or not isinstance(card["query"].get("filters", {}), dict):
                raise invalid("卡片查询与筛选须为对象")
            yield from _filter_inputs(card["query"].get("filters") or {}, ("cards", str(index), "filters"))
        if "logicalQuery" in card:
            query = card["logicalQuery"]
            workshop_sql.inspect(query)
            yield from _filter_inputs(query["parameters"], ("cards", str(index), "parameters"))


def _key(path):
    return "/".join(part.replace("~", "~0").replace("/", "~1") for part in path)


def _shape_card(card):
    if not isinstance(card, dict) or not isinstance(card.get("title"), str) or not 1 <= len(card["title"].strip()) <= 60:
        raise invalid("页面卡片须提供有效标题")
    viz = CardViz(card["viz"])
    if card.get("kind") == _REPLACEMENT_PLAN and card.get(_BOUND_CARD) is True and set(card) == {"title", "viz", "kind", _BOUND_CARD}:
        return
    expected = (execution.METRIC_SYSTEM_PLAN_KIND if viz.value in execution.METRIC_SYSTEM_VIZ else
                execution.TIMESERIES_PLAN_KIND if viz == CardViz.timeseries else execution.METRIC_PLAN_KIND)
    kind = card.get("kind")
    if kind != expected and not (kind == execution.PLAN_KIND and viz == CardViz.table):
        raise invalid("卡片的展示方式与查询合同不一致")
    base = {"title", "viz", "kind"}
    if kind == execution.PLAN_KIND and set(card) == base | {"logicalQuery"}:
        workshop_sql.inspect(card["logicalQuery"])
        return
    if card.get(_BOUND_SERIES) is True and kind != execution.TIMESERIES_PLAN_KIND:
        raise invalid("时序来源映射只适用于时序卡片")
    if card.get(_BOUND_CARD) is True or card.get(_BOUND_SERIES) is True:
        if kind == execution.TIMESERIES_PLAN_KIND:
            from app.modules.data.iotdb_source import IoTDBQueryIn

            series = card.get("series")
            source_fields = {_BOUND_CARD} if _BOUND_SERIES not in card else {_BOUND_SERIES, "requiresMeasurements"}
            if (set(card) != base | source_fields | {"series", "requiresTags"} or type(card["requiresTags"]) is not bool
                    or _BOUND_SERIES in card and type(card.get("requiresMeasurements")) is not bool
                    or not isinstance(series, dict) or set(series) - {"mode", "agg", "limit", "window", "interval", "unit", "startTime", "endTime"}
                    or "mode" not in series or series.get("window") not in (None, *execution._TS_WINDOW_DELTAS)):
                raise invalid("时序卡片的窗口、聚合方式或目标映射无效")
            IoTDBQueryIn.model_validate({"datasourceCode": "source", "pathOrTable": "path", **series})
            return
        if kind == execution.PLAN_KIND and set(card) == base | {_BOUND_CARD}:
            return
        if kind != execution.METRIC_SYSTEM_PLAN_KIND:
            raise invalid("目标查询卡片映射格式无效")
        base.add(_BOUND_CARD)
    if not isinstance(card.get("query"), dict):
        raise invalid("卡片缺少查询合同")
    if kind == execution.METRIC_PLAN_KIND:
        if (set(card) != {"title", "viz", "kind", "metricId", "query"} or "metricVersion" not in card["query"]
                or any("_" in key or key == "releaseVersion" for key in card["query"])):
            raise invalid("指标卡片须绑定可迁移的固定指标版本")
        execution.metric_query(card)
    elif kind == execution.METRIC_SYSTEM_PLAN_KIND:
        from app.modules.static.metric_systems import EvaluateSystemIn, _normalize_eval_filters

        if set(card) != base | {"query"} or set(card["query"]) - {"mode", "rootMetricCode", "filters", "period", "days"}:
            raise invalid("跨本体指标体系卡片须重绑本地指标容器")
        query = EvaluateSystemIn.model_validate(card["query"])
        _normalize_eval_filters(query.filters)
    else:
        raise invalid("物理来源查询须选择目标本体中已保存的卡片")


def clean(target, draft):
    from app.modules.qa.explore_api import ExploreIn

    if not isinstance(draft, dict) or not isinstance(draft.get("name"), str):
        raise invalid("交付定义缺少名称")
    value = deepcopy(clean_json(draft, max_chars=512*1024, max_depth=24))
    value["name"] = value["name"].strip()
    if not 1 <= len(value["name"]) <= (120 if target == "collection" else 30):
        raise invalid("页面或集合名称长度不符合要求")
    if target == "collection":
        if (set(value) != {"name", "mode", "objectType", "query"} or value["mode"] not in ("fixed", "dynamic")
                or not isinstance(value["objectType"], str) or not 1 <= len(value["objectType"]) <= 64
                or not isinstance(value["query"], dict) or set(value["query"]) - {"kw", "filters", "sort", "asOf", "includePendingOverlay"}):
            raise invalid("集合须使用可迁移的对象与查询定义")
        value["query"] = _json(ExploreIn.model_validate(value["query"]), exclude={"page", "size", "with_facets"})
    else:
        if (set(value) != {"name", "workshop", "cards"} or not isinstance(value["cards"], list)
                or len(value["cards"]) > execution.MAX_CARDS):
            raise invalid("页面须提供编排及有序卡片")
        value["workshop"] = _json(WorkshopConfig.model_validate(value["workshop"]))
        if any(node["kind"] == "interface" for _, node in _expressions(value["workshop"].get("expression"))):
            raise invalid("Workshop 编排需要可定位到单个对象类型的表达式")
    probe = deepcopy(value)
    for parent, field, _, kind, _ in _inputs(target, probe):
        if kind not in ("card", "series"):
            parent[field] = ["target"] if kind in ("list", "ids") else "target"
    for card in probe.get("cards", []):
        _shape_card(card)
    return value


def portable(target, draft):
    value = clean(target, draft)
    requirements = []
    for holder, field, path, kind, label in _inputs(target, value):
        item = {"kind": "assetBinding", "key": _key(path), "label": label}
        if kind == "series":
            item.update(input="iotdbSeries", choicesFrom="workshopSeries",
                        requiresMeasurements=holder["requiresMeasurements"], requiresTags=holder["requiresTags"])
        elif kind == "card":
            item.update(input="text", choicesFrom="workshopCards_" + CardViz(holder["viz"]).name + "_" + holder["kind"],
                        source="原查询口径待补全，选择同类目标卡片替换" if holder["kind"] == _REPLACEMENT_PLAN else "选择已核对业务条件的目标页面卡片")
        else:
            item.update(input="json", source='["目标编号"]' if kind == "ids" else '["目标值"]' if kind == "list" else '"目标值"')
            code = (value["objectType"] if target == "collection" and kind == "ids" else
                    holder[field][0][len(_IDS_PREFIX):] if kind == "ids" else holder[field].get("objectType"))
            if code:
                item.update(input="objectId" if kind == "scalar" else "objectIds", objectType=code, choicesFrom="objects")
        requirements.append(item)
    return value, requirements


async def binding_choices(session, user):
    if user.func.get("qa-pages") not in ("view", "manage") or user.is_service_account or user.ontology_ids is not None:
        return {}
    pk = await _owner(session, user)
    rows = await session.execute(select(QaPage.code, QaPage.name, QaPageCard.card_key, QaPageCard.title,
        QaPageCard.viz, QaPageCard.sem_plan).join(QaPageCard, QaPageCard.page_id == QaPage.id).where(
        QaPage.ontology_id == user.ontology_id, QaPage.owner_id == pk, QaPageCard.pending_cr.is_(None))
        .order_by(QaPage.code, QaPageCard.sort_order))
    from app.modules.delivery.workshop_series import destination_choices
    out = await destination_choices(session, user)
    for code, name, key, title, viz, sem_plan in rows:
        plan = (sem_plan or {}).get("execution") or {}
        kind = plan.get("kind")
        if kind not in (execution.PLAN_KIND, execution.TIMESERIES_PLAN_KIND, execution.METRIC_SYSTEM_PLAN_KIND, execution.METRIC_PLAN_KIND):
            continue
        choice = {"value": f"{code}/{key}", "label": f"{name} · {title}"}
        out.setdefault("workshopCards_" + viz.name + "_" + _REPLACEMENT_PLAN, []).append(choice)
        if kind == execution.METRIC_SYSTEM_PLAN_KIND:
            try:
                if not execution.metric_system_query(plan).container_codes:
                    continue
            except AppError:
                continue
        out.setdefault("workshopCards_" + viz.name + "_" + kind, []).append(choice)
    return out


async def _destination_card(session, user, choice, incoming):
    from app.common.ontology import require_ontology_id
    from app.common.sql_guard import assert_single_select, ensure_governed_tables, governed_tables, normalize_read_identifiers
    from app.modules.governance.query_guard import check_sql

    if not isinstance(choice, str) or choice.count("/") != 1:
        raise invalid("请选择目标页面中同类展示方式的查询卡片")
    page_id, key = choice.split("/")
    page = await _page(session, user, page_id, workshop=False)
    card = next((c for c in page.cards if c.card_key == key), None)
    if card is None or card.viz.value != incoming["viz"]:
        raise invalid("选择的目标卡片不存在或展示方式不同")
    await ensure_governed_tables(session)
    release = await execution.ReleaseRepo(session).latest()
    plan = await execution.validate_plan(card, release, session)
    if incoming["kind"] not in (_REPLACEMENT_PLAN, plan["kind"]):
        raise invalid("目标卡片的查询类型与迁入卡片不同")
    fields = {}
    if plan["kind"] == execution.TIMESERIES_PLAN_KIND:
        await execution.authorize_timeseries_access(session, user, plan)
        if incoming.get("requiresTags") and not execution.timeseries_query(plan)["tagFilters"]:
            raise invalid("请选择已限定标签范围的目标时序卡片")
    elif plan["kind"] == execution.PLAN_KIND:
        tree = assert_single_select(plan["sql"])
        tables = governed_tables(require_ontology_id(session), session)
        normalize_read_identifiers(tree, tables)
        await check_sql(session, user, tree, tables)
    elif plan["kind"] == execution.METRIC_PLAN_KIND:
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity
        metric, query = await execution.metric_definition(session, user, plan)
        await enforce(session, user, [identity("metric", metric["id"])], "read", unmasked=True)
        number = int(query.metric_version[1:])
        fields.update(metric_code=metric["id"], metric_name=str(metric.get("name") or metric["id"])[:64],
                      metric_version=number if number <= 2**31 - 1 else None)
    else:
        check_func(user, "metrics", "view")
        query = execution.metric_system_query(plan)
        if incoming["kind"] != _REPLACEMENT_PLAN and not query.container_codes:
            raise invalid("目标指标体系卡片须指定容器以保留集合范围")
        from app.modules.static.metric_systems import MetricContainer
        codes = set(await session.scalars(select(MetricContainer.code).where(
            MetricContainer.ontology_id == user.ontology_id, MetricContainer.code.in_(query.container_codes or []))))
        if codes != set(query.container_codes or []):
            raise invalid("目标卡片的指标容器已变化")
    sem_plan = {"execution": deepcopy(plan)}
    fields["sem_plan"] = sem_plan
    if plan["kind"] == execution.PLAN_KIND:
        if card.sem_plan.get("metricColumns"):
            sem_plan["metricColumns"] = deepcopy(card.sem_plan["metricColumns"])
        # This is a reference to the destination's own query, used by its regular cross-release checks.
        fields["source_turn_id"] = card.source_turn_id
    # Prior steps can publish unrelated definitions. Hash the selected saved contract, not the head
    # release stamp that validate_plan adds during this request.
    return fields, {"page": page_id, "card": key, "sourceContract": card.sem_plan, "turn": card.source_turn_id}


async def bind(session, user, node, option, draft):
    from app.modules.delivery.contracts import digest

    target = node["target"]
    choices = option.get("assetBindings") or {}
    _, requirements = portable(target, node["draft"])
    if (node.get("requirements") != requirements or not isinstance(choices, dict)
            or set(choices) != {item["key"] for item in requirements}):
        raise invalid("请为每个本地对象范围和查询卡片选择目标映射")
    value = clean(target, draft)
    resolved, evidence = {}, {}
    if option.get("newName"):
        value["name"] = option["newName"]
        value = clean(target, value)
    for parent, field, path, kind, label in _inputs(target, value):
        key = _key(path)
        item = choices[key]
        if kind in ("series", "card"):
            from app.modules.delivery.workshop_series import resolve as resolve_series
            reader = resolve_series if kind == "series" else _destination_card
            definition, basis = await reader(session, user, item, parent)
            resolved[key] = definition
            evidence[key] = digest(basis)
            continue
        atoms = item if isinstance(item, list) else [item]
        if ((kind != "scalar") != isinstance(item, list) or not 1 <= len(atoms) <= (5000 if target == "collection" else 10000)
                or any(type(v) not in (int, float, str, bool) or isinstance(v, str) and (not v or len(v) > 512)
                       for v in atoms)
                or kind == "ids" and (not all(isinstance(v, str) for v in atoms) or len(set(atoms)) != len(atoms))):
            raise invalid(f"请填写有效的{label}")
        marker = parent.get(field)
        if isinstance(marker, dict) and (family := marker.get("valueType")):
            try:
                atoms = [json.loads(v.lower() if family == "boolean" else v) if isinstance(v, str) else v for v in atoms]
            except ValueError:
                raise invalid(f"请填写符合原字段类型的{label}") from None
            types = (int, float) if family == "number" else (bool,)
            if any(type(v) not in types for v in atoms):
                raise invalid(f"请填写符合原字段类型的{label}")
            item = atoms if kind == "list" else atoms[0]
        clean_json(item)
        resolved[key] = deepcopy(item)
        evidence[key] = digest(item)
    # Keep local query plans server-side. The durable installation stores only the chosen local references.
    if resolved:
        value["_resolvedInputs"] = resolved
    return value, evidence


async def preflight_problem(session, user, node, option, current):
    if node["target"] != "workshop" or option.get("mode") == "reuse":
        return None
    if user.is_service_account or user.ontology_ids is not None:
        return "请以目标本体的真实成员身份安装操作页"
    name = (option.get("newName") or node["draft"]["name"]).strip()
    if not 1 <= len(name) <= 30:
        return "请填写1至30字的目标页面名称"
    owner = await _owner(session, user)
    found = await session.scalar(select(QaPage.code).where(QaPage.ontology_id == user.ontology_id,
        QaPage.owner_id == owner, QaPage.name == name))
    if found and (option.get("mode") != "update" or not current or current["id"] != found):
        return "已有同名页面，请修改目标页面名称或选择更新"
    return None


async def _local_metric_card(session, user, card, release):
    from app.modules.static.metric_execution_contract import resolve_metric_revision
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    check_func(user, "metrics", "view")
    query = deepcopy(card["query"])
    plan = {"kind": card["kind"], "query": query}
    model_fields = {}
    if release is not None:
        plan.update(releaseId=release.id, releaseVer=release.ver)
    if card["kind"] == execution.METRIC_PLAN_KIND:
        if release is None:
            raise invalid("指标卡需要目标本体已保存的发布版本")
        metric = await resolve_metric_revision(session, user, card["metricId"], query["metricVersion"])
        await enforce(session, user, [identity("metric", metric["id"])], "read", unmasked=True)
        plan["metricId"] = metric["id"]
        execution.metric_query(plan)
        number = int(query["metricVersion"][1:])
        model_fields = {"metric_code": metric["id"], "metric_name": str(metric.get("name") or metric["id"])[:64],
                        "metric_version": number if number <= 2**31 - 1 else None}
    elif query.get("rootMetricCode"):
        metric = await resolve_metric_revision(session, user, query["rootMetricCode"])
        await enforce(session, user, [identity("metric", metric["id"])], "read", unmasked=True)
    return {"sem_plan": {"execution": plan}, **model_fields}


async def install(session, user, target, draft, *, target_id=None):
    from app.modules.qa import pages_api as pages

    check_func(user, PAGES[target], "manage")
    resolved = draft.get("_resolvedInputs", {})
    value = clean(target, {key: item for key, item in draft.items() if key != "_resolvedInputs"})
    catalog = await load_catalog(session, user, launch=False)
    protected = deepcopy(value)
    _protect_scopes(target, protected, catalog)
    if target == "workshop":
        await _protect_metric_filters(session, user, protected, catalog)
        for spec in value["cards"]:
            if logical := spec.get("logicalQuery"):
                codes = {src["objectType"] for src in logical["sources"]}
                workshop_sql.check_inputs(logical, {code: _identity_fields(catalog, code) for code in codes})
    if protected != value:
        raise invalid("目标主键或对象引用的筛选值须由目标本体显式映射")
    inputs = list(_inputs(target, value))
    if set(resolved) != {_key(path) for _, _, path, _, _ in inputs}:
        raise invalid("目标映射不完整，请重新预检")
    for parent, field, path, _, _ in inputs:
        parent[field] = resolved[_key(path)]
    if target == "collection":
        from app.modules.delivery.router import CollectionIn, CollectionPut, create_collection, update_collection

        if target_id is None:
            return (await create_collection(CollectionIn.model_validate(value), session, user))["id"]
        row = await session.scalar(select(ObjectCollection).where(ObjectCollection.ontology_id == user.ontology_id,
                                  ObjectCollection.code == target_id).with_for_update().execution_options(populate_existing=True))
        if row is None:
            raise NotFound("目标集合不存在")
        return (await update_collection(target_id, CollectionPut(lock_version=row.lock_version, **value), session, user))["id"]

    ctx = ViewContext()
    config = WorkshopConfig.model_validate(value["workshop"])
    if target_id is None:
        body = pages.PageCreateIn(name=value["name"], page_type="workshop", workshop=config)
        target_id = await pages._create_page(body, session, user, ctx, definition_only=True)
    await get_adapter(session).xact_lock(session, f"qa.page.cards.{target_id}")
    _, page = await pages._load(session, user, ctx, target_id, "owner")
    if page.workshop is None:
        raise NotFound("目标操作页不存在")
    if config != WorkshopConfig.model_validate(page.workshop):
        await pages.store_workshop(target_id, pages.WorkshopUpdate(lock_version=page.lock_version, workshop=config),
                                   session, user, ctx)
    if page.name != value["name"]:
        await pages._check_name(session, page.owner_id, value["name"], page.id)
        page.name = value["name"]
    release = await execution.ReleaseRepo(session).latest()
    cards = []
    for index, spec in enumerate(value["cards"], 1):
        if "logicalQuery" in spec:
            fields = await workshop_sql.materialize(session, user, spec["logicalQuery"], release)
        elif _BOUND_SERIES in spec:
            fields = spec[_BOUND_SERIES]
        elif _BOUND_CARD not in spec:
            fields = await _local_metric_card(session, user, spec, release)
        else:
            fields = spec[_BOUND_CARD]
            plan = fields["sem_plan"]["execution"]
            if spec["kind"] == execution.METRIC_SYSTEM_PLAN_KIND:
                containers = execution.metric_system_query(plan).container_codes
                fields = await _local_metric_card(session, user, spec, release)
                fields["sem_plan"]["execution"]["query"]["containerCodes"] = containers
            elif spec["kind"] == execution.TIMESERIES_PLAN_KIND:
                q = execution.timeseries_query(plan)
                plan["query"] = {**{k: q[k] for k in ("datasourceCode", "pathOrTable", "measurements", "tagFilters")},
                                 **spec["series"]}
        card = QaPageCard(card_key=f"{target_id}-C{index}", sort_order=index, title=spec["title"],
                          viz=CardViz(spec["viz"]), result_cache={}, **fields)
        await execution.validate_plan(card, release, session)
        cards.append(card)
    # Flush orphan deletion before inserting replacement keys covered by (page_id,card_key).
    if page.cards:
        page.cards.clear()
        await session.flush()
    page.cards = cards
    page.status, page.status_note = pages._status_of(cards)
    page.last_refresh = page.data_as_of = None
    await session.flush()
    await pages.audit(session, user, action="qa.page.delivery", target=target_id, detail={"cards": len(cards)})
    return target_id
