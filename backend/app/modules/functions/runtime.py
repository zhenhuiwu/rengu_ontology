"""Bounded AST sandbox for Ontology Python functions (Functions on Objects).

Never executes arbitrary Python bytecode (`exec`/`eval`), blocks dunder/private attribute
traversal and unrestricted imports, enforces strict node/step/container/byte quotas, and
supports transparent coroutine trampolining for injected `ont` Ontology SDK calls.
"""

from __future__ import annotations

import ast
import inspect
import json
import math
import operator
import re
import statistics
import time
from datetime import date, datetime, timedelta
from typing import Any

from app.core import clock
from app.core.errors import AppError
from app.modules.functions.ontology_sdk import OntologyEditBuilder, OntologySdk

MAX_BYTES = 65_536
MAX_NODES = 4_096
MAX_STEPS = 50_000
MAX_ITEMS = 2_048
MAX_VALUE_NODES = 16_384
MAX_CALL_DEPTH = 16

ALLOWED_IMPORTS = frozenset({"math", "statistics", "re", "json", "datetime", "typing"})


def invalid(message: str, code: str = "FUNCTION_UNSUPPORTED") -> AppError:
    return AppError(message, code=code, status_code=422)


class _SafeNamespace:
    """Read-only namespace wrapper exposing only explicitly whitelisted attributes."""

    __slots__ = ("_name", "_members")

    def __init__(self, name: str, members: dict[str, Any]) -> None:
        self._name = name
        self._members = dict(members)

    def resolve(self, attr: str) -> Any:
        if attr.startswith("_") or attr not in self._members:
            raise invalid(f"模块 {self._name} 不支持访问属性 {attr}")
        return self._members[attr]


def _re_guard(pattern: str, text: str) -> None:
    if not isinstance(pattern, str) or not isinstance(text, str):
        raise invalid("正则表达式与匹配文本须为字符串", "FUNCTION_INPUT_INVALID")
    if len(pattern) > 512 or len(text) > MAX_BYTES:
        raise invalid("正则匹配超出长度上限", "FUNCTION_LIMIT")


def _re_match_dict(m: re.Match[str] | None) -> dict[str, Any] | None:
    if m is None:
        return None
    return {
        "match": m.group(0),
        "groups": list(m.groups()),
        "groupdict": dict(m.groupdict()),
        "span": [m.start(), m.end()],
    }


def _safe_re_search(pattern: str, text: str) -> dict[str, Any] | None:
    _re_guard(pattern, text)
    return _re_match_dict(re.search(pattern, text))


def _safe_re_match(pattern: str, text: str) -> dict[str, Any] | None:
    _re_guard(pattern, text)
    return _re_match_dict(re.match(pattern, text))


def _safe_re_findall(pattern: str, text: str) -> list[Any]:
    _re_guard(pattern, text)
    found = re.findall(pattern, text)
    if len(found) > MAX_ITEMS:
        raise invalid("正则匹配结果超过容器上限", "FUNCTION_LIMIT")
    return [list(item) if isinstance(item, tuple) else item for item in found]


def _safe_re_sub(pattern: str, repl: str, text: str, count: int = 0) -> str:
    _re_guard(pattern, text)
    if not isinstance(repl, str) or type(count) is not int or count < 0:
        raise invalid("re.sub 参数类型无效", "FUNCTION_INPUT_INVALID")
    out = re.sub(pattern, repl, text, count=count)
    if len(out.encode("utf-8")) > MAX_BYTES:
        raise invalid("文本超过 64 KiB", "FUNCTION_LIMIT")
    return out


def _safe_re_split(pattern: str, text: str, maxsplit: int = 0) -> list[str]:
    _re_guard(pattern, text)
    if type(maxsplit) is not int or maxsplit < 0:
        raise invalid("re.split 参数类型无效", "FUNCTION_INPUT_INVALID")
    parts = re.split(pattern, text, maxsplit=maxsplit)
    if len(parts) > MAX_ITEMS:
        raise invalid("文本切分结果超过容器上限", "FUNCTION_LIMIT")
    return parts


