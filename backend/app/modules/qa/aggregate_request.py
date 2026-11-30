"""Resolve explicit single-object aggregate, list, and metric snapshot requests against the visible ontology."""

import re
from decimal import Decimal, InvalidOperation, localcontext

from app.modules.interfaces.service import canonical_type
from app.modules.qa.service import humanize_prop_label

_COUNT_MEASURES = frozenset({"记录数", "数量", "条数", "个数", "总数"})
_COMPLEX_CUES = ("并且", "而且", "或者", "除了", "排除", "其中", "大于", "小于", "高于", "低于", "超过", "不足", "同比", "环比", "趋势", "每天", "每周", "每月", "近", "最近", "昨天", "上周", "上月", "本月", "今年", "去年")


def _unique_object(names: set[str], grounded: dict):
    cleaned = {n.strip() for n in names if n and n.strip()}
    if not cleaned:
        return None
    ids = [code for code, label in grounded.get("objectNames", {}).items() if label in cleaned or code in cleaned]
    if len(ids) != 1:
        return None
    obj = next((o for o in (grounded.get("subgraph") or {}).get("objects", []) if o["id"] == ids[0]), None)
    if not obj or not obj.get("dataReady") or ("objects", ids[0]) not in grounded.get("preloadedDefinitions", ()):
        return None
    return obj


def _property_named(obj: dict, label: str):
    needle = label.strip()
    matches = [
        p
        for p in obj.get("properties", [])
        if needle in (p["name"], p["api"], humanize_prop_label(p["api"], p["name"]))
    ]
    return matches[0] if len(matches) == 1 else None


def _strip_subject_wrappers(raw: str) -> set[str]:
    base = raw.strip()
    variants = {base}
    for prefix in ("当前", "现在", "目前", "所有", "全部", "系统里的", "系统中的", "查询", "查看", "统计", "请帮我查", "帮我查", "请问"):
        if base.startswith(prefix):
            variants.add(base.removeprefix(prefix).strip())
    out = set()
    for subject in variants:
        out.add(subject)
        for suffix in ("", "一共有", "总共有", "共有", "一共", "总共", "共", "有", "的", "记录", "数据", "明细", "列表"):
            if subject.endswith(suffix):
                out.add(subject.removesuffix(suffix).strip())
    return {s for s in out if s}


