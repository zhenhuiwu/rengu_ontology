"""问数 NL2SQL 网关的三条硬规则（api-index §1.4，已定）里骨架能给的部分。

1. `assert_single_select(sql)`：sqlglot 解析，只放行**单条只读 SELECT**。拒绝多语句、DDL/DML、
   `SELECT … INTO`、`FOR UPDATE/SHARE`、CTE 里夹带的 INSERT/UPDATE/DELETE、绑定参数占位符、
   TABLESAMPLE、public 以外的 schema、带 schema 的函数调用（`x.age()`、`pg_catalog.lower()`）、
   白名单以外的类型转换（只允许数值 / 文本 / 日期时间 / 布尔，拒 regclass、oid、自定义类型等）；
   函数走**白名单**（聚合、日期、字符串、数学、条件，见 `_ALLOWED_FUNCS`），
   其它一律 SQL_REJECTED（query_to_xml、pg_stat_file、current_setting、pg_advisory_lock 等）。
   执行用只读引擎 `app.db.session.get_qa_readonly_engine()`（连接时设 statement_timeout 和
   default_transaction_read_only=on；未配置直接报错，不回退主库）。
2. 身份只取我方会话：网关拿 `CurrentUserDep`，**不读请求里的任何用户 id**（见 app/common/auth.py）。
3. `inject_row_filters(sql, filters)`：把受控表替换成带行级条件的子查询
   `(SELECT * FROM public.t WHERE <谓词>) AS t`，不依赖上游 SQL 自带过滤。
   - 按 sqlglot scope 判断引用：只跳过**确实解析到 CTE** 的引用；CTE 内部引用的真表照样加过滤
     （`with store as (select * from store) select * from store` 里内层 store 会被过滤）；
   - 谓词 = `(sql, params)`，sql 里用 `$1..$n`（asyncpg / `exec_driver_sql` 的占位符），值走绑定参数，
     不拼进 SQL；多张表的参数合并后重新编号；谓词里的表都写成 `public.<表>`，不会被用户的同名 CTE 劫持；
   - None = 不限制；`DENY` = `("FALSE", [])`；不在 filters 也不在 allowed 里的表一律拒绝；
   - 不加过滤的表（谓词 None、allowed）也改写成 `public.<表>`，不依赖 search_path。

受控表登记：模块启动时 `register_governed(GovernedTable(...))`（例如 biz 登记 store、biz_order、order_line）。
- 继承上级行级权限：`GovernedTable(..., inherit=InheritVia(local, parent, parent_key))`，如 order_line 经
  order_id → biz_order 继承订单的谓词：`EXISTS (SELECT 1 FROM public.biz_order AS _rf_biz_order
  WHERE _rf_biz_order.id = order_line.order_id AND <biz_order 的谓词>)`（订单谓词本身再一跳到 store）。
  别名 `_rf_` 前缀，只在注入的子查询内部可见，不会和用户的别名冲突。
- 不需要行级的表要**显式**登记 `register_unrestricted(...)`；没登记的表一律拒绝（不是默认放行）。
- 范围值换名用 `value_alias`（product：「商品.品类」按 `split_part(category, '/', 1)` 过滤，值先换一级类目）。
- 前端角色 → 表达式：`effective_expr(object_type, [RoleAccess…])`，按 roles.ts:110-117 effectiveAccess 合并：
  跨角色——只看对该对象有查看权、且不是「defaultDeny 又没配该对象范围」的角色；其中任一角色没配范围 → 不限制，
  否则把这些角色的全部范围摊平取 OR（同一角色多条也 OR，[推断]，
  static-api §1.5@master 443c009 / roles.ts:114）；
  没映射的属性 / 没建表的对象 → 这条范围不贡献任何行（DENY，宁严勿宽）。
`row_filters_for(user)` 按 `auth.row_filter(user, object_type)` + `row_filter.to_sql` 编出各表谓词；
`run_guarded(conn, sql, user)` = 校验 + 注入 + 执行。
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlalchemy import event, exists, select, text, true
from sqlalchemy.dialects.postgresql import asyncpg as _pg_asyncpg
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement, FromClause
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.sql.util import ClauseAdapter
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.common import ontology as _ontology  # noqa: F401 - registers the RLS after_begin hook first
from app.core.errors import AppError, Forbidden

DIALECT = "postgres"
ALLOWED_SCHEMAS = frozenset({"", "public"})

Predicate = tuple[str, list[Any]]  # ("<条件 SQL，占位符 $1..$n>", [参数])
DENY: Predicate = ("FALSE", [])

_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Into,
    exp.Lock,
    exp.Placeholder,
    exp.Parameter,
    exp.TableSample,  # 不静默丢掉 TABLESAMPLE，直接拒
)

# 类型转换白名单（::、CAST()、TRY_CAST 都检查）：数值、文本、日期时间、布尔。其它（regclass、oid、json、
# bytea、数组、xml、带 schema 的自定义类型）一律 SQL_REJECTED。
_T = exp.DataType.Type
_ALLOWED_TYPES = frozenset(
    {
        _T.SMALLINT, _T.INT, _T.BIGINT, _T.DECIMAL, _T.FLOAT, _T.DOUBLE,
        _T.TEXT, _T.VARCHAR, _T.CHAR, _T.BPCHAR,
        _T.DATE, _T.TIME, _T.TIMETZ, _T.TIMESTAMP, _T.TIMESTAMPTZ, _T.INTERVAL,
        _T.BOOLEAN,
    }
)  # fmt: skip

# 函数白名单：sqlglot 的函数类名（同一函数的不同写法会归到同一个类，如 date_part → Extract）。
_ALLOWED_FUNCS = frozenset(
    {
        # 聚合
        "Count", "Sum", "Avg", "Min", "Max", "Median", "Variance", "VariancePop", "Stddev",
        "StddevSamp", "StddevPop", "GroupConcat", "ArrayAgg", "LogicalAnd", "LogicalOr",
        "PercentileCont", "PercentileDisc", "Mode",
        # 窗口
        "RowNumber", "Rank", "DenseRank", "Ntile", "Lead", "Lag", "FirstValue", "LastValue",
        "NthValue", "PercentRank", "CumeDist",
        # 日期
        "TimestampTrunc", "DateTrunc", "Extract", "TimeToStr", "StrToDate", "StrToTime",
        "CurrentTimestamp", "CurrentDate", "CurrentTime", "Localtimestamp", "Date", "DateAdd",
        "DateSub", "DateDiff", "JustifyDays", "JustifyHours", "JustifyInterval", "ToNumber",
        # 字符串
        "Upper", "Lower", "Initcap", "Substring", "Length", "Concat", "ConcatWs", "Trim", "Left",
        "Right", "Replace", "SplitPart", "StrPosition", "Pad", "Reverse", "Translate", "RegexpReplace",
        # 数学
        "Round", "Abs", "Floor", "Ceil", "Trunc", "Sign", "Ln", "Exp", "Log", "Sqrt", "Pow",
        # 条件 / 类型
        "Coalesce", "Nullif", "Greatest", "Least", "Case", "If", "Cast", "TryCast", "Array",
    }
)  # fmt: skip
# sqlglot 不认识（解析成 Anonymous）但允许的函数名
_ALLOWED_ANONYMOUS = frozenset({"age", "make_date", "make_interval", "every", "cardinality"})


class SqlRejected(Forbidden):
    code, message = "SQL_REJECTED", "生成的查询不符合只读规则"


def _func_allowed(node: exp.Func) -> bool:
    # 运算符在 sqlglot 里也是 Func 子类（AND/OR、~、^、EXISTS），不是函数调用
    if isinstance(node, (exp.Binary, exp.Connector, exp.Predicate)):
        return True
    if isinstance(node, exp.Anonymous):
        return node.name.lower() in _ALLOWED_ANONYMOUS
    return type(node).__name__ in _ALLOWED_FUNCS


def _interval_with_fields(this: object) -> bool:
    """`interval day`、`interval day to second`：sqlglot 解析成 DataType(this=Interval(unit=…))。

    只放行字段名（PDE 二审不阻塞项）。
    """
    if not isinstance(this, exp.Interval) or this.this is not None:
        return False
    unit = this.args.get("unit")
    parts = [unit.this, unit.expression] if isinstance(unit, exp.IntervalSpan) else [unit]
    return all(isinstance(p, exp.Var) for p in parts)


def _type_allowed(dt: exp.DataType) -> bool:
    if isinstance(dt, exp.IntervalSpan):  # `day to second` 本身也是 DataType 子类，只能出现在 interval 里
        return isinstance(dt.parent, exp.Interval) and all(
            isinstance(p, exp.Var) for p in (dt.this, dt.expression)
        )
    if _interval_with_fields(dt.this):
        return True
    if dt.this not in _ALLOWED_TYPES:
        return False
    # 只允许长度 / 精度参数（varchar(32)、numeric(10,2)）；不允许嵌套类型、带 schema 的名字
    return all(isinstance(c, exp.DataTypeParam) for c in dt.iter_expressions())


def _check_schema(table: exp.Table) -> None:
    schema = table.args.get("db")
    name = table.db if isinstance(schema, exp.Identifier) and schema.args.get("quoted") else table.db.lower()
    if table.catalog or name not in ALLOWED_SCHEMAS:
        raise SqlRejected(f"只允许查询 public schema：{table.sql(dialect=DIALECT)}")


def assert_single_select(sql: str) -> exp.Expression:
    """解析并校验，返回 AST（后续给 inject_row_filters 用）。不合规抛 SqlRejected（403）。"""
    try:
        stmts = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except sqlglot.errors.ParseError as e:
        raise SqlRejected("SQL 解析失败") from e
    if len(stmts) != 1:
        raise SqlRejected("只允许单条 SELECT")
    tree = stmts[0]
    if not isinstance(tree, exp.Query):
        raise SqlRejected("只允许 SELECT")
    join_count = 0
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise SqlRejected(f"不允许 {node.key.upper()}")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise SqlRejected("不允许 WITH RECURSIVE 递归查询")
        if isinstance(node, exp.Join):
            join_count += 1
            if join_count > 8:
                raise SqlRejected("单次查询关联数量超过上限（最多 8 个 JOIN）")
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
            # x.age(now())、public.age(…)、pg_catalog.lower(…)：带 schema 的函数调用一律拒绝
            raise SqlRejected(f"不允许带 schema 的函数调用：{node.sql(dialect=DIALECT)}")
        if isinstance(node, exp.ObjectIdentifier) or (
            isinstance(node, exp.DataType) and not _type_allowed(node)
        ):  # regclass / oid / regproc / regtype 解析成 ObjectIdentifier
            raise SqlRejected(
                f"不允许转换成类型 {node.sql(dialect=DIALECT)}", details={"type": node.sql(dialect=DIALECT)}
            )
        if isinstance(node, exp.Func) and not _func_allowed(node):
            name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            raise SqlRejected(f"不允许调用 {name.lower()}", details={"function": name.lower()})
        if isinstance(node, exp.Table):
            _check_schema(node)
    return tree


def _real_tables(tree: exp.Expression) -> list[exp.Table]:
    """按作用域找出真实表引用（解析到 CTE 的引用不算）。有作用域没覆盖到的表引用 → 拒绝。"""
    try:
        scopes = traverse_scope(tree)
    except Exception as e:
        raise SqlRejected("无法分析查询的作用域") from e
    real: dict[int, exp.Table] = {}
    cte_refs: set[int] = set()
    for scope in scopes:
        for t in scope.tables:
            if not t.db and t.name in scope.cte_sources:
                cte_refs.add(id(t))
            else:
                real[id(t)] = t
    for t in tree.find_all(exp.Table):
        if id(t) not in real and id(t) not in cte_refs:
            raise SqlRejected(f"无法确定表引用 {t.sql(dialect=DIALECT)} 的作用域")
    return list(real.values())


def _renumber(pred: exp.Expression, offset: int, n_params: int) -> None:
    for p in pred.find_all(exp.Parameter):
        i = int(p.this.name if isinstance(p.this, exp.Expression) else p.this)
        if not 1 <= i <= n_params:
            raise ValueError(f"谓词占位符 ${i} 超出参数个数 {n_params}")
        p.set("this", exp.Literal.number(i + offset))


def _parse_predicate(pred: Predicate) -> exp.Expression:
    text, _params = pred
    node = sqlglot.parse_one(text, read=DIALECT)
    for t in node.find_all(exp.Table):  # 谓词里的表固定到 public，不受用户 CTE 同名影响
        t.set("db", exp.to_identifier("public"))
    return node


def _pin_public(table: exp.Table) -> None:
    """不加过滤的表也写成 public.<表>，不依赖 search_path（search_path 被改也查不到别的 schema）。"""
    table.set("db", exp.to_identifier("public"))


def _sql_name(name: str):
    """大小写混合的对象名必须加引号，否则子查询别名和列引用对不上。"""
    return exp.to_identifier(name, quoted=name != name.lower())


def normalize_read_identifiers(tree: exp.Expression, bound: dict) -> None:
    """Resolve unquoted names only against unique, already-governed tables and columns."""
    try:
        scopes = traverse_scope(tree)
    except Exception as e:
        raise SqlRejected("无法分析查询的作用域") from e
    for scope in scopes:
        try:
            sources = scope.selected_sources
        except Exception as e:
            raise SqlRejected("无法确定查询中的表引用") from e
        aliases = {}
        for alias, (_, source) in sources.items():
            if not isinstance(source, exp.Table):
                continue  # CTE and subquery names are not physical tables.
            identifier = source.this
            if not isinstance(identifier, exp.Identifier):
                continue
            name = identifier.name
            quoted = identifier.args.get("quoted")
            candidates = [key for key, gov in bound.items() if any(
                candidate == name if quoted else candidate.casefold() == name.casefold()
                for candidate in (key, *gov.aliases)
            )]
            if len(candidates) > 1:
                raise SqlRejected("表名存在歧义，请使用明确的受控表名")
            canonical = candidates[0] if candidates else None
            if canonical is None:
                continue
            original_alias = source.args.get("alias")
            if original_alias is None and (canonical != name or (not quoted and name != name.lower())):
                source.set("alias", exp.TableAlias(this=identifier.copy() if quoted else exp.to_identifier(name.lower())))
            elif original_alias is not None and isinstance(original_alias.this, exp.Identifier) and not original_alias.this.args.get("quoted"):
                original_alias.this.set("this", original_alias.this.name.lower())
            source.set("this", _sql_name(canonical))
            aliases.setdefault(alias.casefold(), []).append(bound[canonical])
        for col in scope.columns:
            ident = col.this
            if not isinstance(ident, exp.Identifier) or ident.args.get("quoted"):
                continue
            qualifier = col.table
            qualifier_id = col.args.get("table")
            if isinstance(qualifier_id, exp.Identifier) and not qualifier_id.args.get("quoted"):
                col.set("table", exp.to_identifier(qualifier.lower()))
            matches = aliases.get(qualifier.casefold(), []) if qualifier else (
                next(iter(aliases.values())) if len(sources) == 1 and len(aliases) == 1 else []
            )
            if len(matches) != 1:
                continue
            g = matches[0]
            allowed = g.projection if g.projection is not None else frozenset(g.table.c.keys())
            candidates = [name for name in allowed if name.casefold() == ident.name.casefold()]
            if len(candidates) > 1:
                raise SqlRejected("字段名存在大小写歧义，请使用带引号的准确字段名")
            if candidates:
                col.set("this", _sql_name(candidates[0]))


def inject_row_filters(
    sql: str,
    filters: dict[str, Predicate | None],
    allowed: frozenset[str] = frozenset(),
    projections: dict[str, frozenset[str]] | None = None,
    relations: dict[str, str] | None = None,
) -> tuple[str, list[Any]]:
    """filters：受控表名 → 谓词 (sql, params)（None 不限制，DENY 拒绝全部）；allowed：不需要行级的表。

    返回 (改写后的 SQL, 绑定参数)，占位符 `$1..$n`，直接给 `conn.exec_driver_sql(sql, tuple(params))`。
    """
    tree = assert_single_select(sql)
    params: list[Any] = []
    for table in _real_tables(tree):
        name = table.name
        if name in filters:
            pred = filters[name]
            if pred is None:
                _pin_public(table)
                continue
            node = _parse_predicate(pred)
            _renumber(node, len(params), len(pred[1]))
            params.extend(pred[1])
            alias_def = table.args.get("alias")
            alias = alias_def.this.copy() if alias_def is not None else table.this.copy()
            if isinstance(alias, exp.Identifier) and not alias.args.get("quoted"):
                alias.set("this", alias.name.lower())
            cols = (projections or {}).get(name)
            relation = (relations or {}).get(name)
            if relation:
                for mentioned in node.find_all(exp.Table):
                    if mentioned.name == name:
                        mentioned.set("db", None)
                source = exp.Subquery(
                    this=sqlglot.parse_one(relation, read=DIALECT),
                    alias=exp.TableAlias(this=_sql_name(name)),
                )
            else:
                source = exp.to_table(f"public.{name}")
            selected = [exp.column(col, quoted=col != col.lower()) for col in sorted(cols)] if cols is not None else ["*"]
            sub = exp.select(*selected).from_(source).where(node)
            table.replace(exp.Subquery(this=sub, alias=exp.TableAlias(this=alias)))
        elif name in allowed:
            _pin_public(table)
        else:
            raise SqlRejected(f"不允许查询表 {name}", details={"table": name})
    return tree.sql(dialect=DIALECT), params


# ---------------------------------------------------------------- 受控表登记


@dataclass(frozen=True)
class InheritVia:
    """本表经外键继承上级受控表的行级权限：本表.local = 上级.parent_key。"""

    local: ColumnElement
    parent: GovernedTable
    parent_key: ColumnElement


@dataclass(frozen=True)
class GovernedTable:
    """一张受行级过滤的表。columns / links 是 row_filter.to_sql 的列白名单和一跳关系。

    field_of_prop：权限范围里的中文属性名 → 字段
    （如 {"大区": "big_region"}，或一跳 "order_belongs_to_store.big_region"）。
    value_alias：权限范围里的中文属性名 → {范围值: 库里的值}（如 品类 → CATEGORY_SCOPE_ALIAS），
    `scope_expr` 换名，不在表里的值原样比。
    """

    table: FromClause
    object_type: str
    columns: dict[str, ColumnElement]
    links: dict[str, Any] = field(default_factory=dict)
    field_of_prop: dict[str, str] = field(default_factory=dict)
    inherit: InheritVia | None = None  # 设了就不用自己的 columns/links，权限按上级的 object_type 取
    ontology_id: int | None = None
    value_alias: dict[str, Mapping[str, str]] = field(default_factory=dict)
    write_columns: frozenset[str] | None = None
    projection: frozenset[str] | None = None
    source_sql: str | None = None  # 外部镜像：用这段已限定的 SELECT 代替 public.<表>
    aliases: tuple[str, ...] = ()  # 原对象编号，仅用于兼容已保存的查询
    row_identity: str = "id"  # 物理行标识，与对象的业务主键分开
    scope_column: str = "ontology_id"  # 镜像可用内部别名，避免与业务字段重名
    storage_kind: str = "local"  # Original storage identity survives composition overlays.
    source_metadata: dict[str, Any] | None = None  # 与本次受控来源SQL同时装载的数据状态

    @property
    def name(self) -> str:
        return self.table.name  # type: ignore[attr-defined]

    @property
    def scope_object_type(self) -> str:
        """取行级表达式用的对象类型：继承的表用上级的（order_line → order）。"""
        return self.inherit.parent.scope_object_type if self.inherit else self.object_type


ORG_PROP = "@org"  # 同 app.modules.admin.org_scope.ORG_PROP（基础层不反向依赖 admin）
_GOVERNED: dict[str, GovernedTable] = {}
_UNRESTRICTED: set[str] = set()


def register_governed(*tables: GovernedTable) -> None:
    for g in tables:
        if g.name in _UNRESTRICTED:
            raise ValueError(f"表 {g.name} 已登记为不限制，不能再登记为受控")
        # scope_expr_for_object 按 object_type 找表（取第一个），所以一个对象类型只能对应一张受控表
        clash = next(
            (n for n, t in _GOVERNED.items() if t.object_type == g.object_type and n != g.name), None
        )
        if clash:
            raise ValueError(f"对象类型 {g.object_type} 已由表 {clash} 登记，不能再登记表 {g.name}")
        _GOVERNED[g.name] = g


def register_unrestricted(*names: str) -> None:
    """显式登记不需要行级过滤的表（维度表，如 product）。"""
    for n in names:
        if n in _GOVERNED:
            raise ValueError(f"表 {n} 已登记为受控，不能再登记为不限制")
        _UNRESTRICTED.add(n)


# Physical tables are registered once; workspace bindings are cached in the owning transaction.
_BOUND_SQL = text("SELECT code FROM object_type WHERE ontology_id = :ontology_id")
_BOUND_TTL = 30.0
_BOUND_VERSION: dict[int, int] = {}
_BINDING_TABLES = frozenset({
    "object_type", "property", "governed_binding", "external_read_binding",
    "external_mirror_state", "datasource", "link_type", "qa_goal_profile", "office_profile",
})


def _valid_ontology(ontology_id: Any) -> bool:
    return type(ontology_id) is int and ontology_id > 0


def _store_bound(session, ontology_id: int, codes: Any, version: int | None = None) -> None:
    session.info["governed_binding"] = (
        ontology_id,
        frozenset(codes),
        _BOUND_VERSION.get(ontology_id, 0) if version is None else version,
        time.monotonic(),
    )


def _invalidate_bound(session, oid: int) -> None:
    _BOUND_VERSION[oid] = _BOUND_VERSION.get(oid, 0) + 1
    session.info["governed_dirty"] = True
    session.info.pop("governed_loaded", None)
    session.info.pop("governed_dynamic", None)
    session.info.pop("governance_relations", None)
    session.info.pop("governance_columns", None)


def _bound_snapshot(session, oid: int) -> bool:
    """A synchronous metadata accessor must not erase its transaction across an await.

    Other transactions/TTL request async revalidation; only local writes, rollback,
    scope mismatch or transaction end may discard this session's binding snapshot.
    """
    hit = session.info.get("governed_binding")
    return bool(hit and hit[0] == oid)


def _bound_current(session, oid: int) -> bool:
    hit = session.info.get("governed_binding")
    return bool(
        hit
        and hit[0] == oid
        and hit[2] == _BOUND_VERSION.get(oid, 0)
        and time.monotonic() - hit[3] <= _BOUND_TTL
    )


def _resolve(codes: frozenset[str], ontology_id: int) -> dict[str, GovernedTable]:
    def bound(g: GovernedTable) -> bool:
        # Inherited tables (order_line → biz_order) carry no scope of their own: bound with their parent.
        return bound(g.inherit.parent) if g.inherit else g.object_type in codes

    return {name: g for name, g in _GOVERNED.items() if bound(g) and (g.ontology_id is None or g.ontology_id == ontology_id)}


def governed_tables(ontology_id: int | None = None, session: Any = None) -> dict[str, GovernedTable]:
    """Governed tables of one ontology workspace (no argument = the whole physical registry).

    This is the stable transaction metadata snapshot, not a freshness check.
    Async read/write boundaries must call ensure_governed_tables before execution.
    Missing or mismatched scope fails closed.
    """
    if ontology_id is None:
        return dict(_GOVERNED)
    if not _valid_ontology(ontology_id) or session is None or session.info.get("ontology_id") != ontology_id:
        return {}
    if not _bound_snapshot(session, ontology_id):
        return {}
    relations = session.info.get("governance_relations")
    if relations and relations[0] == ontology_id:
        return dict(relations[1])
    static = _resolve(session.info["governed_binding"][1], ontology_id)
    dynamic = session.info.get("governed_dynamic", {})
    dynamic_objects = session.info.get("governed_dynamic_blocked", set())
    return {**{name: g for name, g in static.items() if g.object_type not in dynamic_objects and name not in dynamic}, **dynamic}


async def load_governed_tables(session: Any, ontology_id: int | None = None) -> dict[str, GovernedTable]:
    """Reload the current (or given) workspace's object type codes and return its governed tables."""
    oid = ontology_id if ontology_id is not None else session.info.get("ontology_id")
    if not _valid_ontology(oid) or oid != session.info.get("ontology_id"):
        return {}
    session.info.pop("governed_loaded", None)
    session.info.pop("governance_relations", None)
    session.info.pop("governance_columns", None)
    version = _BOUND_VERSION.get(oid, 0)
    rows = await session.execute(_BOUND_SQL, {"ontology_id": oid})
    _store_bound(session, oid, rows.scalars(), version)
    from app.modules.data.external_mirror import governed_mirrors
    from app.modules.data.governed_binding import load_bindings
    dynamic, blocked = await load_bindings(session, oid)
    from app.modules.office.ontology_binding import bindings as office_bindings
    dynamic.update(await office_bindings(session, oid))
    static = _resolve(session.info["governed_binding"][1], oid)
    mirrors, gaps = await governed_mirrors(
        session, oid,
        taken_names=set(static) | set(dynamic),
        taken_objects={g.object_type for g in static.values()} | {g.object_type for g in dynamic.values()},
    )
    from app.modules.data.object_composition import load_mirror_compositions
    mirrors, invalid_compositions = await load_mirror_compositions(session, oid, mirrors)
    blocked.update(invalid_compositions)
    dynamic.update(mirrors)
    from app.modules.data.elasticsearch_native import governed_sources
    native, native_blocked = await governed_sources(session, oid, set(static) | set(dynamic),
        {g.object_type for g in static.values()} | {g.object_type for g in dynamic.values()})
    blocked.update(native_blocked)
    dynamic.update(native)
    session.info["governed_dynamic"], session.info["governed_dynamic_blocked"] = dynamic, blocked
    from app.modules.data.object_composition import scope_compositions
    await scope_compositions(session, session.info.get("composition_viewer") or session.info.get("governance_user"))
    session.info["mirror_gaps"] = gaps
    titles = await session.execute(
        text(
            "SELECT o.code, p.source_column FROM object_type o "
            "JOIN property p ON p.object_type_id = o.id "
            "WHERE o.ontology_id = :oid AND p.is_title"
        ),
        {"oid": oid},
    )
    session.info["title_columns"] = {code: column for code, column in titles.all()}
    session.info["governed_loaded"] = (oid, version)
    from app.common.relation_resolver import attach_relations
    await attach_relations(session, oid)
    return governed_tables(oid, session)