def _parse_iso_dt(raw: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise invalid("日期时间须为 ISO 格式文本", "FUNCTION_INPUT_INVALID")
    text = raw.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        try:
            d = date.fromisoformat(text[:10])
            return datetime(d.year, d.month, d.day)
        except ValueError:
            raise invalid(f"无法解析日期时间：{raw[:32]}", "FUNCTION_INPUT_INVALID") from None


def _safe_days_between(start: str, end: str) -> int:
    return (_parse_iso_dt(end).date() - _parse_iso_dt(start).date()).days


def _safe_hours_between(start: str, end: str) -> float:
    a, b = _parse_iso_dt(start), _parse_iso_dt(end)
    if (a.tzinfo is None) != (b.tzinfo is None):
        a, b = a.replace(tzinfo=None), b.replace(tzinfo=None)
    return round((b - a).total_seconds() / 3600.0, 6)


def _safe_add_days(raw: str, days: int | float) -> str:
    if type(days) not in (int, float) or not math.isfinite(days) or abs(days) > 36500:
        raise invalid("天数偏移超出范围", "FUNCTION_INPUT_INVALID")
    if len(raw.strip()) == 10:
        return (date.fromisoformat(raw.strip()) + timedelta(days=int(days))).isoformat()
    return (_parse_iso_dt(raw) + timedelta(days=days)).isoformat()


def _safe_add_hours(raw: str, hours: int | float) -> str:
    if type(hours) not in (int, float) or not math.isfinite(hours) or abs(hours) > 876000:
        raise invalid("小时偏移超出范围", "FUNCTION_INPUT_INVALID")
    return (_parse_iso_dt(raw) + timedelta(hours=hours)).isoformat()


SAFE_MODULES: dict[str, _SafeNamespace] = {
    "math": _SafeNamespace(
        "math",
        {
            "sqrt": math.sqrt,
            "ceil": math.ceil,
            "floor": math.floor,
            "trunc": math.trunc,
            "fabs": math.fabs,
            "log": math.log,
            "log10": math.log10,
            "log2": math.log2,
            "exp": math.exp,
            "pow": math.pow,
            "sin": math.sin,
            "cos": math.cos,
            "tan": math.tan,
            "asin": math.asin,
            "acos": math.acos,
            "atan": math.atan,
            "atan2": math.atan2,
            "hypot": math.hypot,
            "degrees": math.degrees,
            "radians": math.radians,
            "isfinite": math.isfinite,
            "pi": math.pi,
            "e": math.e,
            "tau": math.tau,
        },
    ),
    "statistics": _SafeNamespace(
        "statistics",
        {
            "mean": statistics.mean,
            "fmean": statistics.fmean,
            "median": statistics.median,
            "pstdev": statistics.pstdev,
            "stdev": statistics.stdev,
            "pvariance": statistics.pvariance,
            "variance": statistics.variance,
        },
    ),
    "re": _SafeNamespace(
        "re",
        {
            "search": _safe_re_search,
            "match": _safe_re_match,
            "findall": _safe_re_findall,
            "sub": _safe_re_sub,
            "split": _safe_re_split,
        },
    ),
    "json": _SafeNamespace(
        "json",
        {
            "loads": lambda s: json_value(json.loads(s)),
            "dumps": lambda v: json.dumps(normalize_json(v), ensure_ascii=False, allow_nan=False),
        },
    ),
    "datetime": _SafeNamespace(
        "datetime",
        {
            "today": lambda: clock.today().isoformat(),
            "now": lambda: clock.now().isoformat(),
            "days_between": _safe_days_between,
            "hours_between": _safe_hours_between,
            "add_days": _safe_add_days,
            "add_hours": _safe_add_hours,
        },
    ),
    "typing": _SafeNamespace(
        "typing",
        {"Any": "Any", "Optional": "Optional", "Union": "Union", "Literal": "Literal", "List": list, "Dict": dict},
    ),
}


def _safe_range(*args: Any) -> list[int]:
    if not 1 <= len(args) <= 3 or any(type(a) is not int for a in args):
        raise invalid("range 参数须为整数", "FUNCTION_INPUT_INVALID")
    r = range(*args)
    if len(r) > MAX_ITEMS:
        raise invalid(f"range 长度不能超过 {MAX_ITEMS}", "FUNCTION_LIMIT")
    return list(r)


def _safe_enumerate(iterable: Any, start: int = 0) -> list[tuple[int, Any]]:
    if type(start) is not int:
        raise invalid("enumerate 起始下标须为整数", "FUNCTION_INPUT_INVALID")
    out = list(enumerate(iterable, start=start))
    if len(out) > MAX_ITEMS:
        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
    return out


def _safe_zip(*iterables: Any) -> list[tuple[Any, ...]]:
    out = list(zip(*iterables, strict=False))
    if len(out) > MAX_ITEMS:
        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
    return out


def _safe_sorted(iterable: Any, *, key: Any = None, reverse: bool = False) -> list[Any]:
    if key is not None:
        raise invalid("sorted 暂不支持自定义 key 函数，请使用推导式构造排序元组")
    out = sorted(iterable, reverse=bool(reverse))
    if len(out) > MAX_ITEMS:
        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
    return out


def _safe_isinstance(val: Any, kind: Any) -> bool:
    if isinstance(kind, tuple):
        return any(_safe_isinstance(val, item) for item in kind)
    if kind is None:
        return val is None
    if kind is bool:
        return type(val) is bool
    if kind is int:
        return type(val) is int
    if kind is float:
        return type(val) in (int, float)
    if kind in (str, list, dict, tuple):
        return isinstance(val, kind)
    raise invalid("isinstance 仅支持基础 JSON 类型（int/float/str/bool/list/dict/None）")


SAFE_BUILTINS: dict[str, Any] = {
    "len": len,
    "min": min,
    "max": max,
    "sum": sum,
    "abs": abs,
    "round": round,
    "sorted": _safe_sorted,
    "reversed": lambda seq: list(reversed(seq)),
    "enumerate": _safe_enumerate,
    "zip": _safe_zip,
    "range": _safe_range,
    "any": any,
    "all": all,
    "divmod": divmod,
    "int": lambda v=0, *base: bounded(int(v, *base)),
    "float": lambda v=0.0: bounded(float(v)),
    "str": lambda v="": str(v) if len(str(v)) <= MAX_BYTES else (_ for _ in ()).throw(invalid("文本超过 64 KiB", "FUNCTION_LIMIT")),
    "bool": bool,
    "list": lambda v=(): bounded(list(v)),
    "dict": lambda *a, **kw: bounded(dict(*a, **kw)),
    "isinstance": _safe_isinstance,
}

STR_METHODS = frozenset({
    "strip", "lstrip", "rstrip", "lower", "upper", "title", "capitalize",
    "startswith", "endswith", "split", "rsplit", "splitlines", "replace",
    "join", "find", "rfind", "count", "isdigit", "isalpha", "isalnum",
})
LIST_METHODS = frozenset({"append", "extend", "pop", "index", "count", "copy", "clear", "reverse"})
DICT_METHODS = frozenset({"get", "keys", "values", "items", "copy", "update", "pop", "setdefault"})
SDK_METHODS = frozenset({"get_object", "query_objects", "count_objects", "get_links"})
EDIT_METHODS = frozenset({"create", "modify", "delete", "link", "unlink", "batch"})


def normalize_json(value: Any, depth: int = 0) -> Any:
    if depth > 16:
        raise invalid("输入或结果嵌套过深", "FUNCTION_LIMIT")
    if isinstance(value, tuple):
        return [normalize_json(item, depth + 1) for item in value]
    if isinstance(value, list):
        return [normalize_json(item, depth + 1) for item in value]
    if isinstance(value, dict):
        return {k: normalize_json(v, depth + 1) for k, v in value.items()}
    return value


def bounded(value: Any, depth: int = 0, budget: list[int] | None = None, *, allow_tuple: bool = False) -> Any:
    if budget is None:
        budget = [0, 0]
    budget[0] += 1
    if budget[0] > MAX_VALUE_NODES:
        raise invalid("数据结构超过节点预算", "FUNCTION_LIMIT")
    if depth > 16:
        raise invalid("输入或结果嵌套过深", "FUNCTION_LIMIT")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value.bit_length() > 256:
            raise invalid("整数超过计算范围", "FUNCTION_LIMIT")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise invalid("输入或结果必须是有限数值", "FUNCTION_LIMIT")
    elif isinstance(value, str):
        if "\x00" in value:
            raise invalid("文本不能包含空字符", "VALIDATION_FAILED")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise invalid("文本含无效 Unicode 字符", "VALIDATION_FAILED") from None
        budget[1] += size
        if budget[1] > MAX_BYTES * 4:
            raise invalid("文本超过计算内存上限", "FUNCTION_LIMIT")
    elif isinstance(value, list | dict) or (allow_tuple and isinstance(value, tuple)):
        if len(value) > MAX_ITEMS:
            raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
        if isinstance(value, dict):
            for key in value:
                if not isinstance(key, str):
                    raise invalid("JSON 对象的键必须是文本")
                bounded(key, depth + 1, budget, allow_tuple=allow_tuple)
            values = value.values()
        else:
            values = value
        for item in values:
            bounded(item, depth + 1, budget, allow_tuple=allow_tuple)
    else:
        raise invalid("仅支持受控 JSON 数据类型")
    return value


def json_value(value: Any) -> Any:
    budget = [0, 0]
    bounded(value, 0, budget, allow_tuple=False)
    if budget[0] > 4096:
        raise invalid("JSON 结构最多 4096 个值", "FUNCTION_LIMIT")
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_BYTES:
        raise invalid("输入或结果超过 64 KiB", "FUNCTION_LIMIT")
    return value


def _check_fn_node(fn: ast.FunctionDef, *, is_entry: bool = False) -> None:
    if fn.decorator_list or fn.args.posonlyargs or fn.args.kwonlyargs or fn.args.vararg or fn.args.kwarg:
        raise invalid("不支持装饰器、可变参数或仅限关键字参数")
    if len(fn.args.args) > 32:
        raise invalid("最多 32 个入参", "FUNCTION_LIMIT")
    if any(len(arg.arg) > 64 or arg.arg.startswith("_") for arg in fn.args.args):
        raise invalid("参数名最多 64 字符且不能以下划线开头", "VALIDATION_FAILED")
    if is_entry and any(arg.arg == "ont" for arg in fn.args.args):
        raise invalid("ont 为内置本体上下文对象，无需在函数入参中重复声明", "VALIDATION_FAILED")
    if len({arg.arg for arg in fn.args.args}) != len(fn.args.args):
        raise invalid("入参名不能重复", "VALIDATION_FAILED")


def _parse_module(source: str, name: str) -> tuple[ast.Module, ast.FunctionDef, dict[str, ast.FunctionDef]]:
    if len(source.encode("utf-8")) > MAX_BYTES:
        raise invalid("源码超过 64 KiB", "FUNCTION_LIMIT")
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError):
        raise invalid("代码不是有效的函数定义", "VALIDATION_FAILED") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise invalid(f"源码最多 {MAX_NODES} 个语法节点", "FUNCTION_LIMIT")
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    entries = [node for node in functions if node.name == name]
    if len(entries) != 1:
        raise invalid(f"代码须定义入口函数 {name}", "VALIDATION_FAILED")
    entry = entries[0]
    _check_fn_node(entry, is_entry=True)
    helpers: dict[str, ast.FunctionDef] = {}
    for fn in functions:
        if fn is entry:
            continue
        if fn.name in helpers or fn.name in SAFE_BUILTINS or fn.name in SAFE_MODULES or fn.name == "ont" or fn.name.startswith("_"):
            raise invalid(f"辅助函数名无效或与内置符号冲突：{fn.name}", "VALIDATION_FAILED")
        _check_fn_node(fn, is_entry=False)
        helpers[fn.name] = fn
    return tree, entry, helpers


