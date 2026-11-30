"""OG-RAG ABox Instance Value Grounding Engine.

Resolves natural-language entity mentions (e.g. supplier names, material codes, order numbers,
person names) to concrete `(ObjectType, Property, MatchedValue, SampleObjectId)` anchors via a
single bounded, RLS- and column-governance-enforced SQL `UNION ALL` probe before Turn-1 LLM
planning, feeding discovered `ObjectType`s directly into the OG-RAG Steiner Tree seed set.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from sqlalchemy import String, cast, literal, select, union_all

from app.common.auth import row_filter
from app.common.ontology import require_ontology_id
from app.common.row_filter import is_deny_all
from app.modules.qa.explore_api import ExploreIn, _bind, _esc, _governance_access, flags
from app.modules.qa.readonly import shared_local_reads

_GROUNDING_CACHE: dict[
    tuple[int, str, tuple[str, ...], tuple[str, ...]], tuple[float, list[dict[str, Any]]]
] = {}
_CACHE_TTL_S = 20.0
_MAX_CACHE = 128

_STOP_WORDS = frozenset(
    {
        "请", "帮我", "帮忙", "查询", "查看", "统计", "汇总", "计算", "分析", "列出", "显示", "查找",
        "所有", "全部", "哪些", "什么", "多少", "几个", "几条", "如何", "怎么", "为什么",
        "当前", "现在", "目前", "最新", "历史", "以前", "之前", "刚才", "修改", "变更", "更新", "新建", "删除",
        "双时态", "账本", "时间旅行", "回放", "推演", "沙盘", "如果", "假如", "假设", "执行", "影响",
        "对象", "属性", "关系", "关联", "连接", "动作", "函数", "指标", "规则", "条件", "事件", "接口",
        "记录", "数据", "明细", "列表", "状态", "数量", "总和", "平均", "最大", "最小", "编号", "单号", "主键",
        "没有", "未结", "已结", "通过", "核实", "说明", "对比", "前后", "字段",
    }
)

_SPLIT_RE = re.compile(
    r"[\s,，。？?！!；;：:、（）()【】\[\]《》<>「」『』\"'`~·/\\]+"
    r"|(?:请问|请帮我|帮我|请|查询|查看|统计|汇总|列出|查找|对比|核实|说明|如果把|如果将|如果|把|将|按|中|里|的|与|和|及|或|在|有|没有|关联了哪些|关联的|有哪些|是什么|是多少)"
)
_CODE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{2,14}[-_][A-Za-z0-9_-]{1,36}|[A-Za-z]{1,6}\d[A-Za-z0-9_-]{1,30})(?![A-Za-z0-9])"
)
_EXPLICIT_NUM_PK_RE = re.compile(
    r"(?:编号|单号|工号|账号|户号|卡号|货号|批次号?|流水号|主键|(?<![A-Za-z])ID|(?<![A-Za-z])No\.?|(?<![A-Za-z])code)"
    r"\s*(?:为|是|:|：|#)?\s*(\d{2,20})(?![0-9.%年月日时分秒天周条个笔件次万元亿])",
    re.I,
)
_BARE_NUM_PK_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d{4,20})(?![A-Za-z0-9.%年月日时分秒天周条个笔件次万元亿])"
)
_NUM_UNIT_SUFFIX_RE = re.compile(r"^\s*(?:小时|分钟|个月|季度|名|强|位|元|块|万|亿|%|倍|件|条|个|笔|次|天|周|年|月|日)")
_QUOTED_RE = re.compile(r"[「『\"']([^「』\"'\n]{2,28})[」』\"']")


def extract_candidate_entity_tokens(
    question: str,
    schema_terms: set[str],
    *,
    max_tokens: int = 6,
) -> list[str]:
    if not question or not question.strip():
        return []
    schema_lower = {t.strip().lower() for t in schema_terms if t and len(t.strip()) >= 2}
    found: list[str] = []
    seen: set[str] = set()

    def _add(tok: str, *, allow_digits: bool = False) -> None:
        cleaned = tok.strip()
        if not 2 <= len(cleaned) <= 36:
            return
        low = cleaned.lower()
        if low in seen or low in _STOP_WORDS or low in schema_lower:
            return
        # Skip pure digits unless explicitly anchored as a primary-key/ID token
        if cleaned.isdigit() and not allow_digits:
            return
        # Skip if token is just a substring of a schema object/property name when CJK <= 3 chars
        if len(cleaned) <= 3 and any(low == s for s in schema_lower):
            return
        seen.add(low)
        found.append(cleaned)

    for m in _CODE_TOKEN_RE.finditer(question):
        _add(m.group(0))
    for m in _EXPLICIT_NUM_PK_RE.finditer(question):
        _add(m.group(1), allow_digits=True)
    for m in _BARE_NUM_PK_RE.finditer(question):
        digits = m.group(1)
        if len(digits) == 4 and 1900 <= int(digits) <= 2100:
            continue
        suffix = question[m.end() : min(len(question), m.end() + 8)]
        if _NUM_UNIT_SUFFIX_RE.match(suffix):
            continue
        prefix = question[max(0, m.start() - 10) : m.start()]
        prefix_low = prefix.lower()
        suffix_low = suffix.lower()
        adjacent_hash = prefix.rstrip().endswith("#")
        adjacent_term = any(
            term in prefix_low or term in suffix_low
            for term in schema_lower
            if term not in _STOP_WORDS
        )
        if adjacent_hash or adjacent_term:
            _add(digits, allow_digits=True)
    for m in _QUOTED_RE.finditer(question):
        _add(m.group(1))
    for seg in _SPLIT_RE.split(question):
        seg = seg.strip()
        if 2 <= len(seg) <= 12 and seg.lower() not in _STOP_WORDS:
            _add(seg)

    return found[:max_tokens]


async def ground_entities_in_question(
    session,
    user,
    question: str,
    objects_by_id: dict[str, dict[str, Any]],
    schema_terms: set[str],
    *,
    priority_objects: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Probe authorized local/mirror ObjectTypes in one single `<15ms` `UNION ALL` query."""
    tokens = extract_candidate_entity_tokens(question, schema_terms)
    if not tokens or not objects_by_id:
        return []

    oid = require_ontology_id(session)
    uid = getattr(user, "id", "") or ""
    ordered_codes = list(
        dict.fromkeys(
            [*(priority_objects or ()), *objects_by_id.keys()]
        )
    )
    ready_codes = [
        code
        for code in ordered_codes
        if code in objects_by_id
        and objects_by_id[code].get("dataReady")
        and objects_by_id[code].get("bindingMode") in ("governed", "mirror")
    ][:12]
    if not ready_codes:
        return []

    cache_key = (oid, uid, tuple(tokens), tuple(ready_codes))
    now_mono = time.monotonic()
    cached = _GROUNDING_CACHE.get(cache_key)
    if cached is not None and (now_mono - cached[0]) < _CACHE_TTL_S:
        return list(cached[1])

    probes = []
    first_bound = None

    try:
        async with asyncio.timeout(0.35):
            for code in ready_codes:
                if is_deny_all(await row_filter(user, code)):
                    continue
                _, bound = await _bind(session, code)
                if bound is None or getattr(bound.source, "is_elasticsearch", False) or getattr(bound.source, "is_dm", False):
                    continue
                await _governance_access(session, user, bound, ExploreIn(with_facets=False), operation="read")
                if not bound.out:
                    continue

                pk_api = objects_by_id[code].get("primaryKey")
                title_api = objects_by_id[code].get("titleField")
                enum_apis = [
                    api
                    for api in bound.out
                    if bound.props.get(api) is not None and bound.props[api].data_type == "enum"
                ]
                text_apis: list[str] = []
                for cand_api in [pk_api, title_api, *enum_apis, *bound.out]:
                    if not cand_api or cand_api not in bound.out or cand_api in text_apis:
                        continue
                    prop = bound.props.get(cand_api)
                    if prop is None:
                        continue
                    if cand_api in (pk_api, title_api) or prop.data_type in ("string", "enum", "text") or flags(prop)["searchable"]:
                        text_apis.append(cand_api)
                    if len(text_apis) >= 6:
                        break

                if not text_apis:
                    continue

                base_sub = (await bound.stmt(user)).order_by(None).subquery(f"eg_{code[:24]}")
                for api in text_apis:
                    if api not in base_sub.c:
                        continue
                    col_expr = cast(base_sub.c[api], String)
                    is_key_col = api in (pk_api, title_api) or any(
                        part in api.lower() for part in ("id", "code", "no", "num", "sn")
                    )
                    for tok in tokens:
                        if tok.isdigit():
                            if not is_key_col:
                                continue
                            pred = col_expr == tok
                        else:
                            pred = col_expr.ilike(f"%{_esc(tok)}%", escape="\\")
                        q = (
                            select(
                                literal(tok).label("matched_token"),
                                literal(code).label("object_type"),
                                literal(api).label("prop_api"),
                                col_expr.label("matched_value"),
                                cast(base_sub.c["__id"], String).label("sample_id"),
                            )
                            .where(pred)
                            .limit(2)
                        )
                        probes.append(q)
                if first_bound is None:
                    first_bound = bound

            if not probes or first_bound is None:
                return []

            combined = union_all(*probes[:48]).limit(16)
            async with shared_local_reads(session), first_bound.read(session) as reader:
                rows = (await reader.execute(combined)).mappings().all()
    except Exception:
        return []

    anchors: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    for r in rows:
        code = str(r["object_type"])
        api = str(r["prop_api"])
        val = str(r["matched_value"] or "").strip()
        if not val:
            continue
        dedup = (code, api, val)
        if dedup in seen_pairs:
            continue
        seen_pairs.add(dedup)
        obj_meta = objects_by_id.get(code) or {}
        prop_name = next(
            (p["name"] for p in obj_meta.get("properties", []) if p.get("api") == api),
            api,
        )
        anchors.append(
            {
                "matchedToken": str(r["matched_token"]),
                "objectType": code,
                "objectName": obj_meta.get("name") or code,
                "property": api,
                "propertyName": prop_name,
                "matchedValue": val[:120],
                "sampleObjectId": str(r["sample_id"]),
            }
        )
        if len(anchors) >= 6:
            break

    if len(_GROUNDING_CACHE) >= _MAX_CACHE:
        oldest = min(_GROUNDING_CACHE, key=lambda k: _GROUNDING_CACHE[k][0])
        _GROUNDING_CACHE.pop(oldest, None)
    _GROUNDING_CACHE[cache_key] = (now_mono, list(anchors))
    return anchors
