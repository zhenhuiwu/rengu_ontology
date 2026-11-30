"""Bounded assistant input and patch contracts; no runtime or database access."""

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Target = Literal[
    "function",
    "object",
    "relation",
    "action",
    "metric",
    "dimension",
    "dictionary",
    "knowledge",
    "event",
    "rule",
]


class FunctionEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    target_id: str = Field(alias="targetId", min_length=1, max_length=64)
    lock_version: int | None = Field(default=None, alias="lockVersion", strict=True, ge=1)
    version: str | None = Field(default=None, min_length=1, max_length=32)
    base_digest: str | None = Field(default=None, alias="baseDigest", pattern=r"^[0-9a-f]{64}$")

    @field_validator("target_id", "version")
    @classmethod
    def valid_identifier(cls, value):
        if value is not None:
            if any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError("标识不能包含控制字符")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("标识含无效 Unicode 字符") from None
        return value

    @model_validator(mode="after")
    def require_version(self):
        if self.lock_version is None and self.version is None:
            raise ValueError("修改定义须指定版本或版本锁")
        return self


class CurrentDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    draft: dict = Field(default_factory=dict, max_length=32)
    edit: FunctionEditIn | None = None


class SelectedDefinitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Target
    targetId: str = Field(min_length=1, max_length=64)
    blocked: bool = False

    @field_validator("targetId")
    @classmethod
    def valid_identifier(cls, value):
        return FunctionEditIn.valid_identifier(value)


class AssistantContextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current: CurrentDraftIn | None = None
    selected: SelectedDefinitionIn | None = None
    pageTarget: Target | None = None


# All fields are optional: the user must review and complete the existing form.
FIELDS = {
    "function": {"name": "str", "title": "str", "desc": "str", "timeoutS": "int", "code": "code"},
    "object": {
        "name": "str",
        "api": "str",
        "group": "str",
        "domain": "str",
        "desc": "str",
        "pk": "str",
        "properties": "properties",
    },
    "relation": {
        "name": "str",
        "api": "str",
        "from": "str",
        "to": "str",
        "card": "str",
        "fromProp": "str",
        "toProp": "str",
        "via": "str",
        "reverse": "str",
        "nullable": "bool",
        "desc": "str",
    },
    "action": {"name": "str", "api": "str", "group": "str", "targetKind": "str", "desc": "str", "simulation": "simulation"},
    "metric": {
        "name": "str",
        "api": "str",
        "group": "str",
        "desc": "str",
        "unit": "str",
        "formula": "str",
        "timeField": "str",
        "defaultFilter": "str",
        "relationPlan": "relationPlan",
    },
    "dimension": {
        "name": "str",
        "api": "str",
        "group": "str",
        "desc": "str",
        "kind": "str",
        "object": "str",
        "attr": "str",
        "levels": "levels",
    },
    "dictionary": {
        "name": "str",
        "api": "str",
        "group": "str",
        "desc": "str",
        "kind": "str",
        "levels": "levels",
    },
    "knowledge": {
        "name": "str",
        "type": "str",
        "definition": "str",
        "calc": "str",
        "synonyms": "strings",
        "period": "str",
        "owner": "str",
    },
    "event": {
        "name": "str",
        "api": "str",
        "source": "str",
        "sourceRef": "str",
        "objKind": "str",
        "desc": "str",
        "dedupKey": "str",
        "dedupWindow": "str",
        "retention": "str",
    },
    "rule": {
        "name": "str",
        "objKind": "str",
        "triggerKind": "str",
        "eventType": "str",
        "condition": "str",
        "actionType": "str",
        "executionMode": "str",
    },
}
# These are the existing form/writeback contracts. Source bindings and credentials
# stay outside the assistant contract, including when another field is edited.
FIELDS["function"].update(runtimeMode="str", remote="object", llm="object", jobTimeoutS="duration", inputDescriptions="rows", outputDescription="str", sampleIn="object", sampleOut="json")
FIELDS["object"].update(owner="str", conflict="str")
FIELDS["action"].update(owner="str", runners="str", approval="str", params="rows", conds="rows", edits="rows", effects="rows", config="object", policy="object")
FIELDS["event"].update(owner="str", ruleId="str", delivery="str", ordering="str", payload="rows", subs="rows")
FIELDS["rule"].update(desc="str", level="str", conds="rows", logic="str", trigger="object", autoStage="object", dedupe="str", cooldown="str", output="str")
FIELDS["metric"].update(owner="str", dims="strings", variants="rows", synonyms="strings", defaultRange="object")
for target in ("dimension", "dictionary"):
    FIELDS[target].update(owner="str", column="str", valueSrc="str", sync="str", values="rows", mappings="rows", qa="object")