def exact_aggregate(question: str, grounded: dict):
    text = question.strip().rstrip("。？?!！.").strip()
    if not text or any(cue in text for cue in _COMPLEX_CUES):
        return None
    # Match the whole sentence. Quoted equality is a literal value, and every field
    # and object must independently resolve in the viewer's published definitions.
    filtered = re.fullmatch(
        r"(?:请)?(?:只|仅)?(?:统计|查询|汇总)(.+?)(?:等于|为|=)「([^「」\n]+)」的([^，,。？]+)[，,](?:请)?(?:给出|返回|统计|汇总)(.+)", text
    )
    grouped = (
        re.fullmatch(r"(?:请|帮我|请帮我)?(?:按|根据)(.+?)(?:分组)?(?:统计|汇总|查看)(.+?)的(.+)", text)
        or re.fullmatch(r"(?:请|帮我|请帮我)?(?:查看|查询|统计)?各(.+?)的(.+?)(记录数|数量|条数|个数|总数|.+?(?:合计|总和|均值|平均值))", text)
    )
    count = re.fullmatch(
        r"(?:请|帮我|请帮我)?(?:统计|查询|查看)?(.+?)(?:多少条|多少个|几条|几个|总数是多少|数量是多少|一共有多少|总共有多少)(?:记录|数据)?",
        text,
    )
    listing = re.fullmatch(
        r"(?:请|帮我|请帮我)?(?:列出|查看|查询|显示)(?:所有|全部|当前)?(.+?)(?:列表|明细|记录|数据)?",
        text,
    )

    if filtered:
        obj = _unique_object({filtered[3]}, grounded)
    elif grouped:
        obj = _unique_object(_strip_subject_wrappers(grouped[2]), grounded)
    elif count:
        obj = _unique_object(_strip_subject_wrappers(count[1]), grounded)
    elif listing:
        obj = _unique_object(_strip_subject_wrappers(listing[1]), grounded)
        if obj is not None:
            return {"objectType": obj["id"], "page": 1, "size": 20}
        return None
    else:
        return None

    if obj is None:
        return None

    count_item = {"op": "count", "name": "recordCount"}
    args: dict = {"objectType": obj["id"], "aggregates": [count_item]}
    if not grouped and not filtered:
        if "数量是多少" in text and _property_named(obj, "数量"):
            return None
        return args

    if filtered:
        field = _property_named(obj, filtered[1])
        literal = filtered[2]
        if not field or not field.get("filterable") or canonical_type(field["type"]) != "string":
            return None
        if any(v != literal and v.endswith(f"({literal})") for v in field.get("enumValues", [])):
            return None
        args["filters"] = {field["api"]: literal}
        measures = filtered[4].strip()
    else:
        dimension = _property_named(obj, grouped[1])
        if not dimension:
            return None
        args["groupBy"] = [dimension["api"]]
        measures = grouped[3].strip()
    if measures in _COUNT_MEASURES and measures != "记录数" and _property_named(obj, measures):
        return None
    if measures not in _COUNT_MEASURES:
        include_count = measures.startswith(("记录数和", "数量和", "条数和"))
        rest = re.sub(r"^(?:记录数|数量|条数)和", "", measures)
        measure = re.fullmatch(r"(.+?)(合计|总和|均值|平均值)", rest)
        if not measure:
            return None
        field = _property_named(obj, measure[1])
        if not field or canonical_type(field["type"]) != "number":
            return None
        op = "sum" if measure[2] in ("合计", "总和") else "avg"
        args["aggregates"] = ([count_item] if include_count else []) + [
            {"op": op, "field": field["api"], "name": "measureValue"}
        ]
    if any(a["name"] in args.get("groupBy", []) for a in args["aggregates"]):
        return None
    return args


def exact_metric_snapshot(question: str, grounded: dict):
    """Fast-path a direct single published metric snapshot question when unambiguous."""
    text = question.strip().rstrip("。？?!！.").strip()
    if (
        not text
        or any(cue in text for cue in (*_COMPLEX_CUES, "按", "各", "分", "对比", "比较", "排", "最高", "最低"))
        or re.search(r"前\s*(?:\d+|[一二三四五六七八九十百千万两几])", text)
    ):
        return None
    cleaned = re.sub(r"^(?:请问|请帮我|帮我|请)?(?:查询|查看|算一下|计算|看看)?(?:当前|目前|现在|最新)?", "", text).strip()
    cleaned = re.sub(r"(?:是多少|为多少|的值|指标值|指标|数值|情况)$", "", cleaned).strip()
    if not cleaned:
        return None
    names = grounded.get("metricNames") or {}
    if sum(cleaned in (code, label) for code, label in names.items()) > 1:
        return None
    metrics = (grounded.get("subgraph") or {}).get("metrics") or []
    preloaded = grounded.get("preloadedDefinitions") or set()
    matches = [
        m
        for m in metrics
        if m.get("trialReady")
        and m.get("version")
        and ("metrics", m["id"]) in preloaded
        and cleaned in (m["name"], m["id"])
    ]
    if len(matches) != 1:
        return None
    m = matches[0]
    return {"id": m["id"], "version": m["version"], "input": {"snapshot": True, "groupBy": []}}


