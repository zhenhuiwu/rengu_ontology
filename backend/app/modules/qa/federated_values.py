"""Bounded, authorized literal candidates after a successful empty federated read."""
from types import SimpleNamespace

from sqlglot import exp

from app.common.ontology import require_ontology_id
from app.common.sql_guard import assert_single_select, normalize_read_identifiers, run_guarded
from app.core.clock import now
from app.core.errors import AppError, Forbidden


def _equalities(node):
    if isinstance(node, exp.Paren):
        yield from _equalities(node.this)
    elif isinstance(node, exp.And):
        yield from _equalities(node.this)
        yield from _equalities(node.expression)
    elif isinstance(node, exp.EQ):
        yield node


def _candidates(catalog, command):
    if not isinstance(command, dict) or not isinstance(command.get("sql"), str):
        return None, []
    obj = catalog.get("objects", {}).get(command.get("object"))
    if not isinstance(obj, dict):
        return None, []
    tree = assert_single_select(command["sql"])
    normalize_read_identifiers(tree, {obj["table"]: SimpleNamespace(aliases=(obj["id"],), projection=frozenset(obj["fields"]))})
    tables = list(tree.find_all(exp.Table))
    if (not isinstance(tree, exp.Select) or len(tables) != 1 or tables[0].name != obj["table"]
            or tables[0].catalog or tables[0].db not in ("", "public")
            or tree.args.get("joins") or tree.args.get("with_") or tree.find(exp.Subquery)
            or not tree.args.get("where")):
        return obj, []
    qualifiers = {"", obj["table"], tables[0].alias_or_name}
    selected, seen = [], set()
    for equality in _equalities(tree.args["where"].this):
        column, literal = equality.this, equality.expression
        if isinstance(literal, exp.Column):
            column, literal = literal, column
        if (not isinstance(column, exp.Column) or column.table not in qualifiers or column.db or column.catalog
                or not isinstance(literal, exp.Literal) or not literal.is_string):
            continue
        field = obj.get("fields", {}).get(column.name)
        value = literal.this
        if (not field or field.get("pk") or field.get("type") not in ("string", "enum")
                or not isinstance(value, str) or not value.strip() or len(value) > 120
                or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value)
                or column.name in seen):
            continue
        seen.add(column.name)
        selected.append((column.name, value))
        if len(selected) == 2:
            break
    return obj, selected


def _probe_sql(table, field, value):
    pattern = "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    column = exp.column(field, quoted=True)
    predicate = exp.Escape(this=exp.ILike(this=column.copy(), expression=exp.Literal.string(pattern)),
                           expression=exp.Literal.string("\\"))
    tree = (exp.select(column.copy()).from_(exp.Table(this=exp.to_identifier(table, quoted=True)))
            .where(predicate).group_by(column.copy()).order_by(column.copy()).limit(51))
    return tree.sql(dialect="postgres")


async def probe_empty_values(session, conn, user, catalog, command, *, on_read=None, max_reads=2):
    """The caller proves the original read succeeded with zero rows; this never changes its SQL."""
    if user.ontology_id != require_ontology_id(session):
        raise Forbidden("候选查询身份与当前本体不一致", code="ONTOLOGY_SCOPE_CONFLICT")
    if max_reads <= 0:
        return []
    try:
        obj, fields = _candidates(catalog, command)
    except AppError as exc:
        if exc.status_code in (401, 403) or exc.code == "ES_QUERY_UNSUPPORTED":
            return []
        raise
    output = []
    for field, query_value in fields[:min(2, max_reads)]:
        sql = _probe_sql(obj["table"], field, query_value)
        if on_read is not None:
            on_read()
        try:
            result = await run_guarded(conn, sql, user, session=session)
            values = result.scalars().all()
        except AppError as exc:
            if exc.status_code in (401, 403) or exc.code == "ES_QUERY_UNSUPPORTED":
                continue
            raise
        if any(not isinstance(value, str) for value in values):
            raise AppError("候选字段原值与本体文本类型不一致", code="FEDERATED_RELATION_TYPE_MISMATCH", status_code=422)
        if values and query_value not in values:
            output.append({"field": field, "queryValue": query_value, "values": values[:50],
                           "complete": len(values) <= 50, "source": dict(obj["source"]), "readAt": now().isoformat()})
    return output