FIELDS["knowledge"].update(applies="rows")
PAGES = {
    "function": "functions",
    "object": "object-types",
    "relation": "link-types",
    "action": "action-types",
    "metric": "metrics",
    "dimension": "dimensions",
    "dictionary": "dimensions",
    "knowledge": "glossary",
    "event": "event-types",
    "rule": "rules",
}


_PROP_TYPE_ALIASES = {
    "number": "decimal",
    "float": "decimal",
    "double": "decimal",
    "numeric": "decimal",
    "int": "integer",
    "bool": "boolean",
    "str": "string",
    "text": "string",
    "datetime": "timestamp",
}
_RELATION_CARD_ALIASES = {
    "1:n": "1 : N",
    "1 : n": "1 : N",
    "1-to-n": "1 : N",
    "one_to_many": "1 : N",
    "onetomany": "1 : N",
    "n:1": "N : 1",
    "n : 1": "N : 1",
    "n-to-1": "N : 1",
    "many_to_one": "N : 1",
    "manytoone": "N : 1",
    "1:1": "1 : 1",
    "1 : 1": "1 : 1",
    "1-to-1": "1 : 1",
    "one_to_one": "1 : 1",
    "onetoone": "1 : 1",
    "n:m": "N : M",
    "m:n": "N : M",
    "n : m": "N : M",
    "m : n": "N : M",
    "n-to-m": "N : M",
    "many_to_many": "N : M",
    "manytomany": "N : M",
}
_ACTION_EDIT_OP_ALIASES = {
    "create": "新建",
    "insert": "新建",
    "add": "新建",
    "update": "修改",
    "modify": "修改",
    "edit": "修改",
    "delete": "删除",
    "remove": "删除",
    "link": "关联",
    "unlink": "解绑",
    "function": "函数",
}
_ACTION_PARAM_TYPE_ALIASES = {
    "string": "字符串",
    "str": "字符串",
    "text": "字符串",
    "number": "数值",
    "decimal": "数值",
    "float": "数值",
    "double": "数值",
    "numeric": "数值",
    "int": "整数",
    "integer": "整数",
    "bool": "布尔",
    "boolean": "布尔",
    "date": "日期",
    "datetime": "日期时间",
    "timestamp": "日期时间",
    "enum": "枚举",
}


def _normalize_param_source(val):
    if isinstance(val, dict):
        if "param" in val or "value" in val or "function" in val:
            return val
        if val.get("source") == "param" and isinstance(val.get("name") or val.get("api") or val.get("param"), str):
            return {"param": (val.get("name") or val.get("api") or val.get("param")).strip()}
        return {"value": val}
    if isinstance(val, str):
        m = re.fullmatch(r"\$\{\s*params?\.([A-Za-z_][A-Za-z0-9_]*)\s*\}|\$\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}|params\.([A-Za-z_][A-Za-z0-9_]*)", val.strip())
        if m:
            return {"param": m.group(1) or m.group(2) or m.group(3)}
        return {"value": val}
    return {"value": val}


_EDIT_EXTRA_META_KEYS = frozenset({"match", "where", "filter", "filters", "condition", "conditions", "selector", "pk", "desc", "note", "targetKey"})


def _normalize_edit_target(raw_target, op: str | None):
    if raw_target is None:
        return None
    if isinstance(raw_target, dict):
        if raw_target == {"context": "id"} or raw_target == {"mode": "blank"}:
            return raw_target
        if set(raw_target) == {"param"} and isinstance(raw_target.get("param"), str) and raw_target["param"].strip():
            return {"param": raw_target["param"].strip()}
        return None
    if isinstance(raw_target, str):
        s = raw_target.strip()
        if s in {"context.id", "${context.id}", "self", "current"}:
            return {"context": "id"}
        m = re.fullmatch(r"\$\{\s*params?\.([A-Za-z_][A-Za-z0-9_]*)\s*\}|params?\.([A-Za-z_][A-Za-z0-9_]*)", s)
        if m:
            return {"param": m.group(1) or m.group(2)}
    return None