def _number(value):
    rendered = format(value, ",f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def exact_relation_columns(question, grounded):
    """Resolve an explicit single-record lookup and requested columns across one named neighbour."""
    match = re.fullmatch(
        r"(?:请)?(?:只读)?(?:查询|查看)\s*(.+?)\s+([\w.-]+)\s*(?:及其|及|和其|和)关联(?:的)?(.+?)[，,]\s*"
        r"(?:列出|返回|展示|显示)\s*(.+?)[。？?]?", question.strip(),
    )
    if not match:
        return None
    left, oid, right, requested = match.groups()
    root, target = _unique_object({left}, grounded), _unique_object({right}, grounded)
    if not root or not target or root["id"] == target["id"]:
        return None
    links = [link for link in grounded["subgraph"].get("relations", [])
             if {link["from"], link["to"]} == {root["id"], target["id"]}]
    if (len(links) != 1 or links[0].get("linkMode") in ("dynamic_es_index", "dynamic_iotdb_path")
            or ("relations", links[0]["id"]) not in grounded.get("preloadedDefinitions", ())):
        return None
    projection = []
    for label in re.split(r"[、，,]|和|以及", requested):
        matches = [(side, p["api"]) for side, obj in (("source", root), ("target", target))
                   for p in obj.get("properties", []) if label.strip() in (p["name"], p["api"])]
        if len(matches) != 1:
            return None
        projection.append((*matches[0], label.strip()))
    args = {"id": links[0]["id"], "mode": "navigate", "objectType": root["id"], "objectIds": [oid],
            "sourceFields": [key for side, key, _ in projection if side == "source"],
            "fields": [key for side, key, _ in projection if side == "target"]}
    return args, projection


def repeated_count_text(question, reads):
    """Render an explicit ID/count-only recheck from this turn's complete primary-key read."""
    if not reads or not re.search(r"重新(?:查询|读取)|重查|复查", question):
        return None
    if not re.search(r"(?:只|仅)(?:需|要|给出|告诉我|返回|列出|显示)+"
                     r"(?:本轮|本次|实际|筛选|使用|的|对象|编号|和|以及|及|匹配|记录|数量|条数|几条|数|多少)+[。？！?\s]*$", question):
        return None
    if not re.search(r"条数|几条|记录数|数量|多少", question):
        return None
    facts = set()
    for read in reads:
        args, result = read["arguments"], read["result"]
        if (read["tool"] != "query_objects" or result.get("complete") is not True
                or result.get("sourceComplete") is False or result.get("warnings") or args.get("asOf")
                or args.get("groupBy") or args.get("kw")):
            return None
        primary = result.get("primaryKey")
        filters, ids = args.get("filters") or {}, args.get("objectIds") or []
        if set(filters) == {primary} and not ids:
            value = filters[primary]
            if isinstance(value, dict):
                if value.get("op") not in ("eq", "in"):
                    return None
                value = value.get("value")
            if isinstance(value, list) and len(value) == 1:
                value = value[0]
        elif not filters and len(ids) == 1:
            value = ids[0]
        else:
            return None
        if type(value) not in (str, int):
            return None
        measures = args.get("aggregates") or []
        if not measures and result.get("totalExact") is True:
            count = result.get("total")
        elif (len(measures) == 1 and measures[0].get("op") == "count" and not measures[0].get("field")
              and len(result.get("rows", [])) == 1):
            count = result["rows"][0].get(measures[0].get("name"))
        else:
            return None
        if type(count) is not int or count < 0:
            return None
        facts.add((args.get("objectType"), value, count))
    if len(facts) == 1:
        _, value, count = facts.pop()
        return f"本轮按编号 {value} 重新查询，匹配 {count} 条。"
    return None


def exact_result_text(record, grounded):
    """Present only a complete, independently resolved read, retaining its original evidence and table."""
    result, args = record["result"], record["arguments"]
    if (result.get("complete") is not True or result.get("nextPage") or result.get("warnings")
            or result.get("sourceComplete") is False or result.get("truncated")):
        return None
    rows = result.get("rows")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None
    if record["tool"] == "query_metric":
        query = result.get("exactMetricQuery") or {}
        if len(rows) != 1 or query.get("groupBy") != [] or not query.get("snapshot") or "value" not in rows[0]:
            return None
        value = rows[0]["value"]
        name = result["metricName"]
        if value is None:
            return f"当前可见数据中，「{name}」没有可用数值。"
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return None
        if not amount.is_finite() or not -256 <= amount.as_tuple().exponent <= 256:
            return None
        metric = next((m for m in grounded["subgraph"]["metrics"] if m["id"] == args["id"]), {})
        unit = metric.get("unit") or ""
        return f"当前{name}为 {_number(amount)}{unit}。" + (f"\n\n统计口径为{result['scope']}。" if result.get("scope") else "")
    obj = grounded["objectNames"][args["objectType"]]
    groups = args.get("groupBy") or []
    measures = args.get("aggregates") or []
    if not measures:
        return f"当前可见的{obj}共 {len(rows)} 条。" if rows else f"当前可见范围内没有{obj}记录。"
    has_count = any(a["op"] == "count" for a in measures)
    count = 0
    if has_count:
        for row in rows:
            value = row.get("recordCount")
            if not re.fullmatch(r"[0-9]{1,32}", str(value)):
                return None
            count += int(value)
    if not groups:
        if args.get("filters") and len(rows) == 1:
            props = next(o for o in grounded["subgraph"]["objects"] if o["id"] == args["objectType"])["properties"]
            by_api = {p["api"]: p for p in props}
            key, literal = next(iter(args["filters"].items()))
            subject = f"{by_api[key]['name']}为「{literal}」的{obj}"
            if has_count:
                subject += f"共 {count} 条记录"
            measure = measures[-1]
            if measure["op"] == "count":
                return subject + "。"
            if measure["name"] not in rows[0]:
                return None
            value = rows[0][measure["name"]]
            prop = by_api[measure["field"]]
            label = prop["name"] + ("合计" if measure["op"] == "sum" else "平均值")
            if value is None:
                amount = "没有可用数值"
            else:
                try:
                    number = Decimal(str(value))
                except InvalidOperation:
                    return None
                if not number.is_finite() or not -256 <= number.as_tuple().exponent <= 256:
                    return None
                amount = f"为 {_number(number)}{prop.get('unit') or ''}"
            return subject + ("，" if has_count else "的") + label + amount + "。"
        return f"当前可见的{obj}共 {count} 条记录。" if has_count and len(rows) == 1 else None
    if not rows:
        return f"当前可见范围内没有可分组的{obj}记录。"
    group = groups[0]
    if any(group not in row for row in rows):
        return None
    labels = {c["key"]: c["title"] for c in result.get("columns", []) if c.get("title")}
    text = f"按{labels.get(group, group)}统计，{obj}共 {len(rows)} 组" + (f"，合计 {count} 条记录。" if has_count else "。")
    measure = measures[-1]
    key = measure["name"]
    if any(key not in row for row in rows):
        return None
    try:
        ranked = [(Decimal(str(row[key])), row[group]) for row in rows if row.get(key) is not None]
    except (ValueError, InvalidOperation):
        return None
    if ranked and all(n.is_finite() and -256 <= n.as_tuple().exponent <= 256 for n, _ in ranked):
        peak = max(n for n, _ in ranked)
        leaders = [str(label) if label is not None else "未填写" for n, label in ranked if n == peak]
        prop = next((p for obj_def in grounded["subgraph"]["objects"] if obj_def["id"] == args["objectType"]
                     for p in obj_def["properties"] if p["api"] == measure.get("field")), {})
        title = labels.get(key) or ("记录数" if measure["op"] == "count" else prop["name"])
        unit = prop.get("unit") or ""
        if measure["op"] == "sum":
            with localcontext() as ctx:
                ctx.prec = max(1, max(n.adjusted() for n, _ in ranked) - min(n.as_tuple().exponent for n, _ in ranked) + len(str(len(ranked))) + 2)
                total = sum(n for n, _ in ranked)
            text += f"{prop['name']}合计为 {_number(total)}{unit}。"
        if len(leaders) == 1:
            text += f"\n\n「{leaders[0]}」的{title}为 {_number(peak)}{unit}" + ("，在有数值的组中最高。" if len(ranked) > 1 else "。")
        else:
            text += f"\n\n有 {len(leaders)} 组并列最高，{title}均为 {_number(peak)}{unit}。"
    return text