async def ensure_governed_tables(session: Any) -> None:
    oid = session.info.get("ontology_id")
    changed = (*session.new, *session.dirty, *session.deleted)
    if any(getattr(o, "__tablename__", None) in _BINDING_TABLES for o in changed):
        await session.flush()
    # Stable synchronous metadata is separate from freshness at a read/write boundary.
    # A commit during loading must not label an older projection as newly authorized.
    if _valid_ontology(oid):
        for _ in range(3):
            if (_bound_current(session, oid)
                    and session.info.get("governed_loaded") == (oid, _BOUND_VERSION.get(oid, 0))):
                break
            await load_governed_tables(session)
        if (not _bound_current(session, oid)
                or session.info.get("governed_loaded") != (oid, _BOUND_VERSION.get(oid, 0))):
            raise AppError("受控来源配置在读取期间持续变化，请重新读取当前定义后重试",
                           code="BINDING_CHANGED", status_code=409)
    from app.modules.data.object_composition import scope_compositions
    await scope_compositions(session, session.info.get("composition_viewer") or session.info.get("governance_user"))


@event.listens_for(Session, "after_begin")
def _load_bound_on_begin(session, transaction, connection):
    session.info["governed_connection"] = connection
    oid = session.info.get("ontology_id")
    if _valid_ontology(oid):
        version = _BOUND_VERSION.get(oid, 0)
        _store_bound(session, oid, connection.execute(_BOUND_SQL, {"ontology_id": oid}).scalars(), version)


