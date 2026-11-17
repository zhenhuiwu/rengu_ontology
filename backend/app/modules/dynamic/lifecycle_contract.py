"""Finite lifecycle contracts stored in the existing guard/effect text columns."""

import json
import math
import operator
from decimal import Decimal

from app.common.condition_values import equal
from app.core.errors import AppError


def invalid(message, code="LIFECYCLE_CONTRACT_INVALID"):
    return AppError(message, code=code, status_code=409)


def scalar(value):
    return value is None or type(value) in (str, bool, int) or (type(value) is float and math.isfinite(value))


def same_value(a, b):
    try:
        return equal(a, b)
    except ValueError:
        raise invalid("迁移条件需要可核验的有限数值", "LIFECYCLE_GUARD_UNAVAILABLE") from None


def contract(text, kind, *, legacy=False):
    if text in (None, "", "—"):
        return [] if kind == "guard" else {}
    if not isinstance(text, str) or len(text) > 16384:
        raise invalid("生命周期执行合同须为不超过16384字的文本")
    try:
        data = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        if legacy and isinstance(text, str) and not text.lstrip().startswith(("{", "[")):
            return None
        raise invalid(
            "迁移仍有说明文字或无效JSON，请先改为v1可执行条件/结果合同",
            "LIFECYCLE_CONTRACT_MIGRATION_REQUIRED",
        ) from None
    key = "all" if kind == "guard" else "set"
    if kind == "guard" and isinstance(data, dict) and data.get("v") == 2:
        ref = data.get("condition")
        if (set(data) != {"v", "condition"} or not isinstance(ref, dict) or set(ref) != {"id", "version"}
                or not isinstance(ref["id"], str) or not 1 <= len(ref["id"]) <= 64
                or type(ref["version"]) is not int or not 1 <= ref["version"] <= 2147483647):
            raise invalid("v2迁移条件需要固定业务条件编号和版本")
        return {"condition": ref}
    if (
        not isinstance(data, dict)
        or not {"v", key} <= data.keys()
        or set(data) - {"v", key, "note"}
        or type(data["v"]) is not int
        or data["v"] != 1
    ):
        raise invalid("生命周期合同须为v1的all条件或set结果对象")
    if "note" in data and (not isinstance(data["note"], str) or len(data["note"]) > 2000):
        raise invalid("迁移原说明须为不超过2000字文本")
    value = data[key]
    if kind == "guard":
        if not isinstance(value, list) or len(value) > 20:
            raise invalid("迁移条件须为最多20项的all列表")
        for item in value:
            if (
                not isinstance(item, dict)
                or not {"field", "op"} <= item.keys()
                or set(item) - {"field", "op", "value"}
            ):
                raise invalid("迁移条件仅接受field/op/value")
            op = item["op"]
            if not isinstance(item["field"], str) or not item["field"] or len(item["field"]) > 64:
                raise invalid("迁移条件必须引用公开属性API")
            if op in ("isNull", "notNull"):
                if "value" in item:
                    raise invalid("空值条件不能携带value")
            elif op in ("in", "notIn"):
                if (
                    not isinstance(item.get("value"), list)
                    or not 1 <= len(item["value"]) <= 32
                    or not all(scalar(v) for v in item["value"])
                ):
                    raise invalid("集合条件须为1至32项JSON标量")
            elif (
                op not in ("eq", "ne", "gt", "gte", "lt", "lte")
                or "value" not in item
                or not scalar(item["value"])
            ):
                raise invalid("不支持的迁移条件运算或值")
    else:
        if not isinstance(value, dict) or len(value) > 20:
            raise invalid("迁移结果须为最多20项的set属性映射")
        for field, source in value.items():
            if not isinstance(field, str) or not field or len(field) > 64 or not isinstance(source, dict):
                raise invalid("迁移结果必须引用公开属性API")
            if set(source) == {"value"} and scalar(source["value"]):
                continue
            if (
                set(source) == {"param"}
                and isinstance(source["param"], str)
                and 0 < len(source["param"]) <= 64
            ):
                continue
            raise invalid("迁移结果仅接受JSON标量value或实际动作param")
    return value


