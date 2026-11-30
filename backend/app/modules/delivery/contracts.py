"""Deterministic merge and dependency contracts, independent of runtime state."""

import ast
import hashlib
import io
import json
import keyword
import re
import tokenize
from copy import deepcopy

import sqlglot
from sqlglot import exp

from app.core.errors import AppError


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def manifest_digest(value):
    # JSON editors and browsers send an integral 95.0 back as 95. Both are one JSON number.
    def normalize(node):
        if isinstance(node, dict):
            return {key: normalize(child) for key, child in node.items()}
        if isinstance(node, list):
            return [normalize(child) for child in node]
        return int(node) if isinstance(node, float) and node.is_integer() else node

    return digest(normalize(value))


def merge_fields(base, ours, theirs, choices=None):
    """Arrays are indivisible contracts; never merge unrelated rows by array index."""
    merged, conflicts = deepcopy(theirs), []
    for field in sorted(set(base) | set(ours)):
        if base.get(field) == ours.get(field):
            continue
        if theirs.get(field) != base.get(field) and theirs.get(field) != ours.get(field):
            choice = (choices or {}).get(field)
            if choice not in {"ours", "theirs"}:
                conflicts.append({"field": field, "base": base.get(field), "ours": ours.get(field), "theirs": theirs.get(field)})
                continue
            if choice == "theirs":
                continue
        merged[field] = deepcopy(ours.get(field))
    return merged, conflicts


def unsupported(message):
    return AppError(message, code="PACKAGE_REFERENCE_UNSUPPORTED", status_code=422)


def _python_expression(text):
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
        parts = []
        for token in tokens:
            if token.type == tokenize.COMMENT:
                raise ValueError
            value = token.string
            if token.type == tokenize.NAME:
                if not parts or parts[-1][1] != ".":
                    value = {"AND": "and", "OR": "or", "NOT": "not", "IN": "in", "且": "and", "或": "or", "非": "not", "空": "None", "真": "True", "假": "False"}.get(value, value)
                    value = {"true": "True", "false": "False"}.get(value, value)
            elif value == "=":
                value = "=="
            elif value in {"≤", "≥", "≠", "∈", "∉", "×", "÷"}:
                value = {"≤": "<=", "≥": ">=", "≠": "!=", "∈": "in", "∉": "not in", "×": "*", "÷": "/"}[value]
            parts.append((token.type, value))
        tree = ast.parse(tokenize.untokenize(parts), mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 512:
            raise ValueError
        return tree
    except (ValueError, SyntaxError, tokenize.TokenError, RecursionError):
        raise unsupported("表达式无法安全解析引用，请在原定义中改成明确的受支持表达式") from None


def _expression(text, dialect, identity, version, local_aliases=(), *, application=False):
    if not isinstance(text, str) or not text.strip() or text.strip() in {"全部", "—"}:
        return text
    if len(text) > 8192:
        raise unsupported("表达式过长，请拆分交付定义")
    if dialect == "sql":
        try:
            tree = sqlglot.parse_one(text, read="postgres")
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, RecursionError):
            raise unsupported("指标表达式无法安全解析引用，请先在原指标中校验") from None
        original = tree.sql(dialect="postgres")
        for column in tree.find_all(exp.Column):
            if column.table and column.table not in local_aliases:
                updated = identity("object", column.table)
                if updated != column.table:
                    column.set("table", exp.to_identifier(updated, quoted=True))
            elif not column.table and isinstance(column.parent, exp.Count) and column.name not in local_aliases:
                updated = identity("object", column.name)
                if updated != column.name:
                    column.set("this", exp.to_identifier(updated, quoted=True))
        for call in tree.find_all(exp.Anonymous):
            if call.name.upper() == "METRIC" and call.expressions and isinstance(call.expressions[0], exp.Literal) and call.expressions[0].is_string:
                source_id = call.expressions[0].this
                updated = identity("metric", source_id, True)
                call.expressions[0].set("this", updated)
                if len(call.expressions) > 1 and isinstance(call.expressions[1], exp.Literal) and call.expressions[1].is_string:
                    call.expressions[1].set("this", version("metric", source_id, call.expressions[1].this))
        return text if tree.sql(dialect="postgres") == original else tree.sql(dialect="postgres")
    tree = _python_expression(text)
    original = ast.dump(tree)
    for node in ast.walk(tree):
        if application and isinstance(node, ast.Dict):
            from app.modules.delivery.logic_assets import condition_literal
            condition_literal(node, identity, version)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id not in local_aliases:
            updated = identity("object", node.value.id)
            if updated != node.value.id:
                if not updated.isidentifier() or keyword.iskeyword(updated):
                    raise unsupported("目标对象编号不能用于该属性表达式，请选择合法标识或显式调整原定义")
                node.value.id = updated
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            kind = {"rule_fn": "function", "metric_value": "metric", "related": "relation"}.get(node.func.id)
            if kind and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                source_id = node.args[0].value
                node.args[0].value = identity(kind, source_id, True)
                if kind != "relation" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    node.args[1].value = version(kind, source_id, node.args[1].value)
    return text if ast.dump(tree) == original else ast.unparse(tree)