def definition(source: str, name: str) -> ast.FunctionDef:
    _, entry, _ = _parse_module(source, name)
    return entry


def signature(source: str, name: str) -> tuple[list[dict], dict]:
    fn = definition(source, name)
    inputs = [
        {"name": arg.arg, "type": ast.unparse(arg.annotation) if arg.annotation else "Any", "desc": ""}
        for arg in fn.args.args
    ]
    output = {"name": "result", "type": ast.unparse(fn.returns) if fn.returns else "Any", "desc": ""}
    if any(len(p["type"]) > 128 for p in [*inputs, output]):
        raise invalid("类型说明最多 128 字符", "VALIDATION_FAILED")
    return inputs, output


ALLOWED_AST_NODES = (
    ast.Module,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.Import,
    ast.ImportFrom,
    ast.alias,
    ast.Return,
    ast.Assign,
    ast.AnnAssign,
    ast.AugAssign,
    ast.If,
    ast.For,
    ast.While,
    ast.Break,
    ast.Continue,
    ast.Pass,
    ast.Expr,
    ast.Constant,
    ast.Name,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Subscript,
    ast.Slice,
    ast.Attribute,
    ast.Call,
    ast.keyword,
    ast.UnaryOp,
    ast.BinOp,
    ast.IfExp,
    ast.BoolOp,
    ast.Compare,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.ListComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.Load,
    ast.Store,
    ast.Not,
    ast.UAdd,
    ast.USub,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.And,
    ast.Or,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
)