def _sanitize_edit_field_spec(op: str | None, raw_field):
    """Strip LLM-invented keys (e.g. match/where/filter) from action edit JSON specs while preserving declared text."""
    if isinstance(raw_field, str):
        stripped = raw_field.strip()
        if not stripped.startswith("{"):
            return raw_field
        try:
            spec = json.loads(stripped)
        except (ValueError, TypeError):
            return raw_field
    elif isinstance(raw_field, dict):
        spec = dict(raw_field)
    else:
        return raw_field
    if not isinstance(spec, dict):
        return raw_field

    if op in ("新建", "修改"):
        # Unwrap LLM aliases like {match: ..., set/updates/fields: {...}} into canonical {values: {...}}
        values_dict = spec.get("values")
        if not isinstance(values_dict, dict):
            for alias in ("set", "updates", "fields", "assign", "data"):
                if isinstance(spec.get(alias), dict):
                    values_dict = spec[alias]
                    break
        if isinstance(values_dict, dict):
            clean_spec: dict = {"values": {k: _normalize_param_source(v) for k, v in values_dict.items()}}
            norm_target = _normalize_edit_target(spec.get("target"), op)
            if norm_target is not None:
                clean_spec["target"] = norm_target
            if "lockVersion" in spec and spec["lockVersion"] is not None:
                clean_spec["lockVersion"] = _normalize_param_source(spec["lockVersion"])
            return json.dumps(clean_spec, ensure_ascii=False)
        # Flat {prop_api: source} dict: strip any stray match/where/filter meta keys
        cleaned_flat = {
            k: _normalize_param_source(v)
            for k, v in spec.items()
            if k not in _EDIT_EXTRA_META_KEYS and k not in {"target", "lockVersion"}
        }
        if cleaned_flat:
            if any(k in spec for k in _EDIT_EXTRA_META_KEYS):
                return json.dumps({"values": cleaned_flat}, ensure_ascii=False)
            return json.dumps(cleaned_flat, ensure_ascii=False)
        return json.dumps(spec, ensure_ascii=False)
    if op == "删除":
        clean_del = {}
        norm_target = _normalize_edit_target(spec.get("target"), op)
        if norm_target is not None:
            clean_del["target"] = norm_target
        if "lockVersion" in spec and spec["lockVersion"] is not None:
            clean_del["lockVersion"] = _normalize_param_source(spec["lockVersion"])
        return json.dumps(clean_del or {"target": {"context": "id"}}, ensure_ascii=False)
    if op in ("关联", "解绑"):
        clean_link = {k: spec[k] for k in ("from", "to") if k in spec}
        return json.dumps(clean_link or spec, ensure_ascii=False)
    if op == "函数":
        clean_fn = {k: spec[k] for k in ("function", "version", "inputs") if k in spec}
        return json.dumps(clean_fn or spec, ensure_ascii=False)
    return json.dumps(spec, ensure_ascii=False) if isinstance(raw_field, dict) else raw_field


def _normalize_action_edits(rows: list) -> list:
    merged: dict[tuple[str, str], dict] = {}
    passthrough: list = []
    for row in rows:
        if not isinstance(row, dict):
            passthrough.append(row)
            continue
        item = dict(row)
        if item.get("_delete"):
            if isinstance(item.get("op"), str):
                mapped = _ACTION_EDIT_OP_ALIASES.get(item["op"].strip().lower())
                if mapped:
                    item["op"] = mapped
            passthrough.append(item)
            continue
        op_raw = item.get("op")
        if isinstance(op_raw, str):
            item["op"] = _ACTION_EDIT_OP_ALIASES.get(op_raw.strip().lower(), op_raw.strip())
        op = item.get("op")
        obj = item.get("obj")
        # Already canonical 3-key shape (op, obj, field as str or dict) — also strip stray top-level match/where keys
        clean_keys = set(item) - _EDIT_EXTRA_META_KEYS
        if clean_keys <= {"op", "obj", "field"} and "field" in item:
            passthrough.append({
                **({"op": op} if op is not None else {}),
                **({"obj": obj} if obj is not None else {}),
                "field": _sanitize_edit_field_spec(op, item["field"]),
            })
            continue
        # Shape C: values/set/updates dict placed at top level of edit row (with or without stray match/where)
        top_vals = item.get("values") or item.get("set") or item.get("updates")
        if isinstance(op, str) and isinstance(obj, str) and isinstance(top_vals, dict):
            spec: dict = {"values": {k: _normalize_param_source(v) for k, v in top_vals.items()}}
            norm_target = _normalize_edit_target(item.get("target"), op)
            if norm_target is not None:
                spec["target"] = norm_target
            if "lockVersion" in item and item["lockVersion"] is not None:
                spec["lockVersion"] = _normalize_param_source(item["lockVersion"])
            passthrough.append({"op": op, "obj": obj, "field": json.dumps(spec, ensure_ascii=False)})
            continue
        # Shape D: per-field edit row like {op, obj, api/field, value/source/param}
        prop_api = item.get("api") or (item.get("field") if isinstance(item.get("field"), str) and not item["field"].lstrip().startswith("{") else None)
        if isinstance(op, str) and isinstance(obj, str) and isinstance(prop_api, str) and prop_api.strip():
            key = (op, obj)
            bucket = merged.setdefault(key, {})
            if "param" in item and isinstance(item["param"], str):
                bucket[prop_api.strip()] = {"param": item["param"].strip()}
            elif "value" in item:
                bucket[prop_api.strip()] = _normalize_param_source(item["value"])
            elif "source" in item:
                bucket[prop_api.strip()] = _normalize_param_source(item["source"])
            else:
                bucket[prop_api.strip()] = {"param": prop_api.strip()}
            continue
        passthrough.append(item)
    for (op, obj), vals in merged.items():
        passthrough.append({"op": op, "obj": obj, "field": json.dumps({"values": vals}, ensure_ascii=False)})
    return passthrough