def _binding_change_requires_reload(value, *, new_or_deleted=False):
    name = getattr(value, "__tablename__", None)
    if name not in _BINDING_TABLES:
        return False
    if name != "external_mirror_state" or new_or_deleted:
        return True
    from sqlalchemy import inspect

    state = inspect(value, raiseerr=False)
    if state is None:
        return True
    changed = {attribute.key for attribute in state.attrs if attribute.history.has_changes()}
    # None of these enters mirror_read_issue/current_rows_sql/mirror_metadata.
    # cursor_value is intentionally NOT exempt: CDC watermarks are query evidence.
    return bool(changed - {"processed", "batch_size", "updated_at", "lock_version"})


@event.listens_for(Session, "after_flush")
def _reload_bound_on_object_type_change(session, flush_context):
    oid = session.info.get("ontology_id")
    if not _valid_ontology(oid):
        return
    changed = (*session.new, *session.dirty, *session.deleted)
    if any(_binding_change_requires_reload(
        value, new_or_deleted=value in session.new or value in session.deleted,
    ) for value in changed):
        _invalidate_bound(session, oid)
        version = _BOUND_VERSION.get(oid, 0)
        codes = session.connection().execute(_BOUND_SQL, {"ontology_id": oid}).scalars()
        _store_bound(session, oid, codes, version)


