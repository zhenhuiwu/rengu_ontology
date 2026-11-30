"""Production calls use one explicitly bound, immutable published version."""

import ast
import math

from sqlalchemy import select

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.functions.executor import authorize, invoke_snapshot
from app.modules.functions.models import FnVersion, Function


def annotation_schema(annotation: str) -> dict:
    """Compile only JSON-compatible annotation syntax; never resolve Python names."""

    def unsupported():
        return AppError("函数绑定类型不在受控JSON类型中", code="FUNCTION_TYPE_UNSUPPORTED", status_code=422)

    if not isinstance(annotation, str) or not 1 <= len(annotation) <= 128:
        raise unsupported()
    try:
        node = ast.parse(annotation, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        raise unsupported() from None
    if sum(1 for _ in ast.walk(node)) > 64:
        raise unsupported()

    def name(kind):
        if isinstance(kind, ast.Name):
            return kind.id
        if (
            isinstance(kind, ast.Attribute)
            and isinstance(kind.value, ast.Name)
            and kind.value.id == "typing"
            and kind.attr in {"Any", "List", "Dict", "Optional", "Union", "Literal"}
        ):
            return kind.attr
        return None

    def literal(kind):
        if isinstance(kind, ast.Constant) and type(kind.value) in (str, int, float, bool, type(None)):
            value = kind.value
        elif (
            isinstance(kind, ast.UnaryOp)
            and isinstance(kind.op, ast.USub | ast.UAdd)
            and isinstance(kind.operand, ast.Constant)
            and type(kind.operand.value) in (int, float)
        ):
            value = -kind.operand.value if isinstance(kind.op, ast.USub) else kind.operand.value
        else:
            raise unsupported()
        if isinstance(value, float) and not math.isfinite(value):
            raise unsupported()
        return value

    def compile_type(kind):
        scalar = {
            "str": "string",
            "int": "integer",
            "float": "number",
            "bool": "boolean",
            "list": "array",
            "List": "array",
            "dict": "object",
            "Dict": "object",
        }
        label = name(kind)
        if label in ("Any", "object"):
            return {}
        if label in scalar:
            return {"type": scalar[label]}
        if isinstance(kind, ast.Constant) and kind.value is None:
            return {"type": "null"}
        if isinstance(kind, ast.BinOp) and isinstance(kind.op, ast.BitOr):
            return {"anyOf": [compile_type(kind.left), compile_type(kind.right)]}
        if isinstance(kind, ast.Subscript):
            head = name(kind.value)
            args = kind.slice.elts if isinstance(kind.slice, ast.Tuple) else [kind.slice]
            if head in ("list", "List") and len(args) == 1:
                return {"type": "array", "items": compile_type(args[0])}
            if head in ("dict", "Dict") and len(args) == 2:
                key, value = compile_type(args[0]), compile_type(args[1])
                if key not in ({}, {"type": "string"}):
                    raise unsupported()
                return {"type": "object", "additionalProperties": value}
            if head == "Optional" and len(args) == 1:
                return {"anyOf": [compile_type(args[0]), {"type": "null"}]}
            if head == "Union" and len(args) >= 2:
                return {"anyOf": [compile_type(arg) for arg in args]}
            if head == "Literal" and 1 <= len(args) <= 64:
                return {"enum": [literal(arg) for arg in args]}
        raise unsupported()

    return compile_type(node)


def typed(value, annotation):
    schema = annotation_schema(annotation)
    from app.modules.functions.runtime import json_value

    json_value(value)

    def matches(item, shape):
        if "anyOf" in shape:
            return any(matches(item, child) for child in shape["anyOf"])
        if "enum" in shape:
            return any(type(item) is type(choice) and item == choice for choice in shape["enum"])
        types = {
            "string": (str,),
            "integer": (int,),
            "number": (int, float),
            "boolean": (bool,),
            "null": (type(None),),
            "object": (dict,),
            "array": (list,),
        }
        kind = shape.get("type")
        if kind is not None and type(item) not in types[kind]:
            return False
        if kind == "array":
            return all(matches(child, shape.get("items", {})) for child in item)
        if kind == "object":
            return all(matches(child, shape.get("additionalProperties", {})) for child in item.values())
        return True

    if not matches(value, schema):
        raise AppError("函数输入或结果不符合绑定版本的类型", code="FUNCTION_TYPE_INVALID", status_code=422)


async def version_snapshot(session, user, code: str, version: str):
    check_func(user, "functions", "view")
    await authorize(session, user, code)
    if not isinstance(code, str) or not isinstance(version, str) or not version or version == "current":
        raise AppError("函数调用必须绑定明确的已发布版本", code="FUNCTION_VERSION_REQUIRED", status_code=422)
    record = (
        await session.execute(
            select(Function, FnVersion)
            .join(FnVersion, FnVersion.function_id == Function.id)
            .where(Function.code == code, FnVersion.ver == version)
            .with_for_update(read=True)
        )
    ).one_or_none()
    if record is None or record[0].status != "published":
        raise AppError("绑定函数或已发布版本不可用", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409)
    snapshot = record[1].snapshot
    if not isinstance(snapshot, dict) or not {"name", "code", "timeoutS"} <= snapshot.keys():
        raise AppError("函数版本缺少可执行快照", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409)
    if (
        not isinstance(snapshot["name"], str)
        or not isinstance(snapshot["code"], str)
        or type(snapshot["timeoutS"]) is not int
        or not 1 <= snapshot["timeoutS"] <= 120
    ):
        raise AppError("函数版本执行配置无效", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409)
    return snapshot


async def invoke_version(session, user, code: str, version: str, inputs: dict, *, strict_local=True):
    session.info.pop("last_function_invocation", None)
    snapshot = await version_snapshot(session, user, code, version)
    if snapshot.get("runtimeMode") == "remote_job":
        raise AppError("异步函数需要通过持久任务提交", code="FUNCTION_ASYNC_REQUIRED", status_code=422)
    return await invoke_snapshot(snapshot, inputs, ontology_id=require_ontology_id(session), code=code,
                                 version=version, strict_local=strict_local, session=session, user=user)
