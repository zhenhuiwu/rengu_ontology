"""Request-owned, disk-backed intermediates. Only authorized rows enter this store."""

import json
import sqlite3
import time
from datetime import UTC, datetime
from decimal import Decimal
from itertools import groupby, islice

from app.core.errors import AppError
from app.modules.static.metric_inputs import canonical, decode_value


def decode(value):
    return decode_value(json.loads(value))


def key_json(value):
    if isinstance(value, Decimal):
        value = Decimal(0) if not value else Decimal(format(value, 'f').rstrip('0').rstrip('.') if value.as_tuple().exponent < 0 else format(value, 'f'))
    elif isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(UTC)
    elif isinstance(value, (list, tuple)):
        return '[' + ','.join(key_json(item) for item in value) + ']'
    return canonical(value)


class Spool:
    def __init__(self):
        self.db = sqlite3.connect("", check_same_thread=False)
        self.db.execute("PRAGMA temp_store=FILE")
        self.db.execute("PRAGMA cache_size=-4096")
        self.db.execute("PRAGMA max_page_count=131072")
        self.sequence = 0
        self.deadline = time.monotonic() + 180
        self.db.set_progress_handler(lambda: int(time.monotonic() > self.deadline), 10000)

    def close(self):
        if getattr(self, "db", None) is not None:
            self.db.close()
            self.db = None

    def __del__(self):
        self.close()

    def rows(self, values=()):
        self.sequence += 1
        name = f"r{self.sequence}"
        self.db.execute(f"CREATE TABLE {name}(position INTEGER PRIMARY KEY, payload TEXT, lookup TEXT)")
        rows = Rows(self, name)
        rows.extend(values)
        return rows

    def execute(self, sql, params=()):
        if time.monotonic() > self.deadline:
            raise AppError("本轮多来源计算超时，未返回不完整结果", code="QUERY_TIMEOUT", status_code=504)
        try:
            return self.db.execute(sql, params)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                raise AppError("本轮多来源计算超时，未返回不完整结果", code="QUERY_TIMEOUT", status_code=504) from None
            if "full" in str(exc).lower():
                raise AppError("本次查询的临时数据超过512MiB，未返回截断结果；请增加筛选条件",
                               code="FEDERATED_QUERY_INCOMPLETE", status_code=422) from None
            raise


class Rows:
    def __init__(self, store, name):
        self.store, self.name, self.length = store, name, 0

    def __len__(self):
        return self.length

    def __iter__(self):
        cursor = self.store.execute(f"SELECT payload FROM {self.name} ORDER BY position")
        for (value,) in cursor:
            yield decode(value)

    def __getitem__(self, index):
        if isinstance(index, slice):
            start, stop, step = index.indices(self.length)
            return list(islice(iter(self), start, stop, step))
        if index < 0:
            index += self.length
        value = self.store.execute(f"SELECT payload FROM {self.name} WHERE position=?", (index,)).fetchone()
        if value is None:
            raise IndexError(index)
        return decode(value[0])

    def append(self, value):
        self.store.execute(f"INSERT INTO {self.name}(position,payload) VALUES(?,?)", (self.length, canonical(value)))
        self.length += 1

    def extend(self, values):
        for value in values:
            self.append(value)

    def indexed(self, key, *, unique=False, skip_null=False):
        self.store.execute(f"DROP INDEX IF EXISTS {self.name}_lookup")
        self.store.execute(f"UPDATE {self.name} SET lookup=NULL")
        for position, value in enumerate(self):
            result = key(value)
            if skip_null and result is None:
                continue
            self.store.execute(f"UPDATE {self.name} SET lookup=? WHERE position=?", (key_json(result), position))
        try:
            self.store.execute(f"CREATE {'UNIQUE ' if unique else ''}INDEX {self.name}_lookup ON {self.name}(lookup)")
        except sqlite3.IntegrityError:
            raise AppError("来源身份为空、重复或关联键违反声明基数", code="FEDERATED_CARDINALITY_VIOLATION", status_code=422) from None
        return self

    def lookup(self, key):
        for (payload,) in self.store.execute(f"SELECT payload FROM {self.name} WHERE lookup=? ORDER BY position", (key_json(key),)):
            yield decode(payload)

    def groups(self, key):
        self.indexed(key)
        cursor = self.store.execute(f"SELECT lookup,payload FROM {self.name} ORDER BY lookup,position")
        for encoded, members in groupby(cursor, lambda item: item[0]):
            yield decode(encoded), (decode(item[1]) for item in members)

    def distinct(self, key):
        self.indexed(key, skip_null=True)
        for (encoded,) in self.store.execute(f"SELECT DISTINCT lookup FROM {self.name} WHERE lookup IS NOT NULL ORDER BY lookup"):
            yield decode(encoded)

    def sorted(self, orders, value_of):
        def compare(left, right):
            left, right = decode(left), decode(right)
            for field, descending, nulls_first in orders:
                a, b = value_of(left, field), value_of(right, field)
                if a is None or b is None:
                    result = 0 if a is b else (-1 if a is None else 1) * (1 if nulls_first else -1)
                else:
                    try:
                        result = ((a > b) - (a < b)) * (-1 if descending else 1)
                    except TypeError:
                        raise AppError("排序字段包含不一致的值类型", code="FEDERATED_QUERY_INVALID", status_code=422) from None
                if result:
                    return result
            return 0
        name = self.name + "_sort"
        self.store.db.create_collation(name, compare)
        rows = self.store.rows()
        self.store.execute(f"INSERT INTO {rows.name}(position,payload) SELECT ROW_NUMBER() OVER (ORDER BY payload COLLATE {name},position)-1,payload FROM {self.name}")
        rows.length = self.length
        return rows

    def discard(self):
        self.store.execute(f"DROP TABLE IF EXISTS {self.name}")
        self.length = 0