@event.listens_for(Session, "do_orm_execute")
def _reload_bound_on_bulk_change(state):
    table = getattr(state.statement, "table", None)
    oid = state.session.info.get("ontology_id")
    statement = state.statement
    text_write = (
        isinstance(statement, TextClause)
        and any(name in statement.text.lower() for name in _BINDING_TABLES)
        and not (statement.text.lstrip().upper().startswith("SELECT"))
    )
    model_write = getattr(table, "name", None) in _BINDING_TABLES and (
        state.is_insert or state.is_update or state.is_delete
    )
    if _valid_ontology(oid) and (model_write or text_write):
        result = state.invoke_statement()
        _invalidate_bound(state.session, oid)
        version = _BOUND_VERSION.get(oid, 0)
        codes = state.session.connection().execute(_BOUND_SQL, {"ontology_id": oid}).scalars()
        _store_bound(state.session, oid, codes, version)
        return result


@event.listens_for(Session, "after_transaction_end")
def _clear_bound_on_end(session, transaction):
    if transaction.parent is None:
        session.info.pop("governed_binding", None)
        session.info.pop("governed_loaded", None)
        session.info.pop("governed_dynamic", None)
        session.info.pop("governed_dynamic_blocked", None)
        session.info.pop("governed_connection", None)
        session.info.pop("governed_dirty", None)
        # No derived projection/relations from a completed transaction may be
        # resurrected by the next transaction's after_begin code-only snapshot.
        for key in ("governance_relations", "governance_columns", "supplementary_bindings",
                    "supplementary_invalid", "mirror_composition_issues", "object_compositions", "composition_templates",
                    "composition_local_sources", "composition_source_scopes", "composition_versions",
                    "mirror_gaps", "title_columns"):
            session.info.pop(key, None)