def _definition(target, draft, identity, version, *, application=False):
    """Visit only definition-reference locations. JSON literals and prose stay opaque."""
    value = deepcopy(draft)
    if application:
        from app.modules.delivery.application_assets import ADAPTERS
        if target in ADAPTERS:
            return ADAPTERS[target].visit(target, value, identity, version)
        if target == "rule":
            value = ADAPTERS["automation"].visit(target, value, identity, version)

    def ref(parent, field, kind):
        if isinstance(parent.get(field), str) and parent[field] not in {"", "-", "—"}:
            if kind == "event" and parent[field].split(" ", 1)[0] in {"ActionExecuted", "ActionOutcomeUnknown"}:
                return
            parent[field] = identity(kind, parent[field], True)

    def expr(parent, field, dialect="python", local_aliases=()):
        if parent.get(field):
            parent[field] = _expression(parent[field], dialect, identity, version, local_aliases, application=application)

    def source(node):
        if not isinstance(node, dict) or set(node) == {"value"}:
            return
        if set(node) == {"function", "version", "inputs"} and isinstance(node.get("inputs"), dict):
            source_id = node["function"]
            ref(node, "function", "function")
            node["version"] = version("function", source_id, node["version"])
            for child in node["inputs"].values():
                source(child)

    def mapping(parent, field, *, effect=None):
        raw = parent.get(field)
        if not isinstance(raw, str) or not raw.lstrip().startswith("{"):
            return
        try:
            node = json.loads(raw)
        except (ValueError, RecursionError):
            raise unsupported("结构化动作映射不是有效JSON，不能安全提取交付依赖") from None
        if not isinstance(node, dict):
            raise unsupported("动作映射须为JSON对象")
        if set(node) == {"value"}:
            return
        original = deepcopy(node)
        source(node)
        # Arbitrary property and payload keys are data, only their source objects
        # follow the declared {function,version,inputs}/{param}/{value} grammar.
        for field_name in ("values", "payload"):
            if isinstance(node.get(field_name), dict):
                for child in node[field_name].values():
                    source(child)
        if "values" not in node and "payload" not in node:
            for child in node.values():
                source(child)
        if effect and effect.get("kind") == "事件" and "version" in node:
            node["version"] = version("event", effect["target"], node["version"])
        if node != original:
            parent[field] = json.dumps(node, ensure_ascii=False, separators=(",", ":"))

    if target == "relation":
        for field in ("from", "to", "via"):
            ref(value, field, "object")
    elif target == "metric":
        plan = value.get("relationPlan") or {}
        aliases = {plan.get("root", {}).get("alias"), *(join.get("alias") for join in plan.get("joins", []))}
        if plan:
            ref(plan["root"], "objectType", "object")
            for join in plan.get("joins", []):
                ref(join, "relation", "relation")
            for measure in plan.get("measures", []):
                expr(measure, "expression", "sql", aliases)
        for field in ("formula", "defaultFilter", "timeField"):
            expr(value, field, "sql", aliases)
        if "dims" in value:
            value["dims"] = [identity("dimension", name, True) for name in value["dims"]]
        for variant in value.get("variants", []):
            ref(variant, "code", "metric")
    elif target in {"dimension", "dictionary"}:
        ref(value, "object", "object")
    elif target == "knowledge":
        for apply in value.get("applies", []):
            kind = {"object-type": "object", "metric": "metric"}.get(apply.get("kind"))
            if kind:
                ref(apply, "id", kind)
    elif target == "function":
        llm_cfg = value.get("llm")
        if isinstance(llm_cfg, dict):
            for binding in llm_cfg.get("contextBindings") or []:
                if isinstance(binding, dict):
                    ref(binding, "objectType", "object")
                    if binding.get("kind") == "links":
                        ref(binding, "relation", "relation")
    elif target == "action":
        ref(value, "targetKind", "object")
        for param in value.get("params", []):
            type_name = param.get("type", "")
            for prefix in ("对象引用 · ", "对象引用列表 · "):
                if type_name.startswith(prefix):
                    param["type"] = prefix + identity("object", type_name[len(prefix):], True)
            mapping(param, "def")
        for edit in value.get("edits", []):
            if edit.get("obj") != "*":
                ref(edit, "obj", "relation" if edit.get("op") in {"关联", "解绑"} else "object")
            mapping(edit, "field")
        for condition in value.get("conds", []):
            expr(condition, "expr", local_aliases={"参数", "当前用户", "上下文对象", "上下文对象API", "告警"})
        for effect in value.get("effects", []):
            original = deepcopy(effect)
            if effect.get("kind") == "事件":
                ref(effect, "target", "event")
            mapping(effect, "note", effect=original)
    elif target == "event":
        ref(value, "objKind", "object")
        ref(value, "ruleId", "rule")
        for sub in value.get("subs", []):
            ref(sub, "ruleId", "rule")
            expr(sub, "filter", local_aliases={"event"})
    elif target == "rule":
        for field, kind in (("objKind", "object"), ("actionType", "action"), ("eventType", "event")):
            ref(value, field, kind)
        trigger = value.get("trigger") or {}
        ref(trigger, "eventId", "event")
        expr(trigger, "filter", local_aliases={"event"})
        ref(value.get("autoStage") or {}, "actionTypeId", "action")
        expr(value, "condition", local_aliases={"event"})
        for condition in value.get("conds", []):
            source_id = condition.get("metric")
            ref(condition, "metric", "metric")
            if source_id and condition.get("metricVer") is not None:
                condition["metricVer"] = version("metric", source_id, condition["metricVer"])
            expr(condition, "expression", local_aliases={"event"})
    return value