def guard_fields(items, definitions=None):
    if not isinstance(items, dict):
        return {item["field"] for item in items or []}
    from app.modules.semantics.engine import fields
    ref = items["condition"]
    node = (definitions or {}).get(f"{ref['id']}:{ref['version']}")
    if node is None:
        raise invalid("业务条件未解析，不能跳过校验", "LIFECYCLE_GUARD_UNAVAILABLE")
    return fields(node)


def guard_passed(items, values, definitions=None):
    if isinstance(items, dict):
        from app.modules.semantics.engine import evaluate
        ref = items["condition"]
        node = (definitions or {}).get(f"{ref['id']}:{ref['version']}")
        if node is None:
            raise invalid("业务条件未解析，不能跳过校验", "LIFECYCLE_GUARD_UNAVAILABLE")
        result = evaluate(node, {name: {"status": "observed", "value": value} for name, value in values.items()})
        if result["truth"] not in ("true", "false"):
            raise invalid("业务条件缺少可核验的属性事实", "LIFECYCLE_GUARD_UNAVAILABLE")
        return result["truth"] == "true"
    for item in items:
        field, op = item["field"], item["op"]
        if field not in values:
            raise invalid("迁移条件属性没有可验证的真实值", "LIFECYCLE_GUARD_UNAVAILABLE")
        a, b = values[field], item.get("value")
        if op in ("isNull", "notNull"):
            passed = (a is None) == (op == "isNull")
        elif op in ("in", "notIn"):
            passed = any(same_value(a, v) for v in b) == (op == "in")
        elif op in ("eq", "ne"):
            passed = same_value(a, b) == (op == "eq")
        else:
            if (
                type(a) not in (int, float, Decimal)
                or type(b) not in (int, float, Decimal)
                or (type(a) is float and not math.isfinite(a))
                or (type(b) is float and not math.isfinite(b))
            ):
                raise invalid("迁移大小比较只接受真实数值", "LIFECYCLE_GUARD_UNAVAILABLE")
            a, b = Decimal(str(a)), Decimal(str(b))
            if not a.is_finite() or not b.is_finite():
                raise invalid("迁移大小比较只接受有限数值", "LIFECYCLE_GUARD_UNAVAILABLE")
            passed = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}[op](a, b)
        if not passed:
            return False
    return True


def evaluate_lifecycle(plan, before, after, *, params=None, action_code=None, trigger="动作", observed=False):
    """Return the unique transition and same-object effects; never mutate input facts."""
    field = plan["field"]
    if field not in after:
        return None, {}
    new = after[field]
    old = before.get(field) if before is not None else None
    if before is not None and old == new:
        return None, {}
    if (
        not isinstance(new, str)
        or not 0 < len(new) <= 64
        or (before is not None and (not isinstance(old, str) or not 0 < len(old) <= 64))
    ):
        raise invalid("生命周期状态须为1至64字的真实文本值", "LIFECYCLE_STATE_UNAVAILABLE")
    if before is None:
        if new not in {s["key"] for s in plan["states"] if s["kind"] == "初始"}:
            raise invalid("新建对象必须使用生命周期初始状态", "LIFECYCLE_INITIAL_STATE_REQUIRED")
        return None, {}
    matches = [
        t
        for t in plan["transitions"]
        if t["from"] == old
        and t["to"] == new
        and (
            observed or (t["trigger"] == trigger and (trigger != "动作" or t.get("actionId") == action_code))
        )
    ]
    if len(matches) != 1:
        raise invalid(
            "当前状态变化没有唯一的已授权迁移",
            "LIFECYCLE_TRANSITION_AMBIGUOUS" if matches else "LIFECYCLE_TRANSITION_DENIED",
        )
    transition = matches[0]
    guards, effects = contract(transition.get("guard"), "guard"), contract(transition.get("effect"), "effect")
    if not guard_passed(guards, before, plan.get("conditionDefinitions")):
        raise invalid("生命周期迁移条件未满足", "LIFECYCLE_GUARD_FAILED")
    result = {}
    for api, source in effects.items():
        if api == field:
            raise invalid("迁移结果不能再次写入状态字段")
        if "param" in source:
            if params is None or source["param"] not in params:
                raise invalid("迁移结果引用的实际动作参数不存在")
            value = params[source["param"]]
        else:
            value = source["value"]
        if not scalar(value):
            raise invalid("迁移结果只接受JSON标量")
        if api in after and not same_value(after[api], value):
            raise invalid("动作编辑与生命周期迁移结果冲突")
        result[api] = value
    return transition, result