@event.listens_for(Session, "after_commit")
def _invalidate_bound_on_commit(session):
    oid = session.info.get("ontology_id")
    if _valid_ontology(oid) and session.info.get("governed_dirty"):
        current = _bound_current(session, oid)
        _invalidate_bound(session, oid)
        hit = session.info.get("governed_binding")
        if current:
            _store_bound(session, oid, hit[1])
        else:
            session.info.pop("governed_binding", None)


@event.listens_for(Session, "after_soft_rollback")
def _reload_bound_on_rollback(session, transaction):
    oid = session.info.get("ontology_id")
    if transaction.parent is not None and session.is_active and _valid_ontology(oid):
        session.info.pop("governed_loaded", None)
        session.info.pop("governed_dynamic", None)
        session.info.pop("governance_relations", None)
        session.info.pop("governance_columns", None)
        if session.info.get("governed_dirty"):
            _invalidate_bound(session, oid)
        connection = session.info.get("governed_connection")
        if connection is None:
            session.info.pop("governed_binding", None)
            return
        try:
            version = _BOUND_VERSION.get(oid, 0)
            codes = connection.execute(_BOUND_SQL, {"ontology_id": oid}).scalars()
            _store_bound(session, oid, codes, version)
        except InvalidRequestError:
            session.info.pop("governed_binding", None)