def _strip_typing_imports(code: str) -> str:
    lines = []
    for line in code.splitlines():
        stripped = line.strip()
        if re.match(r"^(?:from\s+typing\s+import\s+.+|import\s+typing(?:\s+as\s+\w+)?)$", stripped):
            continue
        lines.append(line)
    return "\n".join(lines).lstrip("\n")


def _normalize_target_value(target: Target, key: str, value):
    if target == "relation" and key == "card" and isinstance(value, str):
        norm = _RELATION_CARD_ALIASES.get(re.sub(r"\s+", " ", value.strip()).lower())
        if norm:
            return norm
    if target == "action" and key == "edits" and isinstance(value, list):
        return _normalize_action_edits(value)
    if target == "action" and key == "params" and isinstance(value, list):
        normalized = []
        for row in value:
            if not isinstance(row, dict):
                normalized.append(row)
                continue
            item = dict(row)
            if isinstance(item.get("type"), str):
                mapped = _ACTION_PARAM_TYPE_ALIASES.get(item["type"].strip().lower())
                if mapped:
                    item["type"] = mapped
            item.pop("desc", None)
            if "required" in item and not isinstance(item["required"], bool):
                item["required"] = bool(item["required"])
            normalized.append(item)
        return normalized
    if target == "object" and key == "properties" and isinstance(value, list):
        normalized = []
        for row in value:
            if not isinstance(row, dict):
                normalized.append(row)
                continue
            item = {k: v for k, v in row.items() if k != "required" and not (v is None and k in {"desc", "source", "group", "visibility"})}
            if isinstance(item.get("type"), str):
                mapped = _PROP_TYPE_ALIASES.get(item["type"].strip().lower())
                if mapped:
                    item["type"] = mapped
            normalized.append(item)
        return normalized
    if target == "function" and key == "code" and isinstance(value, str):
        return _strip_typing_imports(value)
    return value


_METRIC_OUTSIDE_QUOTE_RE = re.compile(r"('(?:''|[^'])*'|\"(?:[^\"]*)\")")
_CN_FILTER_OPS = (
    (re.compile(r"不等于"), " <> "),
    (re.compile(r"大于等于"), " >= "),
    (re.compile(r"小于等于"), " <= "),
    (re.compile(r"等于"), " = "),
    (re.compile(r"大于"), " > "),
    (re.compile(r"小于"), " < "),
    (re.compile(r"(?:不为空|非空)"), " IS NOT NULL "),
    (re.compile(r"为空"), " IS NULL "),
    (re.compile(r"并且|(?<=\s)且(?=\s)"), " AND "),
    (re.compile(r"或者|(?<=\s)或(?=\s)"), " OR "),
)
_METRIC_OBJ_REF_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z_][A-Za-z0-9_]*\b")
_BARE_RHS_RE = re.compile(
    r"(\b(?:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*\s*(?:<>|!=|=)\s*)([^\s'\"(),;]+)"
)
_BARE_LHS_RE = re.compile(
    r"(^|\bAND\s+|\bOR\s+|\bNOT\s+|\(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*(?:<>|!=|=|>=|<=|>|<|\bIN\b|\bIS\b))",
    re.I,
)
_SQL_KEYWORDS = frozenset({"AND", "OR", "NOT", "NULL", "TRUE", "FALSE", "IN", "IS", "CASE", "WHEN", "THEN", "ELSE", "END"})