def validate_source(source: str, name: str) -> ast.FunctionDef:
    tree, entry, helpers = _parse_module(source, name)
    all_fns = [entry, *helpers.values()]
    for fn in all_fns:
        if any(isinstance(node, ast.Constant) and node.value is Ellipsis for node in ast.walk(fn)):
            raise invalid("函数代码尚未实现（...），不能返回登记示例代替执行", "FUNCTION_NOT_IMPLEMENTED")
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            continue  # module docstring
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name not in ALLOWED_IMPORTS:
                    raise invalid(f"不支持导入模块：{alias.name}")
            continue
        if isinstance(stmt, ast.ImportFrom):
            if stmt.level != 0 or stmt.module not in ALLOWED_IMPORTS:
                raise invalid(f"不支持导入模块：{stmt.module or '.'}")
            for alias in stmt.names:
                if alias.name == "*" or alias.name.startswith("_"):
                    raise invalid("不支持通配导入或私有属性导入")
                SAFE_MODULES[stmt.module].resolve(alias.name)
            continue
        raise invalid("模块顶层仅支持受控标准库导入与函数定义")

    for fn in all_fns:
        for section in [*fn.body, *fn.args.defaults]:
            for child in ast.walk(section):
                if not isinstance(child, ALLOWED_AST_NODES):
                    raise invalid(f"不支持语法：{type(child).__name__}")
                if isinstance(child, ast.Attribute) and child.attr.startswith("_"):
                    raise invalid("禁止访问双下划线或私有属性")
                if isinstance(child, ast.Name) and child.id.startswith("__"):
                    raise invalid("禁止访问内部特殊标识符")
                if isinstance(child, ast.Call):
                    if any(arg_node.__class__.__name__ == "Starred" for arg_node in child.args):
                        raise invalid("不支持可变星号展开调用")
                    if any(kw.arg is None for kw in child.keywords):
                        raise invalid("不支持双星号字典展开调用")
                if isinstance(child, ast.comprehension) and child.is_async:
                    raise invalid("不支持异步推导式")
    return entry


class _LoopBreak(Exception):
    pass


class _LoopContinue(Exception):
    pass


