"""Paged discovery over an already authorized, version-pinned metadata catalog."""

import json
import re

from app.core.errors import AppError

SECTIONS = ("objects", "relations", "actions", "metrics", "functions", "rules", "events",
            "interfaces", "sharedProperties", "automations", "conditions")
PAGE_SIZE = 10
TEXT_SIZE = 500


def resources(catalog):
    for section in SECTIONS:
        for item in catalog.get(section, []):
            # 对象类型没有行权限时仍要读定义结构。其它类别的拒绝结果不进入发现页。
            if item.get("id") and (section == "objects" or item.get("rowAccess") != "none"):
                yield section, item


def search(catalog, query, *, section=None, offset=0):
    words = re.findall(r"[a-z0-9_-]+|[\u4e00-\u9fff]+", query.casefold())
    object_names = {
        item["id"]: item.get("name", "") for kind, item in resources(catalog) if kind == "objects"
    }
    grams = {
        word[index : index + 2]
        for word in words
        if re.fullmatch(r"[\u4e00-\u9fff]+", word)
        for index in range(len(word) - 1)
    }
    hits, fuzzy_hits, exact_hits = [], [], []
    for kind, item in resources(catalog):
        if section and kind != section:
            continue
        if (
            query.strip().casefold()
            in {str(item.get(key) or "").casefold() for key in ("id", "api", "name", "title")}
            and query.strip()
        ):
            exact_hits.append((1000, kind, item))
        names = [
            str(item.get(key) or "").casefold()
            for key in ("id", "api", "name", "title", "object", "from", "to")
        ]
        names.extend(str(object_names.get(item.get(key), "")).casefold() for key in ("object", "from", "to"))
        field_names = [
            str(prop.get(key) or "").casefold()
            for prop in item.get("properties", [])
            for key in ("api", "name")
        ]
        description = str(item.get("description") or item.get("desc") or "").casefold()
        score = sum(
            100
            if word in names
            else 10
            if any(word in name for name in names)
            else 1
            if word in description or any(word in name for name in field_names)
            else 0
            for word in words
        )
        if not score and grams:
            fuzzy_score = sum(any(gram in name for name in names if name) for gram in grams)
            if fuzzy_score:
                fuzzy_hits.append((fuzzy_score, kind, item))
        if words and not score:
            continue
        hits.append((score, kind, item))
    if exact_hits:
        hits = exact_hits
    elif not hits:
        hits = fuzzy_hits
    hits.sort(key=lambda hit: (-hit[0], hit[1], hit[2]["id"]))
    page = hits[offset : offset + PAGE_SIZE]
    return {
        "fingerprint": catalog["fingerprint"],
        "total": len(hits),
        "nextOffset": offset + len(page) if offset + len(page) < len(hits) else None,
        "items": [
            {
                "section": kind,
                "id": item["id"],
                "name": str(item.get("title") or item.get("name") or item["id"])[:TEXT_SIZE],
                "version": item.get("version"),
                **{key: item[key] for key in ("from", "to", "object") if item.get(key) in object_names},
                **{
                    key + "Name": str(object_names[item[key]])[:TEXT_SIZE]
                    for key in ("from", "to", "object")
                    if item.get(key) in object_names
                },
            }
            for _, kind, item in page
        ],
    }


def read(catalog, section, resource_id, *, path=(), offset=0):
    value = next(
        (item for kind, item in resources(catalog) if kind == section and item["id"] == resource_id), None
    )
    if value is None:
        raise AppError("资源不存在或不可见", code="QA_RESOURCE_NOT_FOUND", status_code=404)
    return read_value(value, section=section, resource_id=resource_id, fingerprint=catalog["fingerprint"],
                      path=path, offset=offset)


def read_value(value, *, section, resource_id, fingerprint, path=(), offset=0):
    if (type(offset) is not int or offset < 0 or not isinstance(path, (list, tuple)) or len(path) > 12
            or any(type(key) not in (str, int) for key in path)):
        raise AppError("读取路径或偏移量无效", code="QA_RESOURCE_PATH_INVALID", status_code=422)
    try:
        for key in path:
            value = value[int(key)] if isinstance(value, list) and str(key).isdigit() else value[key]
    except (KeyError, IndexError, TypeError, ValueError):
        raise AppError("定义路径不存在", code="QA_RESOURCE_PATH_INVALID", status_code=422) from None

    def preview(child, child_path, *, expand=False):
        if isinstance(child, dict) and expand:
            return {key: preview(val, [*child_path, key]) for key, val in list(child.items())[:PAGE_SIZE]}
        if isinstance(child, (dict, list)) or (isinstance(child, str) and len(child) > TEXT_SIZE):
            return {"path": child_path, "type": type(child).__name__, "size": len(child), "readMore": True}
        return child

    if isinstance(value, dict):
        entries = list(value.items())[offset : offset + PAGE_SIZE]
        data = {key: preview(val, [*path, key]) for key, val in entries}
        count, total = len(entries), len(value)
    elif isinstance(value, list):
        entries = value[offset : offset + PAGE_SIZE]
        # Each element remains addressable; no hidden fields disappear behind a summary.
        data = [
            {
                "path": [*path, str(offset + index)],
                "value": preview(item, [*path, str(offset + index)], expand=True),
                "readMore": isinstance(item, dict) and len(item) > PAGE_SIZE,
            }
            for index, item in enumerate(entries)
        ]
        count, total = len(entries), len(value)
    elif isinstance(value, str):
        data = value[offset : offset + TEXT_SIZE]
        count, total = len(data), len(value)
    else:
        data, count, total = value, 1, 1
    result = {
        "section": section,
        "id": resource_id,
        "path": list(path),
        "fingerprint": fingerprint,
        "data": data,
        "total": total,
        "nextOffset": offset + count if offset + count < total else None,
    }
    if len(json.dumps(result, ensure_ascii=False)) > 64000:
        raise AppError("定义页过大，请指定更深的字段路径", code="QA_RESOURCE_PAGE_TOO_LARGE", status_code=422)
    return result