def _normalize_sql_outside_quotes(text: str, *, allow_cn_ops: bool = False) -> str:
    # Convert curly quotes to standard single quotes before splitting on quoted segments
    text = text.replace("“", "'").replace("”", "'").replace("‘", "'").replace("’", "'")
    segments = _METRIC_OUTSIDE_QUOTE_RE.split(text)
    out = []
    for idx, seg in enumerate(segments):
        if idx % 2 == 1:
            # Double-quoted Chinese/string literal like "已关闭" -> '已关闭'
            if seg.startswith('"') and seg.endswith('"') and not re.fullmatch(r'"[A-Za-z_][A-Za-z0-9_]*"', seg):
                out.append("'" + seg[1:-1].replace("'", "''") + "'")
            else:
                out.append(seg)
            continue
        s = seg.translate(str.maketrans({"＝": "=", "≠": "<>", "＞": ">", "＜": "<", "≥": ">=", "≤": "<=", "−": "-", "！": "!"}))
        s = re.sub(r"!=", "<>", s)
        if allow_cn_ops:
            for pattern, repl in _CN_FILTER_OPS:
                s = pattern.sub(repl, s)
        out.append(s)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _normalize_metric_filter(raw_filter: str, default_obj: str | None = None) -> str:
    text = raw_filter.strip()
    if not text:
        return ""
    text = re.sub(r"^\s*WHERE\s+", "", text, flags=re.I)
    text = _normalize_sql_outside_quotes(text, allow_cn_ops=True)

    # Quote bare Chinese/non-numeric string values on RHS of = / <> (e.g. status <> 已关闭 -> status <> '已关闭')
    def _quote_rhs(match: re.Match) -> str:
        prefix, rhs = match.group(1), match.group(2)
        upper = rhs.upper()
        if upper in _SQL_KEYWORDS or re.fullmatch(r"[+-]?\d+(?:\.\d+)?", rhs):
            return match.group(0)
        if "." in rhs and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*", rhs):
            return match.group(0)
        return f"{prefix}'{rhs.replace(chr(39), chr(39) * 2)}'"

    segments = _METRIC_OUTSIDE_QUOTE_RE.split(text)
    for idx in range(0, len(segments), 2):
        segments[idx] = _BARE_RHS_RE.sub(_quote_rhs, segments[idx])
    text = "".join(segments)

    # Prefix bare attribute identifiers with default_obj when unambiguous
    if default_obj:
        segments = _METRIC_OUTSIDE_QUOTE_RE.split(text)
        for idx in range(0, len(segments), 2):
            def _prefix_lhs(match: re.Match) -> str:
                lead, col, op = match.group(1), match.group(2), match.group(3)
                if col.upper() in _SQL_KEYWORDS:
                    return match.group(0)
                return f"{lead}{default_obj}.{col}{op}"
            segments[idx] = _BARE_LHS_RE.sub(_prefix_lhs, segments[idx])
        text = "".join(segments)
    return text.strip()


def _normalize_metric_draft(out: dict) -> dict:
    raw_formula = out.get("formula")
    raw_filter = out.get("defaultFilter")
    if not isinstance(raw_formula, str) or not raw_formula.strip():
        if isinstance(raw_filter, str) and raw_filter.strip():
            out["defaultFilter"] = _normalize_metric_filter(raw_filter)
        return out

    formula = _normalize_sql_outside_quotes(raw_formula.strip(), allow_cn_ops=False)
    extracted_filters: list[str] = []
    from_obj: str | None = None

    # 1. Unwrap full SQL query: SELECT <agg> FROM <obj> [WHERE <cond>]
    sel_m = re.fullmatch(
        r"SELECT\s+(.+?)\s+FROM\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+WHERE\s+(.+))?",
        formula,
        flags=re.I,
    )
    if sel_m:
        formula = sel_m.group(1).strip()
        from_obj = sel_m.group(2).strip()
        if sel_m.group(3):
            extracted_filters.append(sel_m.group(3).strip())

    # 2. Unwrap Postgres aggregate FILTER (WHERE <cond>)
    flt_m = re.fullmatch(r"(.+?)\s+FILTER\s*\(\s*WHERE\s+(.+)\s*\)", formula, flags=re.I)
    if flt_m:
        formula = flt_m.group(1).strip()
        extracted_filters.append(flt_m.group(2).strip())

    # 3. Split inline WHERE <cond> (when not inside CASE ... END)
    if not re.search(r"\bCASE\b", formula, flags=re.I):
        where_m = re.fullmatch(r"(.+?)\s+WHERE\s+(.+)", formula, flags=re.I)
        if where_m:
            formula = where_m.group(1).strip()
            extracted_filters.append(where_m.group(2).strip())

    # Determine single object prefix referenced by formula / FROM / filter
    refs = set(_METRIC_OBJ_REF_RE.findall(formula))
    if from_obj:
        refs.add(from_obj)
    if not refs:
        count_obj = re.fullmatch(r"COUNT\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", formula, flags=re.I)
        if count_obj and count_obj.group(1).upper() not in _SQL_KEYWORDS:
            refs.add(count_obj.group(1))
    all_raw_filters = [*extracted_filters, *([raw_filter.strip()] if isinstance(raw_filter, str) and raw_filter.strip() else [])]
    for flt in all_raw_filters:
        refs.update(_METRIC_OBJ_REF_RE.findall(flt))
    single_obj = next(iter(refs)) if len(refs) == 1 else from_obj

    # Rewrite COUNT(*) / COUNT(1) -> COUNT(<single_obj>) when object is unambiguous
    if single_obj and re.fullmatch(r"COUNT\s*\(\s*(?:\*|1)\s*\)", formula, flags=re.I):
        formula = f"COUNT({single_obj})"

    # Prefix bare column inside simple AGG(col) when from_obj is known
    if from_obj:
        simple_agg = re.fullmatch(r"(COUNT|SUM|AVG|MIN|MAX)\s*\(\s*(DISTINCT\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\)", formula, flags=re.I)
        if simple_agg and simple_agg.group(3) != from_obj and simple_agg.group(3).upper() not in _SQL_KEYWORDS:
            fn_name = simple_agg.group(1).upper()
            dist = "DISTINCT " if simple_agg.group(2) else ""
            formula = f"{fn_name}({dist}{from_obj}.{simple_agg.group(3)})"

    out["formula"] = formula
    if all_raw_filters:
        norm_parts = [p for p in (_normalize_metric_filter(f, single_obj) for f in all_raw_filters) if p]
        if norm_parts:
            deduped = list(dict.fromkeys(norm_parts))
            out["defaultFilter"] = " AND ".join(f"({p})" if len(deduped) > 1 and " OR " in p.upper() else p for p in deduped)
    return out


