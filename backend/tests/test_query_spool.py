from decimal import Decimal

from app.modules.qa.query_spool import Spool
from app.modules.qa.query_aggregates import aggregate_group


def test_disk_rows_over_ten_thousand_keep_exact_sort_and_groups():
    store = Spool()
    try:
        rows = store.rows({'id': i, 'amount': Decimal('0.01'), 'group': i % 3} for i in range(10005))
        assert len(rows) == 10005
        descending = rows.sorted([('id', True, False)], lambda row, key: row[key])
        assert [row['id'] for row in descending[:2]] == [10004, 10003]
        assert [sum(1 for _ in members) for _, members in rows.groups(lambda row: row['group'])] == [3335] * 3
        assert rows[10004]['amount'] == Decimal('0.01')
    finally:
        store.close()
    assert store.db is None


def test_streaming_aggregates_keep_large_decimal_and_distinct():
    store = Spool()
    try:
        values = [{'s': {'id': i, 'x': Decimal('12345678901234567890123456789.01')}} for i in range(2)]
        refs = [(('s', 'x'), 'sum', 'sum'), (('s', 'x'), 'countDistinct', 'unique')]
        result = aggregate_group(store, iter(values), refs, lambda row, ref: row[ref[0]][ref[1]],
                                 {'s': {'pk': 'id', 'object': 'o'}}, lambda _: {'fields': {'x': {'type': 'decimal'}}})
        assert result == [Decimal('24691357802469135780246913578.02'), 1]
    finally:
        store.close()