def references(target, value, aliases, *, application=False):
    found = set()
    def identity(kind, code, required=False):
        candidates = aliases.get((kind, code), [])
        if len(candidates) > 1:
            raise unsupported("定义引用不能唯一定位，请先使用明确的定义编号")
        if required and not candidates:
            raise AppError("定义依赖不存在或不可见", code="PACKAGE_DEPENDENCY_MISSING", status_code=422,
                           details={"target": kind, "id": code})
        found.update(candidates)
        return code
    _definition(target, value, identity, lambda kind, code, ver: ver, application=application)
    return found


def dependency_pins(target, value, *, application=False):
    """Fixed versions must be included or explicitly rejected by package preflight."""
    pins = []
    def version(kind, code, ver):
        pins.append({"target": kind, "id": code, "version": ver})
        return ver
    _definition(target, value, lambda kind, code, required=False: code, version, application=application)
    return pins


def ordered(nodes):
    pending = {key: set(node.get("dependsOn", [])) for key, node in nodes.items()}
    if any(deps - nodes.keys() for deps in pending.values()):
        raise AppError("依赖包不完整，请重新导出依赖闭包", code="PACKAGE_DEPENDENCY_MISSING", status_code=422)
    result = []
    while pending:
        ready = sorted(key for key, deps in pending.items() if not deps)
        if not ready:
            raise AppError("定义依赖形成循环，请先拆开订阅或循环引用", code="PACKAGE_DEPENDENCY_CYCLE", status_code=422, details={"definitions": sorted(pending)})
        for key in ready:
            result.append(key)
            pending.pop(key)
        for deps in pending.values():
            deps.difference_update(ready)
    return result