class Interpreter:
    def __init__(
        self,
        base_env: dict[str, Any],
        helpers: dict[str, ast.FunctionDef],
        deadline: float,
    ) -> None:
        self.base_env = base_env
        self.helpers = helpers
        self.steps = 0
        self.deadline = deadline
        self.call_depth = 0

    def tick(self) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS or time.perf_counter() > self.deadline:
            raise invalid("函数超过计算预算", "FUNCTION_LIMIT")

    def _assign_target(self, target: ast.AST, val: Any, env: dict[str, Any]) -> Any:
        if isinstance(target, ast.Name):
            if target.id in ("ont",) or target.id.startswith("_"):
                raise invalid(f"不能覆盖受保护变量：{target.id}")
            env[target.id] = bounded(val, allow_tuple=True)
            return
        if isinstance(target, ast.Tuple | ast.List):
            if not isinstance(val, list | tuple) or len(val) != len(target.elts):
                raise invalid("解包赋值数量不匹配", "FUNCTION_INPUT_INVALID")
            for sub_target, item in zip(target.elts, val, strict=True):
                yield from self._assign_target(sub_target, item, env)
            return
        if isinstance(target, ast.Subscript):
            container = yield from self.value(target.value, env)
            index = yield from self.value(target.slice, env)
            if isinstance(container, dict):
                if not isinstance(index, str):
                    raise invalid("字典键必须是文本")
                if index not in container and len(container) >= MAX_ITEMS:
                    raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                container[index] = bounded(val, allow_tuple=True)
                return
            if isinstance(container, list) and type(index) is int:
                container[index] = bounded(val, allow_tuple=True)
                return
            raise invalid("下标赋值仅支持字典文本键或列表整数下标")
        raise invalid("不支持该赋值目标")

    def _eval_comprehensions(
        self,
        generators: list[ast.comprehension],
        idx: int,
        env: dict[str, Any],
        on_leaf: Any,
    ) -> Any:
        if idx >= len(generators):
            yield from on_leaf(env)
            return
        gen = generators[idx]
        seq = yield from self.value(gen.iter, env)
        if not isinstance(seq, list | tuple | dict | str):
            raise invalid("推导式仅支持遍历列表、字典或字符串")
        items = list(seq.keys()) if isinstance(seq, dict) else list(seq)
        if len(items) > MAX_ITEMS:
            raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
        for item in items:
            self.tick()
            yield from self._assign_target(gen.target, item, env)
            passed = True
            for cond in gen.ifs:
                if not (yield from self.value(cond, env)):
                    passed = False
                    break
            if passed:
                yield from self._eval_comprehensions(generators, idx + 1, env, on_leaf)

    def _resolve_attribute(self, owner: Any, attr: str) -> Any:
        if attr.startswith("_"):
            raise invalid("禁止访问私有属性")
        if isinstance(owner, _SafeNamespace):
            return owner.resolve(attr)
        if isinstance(owner, OntologySdk):
            if attr == "edit":
                return owner.edit
            if attr in SDK_METHODS:
                return getattr(owner, attr)
            raise invalid(f"ont 不支持方法或属性：{attr}")
        if isinstance(owner, OntologyEditBuilder):
            if attr in EDIT_METHODS:
                return getattr(owner, attr)
            raise invalid(f"ont.edit 不支持方法：{attr}")
        if isinstance(owner, str) and attr in STR_METHODS:
            return getattr(owner, attr)
        if isinstance(owner, list):
            if attr == "sort":
                return lambda *, reverse=False: owner.sort(reverse=bool(reverse))
            if attr in LIST_METHODS:
                return getattr(owner, attr)
        if isinstance(owner, dict) and attr in DICT_METHODS:
            if attr == "keys":
                return lambda: list(owner.keys())
            if attr == "values":
                return lambda: list(owner.values())
            if attr == "items":
                return lambda: list(owner.items())
            return getattr(owner, attr)
        raise invalid(f"类型 {type(owner).__name__} 不支持访问属性或方法 {attr}")

    def _call_helper(self, fn: ast.FunctionDef, pos_args: list[Any], kw_args: dict[str, Any]) -> Any:
        if self.call_depth >= MAX_CALL_DEPTH:
            raise invalid("辅助函数调用嵌套过深", "FUNCTION_LIMIT")
        self.call_depth += 1
        try:
            local_env = dict(self.base_env)
            arg_names = [a.arg for a in fn.args.args]
            if len(pos_args) > len(arg_names):
                raise invalid(f"函数 {fn.name} 传入参数过多", "FUNCTION_INPUT_INVALID")
            for name, val in zip(arg_names, pos_args, strict=False):
                local_env[name] = val
            for k, val in kw_args.items():
                if k not in arg_names:
                    raise invalid(f"函数 {fn.name} 不包含参数 {k}", "FUNCTION_INPUT_INVALID")
                if k in local_env and arg_names.index(k) < len(pos_args):
                    raise invalid(f"函数 {fn.name} 参数 {k} 重复传入", "FUNCTION_INPUT_INVALID")
                local_env[k] = val
            default_args = fn.args.args[-len(fn.args.defaults) :] if fn.args.defaults else []
            for arg, default_node in zip(default_args, fn.args.defaults, strict=True):
                if arg.arg not in local_env:
                    local_env[arg.arg] = yield from self.value(default_node, self.base_env)
            if missing := set(arg_names) - set(local_env) - set(self.base_env):
                raise invalid(f"函数 {fn.name} 缺少参数：" + "、".join(sorted(missing)), "FUNCTION_INPUT_INVALID")
            returned, out = yield from self.body(fn.body, local_env)
            return out if returned else None
        finally:
            self.call_depth -= 1

    def _apply_binop(self, op: ast.operator, a: Any, b: Any) -> Any:
        if isinstance(op, ast.Add):
            if isinstance(a, str) and isinstance(b, str):
                if len(a) + len(b) > MAX_BYTES * 2:
                    raise invalid("文本超过计算范围", "FUNCTION_LIMIT")
                return bounded(a + b, allow_tuple=True)
            if isinstance(a, list) and isinstance(b, list):
                if len(a) + len(b) > MAX_ITEMS:
                    raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                return bounded(a + b, allow_tuple=True)
            if isinstance(a, tuple) and isinstance(b, tuple):
                if len(a) + len(b) > MAX_ITEMS:
                    raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                return bounded(a + b, allow_tuple=True)
        if isinstance(op, ast.Mult) and isinstance(a, list | str) and type(b) is int:
            if b > MAX_ITEMS or len(a) * max(0, b) > (MAX_BYTES if isinstance(a, str) else MAX_ITEMS):
                raise invalid("重复构造超过容量预算", "FUNCTION_LIMIT")
            return bounded(a * b, allow_tuple=True)
        if isinstance(op, ast.Pow):
            if type(a) not in (int, float) or type(b) not in (int, float):
                raise invalid("幂运算仅支持数值")
            if isinstance(a, int) and isinstance(b, int) and b > 0 and max(1, a.bit_length()) * b > 256:
                raise invalid("幂运算超过整数范围", "FUNCTION_LIMIT")
            return bounded(a ** b, allow_tuple=True)
        ops = {
            ast.Add: operator.add,
            ast.Sub: operator.sub,
            ast.Mult: operator.mul,
            ast.Div: operator.truediv,
            ast.FloorDiv: operator.floordiv,
            ast.Mod: operator.mod,
        }
        if type(a) not in (int, float) or type(b) not in (int, float) or type(op) not in ops:
            raise invalid("只支持有限数值的 + - * / // % ** 或文本/列表拼接")
        return bounded(ops[type(op)](a, b), allow_tuple=True)

    def value(self, node: ast.AST, env: dict[str, Any]) -> Any:
        self.tick()
        match node:
            case ast.Constant(value=val):
                return bounded(val, allow_tuple=True)
            case ast.Name(id=ident):
                if ident in env:
                    return env[ident]
                if ident in self.base_env:
                    return self.base_env[ident]
                raise invalid(f"缺少参数或未定义变量：{ident}", "FUNCTION_INPUT_INVALID")
            case ast.List(elts=items):
                out_list = []
                for item in items:
                    out_list.append((yield from self.value(item, env)))
                return bounded(out_list, allow_tuple=True)
            case ast.Tuple(elts=items):
                out_tuple = []
                for item in items:
                    out_tuple.append((yield from self.value(item, env)))
                return bounded(tuple(out_tuple), allow_tuple=True)
            case ast.Dict(keys=keys, values=values):
                out_dict: dict[str, Any] = {}
                for k_node, v_node in zip(keys, values, strict=True):
                    if k_node is None:
                        raise invalid("不支持字典解包语法")
                    k_val = yield from self.value(k_node, env)
                    if not isinstance(k_val, str):
                        raise invalid("结果字典的键必须是文本")
                    out_dict[k_val] = yield from self.value(v_node, env)
                return bounded(out_dict, allow_tuple=True)
            case ast.Slice(lower=lo, upper=hi, step=st):
                lo_v = (yield from self.value(lo, env)) if lo is not None else None
                hi_v = (yield from self.value(hi, env)) if hi is not None else None
                st_v = (yield from self.value(st, env)) if st is not None else None
                if any(v is not None and type(v) is not int for v in (lo_v, hi_v, st_v)) or st_v == 0:
                    raise invalid("切片下标须为非零整数", "FUNCTION_INPUT_INVALID")
                return slice(lo_v, hi_v, st_v)
            case ast.Subscript(value=container_node, slice=index_node):
                obj = yield from self.value(container_node, env)
                key = yield from self.value(index_node, env)
                if isinstance(key, slice):
                    if not isinstance(obj, list | tuple | str):
                        raise invalid("仅列表、元组或文本支持切片")
                    return bounded(obj[key], allow_tuple=True)
                if isinstance(obj, dict):
                    if not isinstance(key, str):
                        raise invalid("JSON 对象键须为文本")
                    return bounded(obj[key], allow_tuple=True)
                if isinstance(obj, list | tuple | str) and type(key) is int:
                    return bounded(obj[key], allow_tuple=True)
                raise invalid("仅支持 JSON 对象文本键或序列整数下标")
            case ast.Attribute(value=owner_node, attr=attr):
                owner = yield from self.value(owner_node, env)
                return self._resolve_attribute(owner, attr)
            case ast.JoinedStr(values=parts):
                pieces: list[str] = []
                for part in parts:
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        pieces.append(part.value)
                    elif isinstance(part, ast.FormattedValue):
                        val = yield from self.value(part.value, env)
                        if part.conversion == ord("r"):
                            val = repr(val)
                        elif part.conversion == ord("s"):
                            val = str(val)
                        fmt = (yield from self.value(part.format_spec, env)) if part.format_spec else ""
                        pieces.append(format(val, fmt) if fmt else str(val))
                    else:
                        pieces.append(str((yield from self.value(part, env))))
                joined = "".join(pieces)
                if len(joined.encode("utf-8")) > MAX_BYTES * 2:
                    raise invalid("格式化文本超过上限", "FUNCTION_LIMIT")
                return joined
            case ast.ListComp(elt=elt, generators=generators):
                acc: list[Any] = []
                comp_env = dict(env)

                def add_item(scope_env: dict[str, Any]):
                    if len(acc) >= MAX_ITEMS:
                        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                    acc.append((yield from self.value(elt, scope_env)))

                yield from self._eval_comprehensions(generators, 0, comp_env, add_item)
                return bounded(acc, allow_tuple=True)
            case ast.GeneratorExp(elt=elt, generators=generators):
                acc_gen: list[Any] = []
                comp_env = dict(env)

                def add_gen_item(scope_env: dict[str, Any]):
                    if len(acc_gen) >= MAX_ITEMS:
                        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                    acc_gen.append((yield from self.value(elt, scope_env)))

                yield from self._eval_comprehensions(generators, 0, comp_env, add_gen_item)
                return bounded(acc_gen, allow_tuple=True)
            case ast.DictComp(key=k_elt, value=v_elt, generators=generators):
                acc_dict: dict[str, Any] = {}
                comp_env = dict(env)

                def add_pair(scope_env: dict[str, Any]):
                    if len(acc_dict) >= MAX_ITEMS:
                        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                    k_val = yield from self.value(k_elt, scope_env)
                    if not isinstance(k_val, str):
                        raise invalid("字典推导式的键必须是文本")
                    acc_dict[k_val] = yield from self.value(v_elt, scope_env)

                yield from self._eval_comprehensions(generators, 0, comp_env, add_pair)
                return bounded(acc_dict, allow_tuple=True)
            case ast.Call(func=func_node, args=arg_nodes, keywords=kw_nodes):
                pos_args = []
                for a_node in arg_nodes:
                    pos_args.append((yield from self.value(a_node, env)))
                kw_args: dict[str, Any] = {}
                for kw in kw_nodes:
                    if kw.arg is None:
                        raise invalid("不支持双星号字典展开调用")
                    kw_args[kw.arg] = yield from self.value(kw.value, env)
                if isinstance(func_node, ast.Name) and func_node.id in self.helpers:
                    return (yield from self._call_helper(self.helpers[func_node.id], pos_args, kw_args))
                target_fn = yield from self.value(func_node, env)
                if not callable(target_fn):
                    raise invalid("目标不可调用")
                result = target_fn(*pos_args, **kw_args)
                if inspect.isawaitable(result):
                    result = yield result
                return bounded(result, allow_tuple=True)
            case ast.UnaryOp(op=op, operand=operand):
                val = yield from self.value(operand, env)
                if isinstance(op, ast.Not):
                    return not val
                if type(val) not in (int, float) or not isinstance(op, ast.UAdd | ast.USub):
                    raise invalid("不支持此一元运算")
                return bounded(val if isinstance(op, ast.UAdd) else -val, allow_tuple=True)
            case ast.BinOp(left=left, op=op, right=right):
                a = yield from self.value(left, env)
                b = yield from self.value(right, env)
                return self._apply_binop(op, a, b)
            case ast.IfExp(test=test, body=body, orelse=other):
                cond = yield from self.value(test, env)
                return (yield from self.value(body if cond else other, env))
            case ast.BoolOp(op=op, values=values):
                result = yield from self.value(values[0], env)
                for item in values[1:]:
                    if (isinstance(op, ast.And) and not result) or (isinstance(op, ast.Or) and result):
                        break
                    result = yield from self.value(item, env)
                return result
            case ast.Compare(left=left, ops=ops, comparators=items):
                a = yield from self.value(left, env)
                compare = {
                    ast.Eq: operator.eq,
                    ast.NotEq: operator.ne,
                    ast.Lt: operator.lt,
                    ast.LtE: operator.le,
                    ast.Gt: operator.gt,
                    ast.GtE: operator.ge,
                    ast.In: lambda x, y: x in y,
                    ast.NotIn: lambda x, y: x not in y,
                    ast.Is: operator.is_,
                    ast.IsNot: operator.is_not,
                }
                for op, item in zip(ops, items, strict=True):
                    b = yield from self.value(item, env)
                    if type(op) not in compare:
                        raise invalid("不支持此比较运算")
                    if isinstance(op, ast.In | ast.NotIn) and not isinstance(b, list | tuple | dict | str):
                        raise invalid("in / not in 右侧须为列表、字典或文本")
                    if not compare[type(op)](a, b):
                        return False
                    a = b
                return True
            case _:
                raise invalid(f"不支持语法：{type(node).__name__}")

    def body(self, rows: list[ast.stmt], env: dict[str, Any]) -> Any:
        for row in rows:
            self.tick()
            match row:
                case ast.Return(value=val_node):
                    return True, None if val_node is None else (yield from self.value(val_node, env))
                case ast.Assign(targets=targets, value=val_node):
                    val = yield from self.value(val_node, env)
                    for target in targets:
                        yield from self._assign_target(target, val, env)
                case ast.AnnAssign(target=target, value=val_node):
                    if val_node is not None:
                        val = yield from self.value(val_node, env)
                        yield from self._assign_target(target, val, env)
                case ast.AugAssign(target=target, op=op, value=val_node):
                    rhs = yield from self.value(val_node, env)
                    if isinstance(target, ast.Name):
                        lhs = yield from self.value(ast.Name(id=target.id, ctx=ast.Load()), env)
                        updated = self._apply_binop(op, lhs, rhs)
                        yield from self._assign_target(target, updated, env)
                    elif isinstance(target, ast.Subscript):
                        container = yield from self.value(target.value, env)
                        idx = yield from self.value(target.slice, env)
                        lhs = container[idx]
                        updated = self._apply_binop(op, lhs, rhs)
                        container[idx] = bounded(updated, allow_tuple=True)
                    else:
                        raise invalid("增量赋值仅支持变量或下标")
                case ast.If(test=test, body=if_body, orelse=other):
                    cond = yield from self.value(test, env)
                    returned, val = yield from self.body(if_body if cond else other, env)
                    if returned:
                        return True, val
                case ast.For(target=target, iter=iter_node, body=loop_body, orelse=orelse):
                    seq = yield from self.value(iter_node, env)
                    if not isinstance(seq, list | tuple | dict | str):
                        raise invalid("for 循环仅支持遍历列表、字典或字符串")
                    items = list(seq.keys()) if isinstance(seq, dict) else list(seq)
                    if len(items) > MAX_ITEMS:
                        raise invalid(f"容器最多 {MAX_ITEMS} 项", "FUNCTION_LIMIT")
                    broke = False
                    for item in items:
                        self.tick()
                        yield from self._assign_target(target, item, env)
                        try:
                            returned, val = yield from self.body(loop_body, env)
                            if returned:
                                return True, val
                        except _LoopContinue:
                            continue
                        except _LoopBreak:
                            broke = True
                            break
                    if not broke and orelse:
                        returned, val = yield from self.body(orelse, env)
                        if returned:
                            return True, val
                case ast.While(test=test, body=loop_body, orelse=orelse):
                    broke = False
                    while True:
                        self.tick()
                        if not (yield from self.value(test, env)):
                            break
                        try:
                            returned, val = yield from self.body(loop_body, env)
                            if returned:
                                return True, val
                        except _LoopContinue:
                            continue
                        except _LoopBreak:
                            broke = True
                            break
                    if not broke and orelse:
                        returned, val = yield from self.body(orelse, env)
                        if returned:
                            return True, val
                case ast.Break():
                    raise _LoopBreak()
                case ast.Continue():
                    raise _LoopContinue()
                case ast.Pass():
                    pass
                case ast.Expr(value=ast.Constant(value=str())):
                    pass  # docstring
                case ast.Expr(value=expr_node):
                    _ = yield from self.value(expr_node, env)
                case _:
                    raise invalid(f"不支持语句：{type(row).__name__}")
        return False, None