_DIM_KIND_ALIASES = {
    "dimension": "维度",
    "dim": "维度",
    "categorical": "维度",
    "分类维度": "维度",
    "业务维度": "维度",
    "分析维度": "维度",
    "层级维度": "维度",
    "维度": "维度",
    "dictionary": "码表",
    "dict": "码表",
    "codelist": "码表",
    "code_list": "码表",
    "code": "码表",
    "enum": "码表",
    "枚举": "码表",
    "字典": "码表",
    "代码表": "码表",
    "码表": "码表",
}

_KNOWLEDGE_TYPE_ALIASES = {
    "glossary": "术语",
    "term": "术语",
    "terminology": "术语",
    "knowledge": "术语",
    "sla": "术语",
    "业务术语": "术语",
    "概念": "术语",
    "名词": "术语",
    "术语": "术语",
    "rule": "业务规则",
    "business_rule": "业务规则",
    "business rule": "业务规则",
    "policy": "业务规则",
    "guideline": "业务规则",
    "规则": "业务规则",
    "规范": "业务规则",
    "业务规范": "业务规则",
    "业务规则": "业务规则",
    "fiscal_calendar": "财务日历",
    "fiscal": "财务日历",
    "calendar": "财务日历",
    "财年": "财务日历",
    "日历": "财务日历",
    "财务日历": "财务日历",
    "metric_note": "口径说明",
    "metric": "口径说明",
    "caliber": "口径说明",
    "definition": "口径说明",
    "formula": "口径说明",
    "口径": "口径说明",
    "指标口径": "口径说明",
    "口径说明": "口径说明",
}

_RULE_LEVEL_ALIASES = {
    "high": "高",
    "critical": "高",
    "urgent": "高",
    "severe": "高",
    "严重": "高",
    "高危": "高",
    "紧急": "高",
    "高": "高",
    "medium": "中",
    "warn": "中",
    "warning": "中",
    "normal": "中",
    "中危": "中",
    "一般": "中",
    "中": "中",
    "low": "低",
    "info": "低",
    "minor": "低",
    "低危": "低",
    "提示": "低",
    "低": "低",
}

_RULE_OUTPUT_ALIASES = {
    "alert": "告警",
    "alarm": "告警",
    "告警": "告警",
    "notify": "通知",
    "notification": "通知",
    "通知": "通知",
}

_LC_STATE_KIND_ALIASES = {
    "initial": "初始",
    "start": "初始",
    "init": "初始",
    "开始": "初始",
    "初始": "初始",
    "middle": "中间",
    "intermediate": "中间",
    "active": "中间",
    "normal": "中间",
    "进行中": "中间",
    "中间": "中间",
    "final": "终态",
    "end": "终态",
    "terminal": "终态",
    "closed": "终态",
    "结束": "终态",
    "终态": "终态",
}

_LC_TRIGGER_ALIASES = {
    "event": "事件",
    "事件": "事件",
    "action": "动作",
    "动作": "动作",
    "system": "系统",
    "auto": "系统",
    "系统": "系统",
    "manual": "人工",
    "human": "人工",
    "人工": "人工",
}