def remap(value, mapping, target=None, field="", version_mapping=None, *, application=False):
    versions = version_mapping or {}
    def version(kind, code, original):
        replacement = versions.get((kind, code), original)
        if type(original) is int and isinstance(replacement, str):
            if not re.fullmatch(r"v?[1-9][0-9]*", replacement):
                raise unsupported("目标指标版本不能映射为明确的整数版本")
            return int(replacement.removeprefix("v"))
        return replacement
    return _definition(target, value, lambda kind, code, required=False: mapping.get((kind, code), code),
                       version, application=application)


def rename_function_source(source, old_name, new_name):
    """Change only the AST-confirmed top-level entrypoint function-definition name token."""
    if not isinstance(source, str) or len(source.encode("utf-8")) > 65536 or not isinstance(new_name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", new_name) or keyword.iskeyword(new_name):
        raise unsupported("函数重命名须为合法小写Python函数名，源码上限64KiB")
    try:
        tree = ast.parse(source)
        matches = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == old_name]
        if len(matches) != 1 or matches[0].decorator_list or any(isinstance(node, (ast.AsyncFunctionDef, ast.ClassDef)) for node in ast.walk(tree)):
            raise ValueError
        definition = matches[0]
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
        start = next(index for index, token in enumerate(tokens) if token.type == tokenize.NAME and token.string == "def" and token.start[0] == definition.lineno and token.start[1] == definition.col_offset)
        token = tokens[start + 1]
        if token.type != tokenize.NAME or token.string != old_name:
            raise ValueError
        lines = source.splitlines(keepends=True)
        line = lines[token.start[0] - 1]
        lines[token.start[0] - 1] = line[:token.start[1]] + new_name + line[token.end[1]:]
        return "".join(lines)
    except (SyntaxError, ValueError, tokenize.TokenError, StopIteration, RecursionError):
        raise unsupported("仅支持顶层普通入口函数的定义名重命名，请在原函数中处理其他结构") from None


def portable(target, draft):
    value = deepcopy(draft)
    requirements = []
    if target == "action":
        if value.get("simulation") == "":
            value["simulation"] = None
        config = value.pop("config", None)
        if config and config.get("sysId"):
            requirements.append({"kind": "externalSystem", "source": config.get("sysId"), "endpoint": config.get("httpEndpointId")})
        if isinstance(value.get("policy"), dict):
            value["policy"]["mode"] = "confirm"
            value["policy"].pop("limits", None)
        for effect in value.get("effects", []):
            if effect.get("kind") in {"通知", "Webhook"} and isinstance(effect.get("target"), str):
                requirements.append({"kind": "externalSystem", "source": effect["target"].partition(":")[0], "effectTarget": effect["target"], "effectKind": effect["kind"]})
    if target == "function" and value.get("runtimeMode", "local") in {"remote_http", "remote_job"}:
        remote = value.get("remote") or {}
        requirements.append({"kind": "remoteFunction", "source": remote.get("targetKey"), "revision": remote.get("revision"), "runtimeMode": value.get("runtimeMode"), "inputSchema": remote.get("inputSchema"), "outputSchema": remote.get("outputSchema")})
        value.pop("remote", None)
    if target == "object":
        requirements.append({"kind": "dataBinding", "object": value.get("api")})
    if target == "rule":
        if (value.get("trigger") or {}).get("interfaceOrigin"):
            raise unsupported("共享接口托管规则须随接口定义交付，不能单独移植为普通规则")
        value["trigger"] = {**(value.get("trigger") or {}), "enabled": False}
        value["autoStage"] = {**(value.get("autoStage") or {}), "enabled": False, "executionMode": "confirm"}
        value["executionMode"] = "confirm"
        value["trigger"].pop("runAsUserId", None)
        value["autoStage"]["confirmer"] = None
    if target == "event":
        value["subs"] = [{**{k: v for k, v in sub.items() if k != "weekly"}, "status": "停用"}
                         for sub in value.get("subs") or []]
    return value, requirements