def _build_base_env(tree: ast.Module, ont: OntologySdk | None) -> dict[str, Any]:
    env: dict[str, Any] = {
        **SAFE_BUILTINS,
        "math": SAFE_MODULES["math"],
        "statistics": SAFE_MODULES["statistics"],
        "re": SAFE_MODULES["re"],
        "json": SAFE_MODULES["json"],
        "datetime": SAFE_MODULES["datetime"],
        "ont": ont if ont is not None else OntologySdk(None, None),
        "int": SAFE_BUILTINS["int"],
        "float": SAFE_BUILTINS["float"],
        "str": SAFE_BUILTINS["str"],
        "bool": SAFE_BUILTINS["bool"],
        "list": list,
        "dict": dict,
    }
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                env[alias.asname or alias.name] = SAFE_MODULES[alias.name]
        elif isinstance(stmt, ast.ImportFrom) and stmt.module in SAFE_MODULES:
            mod = SAFE_MODULES[stmt.module]
            for alias in stmt.names:
                env[alias.asname or alias.name] = mod.resolve(alias.name)
    return env


def _prepare_execution(
    source: str,
    name: str,
    inputs: dict[str, Any],
    timeout_s: int,
    *,
    strict_types: bool,
    ont: OntologySdk | None,
    allow_io_timeout: bool,
):
    json_value(inputs)
    validate_source(source, name)
    tree, fn, helpers = _parse_module(source, name)
    arg_names = [arg.arg for arg in fn.args.args]
    if set(inputs) - set(arg_names):
        raise invalid("输入包含未声明参数", "FUNCTION_INPUT_INVALID")
    budget_s = max(1, min(timeout_s, 30)) if allow_io_timeout else min(timeout_s, 2)
    base_env = _build_base_env(tree, ont)
    interpreter = Interpreter(base_env, helpers, time.perf_counter() + budget_s)
    local_env = dict(inputs)

    def execute_gen():
        try:
            default_args = fn.args.args[-len(fn.args.defaults) :] if fn.args.defaults else []
            for arg, default_node in zip(default_args, fn.args.defaults, strict=True):
                if arg.arg not in local_env:
                    local_env[arg.arg] = yield from interpreter.value(default_node, base_env)
            if missing := set(arg_names) - set(local_env):
                raise invalid("缺少参数：" + "、".join(sorted(missing)), "FUNCTION_INPUT_INVALID")
            if strict_types:
                from app.contracts.functions import typed

                for arg in fn.args.args:
                    typed(normalize_json(local_env[arg.arg]), ast.unparse(arg.annotation) if arg.annotation else "Any")
            returned, output = yield from interpreter.body(fn.body, local_env)
            if not returned:
                raise invalid("函数必须显式 return；空实现不能作为成功运行", "FUNCTION_NOT_IMPLEMENTED")
            return json_value(normalize_json(output))
        except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, OverflowError, RecursionError, _LoopBreak, _LoopContinue) as exc:
            if isinstance(exc, AppError):
                raise
            raise invalid(f"计算失败：{type(exc).__name__}", "FUNCTION_INPUT_INVALID") from None

    return execute_gen()