def _pre_normalize_draft(target: Target, draft: object) -> object:
    if not isinstance(draft, dict):
        return draft
    out = dict(draft)
    if target in ("dimension", "dictionary"):
        if "kind" in out:
            raw_kind = out.get("kind")
            if isinstance(raw_kind, str) and raw_kind.strip():
                mapped = _DIM_KIND_ALIASES.get(raw_kind.strip().lower())
                if mapped:
                    out["kind"] = mapped
            elif raw_kind is None or raw_kind == "":
                out["kind"] = "维度" if target == "dimension" else "码表"
        if isinstance(out.get("values"), list):
            norm_vals = []
            for row in out["values"]:
                if isinstance(row, dict):
                    item = dict(row)
                    if not item.get("key") and (item.get("code") or item.get("name")):
                        item["key"] = str(item.get("code") or item.get("name"))
                    if not item.get("code") and item.get("key"):
                        item["code"] = str(item["key"])
                    norm_vals.append(item)
                else:
                    norm_vals.append(row)
            out["values"] = norm_vals
        return out
    if target == "knowledge":
        if "type" in out:
            raw_type = out.get("type")
            if isinstance(raw_type, str) and raw_type.strip():
                mapped = _KNOWLEDGE_TYPE_ALIASES.get(raw_type.strip().lower())
                if mapped:
                    out["type"] = mapped
            elif raw_type is None or raw_type == "":
                out["type"] = "术语"
        if isinstance(out.get("applies"), list):
            norm_applies = []
            for row in out["applies"]:
                if isinstance(row, dict):
                    item = dict(row)
                    rk = item.get("kind")
                    if isinstance(rk, str) and rk.strip().lower() in {"object", "object_type", "对象", "对象类型"}:
                        item["kind"] = "object-type"
                    elif isinstance(rk, str) and rk.strip().lower() in {"metric", "指标"}:
                        item["kind"] = "metric"
                    norm_applies.append(item)
                else:
                    norm_applies.append(row)
            out["applies"] = norm_applies
        return out
    if target == "rule":
        raw_level = out.get("level")
        if isinstance(raw_level, str) and raw_level.strip():
            mapped = _RULE_LEVEL_ALIASES.get(raw_level.strip().lower())
            if mapped:
                out["level"] = mapped
        raw_output = out.get("output")
        if isinstance(raw_output, str) and raw_output.strip():
            mapped = _RULE_OUTPUT_ALIASES.get(raw_output.strip().lower())
            if mapped:
                out["output"] = mapped
        return out
    if target == "metric":
        return _normalize_metric_draft(out)
    if target == "function":
        if "inputs" in out:
            raw_inputs = out.pop("inputs")
            if "inputDescriptions" not in out and isinstance(raw_inputs, list):
                descs = [
                    {"name": row["name"], "desc": str(row.get("desc") or "")}
                    for row in raw_inputs
                    if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"].strip()
                ]
                if descs:
                    out["inputDescriptions"] = descs
        if "output" in out:
            raw_out = out.pop("output")
            if "outputDescription" not in out:
                if isinstance(raw_out, dict) and isinstance(raw_out.get("desc"), str):
                    out["outputDescription"] = raw_out["desc"]
                elif isinstance(raw_out, str):
                    out["outputDescription"] = raw_out
        code_text = out.get("code")
        def_match = re.search(r"^\s*(?:async\s+)?def\s+([a-z][a-zA-Z0-9_]*)\s*\(", code_text, re.M) if isinstance(code_text, str) else None
        def_name = def_match.group(1) if def_match else None
        raw_name = out.get("name")
        raw_title = out.get("title")
        valid_ident = lambda s: isinstance(s, str) and bool(re.fullmatch(r"[a-z][a-zA-Z0-9_]{0,63}", s))
        if not valid_ident(raw_name):
            # LLM put Chinese display name into `name` (or swapped `name` and `title`).
            if isinstance(raw_name, str) and raw_name.strip() and (not raw_title or valid_ident(raw_title)):
                out["title"] = raw_name.strip()
            if def_name:
                out["name"] = def_name
            elif valid_ident(raw_title):
                out["name"] = raw_title
        elif def_name and raw_name != def_name:
            # Keep `name` synced with actual Python `def` name.
            if not raw_title or raw_title == def_name:
                out["title"] = raw_title or raw_name
            out["name"] = def_name
        if not out.get("title") and isinstance(out.get("name"), str) and out["name"].strip():
            out["title"] = out["name"].strip()
    elif target == "action":
        if isinstance(out.get("edits"), list):
            out["edits"] = _normalize_action_edits(out["edits"])
        tk = out.get("targetKind")
        if isinstance(tk, str) and tk.strip().lower() in {"create", "update", "delete", "新建", "修改", "删除"}:
            edits = out.get("edits")
            if isinstance(edits, list) and edits and isinstance(edits[0], dict) and isinstance(edits[0].get("obj"), str):
                out["targetKind"] = edits[0]["obj"]
    return out