def unrestricted_tables() -> frozenset[str]:
    return frozenset(_UNRESTRICTED)


_PG = _pg_asyncpg.dialect()


def compile_predicate(g: GovernedTable, expr: dict | None, user_attrs: dict[str, Any]) -> Predicate | None:
    """行级表达式 → 谓词 (sql, params)，占位符 $n（和 exec_driver_sql 一致）。None = 不限制。"""
    from app.common.row_filter import is_deny_all

    if expr is None and g.inherit is None:
        return None
    if expr is not None and is_deny_all(expr):
        return DENY
    cond = _condition(g, expr, user_attrs)
    compiled = (
        select(1)
        .select_from(g.table)
        .where(cond)
        .compile(dialect=_PG, compile_kwargs={"render_postcompile": True})
    )
    where = sqlglot.parse_one(str(compiled), read=DIALECT).args["where"].this
    names: Sequence[str] = compiled.positiontup or ()
    return where.sql(dialect=DIALECT), [compiled.params[n] for n in names]


def scope_expr(g: GovernedTable, scopes: Sequence[dict[str, Any]]) -> dict | None:
    """前端 RowScope 列表 {prop, op, values} → 行级表达式（多条之间 OR）。

    属性名按 field_of_prop 换成字段，取值按 value_alias 换名（不在表里的原样保留）；
    多条范围 OR **[推断]**（static-api §1.5@master 443c009 / roles.ts:114：同一角色多条也 OR；
    mock 里没有这种角色）。
    **没映射的属性 / 非正向 op → 这条是 DENY_ALL**（宁严勿宽，绝不忽略成「不限制」）：
    OR 里它不贡献行，全都这样 → DENY_ALL。
    空列表 → None（不限制）。多个角色用 effective_expr 合并。
    """
    from app.common.row_filter import DENY_ALL, combine_or, from_row_scope, valid_row_scope

    parts: list[dict] = []
    for sc in scopes:
        # 组织规则（admin/org_scope）：field 由本体的组织列配置给出，必须是本表白名单列，否则拒绝。
        if isinstance(sc, dict) and sc.get("prop") == ORG_PROP:
            field = sc.get("field")
            if isinstance(field, str) and field in g.columns and valid_row_scope(sc):
                parts.append(from_row_scope({**sc, "prop": field}))
            else:
                parts.append(dict(DENY_ALL))
            continue
        # 先查结构（prop 可能是列表等不可哈希的值，不能直接拿去查 field_of_prop）
        if valid_row_scope(sc) and sc["prop"] not in g.field_of_prop and "." in sc["prop"]:
            from app.common.relation_resolver import resolve_path
            try:
                resolve_path(g.links, sc["prop"])
                parts.append(from_row_scope(sc))
            except AppError:
                parts.append(dict(DENY_ALL))
            continue
        if not valid_row_scope(sc) or sc["prop"] not in g.field_of_prop:
            parts.append(dict(DENY_ALL))
            continue
        prop = sc["prop"]
        alias = g.value_alias.get(prop, {})
        parts.append(
            from_row_scope({**sc, "values": [alias.get(v, v) for v in sc["values"]]}, g.field_of_prop)
        )
    if not parts:
        return None
    return combine_or(parts)


