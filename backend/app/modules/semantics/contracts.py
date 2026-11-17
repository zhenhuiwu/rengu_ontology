"""Compile approved predicate references into the existing condition evaluators."""

import ast
import json
import keyword

from sqlalchemy import select

from app.core.errors import AppError
from app.modules.semantics.models import BusinessCondition, BusinessConditionVersion
from app.modules.semantics.schemas import Condition


def invalid(message):
    return AppError(message, code="CONDITION_INVALID", status_code=422)


def reference(text):
    if not isinstance(text, str) or not text.strip().startswith("{"):
        return None
    try:
        if len(text) > 4096:
            raise ValueError()
        try:
            data = json.loads(text)
        except ValueError:
            data = ast.literal_eval(text)
        if not isinstance(data, dict) or data.get("v") != 2 or "condition" not in data:
            return None
        ref = data["condition"]
        if (
            type(data["v"]) is not int
            or set(data) != {"v", "condition"}
            or not isinstance(ref, dict)
            or set(ref) != {"id", "version"}
        ):
            raise ValueError()
        code, version = ref["id"], ref["version"]
        if (
            not isinstance(code, str)
            or not 1 <= len(code) <= 64
            or type(version) is not int
            or not 1 <= version <= 2147483647
        ):
            raise ValueError()
        return code, version
    except (SyntaxError, ValueError, TypeError, RecursionError):
        raise invalid("业务条件引用需要固定编号和整数版本") from None


async def resolve(session, code, revision, object_type, *, trail=(), budget=None, user=None):
    """Metadata-only adapter; caller remains responsible for obtaining authorized facts."""
    key = (code, revision)
    budget = budget if budget is not None else [0]
    budget[0] += 1
    if key in trail or len(trail) >= 8 or budget[0] > 24:
        raise invalid("业务条件存在循环或依赖超过预算")
    row = await session.scalar(select(BusinessCondition).where(BusinessCondition.code == code))
    if row is None or not row.enabled or row.retired or row.object_code != object_type:
        raise invalid("业务条件不可用或与当前对象类型不匹配")
    version = await session.scalar(
        select(BusinessConditionVersion).where(
            BusinessConditionVersion.condition_id == row.id, BusinessConditionVersion.version == revision
        )
    )
    if version is None:
        raise invalid("引用的业务条件版本不存在")

    async def expand(node):
        if node.kind == "condition":
            return await resolve(
                session,
                node.condition,
                node.version,
                object_type,
                trail=(*trail, key),
                budget=budget,
                user=user,
            )
        result = node.model_dump(mode="json", by_alias=True)
        result["children"] = [await expand(child) for child in node.children]
        return result

    value = await expand(Condition.model_validate(version.definition["expression"]))
    Condition.model_validate(value)
    if not trail:
        from app.modules.static.models import ObjectType, ObjectStatus
        from app.modules.semantics.engine import fields
        from app.modules.semantics.service import validate_properties

        obj = await session.scalar(
            select(ObjectType).where(
                ObjectType.code == object_type, ObjectType.status == ObjectStatus.published
            )
        )
        if obj is None:
            raise invalid("业务条件的对象定义不可用")
        properties = {
            p.api_name: {"type": p.data_type}
            for p in obj.properties
            if p.visibility != "hidden" and not p.transform
        }
        validate_properties(value, properties)
        if user is not None:
            from app.modules.governance.policy import enforce
            from app.modules.static.lineage import identity

            await enforce(
                session,
                user,
                [identity("property", object_type, name) for name in fields(value)],
                "read",
                unmasked=True,
            )
    return value


def expression(value, prefix):
    result = _expression(value, prefix)
    if len(result.encode("utf-8")) > 4096:
        raise invalid("条件超过当前动作或规则解释器的4096字节预算，请拆分后引用")
    return result


def _expression(value, prefix):
    node = Condition.model_validate(value)
    if node.kind in ("all", "any"):
        result = (
            "("
            + (" and " if node.kind == "all" else " or ").join(expression(c, prefix) for c in node.children)
            + ")"
        )
        return result
    if node.kind == "not":
        return "(not " + expression(node.children[0], prefix) + ")"
    if node.kind != "field" or not node.field.isidentifier() or keyword.iskeyword(node.field):
        raise invalid("此条件属性不能绑定到原表达式解释器")
    left = f"{prefix}.{node.field}"
    if node.op in ("isNull", "notNull"):
        return f"({left} {'==' if node.op == 'isNull' else '!='} None)"
    if node.op == "between":
        return f"({left} >= {node.value[0]!r} and {left} <= {node.value[1]!r})"
    op = {
        "eq": "==",
        "ne": "!=",
        "gt": ">",
        "gte": ">=",
        "lt": "<",
        "lte": "<=",
        "in": "in",
        "notIn": "not in",
    }[node.op]
    return f"({left} {op} {node.value!r})"


async def expand_rule(session, tree, obj, user=None):
    nodes = [(n, reference(ast.unparse(n))) for n in ast.walk(tree) if isinstance(n, ast.Dict)]
    nodes = [(node, ref) for node, ref in nodes if ref]
    if not nodes:
        return tree
    replacements = {}
    for node, (code, revision) in nodes:
        value = await resolve(session, code, revision, obj.code, user=user)
        replacements[id(node)] = ast.parse(expression(value, obj.api_name), mode="eval").body

    class Expand(ast.NodeTransformer):
        def visit_Dict(self, node):
            return replacements.get(id(node)) or self.generic_visit(node)

    tree = ast.fix_missing_locations(Expand().visit(tree))
    tree.condition_semantics = 2
    return tree