def clean_draft(target: Target, draft: object) -> dict:
    draft = _pre_normalize_draft(target, draft)
    if not isinstance(draft, dict) or set(draft) - FIELDS[target].keys():
        raise ValueError("草稿字段无效")
    result = {}
    for key, value in draft.items():
        value = _normalize_target_value(target, key, value)
        kind = FIELDS[target][key]
        if kind in ("str", "code"):
            maximum = 65536 if kind == "code" else 8192 if key in {"desc", "outputDescription", "definition", "calc", "condition", "formula"} else 512
            if (
                not isinstance(value, str)
                or len(value) > maximum
                or "\x00" in value
            ):
                raise ValueError("草稿文本无效")
        elif kind == "simulation":
            from app.modules.semantics.simulation_contract import parse
            clean_json(value)
            value = parse(value)
        elif kind in {"object", "rows", "json"}:
            if target == "function" and key == "inputDescriptions":
                from app.modules.functions.schemas import InputDescriptionIn

                if not isinstance(value, list) or len(value) > 32:
                    raise ValueError("参数说明须为不超过32行的数组")
                names = [InputDescriptionIn.model_validate(row).name for row in value]
                if len(names) != len(set(names)):
                    raise ValueError("参数说明的参数名不能重复")
            if kind == "object" and value is not None and not isinstance(value, dict):
                raise ValueError("草稿配置须为JSON对象")
            if kind == "rows" and (not isinstance(value, list) or len(value) > 100):
                raise ValueError("草稿明细须为不超过100行的数组")
            clean_json(value)
        elif kind == "duration":
            if value is not None and (type(value) is not int or not 1 <= value <= 604800):
                raise ValueError("任务期限须为1至604800秒")
        elif kind == "relationPlan":
            if value is not None:
                from app.core.errors import AppError
                from app.modules.static.metric_relation import parse_relation_plan

                try:
                    parse_relation_plan({"execDef": {"relationPlan": value}})
                except AppError as error:
                    raise ValueError(error.message) from None
        elif kind == "bool":
            if not isinstance(value, bool):
                raise ValueError("草稿布尔值无效")
        elif kind == "int":
            if type(value) is not int or not 1 <= value <= 60:
                raise ValueError("草稿数值无效")
        else:
            if not isinstance(value, list) or len(value) > (500 if kind == "properties" else 32):
                raise ValueError("草稿列表无效")
            for item in value:
                if kind == "strings":
                    if not isinstance(item, str) or len(item) > 128:
                        raise ValueError("草稿列表项无效")
                else:
                    allowed = (
                        {"name", "api", "type", "desc", "required", "title", "pk", "dim", "sensitive", "group", "source", "enumName", "searchable", "filterable", "sortable", "listed", "visibility", "order", "listWidth", "format", "unit", "_delete"}
                        if kind == "properties"
                        else {"name", "api", "source", "note"}
                    )
                    if not isinstance(item, dict) or set(item) - allowed:
                        raise ValueError("草稿列表项字段无效")
                    for k, v in item.items():
                        if k in {"required", "title", "pk", "dim", "sensitive", "searchable", "filterable", "sortable", "listed", "_delete"}:
                            if not isinstance(v, bool):
                                raise ValueError("草稿列表项类型无效")
                        elif k in {"order", "listWidth"}:
                            if v is not None and (type(v) is not int or not 0 <= v <= 2147483647):
                                raise ValueError("属性展示数值无效")
                        elif k in {"enumName", "format", "unit"} and v is None:
                            continue
                        elif not isinstance(v, str) or len(v) > 512 or "\x00" in v:
                            raise ValueError("草稿列表项类型无效")
        result[key] = value
    return result


def clean_json(value, *, max_chars=65536, max_depth=12):
    """Bound persistence and exclude actual credential-bearing configuration."""
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(raw) > max_chars or "\\u0000" in raw or re.search(r"rg_(?:live|test)_[\w-]+|Bearer\s+\S+|sk-[\w-]{8,}", raw, re.I):
        raise ValueError("配置过长或包含凭据")
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > max_depth:
            raise ValueError("配置嵌套过深")
        if isinstance(item, dict):
            if any(not isinstance(key, str) or re.fullmatch(r"password|passwd|secret|api[_-]?key|authorization|access[_-]?token", key, re.I) for key in item):
                raise ValueError("助手配置不能包含凭据字段")
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            if "\x00" in item:
                raise ValueError("配置不能包含空字符")
            item.encode("utf-8")
    return value