def scope_expr_for_object(object_type: str, scopes: Sequence[dict[str, Any]], *, governed=None) -> dict | None:
    """按对象类型找受控表再 scope_expr。

    对象类型没有登记受控表（一期的会员、库存快照）且配了范围 → DENY_ALL。
    """
    from app.common.row_filter import DENY_ALL

    registry = _GOVERNED if governed is None else governed
    candidates = [t for t in registry.values() if t.object_type == object_type]
    matches = [t for t in candidates if t.inherit is None]
    if not matches and len(candidates) == 1:
        matches = candidates  # Existing standalone inherited tables keep their own scope contract.
    if len(matches) != 1:
        return dict(DENY_ALL) if scopes else None
    return scope_expr(matches[0], scopes)


@dataclass(frozen=True)
class RoleAccess:
    """用户的一个角色在某个对象上的权限（PDE 的 row_filter 从角色表组装）。"""

    view: bool  # 该角色对该对象有查看权（roles.ts objs[].view）
    default_deny: bool = False  # roles.ts Role.defaultDeny
    scopes: tuple[dict[str, Any], ...] = ()  # 该角色在**该对象**上的 RowScope {prop, op, values}


def effective_expr(object_type: str, roles: Sequence[RoleAccess], *, governed=None) -> dict | None:
    """一个用户在某对象上的有效行级表达式。

    照前端 effectiveAccess（roles.ts:110-117，static-api §1.5@master 443c009）：

    1. 只算 granted 角色：有查看权，且不是「defaultDeny 又没配该对象范围」（roles.ts:110）；没有 → DENY_ALL；
    2. granted 里任一角色没配该对象范围 → None（不限制）；
    3. 否则 granted 角色的全部范围摊平后 OR（角色内、角色间都 OR，角色内 [推断]，
       static-api §1.5@master 443c009）；
       映射不了的范围不贡献行，全都映射不了 → DENY_ALL。
    """
    from app.common.row_filter import DENY_ALL

    granted = [r for r in roles if r.view and not (r.default_deny and not r.scopes)]
    if not granted:
        return dict(DENY_ALL)
    if any(not r.scopes for r in granted):
        return None
    return scope_expr_for_object(object_type, [sc for r in granted for sc in r.scopes], governed=governed)


_ALIAS_PREFIX = "_rf_"


def _condition(g: GovernedTable, expr: dict | None, user_attrs: dict[str, Any]) -> ColumnElement[bool]:
    from app.common.row_filter import to_sql

    via = g.inherit
    if via is None:
        return true() if expr is None else to_sql(expr, g.columns, user_attrs, g.links)
    parent = via.parent
    alias = parent.table.alias(_ALIAS_PREFIX + parent.name)
    inner = ClauseAdapter(alias).traverse(_condition(parent, expr, user_attrs))
    key = alias.c[via.parent_key.key]
    conditions = [key == via.local, inner]
    local_table = getattr(via.local, "table", None)
    if local_table is not None and g.scope_column in local_table.c and parent.scope_column in alias.c:
        conditions.append(alias.c[parent.scope_column] == local_table.c[g.scope_column])
    return exists(select(1).select_from(alias).where(*conditions))


