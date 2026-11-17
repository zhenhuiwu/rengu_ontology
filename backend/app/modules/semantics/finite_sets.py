"""Exact finite set cardinality using shared Boolean formulas, with bounded state growth."""
from fractions import Fraction


def compare_count(em, base, matched, node):
    nonempty = em.Or(base)
    if node["measure"] == "all":
        if node.get("op", "eq") not in ("eq", "ne"):
            raise ValueError("全部满足的集合条件需要明确的真假比较")
        value = em.And([em.Implies(left, right) for left, right in zip(base, matched, strict=True)])
        return (em.Not(value) if node.get("op") == "ne" else value), nonempty
    if node.get("op") in ("isNull", "notNull"):
        return em.Bool(node["op"] == "notNull"), nonempty if node["measure"] == "ratio" else em.Bool(True)
    states = {(0, 0): em.Bool(True)}
    cost = 0
    for left, right in zip(base, matched, strict=True):
        following = {}
        choices = [(0, 0, em.Not(left)), (1, 0, em.And(left, em.Not(right))), (1, 1, right)]
        if node["measure"] == "count":
            choices = [(0, 0, em.Not(right)), (0, 1, right)]
        for (total, count), previous in states.items():
            for add_total, add_count, condition in choices:
                key = (total + add_total, count + add_count)
                alternative = em.And(previous, condition)
                following[key] = em.Or(following[key], alternative) if key in following else alternative
                cost += 1
        if cost > 20000:
            raise ValueError("集合推演超过精确组合预算，请缩小明确的对象范围")
        states = following
    selected = []
    for (total, count), condition in states.items():
        if node["measure"] == "ratio" and total == 0:
            continue
        actual = Fraction(count, total) if node["measure"] == "ratio" else Fraction(count)
        expected = node.get("expected")
        values = expected if node.get("op") == "between" else [expected]
        thresholds = [Fraction(str(value)) for value in values]
        op = node.get("op", "eq")
        accepted = {"eq": lambda: actual == thresholds[0], "ne": lambda: actual != thresholds[0],
            "gt": lambda: actual > thresholds[0], "gte": lambda: actual >= thresholds[0],
            "lt": lambda: actual < thresholds[0], "lte": lambda: actual <= thresholds[0],
            "between": lambda: thresholds[0] <= actual <= thresholds[1]}[op]()
        if accepted:
            selected.append(condition)
    return em.Or(selected), nonempty if node["measure"] == "ratio" else em.Bool(True)


def filter_tree(values):
    if not isinstance(values, dict):
        raise ValueError("集合筛选需要明确的属性映射")
    children = []
    for field, value in values.items():
        if isinstance(value, list):
            node = {"kind": "field", "field": field, "op": "in", "value": value}
        elif isinstance(value, dict) and "op" in value and set(value) <= {"op", "value"}:
            node = {"kind": "field", "field": field, **value}
        elif isinstance(value, dict) and value and set(value) <= {"min", "max"}:
            children.extend({"kind": "field", "field": field, "op": "gte" if key == "min" else "lte", "value": threshold}
                            for key, threshold in value.items())
            continue
        elif isinstance(value, dict):
            raise ValueError("此集合筛选尚无精确的状态模型")
        else:
            node = {"kind": "field", "field": field, "op": "eq", "value": value}
        children.append(node)
    return {"kind": "all", "children": children} if children else {"kind": "literal", "value": True}