def run(
    source: str,
    name: str,
    inputs: dict[str, Any],
    timeout_s: int,
    *,
    strict_types: bool = False,
    ont: OntologySdk | None = None,
) -> Any:
    gen = _prepare_execution(
        source, name, inputs, timeout_s, strict_types=strict_types, ont=ont, allow_io_timeout=False
    )
    try:
        awaitable = next(gen)
    except StopIteration as stop:
        return stop.value
    if inspect.iscoroutine(awaitable):
        awaitable.close()
    gen.close()
    raise invalid(
        "当前同步预演仅执行纯计算函数，无法读取本体实例数据；请在运行态调用或提供结果证据",
        "FUNCTION_ONTOLOGY_CONTEXT_UNAVAILABLE",
    )


async def run_async(
    source: str,
    name: str,
    inputs: dict[str, Any],
    timeout_s: int,
    *,
    strict_types: bool = False,
    ont: OntologySdk | None = None,
) -> Any:
    gen = _prepare_execution(
        source, name, inputs, timeout_s, strict_types=strict_types, ont=ont, allow_io_timeout=ont is not None
    )
    sent: Any = None
    throwing: BaseException | None = None
    try:
        while True:
            try:
                awaitable = gen.throw(throwing) if throwing is not None else gen.send(sent)
                throwing = None
            except StopIteration as stop:
                return stop.value
            try:
                sent = await awaitable
            except BaseException as exc:
                sent = None
                throwing = exc
    finally:
        gen.close()