async def row_filters_for(user: Any, session: Any = None) -> dict[str, Predicate | None]:
    from app.common.auth import row_filter

    if session is not None:
        session.info["composition_viewer"] = user
        await ensure_governed_tables(session)
        from app.modules.data.object_composition import scope_compositions
        await scope_compositions(session, user)
    ontology_id = getattr(user, "ontology_id", None)
    governed = governed_tables(ontology_id, session) if _valid_ontology(ontology_id) else {}
    if not governed and _valid_ontology(ontology_id):
        # A concurrent CDC/mirror publish may have bumped the binding version after
        # ensure_governed_tables ran. Reload once before failing the query.
        await load_governed_tables(session)
        governed = governed_tables(ontology_id, session)
    if not governed:
        raise SqlRejected("当前本体工作空间尚未绑定可执行的受控数据源")
    out: dict[str, Predicate | None] = {}
    for name, g in governed.items():
        pred = compile_predicate(g, await row_filter(user, g.scope_object_type), user.attrs)
        clause, values = pred if pred is not None else ("TRUE", [])
        table_name = _sql_name(name).sql(dialect=DIALECT)
        scope_name = _sql_name(g.scope_column).sql(dialect=DIALECT)
        out[name] = (f"({clause}) AND {table_name}.{scope_name} = ${len(values) + 1}", [*values, ontology_id])
    return out


async def run_guarded(
    conn: Any, sql: str, user: Any, allowed: frozenset[str] = frozenset(), *, session: Any = None
) -> Any:
    """校验 + 注入行级条件 + 执行。

    conn = 只读引擎的 AsyncConnection（`get_qa_readonly_engine().connect()`）。
    """
    if allowed or unrestricted_tables():
        raise SqlRejected("物理表必须登记工作空间绑定，不能绕过本体边界")
    filters = await row_filters_for(user, session)
    bound = governed_tables(getattr(user, "ontology_id", None), session)
    tree = assert_single_select(sql)
    normalize_read_identifiers(tree, bound)
    from app.modules.governance.query_guard import check_sql
    await check_sql(session, user, tree, bound)
    sources = {table.name for table in _real_tables(tree)}
    native = [bound[name] for name in sources if name in bound and bound[name].storage_kind == 'elasticsearch']
    if native:
        if len(sources) != 1 or len(native) != 1:
            from app.modules.data.elasticsearch_native import unsupported
            raise unsupported('Elasticsearch 原生查询不能与其他索引或数据库进行 JOIN')
        from app.modules.data.elasticsearch_native import run_guarded as run_native
        return await run_native(session, user, tree, native[0])
    for scope in traverse_scope(tree):
        sources = {alias: source for alias, (_, source) in scope.selected_sources.items() if isinstance(source, exp.Table)}
        for alias, source in sources.items():
            child = bound.get(source.name)
            if not child or not child.inherit or child.object_type != child.inherit.parent.object_type:
                continue
            parents = [a for a, t in sources.items() if t.name == child.inherit.parent.name]
            if len(parents) != 1:
                raise SqlRejected("补充表必须与唯一主表按配置关联")
            expected = {(alias, child.inherit.local.key), (parents[0], child.inherit.parent_key.key)}
            spec = (session.info.get("supplementary_bindings", {}).get(child.object_type) or ({}, None))[0]
            visible = set(spec.get("fields", {}).values())
            joins = scope.expression.args.get("joins") or []
            valid = False
            allowed_join_terms = set()
            for join in joins:
                terms, pending = [], [join.args.get("on")]
                while pending:
                    on = pending.pop()
                    if isinstance(on, exp.Paren):
                        pending.append(on.this)
                    elif isinstance(on, exp.And):
                        pending.extend((on.this, on.expression))
                    else:
                        terms.append(on)
                for term in terms:
                    if isinstance(term, exp.EQ) and isinstance(term.this, exp.Column) and isinstance(term.expression, exp.Column):
                        if {(term.this.table, term.this.name), (term.expression.table, term.expression.name)} == expected:
                            valid = True
                            allowed_join_terms.add(id(term))
            if not valid:
                raise SqlRejected("补充表必须按已批准字段进行等值关联")
            for column in scope.columns:
                if column.table == alias and column.name == child.scope_column:
                    raise SqlRejected("不能读取补充表系统字段")
                if column.name == child.inherit.local.key and column.name not in visible and column.table in ("", alias):
                    if not isinstance(column.parent, exp.EQ) or id(column.parent) not in allowed_join_terms:
                        raise SqlRejected("关联字段仅可用于已批准的连接条件")
            for star in scope.expression.selects:
                if isinstance(star, exp.Star) or (isinstance(star, exp.Column) and isinstance(star.this, exp.Star) and star.table == alias):
                    raise SqlRejected("补充表查询必须明确投影字段")
    projections = {name: g.projection for name, g in bound.items() if g.projection is not None}
    relations = {name: g.source_sql for name, g in bound.items() if g.source_sql}
    final, params = inject_row_filters(tree.sql(dialect=DIALECT), filters, projections=projections, relations=relations)
    sources = {t.name for t in _real_tables(tree)}
    read_sources = [dict(bound[name].source_metadata or {
        'objectType': bound[name].object_type, 'table': name, 'sourceType': 'PostgreSQL', 'readMode': 'sql',
    }) for name in sorted(sources) if name in bound]
    from app.modules.data.external_mirror import validate_read_snapshot
    from app.modules.qa.readonly import local_read

    async with local_read(session, conn) as reader:
        await validate_read_snapshot(session, [g.source_metadata for g in bound.values() if g.source_metadata])
        result = await reader.exec_driver_sql(final, tuple(params))
        from app.common.source_read import record
        from app.core.clock import now
        from app.core.schema import _fmt_dt_seconds

        read_at = _fmt_dt_seconds(now())
        record(session, [{**source, 'readAt': read_at} for source in read_sources])
        return result
