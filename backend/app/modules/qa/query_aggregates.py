"""Streaming exact aggregates; contribution identities spill to the request store."""

import sqlite3
from decimal import Decimal, DecimalException, localcontext

from app.modules.static.metric_inputs import canonical
from app.modules.qa.query_spool import key_json


def aggregate_group(store, members, specifications, value, results, object_of):
    from app.modules.qa.federated_query import _key, _number_value, invalid

    store.sequence += 1
    name = f"seen{store.sequence}"
    store.execute(f"CREATE TABLE {name}(slot INTEGER,value TEXT,PRIMARY KEY(slot,value)) WITHOUT ROWID")
    counters = [0] * len(specifications)
    totals = [None] * len(specifications)
    try:
        for record in members:
            for index, (ref, op, _) in enumerate(specifications):
                source = record.get(ref[0])
                if source is not None and op in ("count", "sum", "avg"):
                    identity = _key(source[results[ref[0]]["pk"]])
                    try:
                        store.execute(f"INSERT INTO {name} VALUES(?,?)", (index, canonical(identity)))
                    except sqlite3.IntegrityError:
                        raise invalid("关联展开重复了本次统计对象；请先聚合子来源或使用 countDistinct 主键", "FEDERATED_CARDINALITY_VIOLATION") from None
                item = value(record, ref) if ref[1] is not None else (1 if source is not None else None)
                if item is None:
                    continue
                if isinstance(item, (dict, list)):
                    raise invalid("精确聚合只支持原始标量字段")
                kind = object_of(results[ref[0]]["object"])["fields"][ref[1]]["type"] if ref[1] is not None else "integer"
                if kind in ("int", "integer", "decimal", "number") and op != "count":
                    item = _number_value(item)
                if op == "countDistinct":
                    store.execute(f"INSERT OR IGNORE INTO {name} VALUES(?,?)", (index, key_json(item)))
                elif op in ("sum", "avg"):
                    number, previous = _number_value(item), totals[index] or Decimal(0)
                    precision = max(128, max(previous.adjusted(), number.adjusted()) - min(previous.as_tuple().exponent, number.as_tuple().exponent) + 3)
                    if precision > 10000:
                        raise invalid("数值超过精确计算上限，未返回舍入结果", "FEDERATED_QUERY_INCOMPLETE")
                    try:
                        with localcontext() as context:
                            context.prec = precision
                            totals[index] = previous + number
                    except DecimalException:
                        raise invalid("数值超过精确计算范围", "FEDERATED_QUERY_INCOMPLETE") from None
                elif op in ("min", "max"):
                    try:
                        totals[index] = item if totals[index] is None else (min(totals[index], item) if op == "min" else max(totals[index], item))
                    except TypeError:
                        raise invalid("聚合字段包含不兼容类型") from None
                counters[index] += 1
        output = []
        for index, (_, op, _) in enumerate(specifications):
            result = totals[index]
            if op == "count":
                result = counters[index]
            elif op == "countDistinct":
                result = store.execute(f"SELECT COUNT(*) FROM {name} WHERE slot=?", (index,)).fetchone()[0]
            elif op == "avg" and result is not None:
                with localcontext() as context:
                    context.prec = max(128, len(result.as_tuple().digits) + 20)
                    result /= counters[index]
            output.append(result)
        return output
    finally:
        store.execute(f"DROP TABLE {name}")
