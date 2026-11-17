"""Shared scalar semantics. Legacy callers opt into their original coercion policy."""

import operator
from decimal import Decimal, InvalidOperation


def number(value, *, decimal_text=False):
    if isinstance(value, bool) or not isinstance(
        value, (int, float, Decimal, str) if decimal_text else (int, float, Decimal)
    ):
        raise ValueError("条件值不是数值")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("条件值不是有限数值") from None
    if not result.is_finite():
        raise ValueError("条件值不是有限数值")
    return result


def equal(left, right):
    numeric = (int, float, Decimal)
    if type(left) in numeric and type(right) in numeric:
        return number(left) == number(right)
    return type(left) is type(right) and left == right


def compare(actual, op, expected=None, *, numeric=False, mismatched_equal=False):
    """Unknown/malformed values raise; a known null remains distinct from an absent field."""
    if op == "isNull":
        return actual is None
    if op == "notNull":
        return actual is not None
    if op in ("in", "notIn"):
        if not isinstance(expected, list) or not 1 <= len(expected) <= 2000:
            raise ValueError("成员条件需要有界非空值列表")
        if numeric:
            actual = number(actual, decimal_text=True)
            expected = [number(value) if value is not None else None for value in expected]
        found = any(equal(actual, value) for value in expected)
        return found if op == "in" else not found
    if actual is None or expected is None:
        if numeric:
            raise ValueError("数值条件缺少实际值或目标值")
        if op == "eq":
            return actual is expected
        if op == "ne":
            return actual is not expected
        raise ValueError("缺失值不能参与大小比较")
    if op == "between":
        if not isinstance(expected, list) or len(expected) != 2:
            raise ValueError("区间条件需要两个边界")
        low, high = map(number, expected)
        return low <= number(actual, decimal_text=numeric) <= high
    if mismatched_equal and op in ("eq", "ne"):
        result = equal(actual, expected)
        return result if op == "eq" else not result
    if numeric or type(actual) in (int, float, Decimal):
        left, right = number(actual, decimal_text=numeric), number(expected)
    else:
        if type(actual) is not type(expected):
            raise ValueError("实际值与条件类型不一致")
        left, right = actual, expected
    if op in ("gt", "gte", "lt", "lte") and not isinstance(left, Decimal):
        raise ValueError("大小比较仅用于数值")
    operation = {
        "eq": operator.eq,
        "ne": operator.ne,
        "gt": operator.gt,
        "gte": operator.ge,
        "lt": operator.lt,
        "lte": operator.le,
    }.get(op)
    if operation is None:
        raise ValueError("不支持的条件运算")
    return operation(left, right)


def combine(kind, truths):
    """Evidence-complete logic: unknown/conflict is never converted to false by negation."""
    values = list(truths)
    if not values or any(v not in ("true", "false", "unknown", "conflict") for v in values):
        raise ValueError("逻辑条件缺少有效事实")
    if kind == "not":
        if len(values) != 1:
            raise ValueError("否定条件只能包含一个子条件")
        return {"true": "false", "false": "true"}.get(values[0], values[0])
    if kind not in ("all", "any"):
        raise ValueError("不支持的逻辑条件")
    if kind == "any" and "true" in values:
        return "true"
    if "conflict" in values:
        return "conflict"
    if "unknown" in values:
        return "unknown"
    return "true" if (all(v == "true" for v in values) if kind == "all" else False) else "false"
