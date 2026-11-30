"""Authorized single-index SQL reads, translated to Elasticsearch without a local copy."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlglot
from sqlalchemy import Column, MetaData, Table, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData
from sqlalchemy.orm import selectinload
from sqlglot import exp

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.core.config import get_settings
from app.modules.data import elasticsearch_source as es
from app.modules.data.models import Datasource, DsType, ExternalReadBinding
from app.modules.static.models import ObjectStatus, ObjectType

MAX_RESULT = 10001
MAX_BUCKETS = 50000
PAGE_SIZE = 500


def unsupported(message='此查询不能安全下推到单个 Elasticsearch 索引；请简化查询', *, details=None):
    return AppError(message, code='ES_QUERY_UNSUPPORTED', status_code=422, details=details)


def binding_issue(obj, binding, source):
    from app.modules.qa.object_source import primary_property
    if not obj or obj.status != ObjectStatus.published or not binding or not source:
        return '对象尚未发布或尚未配置读取授权'
    if source.type.value != 'Elasticsearch' or binding.datasource_code != source.code or obj.datasource_name not in (source.code, source.name):
        return '对象来源与 Elasticsearch 读取授权不一致'
    if binding.schema_name != es.SCHEMA or not es.valid_index(binding.table_name) or obj.source_table != f'{es.SCHEMA}.{binding.table_name}':
        return 'Elasticsearch 读取授权必须绑定一个精确索引'
    primary = primary_property(obj)
    props = {p.source_column for p in obj.properties if not p.is_sensitive and p.visibility != 'hidden' and not p.transform}
    if (not primary or primary.source_column != '_id' or '_id' not in (binding.read_columns or [])
            or not set(binding.read_columns or []) <= props):
        return 'Elasticsearch 必须以 _id 为公开主键，授权字段必须来自公开对象映射'
    return None


async def governed_sources(session, oid, taken_names, taken_objects):
    from app.common.sql_guard import GovernedTable
    from app.modules.data.external_mirror import _logical_name
    from app.modules.qa.object_source import TYPES
    rows = list(await session.execute(
        select(ObjectType, ExternalReadBinding, Datasource)
        .outerjoin(ExternalReadBinding, (ExternalReadBinding.object_code == ObjectType.code) & (ExternalReadBinding.ontology_id == oid))
        .join(Datasource, or_(Datasource.code == ObjectType.datasource_name, Datasource.name == ObjectType.datasource_name)
              & (Datasource.ontology_id == oid))
        .where(ObjectType.ontology_id == oid, Datasource.type == DsType.elasticsearch)
        .options(selectinload(ObjectType.properties))
        .execution_options(populate_existing=True)
    ))
    from collections import Counter
    identities = Counter(obj.code for obj, _, _ in rows)
    result, blocked = {}, set()
    for obj, binding, source in rows:
        blocked.add(obj.code)
        name = _logical_name(obj.code, set(taken_names) | set(result))
        if identities[obj.code] != 1 or obj.code in taken_objects or not name or binding_issue(obj, binding, source):
            continue
        props = [p for p in obj.properties if p.source_column in binding.read_columns and p.data_type in TYPES
                 and not p.is_sensitive and p.visibility != 'hidden' and not p.transform]
        columns = {p.source_column: p for p in props}
        if set(columns) != set(binding.read_columns):
            continue
        table = Table(name, MetaData(), *(Column(c, TYPES[p.data_type](), comment=p.display_name) for c, p in columns.items()))
        table.info['elasticsearch'] = {'datasource': source.code, 'index': binding.table_name,
                                       'object': obj.code, 'bindingVersion': binding.lock_version}
        metadata = {'mode': 'native', 'readMode': 'native', 'sourceType': 'Elasticsearch',
                    'objectType': obj.code, 'datasourceId': source.code, 'index': binding.table_name,
                    'bindingVersion': binding.lock_version}
        result[name] = GovernedTable(table, obj.code, {c: table.c[c] for c in columns}, ontology_id=oid,
            field_of_prop={p.display_name: p.source_column for p in props if p.display_name},
            projection=frozenset(columns), aliases=(obj.code,), row_identity='_id', storage_kind='elasticsearch',
            source_metadata=metadata, write_columns=frozenset())
    return result, blocked


async def source_context(session, governed):
    from app.modules.data.governed_router import external_source_config
    oid = require_ontology_id(session)
    spec = governed.table.info.get('elasticsearch') or {}
    obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == governed.object_type)
                               .options(selectinload(ObjectType.properties)).execution_options(populate_existing=True))
    binding = await session.scalar(select(ExternalReadBinding).where(ExternalReadBinding.ontology_id == oid,
        ExternalReadBinding.object_code == governed.object_type).execution_options(populate_existing=True))
    source = await session.scalar(select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == spec.get('datasource'))
                                  .execution_options(populate_existing=True))
    issue = binding_issue(obj, binding, source)
    if issue or binding.lock_version != spec.get('bindingVersion') or set(binding.read_columns) != set(governed.projection):
        raise AppError(issue or '读取授权已变化，请刷新后重试', code='ES_BINDING_UNAVAILABLE', status_code=409)
    cfg = external_source_config(source)
    specs = await es.field_specs(cfg, binding.table_name)
    if not set(binding.read_columns) <= specs.keys():
        raise AppError('索引字段已变化，请重新核对对象映射与读取授权', code='ES_MAPPING_CHANGED', status_code=409)
    for prop in obj.properties:
        if prop.source_column in binding.read_columns and prop.data_type not in (specs[prop.source_column]['kind'],
                'enum' if specs[prop.source_column]['kind'] == 'string' else specs[prop.source_column]['kind'],
                'int' if specs[prop.source_column]['kind'] == 'integer' else specs[prop.source_column]['kind']):
            raise AppError('索引字段类型与对象映射不一致，请重新核对定义', code='ES_MAPPING_CHANGED', status_code=409)
    return cfg, binding.table_name, specs


class NativeSource:
    is_dm = False
    is_elasticsearch = True

    def __init__(self, session, governed, columns):
        self.session, self.governed = session, governed
        self.table, self.columns, self.id_column = governed.table, columns, '_id'
        self.datasource, self.ontology_id = governed.table.info['elasticsearch']['datasource'], governed.ontology_id
        self.url = ('elasticsearch', self.datasource, governed.table.info['elasticsearch']['index'])
        self.source_metadata = dict(governed.source_metadata)

    @asynccontextmanager
    async def read(self):
        async with source_snapshot(self.session, self.governed) as context:
            reader = NativeSource(self.session, self.governed, self.columns)
            reader.snapshot_context = context
            try:
                yield reader
            finally:
                self.source_metadata = reader.source_metadata

    async def execute(self, statement):
        result = await execute(self.session, self.governed, self._statement_tree(statement),
                               snapshot_context=getattr(self, 'snapshot_context', None))
        self._observe_read()
        return result

    def _statement_tree(self, statement):
        if not getattr(statement, 'is_select', False):
            raise unsupported('Elasticsearch 原生读取仅接受受控 SELECT')
        # sqlglot consumes literal SQL directly, before any DBAPI percent interpolation.
        dialect = postgresql.dialect(paramstyle='named')
        dialect._backslash_escapes = False  # Match PostgreSQL standard_conforming_strings when parsing literal SQL.
        sql = str(statement.compile(dialect=dialect, compile_kwargs={'literal_binds': True}))
        return sqlglot.parse_one(sql, read='postgres')

    def _observe_read(self):
        sources = getattr(self.session, 'info', {}).get('last_guarded_sources') or []
        if sources:
            self.source_metadata = dict(sources[0])

    async def stream_rows(self, statement, size):
        """Read one authorized projection to EOF using a forward cursor in the existing PIT."""
        cfg, specs, snapshot = self.snapshot_context
        plan = Plan(self.governed, specs, self._statement_tree(statement))
        if any(plan.tree.args.get(key) is not None for key in ('limit', 'offset', 'group')):
            raise unsupported('联邦来源明细读取的分页和聚合由联邦引擎执行')
        selected, columns, _, request = _document_projection(plan)
        request.update(size=size, track_total_hits=False)
        keys = [label for label, _, _ in selected]
        budget = max(0.001, get_settings().qa_statement_timeout_ms / 1000)
        try:
            async with asyncio.timeout(budget):
                await _validate_single_values(cfg, snapshot, plan, plan.where)
            recorded = False
            while True:
                async with asyncio.timeout(budget):
                    page = await _search(cfg, snapshot, request)
                hits = page['hits']['hits']
                if not recorded:
                    _record_snapshot(self.session, self.governed, snapshot)
                    self._observe_read()
                    recorded = True
                if hits:
                    yield [dict(zip(keys, row, strict=True)) for row in _document_values(hits, plan, selected, columns)]
                if len(hits) < size:
                    break
                request = {**request, 'search_after': hits[-1]['sort']}
        except TimeoutError:
            raise AppError('Elasticsearch 来源批次超时，请缩小筛选范围', code='ES_QUERY_TIMEOUT', status_code=504) from None
        except es.ElasticsearchError as exc:
            raise AppError(str(exc), code='ES_READ_FAILED', status_code=503) from None


async def close_snapshot(cfg, snapshot):
    try:
        async with asyncio.timeout(1):
            await es.close_snapshot(cfg, snapshot)
    except (es.ElasticsearchError, TimeoutError):
        pass  # PIT expires automatically; do not hide the original read failure.


@asynccontextmanager
async def source_snapshot(session, governed):
    from app.core.clock import now
    from app.core.schema import _fmt_dt_seconds

    try:
        async with asyncio.timeout(max(0.001, get_settings().qa_statement_timeout_ms / 1000)):
            cfg, index, specs = await source_context(session, governed)
    except TimeoutError:
        raise AppError('Elasticsearch 查询超过本体问数执行时限，请缩小筛选范围或分页窗口',
                       code='ES_QUERY_TIMEOUT', status_code=504) from None
    except es.ElasticsearchError:
        raise AppError('ES来源快照无法建立，请检查连接后重试', code='ES_READ_FAILED', status_code=503) from None
    stack = session.info.get('local_read_stack')
    cache = session.info.setdefault('es_read_snapshots', {}) if stack is not None else {}
    spec = governed.table.info['elasticsearch']
    key = (governed.ontology_id, spec['datasource'], index)
    context = cache.get(key)
    if context is None:
        try:
            async with asyncio.timeout(max(0.001, get_settings().qa_statement_timeout_ms / 1000)):
                snapshot = {'pitId': await es.open_snapshot(cfg, index)}
        except TimeoutError:
            raise AppError('Elasticsearch 查询超过本体问数执行时限，请缩小筛选范围或分页窗口',
                           code='ES_QUERY_TIMEOUT', status_code=504) from None
        except es.ElasticsearchError:
            raise AppError('ES来源快照无法建立，请检查连接后重试', code='ES_READ_FAILED', status_code=503) from None
        snapshot['readSnapshotId'] = uuid4().hex
        snapshot['snapshotStartedAt'] = _fmt_dt_seconds(now())
        context = cfg, specs, snapshot
        if stack is not None:
            cache[key] = context
            stack.push_async_callback(close_snapshot, cfg, snapshot)
    else:
        # Recheck bindings/mappings on each step; never silently open a new PIT mid-query.
        if context[0] != cfg or context[1] != specs:
            raise AppError('同一次查询中ES字段定义已变化，请重新查询', code='ES_MAPPING_CHANGED', status_code=409)
    try:
        yield context
    finally:
        if stack is None:
            await close_snapshot(context[0], context[2])


def _number(node, default=0):
    if node is None:
        return default
    options = node.args.get('limit_options')
    if options is not None and (options.args.get('percent') or options.args.get('with_ties')):
        raise unsupported('原生分页不支持 PERCENT 或 WITH TIES')
    if isinstance(node, exp.Fetch):
        value = node.args.get('count')
        if value is None:
            return 1
    else:
        value = node.expression if isinstance(node, (exp.Limit, exp.Offset)) else node
    if not isinstance(value, exp.Literal) or value.is_string or not str(value.this).isdigit():
        raise unsupported('LIMIT 与 OFFSET 必须为非负整数')
    number = int(value.this)
    if isinstance(node, exp.Fetch) and number == 0:
        raise unsupported('FETCH 行数必须为正整数')
    return number


def _from(tree):
    source = tree.args.get('from_') or tree.args.get('from')
    return source.this if source is not None else None


def flatten(tree):
    """Unwrap generated result/count/facet wrappers; never execute a derived join locally."""
    tree = tree.copy()
    while isinstance(tree, exp.Select) and isinstance(_from(tree), exp.Subquery):
        if tree.args.get('joins') or tree.args.get('with_'):
            raise unsupported()
        child = _from(tree).this.copy()
        if not isinstance(child, exp.Select):
            raise unsupported()
        if len(tree.selects) == 1 and isinstance(tree.selects[0], exp.Star) and not any(tree.args.get(k) for k in ('where', 'group', 'order', 'having', 'distinct', 'offset')):
            limit = min(_number(tree.args.get('limit'), MAX_RESULT), _number(child.args.get('limit'), MAX_RESULT))
            child.set('limit', exp.Limit(expression=exp.Literal.number(limit)))
            tree = child
            continue
        if any(child.args.get(k) for k in ('group', 'having', 'limit', 'offset', 'distinct', 'joins')) or any(isinstance(n, exp.AggFunc) for n in child.walk()):
            raise unsupported('不支持聚合结果的二次聚合或分页子查询')
        aliases = {}
        for item in child.selects:
            if isinstance(item, exp.Star):
                continue
            aliases[item.alias_or_name] = item.this if isinstance(item, exp.Alias) else item
        qualifier = _from(tree).alias
        for key, value in list(tree.args.items()):
            if key in ('from', 'from_'):
                continue
            for expression in value if isinstance(value, list) else [value]:
                if isinstance(expression, exp.Expression):
                    for node in list(expression.find_all(exp.Column)):
                        if node.table in ('', qualifier) and node.name in aliases:
                            node.replace(aliases[node.name].copy())
        tree.set('from_', child.args.get('from_') or child.args.get('from'))
        outer_where = tree.args.get('where')
        inner_where = child.args.get('where')
        if inner_where is not None:
            tree.set('where', exp.Where(this=exp.and_(inner_where.this, outer_where.this) if outer_where else inner_where.this.copy()))
    return tree


def _all(queries):
    return {'bool': {'filter': queries}} if queries else {'match_all': {}}


def _any(queries):
    return {'bool': {'should': queries, 'minimum_should_match': 1}} if queries else {'match_none': {}}


def _not(query):
    return {'bool': {'must_not': [query]}}


async def _search(cfg, snapshot, body):
    data = await es.search(cfg, None, {**body, 'pit': {'id': snapshot['pitId'], 'keep_alive': '2m'}})
    snapshot['pitId'] = data.get('pit_id') or snapshot['pitId']
    return data


class Plan:
    def __init__(self, governed, specs, tree):
        self.governed, self.specs, self.tree = governed, specs, flatten(tree)
        self.operands = set()
        tree = self.tree
        if (not isinstance(tree, exp.Select) or tree.args.get('joins') or tree.args.get('with_')
                or tree.args.get('having') or tree.args.get('distinct') or tree.args.get('qualify')
                or any(isinstance(n, (exp.Window, exp.Union, exp.Intersect, exp.Except)) for n in tree.walk())):
            raise unsupported('Elasticsearch 原生查询不支持 JOIN、CTE、窗口或集合运算')
        tables = list(tree.find_all(exp.Table))
        if len(tables) != 1 or tables[0].name != governed.name or not isinstance(_from(tree), exp.Table):
            raise unsupported('Elasticsearch 原生查询只能读取一个已授权索引，不能跨来源关联')
        self.qualifiers = {'', governed.name, tables[0].alias_or_name}
        self.limit = min(_number(tree.args.get('limit'), MAX_RESULT), MAX_RESULT)
        self.offset = _number(tree.args.get('offset'))
        self.where = self.predicate(tree.args['where'].this)[0] if tree.args.get('where') else {'match_all': {}}

    def column(self, node, *, exact=False):
        if (not isinstance(node, exp.Column) or node.table not in self.qualifiers or node.name not in self.governed.projection
                or node.catalog or node.db not in ('', 'public')):
            raise unsupported('查询字段不在当前对象的读取授权内')
        spec = self.specs[node.name]
        if exact:
            if spec.get('json') or not spec.get('exact'):
                reason = spec.get('exactUnavailableReason') or '没有可精确过滤或聚合的标量映射'
                raise unsupported(f'字段 {node.name}：{reason}；仍可读取原值')
            self.operands.add(node.name)
        return node.name, spec

    def value(self, node):
        if isinstance(node, exp.Paren):
            return self.value(node.this)
        if type(node) is exp.Cast and not list(node.this.find_all(exp.Column)):
            value = self.value(node.this)
            target = node.args['to'].sql(dialect='postgres').upper()
            if target in ('TEXT', 'VARCHAR', 'BOOLEAN', 'SMALLINT', 'INT', 'INTEGER', 'BIGINT', 'DATE'):
                if value is None:
                    return None
                if target in ('TEXT', 'VARCHAR') and type(value) is str:
                    return value
                if target == 'BOOLEAN' and type(value) is bool:
                    return value
                bounds = {'SMALLINT': (-(2 ** 15), 2 ** 15), 'INT': (-(2 ** 31), 2 ** 31),
                          'INTEGER': (-(2 ** 31), 2 ** 31), 'BIGINT': (-(2 ** 63), 2 ** 63)}
                if target in bounds and type(value) is int and bounds[target][0] <= value < bounds[target][1]:
                    return value
                if target == 'DATE' and type(value) is str:
                    try:
                        if date.fromisoformat(value).isoformat() == value:
                            return value
                    except ValueError:
                        pass
            raise unsupported('该常量 CAST 无法保证 SQL 类型转换语义，请使用明确类型的原始常量')
        if isinstance(node, exp.Literal):
            if node.is_string:
                return node.this
            return float(node.this) if any(c in str(node.this).lower() for c in '.e') else int(node.this)
        if isinstance(node, exp.Neg):
            return -self.value(node.this)
        if isinstance(node, exp.Boolean):
            return bool(node.this)
        if isinstance(node, exp.Null):
            return None
        raise unsupported('原生过滤只支持标量常量，不支持字段间运算或任意表达式')

    def exists(self, name, spec):
        return {'match_all': {}} if name == '_id' else {'exists': {'field': spec['exact']}}

    def predicate(self, node):
        if isinstance(node, exp.Paren):
            return self.predicate(node.this)
        if isinstance(node, exp.Boolean):
            return ({'match_all': {}}, {'match_none': {}}) if node.this else ({'match_none': {}}, {'match_all': {}})
        if isinstance(node, exp.Not):
            yes, no = self.predicate(node.this)
            return no, yes
        if isinstance(node, (exp.And, exp.Or)):
            left, right = self.predicate(node.this), self.predicate(node.expression)
            return (_all([left[0], right[0]]), _any([left[1], right[1]])) if isinstance(node, exp.And) else (_any([left[0], right[0]]), _all([left[1], right[1]]))
        if isinstance(node, exp.Escape):
            if self.value(node.expression) != '\\':
                raise unsupported('LIKE 仅支持默认反斜杠转义')
            return self.predicate(node.this)
        left = node.this
        if isinstance(left, (exp.Literal, exp.Boolean, exp.Null)) and isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
            a, b = self.value(left), self.value(node.expression)
            if a is None or b is None:
                return {'match_none': {}}, {'match_none': {}}
            operations = {exp.EQ: lambda: a == b, exp.NEQ: lambda: a != b, exp.GT: lambda: a > b,
                          exp.GTE: lambda: a >= b, exp.LT: lambda: a < b, exp.LTE: lambda: a <= b}
            try:
                answer = operations[type(node)]()
            except TypeError:
                raise unsupported('常量比较的类型不一致') from None
            return self.predicate(exp.Boolean(this=answer))
        if isinstance(left, exp.Cast) and isinstance(node, (exp.Like, exp.ILike)):
            if (type(left) is not exp.Cast or left.args['to'].sql(dialect='postgres').upper() not in ('TEXT', 'VARCHAR')
                    or self.column(left.this, exact=True)[1]['kind'] != 'string'):
                raise unsupported('LIKE 字段 CAST 仅支持文本字段到 TEXT 或无长度 VARCHAR 的无损转换')
            left = left.this
        name, spec = self.column(left, exact=True)
        exists = self.exists(name, spec)
        if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
            missing = _not(exists)
            return (exists, missing) if node.args.get('negate') else (missing, exists)
        if isinstance(node, exp.In):
            if node.args.get('query'):
                raise unsupported('不支持 IN 子查询')
            values = [self.value(n) for n in node.expressions]
            nonnull = [v for v in values if v is not None]
            yes = {'ids': {'values': nonnull}} if name == '_id' else {'terms': {spec['exact']: nonnull}}
            return yes, {'match_none': {}} if None in values else _all([exists, _not(yes)])
        if isinstance(node, exp.Between):
            if name == '_id':
                raise unsupported('_id 仅支持等值读取')
            return self.predicate(exp.And(
                this=exp.GTE(this=left.copy(), expression=node.args['low'].copy()),
                expression=exp.LTE(this=left.copy(), expression=node.args['high'].copy())))
        value = self.value(node.expression)
        if spec['kind'] in ('date', 'timestamp') and isinstance(value, str):
            try:
                value = datetime.fromisoformat(value).isoformat()
            except ValueError:
                raise unsupported('日期过滤值必须是明确的 ISO 日期或时间') from None
        if value is None:
            return {'match_none': {}}, {'match_none': {}}
        if isinstance(node, (exp.EQ, exp.NEQ)):
            yes = {'ids': {'values': [str(value)]}} if name == '_id' else {'term': {spec['exact']: value}}
            no = _all([exists, _not(yes)])
            return (no, yes) if isinstance(node, exp.NEQ) else (yes, no)
        if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            if name == '_id':
                raise unsupported('_id 仅支持等值读取')
            op = {exp.GT: 'gt', exp.GTE: 'gte', exp.LT: 'lt', exp.LTE: 'lte'}[type(node)]
            yes = {'range': {spec['exact']: {op: value}}}
            return yes, _all([exists, _not(yes)])
        if isinstance(node, (exp.Like, exp.ILike)) and isinstance(value, str) and spec['kind'] == 'string' and name != '_id':
            pattern, escaped = '', False
            for char in value:
                if escaped:
                    pattern += '\\' + char if char in '*?\\' else char
                    escaped = False
                elif char == '\\':
                    escaped = True
                else:
                    pattern += {'%': '*', '_': '?', '*': '\\*', '?': '\\?'}.get(char, char)
            if escaped:
                raise unsupported('LIKE 转义不完整')
            yes = {'wildcard': {spec['exact']: {'value': pattern, 'case_insensitive': isinstance(node, exp.ILike)}}}
            return yes, _all([exists, _not(yes)])
        raise unsupported('该过滤表达式尚不能安全下推到 Elasticsearch')

    def group(self, node):
        zone, interval, is_date = 'UTC', None, False
        expression = node
        while True:
            if isinstance(node, exp.Cast) and str(node.args.get('to')).upper() == 'DATE':
                interval, is_date, node = interval or 'day', True, node.this
            elif type(node).__name__ in ('TimestampTrunc', 'DateTrunc'):
                interval = str(node.args.get('unit') or '').strip("'").lower()
                node = node.this
            elif type(node).__name__ == 'AtTimeZone':
                zone, node = self.value(node.args.get('zone')), node.this
            else:
                break
        name, spec = self.column(node, exact=True)
        if name == '_id':
            raise unsupported('_id 不支持分组、排序或聚合')
        if interval:
            if spec['kind'] not in ('date', 'timestamp') or interval not in ('day', 'week', 'month', 'year', 'hour', 'minute'):
                raise unsupported('不支持该日期分组粒度')
            try:
                ZoneInfo(zone)
            except (ValueError, KeyError):
                raise unsupported('日期分组需要有效的 IANA 时区') from None
            return {'date_histogram': {'field': spec['exact'], 'calendar_interval': interval, 'time_zone': zone,
                                       'missing_bucket': True}}, expression.sql(), (zone, is_date)
        return {'terms': {'field': spec['exact'], 'missing_bucket': True}}, expression.sql(), None

    def expression_identity(self, node):
        while isinstance(node, (exp.Alias, exp.Paren)):
            node = node.this
        if isinstance(node, exp.Column):
            name, _ = self.column(node)
            return ('expression', exp.column(name, quoted=True).sql(dialect='postgres'))
        if isinstance(node, exp.AggFunc):
            _, operation, field = self.aggregate(node, '')
            return ('aggregate', operation, field)
        node = node.copy()
        for column in list(node.find_all(exp.Column)):
            name, _ = self.column(column)
            column.replace(exp.column(name, quoted=True))
        return ('expression', node.sql(dialect='postgres'))

    def aggregate(self, node, key):
        if isinstance(node, exp.Count):
            if isinstance(node.this, exp.Star):
                return None, 'count_all', None
            if isinstance(node.this, (exp.Literal, exp.Boolean, exp.Null)):
                if self.value(node.this) is not None:
                    return None, 'count_all', None
                raise unsupported('COUNT(NULL) 尚不支持原生下推，不能按 COUNT(*) 计算')
            if isinstance(node.this, exp.Distinct):
                if len(node.this.expressions) != 1:
                    raise unsupported('COUNT DISTINCT 仅支持一个字段')
                name, spec = self.column(node.this.expressions[0], exact=True)
                if name == '_id':
                    return None, 'count_all', None
                return None, 'distinct', name
            name, spec = self.column(node.this, exact=True)
            return (None, 'count_all', None) if name == '_id' else ({'value_count': {'field': spec['exact']}}, 'count', name)
        operation = {exp.Sum: 'sum', exp.Avg: 'avg', exp.Min: 'min', exp.Max: 'max'}.get(type(node))
        if not operation:
            raise unsupported('原生聚合仅支持 COUNT、COUNT DISTINCT、SUM、AVG、MIN、MAX')
        name, spec = self.column(node.this, exact=True)
        if name == '_id' or spec['kind'] not in ('integer', 'decimal', 'date', 'timestamp') or (operation in ('sum', 'avg') and spec['kind'] in ('date', 'timestamp')):
            raise unsupported('该字段不支持请求的数值或日期聚合')
        return {operation: {'field': spec['exact']}}, operation, name


async def _validate_single_values(cfg, index, plan, query):
    fields = [name for name in plan.operands if name != '_id']
    if not fields:
        return
    validated = index.setdefault('validatedScalarFields', set()) if isinstance(index, dict) else None
    unchecked = [name for name in fields if validated is None or name not in validated]
    if not unchecked:
        return
    # Source inspection stays inside ES; doc values alone hide empty/duplicate-valued arrays.
    runtime = {'__rengu_array_guard': {'type': 'boolean', 'script': {
        'source': 'for (def f : params.fields) { if (params._source[f] instanceof List) { emit(true); return; } } emit(false);',
        'params': {'fields': [plan.specs[name]['path'] for name in unchecked]}}}}
    # Validate the scalar field contract before filtering: NOT/IS NULL can otherwise hide arrays.
    checked = await _search(cfg, index, {'size': 0, 'runtime_mappings': runtime, 'query': {'match_all': {}},
        'aggs': {'invalid_arrays': {'filter': {'term': {'__rengu_array_guard': True}}}}})
    if checked['aggregations']['invalid_arrays']['doc_count']:
        raise unsupported('筛选、排序、分组或聚合字段包含多值数组；不能按 SQL 标量语义计算')
    if validated is not None:
        validated.update(unchecked)


async def _distinct(cfg, index, plan, name, query):
    count, after = 0, None
    while True:
        composite = {'size': PAGE_SIZE, 'sources': [{'v': {'terms': {'field': plan.specs[name]['exact']}}}]}
        if after:
            composite['after'] = after
        result = await _search(cfg, index, {'size': 0, 'query': query, 'aggs': {'distinct_values': {'composite': composite}}})
        group = result['aggregations']['distinct_values']
        count += len(group['buckets'])
        if count > MAX_BUCKETS:
            raise unsupported('精确去重值超过单次查询上限，请缩小筛选范围')
        if not group['buckets'] or not group.get('after_key'):
            return count
        after = group['after_key']


def _document_projection(plan):
    selected = []
    for item in plan.tree.selects:
        if isinstance(item, exp.Star):
            selected.extend((name, name, True) for name in sorted(plan.governed.projection))
        else:
            node = item.this if isinstance(item, exp.Alias) else item
            if isinstance(node, exp.Column):
                name, _ = plan.column(node)
                selected.append((item.alias_or_name or name, name, True))
            elif isinstance(node, (exp.Literal, exp.Boolean, exp.Null)):
                selected.append((item.alias_or_name or node.sql(), plan.value(node), False))
            else:
                raise unsupported('原生明细查询只支持授权字段投影与常量')
    columns = list(dict.fromkeys(value for _, value, column in selected if column))
    sorts = []
    aliases = {item.alias: item.this for item in plan.tree.selects if isinstance(item, exp.Alias)}
    for ordered in (plan.tree.args.get('order') or exp.Order()).expressions:
        node = aliases.get(ordered.this.name, ordered.this) if isinstance(ordered.this, exp.Column) and not ordered.this.table else ordered.this
        name, spec = plan.column(node, exact=True)
        if name == '_id':
            raise unsupported('_id 不支持排序，请使用已映射的可排序字段')
        sorts.append({spec['exact']: {'order': 'desc' if ordered.args.get('desc') else 'asc',
                                     'missing': '_first' if ordered.args.get('nulls_first') else '_last'}})
    source = es.source_projection(plan.specs, columns) or False
    fields = [{'field': plan.specs[c]['path'], 'format': 'strict_date_optional_time_nanos'} for c in columns if plan.specs[c]['kind'] in ('date', 'timestamp')]
    body = {'query': plan.where, 'size': plan.limit, '_source': source, 'sort': [*sorts, '_shard_doc']}
    if fields:
        body['fields'] = fields
    return selected, columns, sorts, body


def _document_values(hits, plan, selected, columns):
    for hit in hits:
        row = es.project_hit(hit, plan.specs, columns)
        yield tuple(row.get(value) if column else value for _, value, column in selected)


async def _rows(cfg, index, plan):
    selected, columns, sorts, body = _document_projection(plan)
    keys = [label for label, _, _ in selected]
    await _validate_single_values(cfg, index, plan, plan.where)
    if not plan.limit:
        return keys, []
    import hashlib
    cursor_key = hashlib.sha256(json.dumps({'query': plan.where, 'sort': sorts}, sort_keys=True, default=str).encode()).hexdigest()
    checkpoints = index.setdefault('documentCursors', {})
    checkpoint = checkpoints.get(cursor_key)
    if plan.offset + plan.limit <= 10000 and not checkpoint:
        result = await _search(cfg, index, {**body, 'from': plan.offset})
        hits = result['hits']['hits']
    else:
        hits, cursor, skipped = [], None, 0
        if checkpoint and checkpoint[0] <= plan.offset:
            skipped, cursor = checkpoint
        while skipped < plan.offset:
            size = min(1000, plan.offset - skipped)
            request = {'query': plan.where, 'size': size, '_source': False, 'sort': [*sorts, '_shard_doc']}
            if cursor:
                request['search_after'] = cursor
            page = await _search(cfg, index, request)
            batch = page['hits']['hits']
            skipped += len(batch)
            if len(batch) < size:
                return keys, []
            cursor = batch[-1]['sort']
        remaining = plan.limit
        while remaining:
            request = {**body, 'size': min(1000, remaining)}
            if cursor:
                request['search_after'] = cursor
            page = await _search(cfg, index, request)
            batch = page['hits']['hits']
            hits.extend(batch)
            remaining -= len(batch)
            if len(batch) < request['size']:
                break
            cursor = batch[-1]['sort']
    if hits:
        checkpoints[cursor_key] = (plan.offset + len(hits), hits[-1]['sort'])
    return keys, list(_document_values(hits, plan, selected, columns))


async def _latest(cfg, snapshot, plan, latest):
    if (not isinstance(latest, dict) or set(latest) != {'key', 'time'} or plan.offset
            or plan.tree.args.get('group') or plan.tree.find(exp.AggFunc)):
        raise unsupported('最新态势只接受明确实体键、时间字段和完整明细投影')
    key, key_spec = plan.column(exp.column(latest['key']), exact=True)
    moment, time_spec = plan.column(exp.column(latest['time']), exact=True)
    if key == '_id' or time_spec['kind'] not in ('date', 'timestamp'):
        raise unsupported('最新态势需要可分组的实体键及真实日期时间字段')
    columns = []
    for selected in plan.tree.selects:
        name, _ = plan.column(selected)
        if name in columns:
            raise unsupported('最新态势不能使用重复或别名投影')
        columns.append(name)
    if key not in columns or moment not in columns:
        raise unsupported('最新态势必须包含实体键和时间字段投影')
    sorts = [{time_spec['exact']: {'order': 'desc'}}]
    for ordered in (plan.tree.args.get('order') or exp.Order()).expressions:
        node = ordered.this
        if isinstance(node, exp.Literal) and not node.is_string and str(node.this).isdigit():
            position = int(node.this) - 1
            if not 0 <= position < len(columns):
                raise unsupported('最新态势排序序号超出真实投影')
            node = exp.column(columns[position])
        name, spec = plan.column(node, exact=True)
        if name not in columns:
            raise unsupported('最新态势排序依据必须是已授权且真实投影的字段')
        if name in (key, moment):
            continue
        if name == '_id':
            raise unsupported('Elasticsearch _id 不支持排序，请明确一个可排序的业务字段')
        sorts.append({spec['exact']: {'order': 'desc' if ordered.args.get('desc') else 'asc',
                                     'missing': '_first' if ordered.args.get('nulls_first') else '_last'}})
    await _validate_single_values(cfg, snapshot, plan, plan.where)
    query = _all([plan.where, {'exists': {'field': time_spec['exact']}}])
    after, rows = None, []
    while True:
        composite = {'size': PAGE_SIZE, 'sources': [{'entity': {'terms': {'field': key_spec['exact']}}}]}
        if after:
            composite['after'] = after
        top_hits = {'size': 2, 'sort': sorts,
                    '_source': es.source_projection(plan.specs, columns)}
        dates = es.date_projection(plan.specs, columns)
        if dates:
            top_hits['docvalue_fields'] = dates
        data = await _search(cfg, snapshot, {'size': 0, 'query': query,
            'aggs': {'entities': {'composite': composite, 'aggs': {'latest_rows': {'top_hits': top_hits}}}}})
        entities = data['aggregations']['entities']
        for bucket in entities['buckets']:
            hits = bucket['latest_rows']['hits']['hits']
            if (not hits or any(not isinstance(hit.get('sort'), list) or len(hit['sort']) < len(sorts) for hit in hits[:2])):
                raise unsupported('最新态势响应没有可验证的时间排序')
            if len(hits) > 1 and hits[0]['sort'][:len(sorts)] == hits[1]['sort'][:len(sorts)] and hits[0]['_id'] != hits[1]['_id']:
                raise AppError('同一实体最大时间及指定排序依据仍并列，请明确额外唯一业务排序字段',
                               code='FEDERATED_LATEST_AMBIGUOUS', status_code=422)
            row = es.project_hit(hits[0], plan.specs, columns)
            rows.append(tuple(row[name] for name in columns))
            if len(rows) > 10000:
                raise AppError('最新态势实体超过10000个，不能截断后关联统计', code='FEDERATED_QUERY_INCOMPLETE', status_code=422)
        if not entities['buckets'] or not entities.get('after_key'):
            return columns, rows
        after = entities['after_key']


async def _aggregates(cfg, index, plan):
    tree = plan.tree
    groups = (tree.args.get('group') or exp.Group()).expressions
    group_specs = [plan.group(node) for node in groups]
    group_identities = [plan.expression_identity(node) for node in groups]
    keys, selections, aggs = [], [], {}
    for i, item in enumerate(tree.selects):
        node = item.this if isinstance(item, exp.Alias) else item
        key = item.alias_or_name or node.sql()
        keys.append(key)
        matches = [j for j, identity in enumerate(group_identities) if identity == plan.expression_identity(node)]
        if matches:
            selections.append(('group', matches[0], None))
        elif isinstance(node, exp.AggFunc):
            agg, operation, field = plan.aggregate(node, f'm{i}')
            selections.append((operation, f'm{i}', field))
            if agg:
                aggs[f'm{i}'] = agg
                if operation not in ('count',):
                    aggs[f'n{i}'] = {'value_count': {'field': plan.specs[field]['exact']}}
        elif isinstance(node, (exp.Literal, exp.Boolean, exp.Null)):
            selections.append(('literal', plan.value(node), None))
        else:
            raise unsupported('每个非聚合投影必须是 GROUP BY 字段')
    if any(operation == 'distinct' for operation, _, _ in selections) and groups:
        raise unsupported('分组内精确 COUNT DISTINCT 尚不可用，请单独按字段去重统计')
    order_specs, metric_orders, order_sequence = [], [], []
    for ordered in (tree.args.get('order') or exp.Order()).expressions:
        node = ordered.this
        if isinstance(node, exp.Column) and not node.table and node.name in keys:
            if keys.count(node.name) != 1:
                raise unsupported('排序输出名称存在歧义，请使用唯一的已投影字段或聚合表达式')
            position = keys.index(node.name)
            expression = tree.selects[position]
            node = expression.this if isinstance(expression, exp.Alias) else expression
        elif isinstance(node, exp.Literal) and not node.is_string:
            position = int(node.this) - 1
            if not 0 <= position < len(tree.selects):
                raise unsupported()
            expression = tree.selects[position]
            node = expression.this if isinstance(expression, exp.Alias) else expression
        identity = plan.expression_identity(node)
        found = next((i for i, group in enumerate(group_identities) if identity == group), None)
        if found is None:
            position = next((i for i, item in enumerate(tree.selects)
                             if identity == plan.expression_identity(item)), None)
            if position is None or selections[position][0] in ('group', 'literal', 'distinct'):
                raise unsupported('分组排序必须引用已投影的聚合值或分组字段', details={
                    'orderExpression': node.sql(dialect='postgres'), 'orderIdentity': list(identity),
                    'projectedExpressions': [{'expression': (item.this if isinstance(item, exp.Alias) else item).sql(dialect='postgres'),
                                              'alias': item.alias, 'identity': list(plan.expression_identity(item))}
                                             for item in tree.selects],
                    'groupExpressions': [node.sql(dialect='postgres') for node in groups],
                })
            metric_orders.append((position, bool(ordered.args.get('desc')), bool(ordered.args.get('nulls_first'))))
            order_sequence.append(('metric', position))
        else:
            order_specs.append((found, 'desc' if ordered.args.get('desc') else 'asc', bool(ordered.args.get('nulls_first'))))
            order_sequence.append(('group', found))
    if metric_orders and order_sequence[0][0] == 'group':
        before_metric = set()
        for kind, position in order_sequence:
            if kind == 'metric':
                break
            before_metric.add(position)
        if len(before_metric) != len(groups):
            raise unsupported('分组字段与聚合值混合排序不能保证精确分页')
        metric_orders = []
    await _validate_single_values(cfg, index, plan, plan.where)

    def unpack(bucket, count, group_keys=None):
        row = []
        for i, (operation, key, field) in enumerate(selections):
            if operation == 'group':
                value = (group_keys or {})[f'g{key}']
                if group_specs[key][2] and value is not None:
                    zone, is_date = group_specs[key][2]
                    moment = datetime.fromtimestamp(value / 1000, ZoneInfo(zone))
                    value = moment.date().isoformat() if is_date else moment.isoformat()
            elif operation == 'literal':
                value = key
            elif operation == 'count_all':
                value = count
            elif operation == 'distinct':
                value = bucket[key]
            else:
                data = bucket[key]
                value = data.get('value_as_string', data.get('value'))
                if operation != 'count' and bucket[f'n{i}']['value'] == 0:
                    value = None
            row.append(value)
        return tuple(row)

    if not groups:
        data = await _search(cfg, index, {'size': 0, 'query': plan.where, 'track_total_hits': True, **({'aggs': aggs} if aggs else {})})
        bucket = data.get('aggregations', {})
        for operation, key, field in selections:
            if operation == 'distinct':
                bucket[key] = await _distinct(cfg, index, plan, field, plan.where)
        total = data['hits']['total']
        count = total['value'] if isinstance(total, dict) else total
        return keys, [unpack(bucket, count)] if plan.offset == 0 and plan.limit else []
    if metric_orders:
        if len(groups) != 1 or len(metric_orders) != 1 or group_specs[0][2] or plan.offset + plan.limit > 10000:
            raise unsupported('按聚合值排序仅支持一个标量分组且结果窗口不超过 10000')
        index_key = group_specs[0][0]['terms']['field']
        position, descending, _ = metric_orders[0]
        operation, metric_key, _ = selections[position]
        sort_key = '_count' if operation == 'count_all' else metric_key
        group_direction = order_specs[0][1] if order_specs else 'asc'
        terms = {'field': index_key, 'size': max(50, plan.offset + plan.limit),
                 'order': [{sort_key: 'desc' if descending else 'asc'}, {'_key': group_direction}],
                 'show_term_doc_count_error': True}
        data = await _search(cfg, index, {'size': 0, 'query': plan.where, 'aggs': {
            'groups': {'terms': terms, 'aggs': aggs},
            'missing': {'filter': _not({'exists': {'field': index_key}}), 'aggs': aggs},
        }})
        result = data['aggregations']['groups']
        if result.get('sum_other_doc_count', 0) and result.get('doc_count_error_upper_bound', -1) != 0:
            raise unsupported('分片聚合无法保证排序结果精确，请按分组字段分页或缩小筛选范围')
        records = [(unpack(bucket, bucket['doc_count'], {'g0': bucket['key']}), bucket['key']) for bucket in result['buckets']]
        missing = data['aggregations']['missing']
        if missing['doc_count']:
            records.append((unpack(missing, missing['doc_count'], {'g0': None}), None))
        for group_index, direction, nulls_first in reversed(order_specs):
            populated = [record for record in records if record[1] is not None]
            nulls = [record for record in records if record[1] is None]
            populated.sort(key=lambda record: record[1], reverse=direction == 'desc')
            records = nulls + populated if nulls_first else populated + nulls
        for position, descending, nulls_first in reversed(metric_orders):
            nonnull = [record for record in records if record[0][position] is not None]
            nulls = [record for record in records if record[0][position] is None]
            nonnull.sort(key=lambda record: record[0][position], reverse=descending)
            records = nulls + nonnull if nulls_first else nonnull + nulls
        return keys, [row for row, _ in records[plan.offset:plan.offset + plan.limit]]
    order = [index for index, _, _ in order_specs] + [i for i in range(len(groups)) if i not in {j for j, _, _ in order_specs}]
    sources = []
    for i in order:
        definition = group_specs[i][0]
        kind = next(iter(definition))
        options = dict(definition[kind])
        direction = next((direction for j, direction, _ in order_specs if j == i), 'asc')
        options['order'] = direction
        options['missing_order'] = 'first' if next((first for j, _, first in order_specs if j == i), False) else 'last'
        sources.append({f'g{i}': {kind: options}})
    after, rows, seen = None, [], 0
    while len(rows) < plan.limit:
        composite = {'size': min(PAGE_SIZE, plan.offset + plan.limit - seen), 'sources': sources}
        if after:
            composite['after'] = after
        data = await _search(cfg, index, {'size': 0, 'query': plan.where, 'aggs': {'groups': {'composite': composite, 'aggs': aggs}}})
        result = data['aggregations']['groups']
        for bucket in result['buckets']:
            if seen >= plan.offset:
                rows.append(unpack(bucket, bucket['doc_count'], bucket['key']))
            seen += 1
        if seen > MAX_BUCKETS:
            raise unsupported('分组分页超过单次查询上限，请缩小筛选范围')
        if not result['buckets'] or not result.get('after_key'):
            break
        after = result['after_key']
    return keys, rows


async def execute(session, governed, tree, predicate=None, *, latest=None, snapshot_context=None):
    if snapshot_context is None:
        async with source_snapshot(session, governed) as context:
            return await execute(session, governed, tree, predicate, latest=latest, snapshot_context=context)
    budget = max(0.001, get_settings().qa_statement_timeout_ms / 1000)
    cfg, specs, snapshot = snapshot_context
    try:
        async with asyncio.timeout(budget):
            tree = flatten(tree)
            if predicate is not None:
                where = tree.args.get('where')
                tree.set('where', exp.Where(this=exp.and_(where.this, predicate) if where else predicate.copy()))
            plan = Plan(governed, specs, tree)
            aggregate = bool(plan.tree.args.get('group')) or any(isinstance(node, exp.AggFunc) for node in plan.tree.walk())
            if latest is not None:
                keys, rows = await _latest(cfg, snapshot, plan, latest)
            else:
                keys, rows = await (_aggregates(cfg, snapshot, plan) if aggregate else _rows(cfg, snapshot, plan))
    except TimeoutError:
        raise AppError('Elasticsearch 查询超过本体问数执行时限，请缩小筛选范围或分页窗口',
                       code='ES_QUERY_TIMEOUT', status_code=504) from None
    except es.ElasticsearchError as exc:
        raise AppError(str(exc), code='ES_READ_FAILED', status_code=503) from None
    _record_snapshot(session, governed, snapshot)
    return IteratorResult(SimpleResultMetaData(keys), iter(rows))


def _record_snapshot(session, governed, snapshot):
    from app.common.source_read import record
    from app.core.clock import now
    from app.core.schema import _fmt_dt_seconds

    record(session, [{**governed.source_metadata, 'readAt': _fmt_dt_seconds(now()),
                      'readSnapshotId': snapshot['readSnapshotId'], 'snapshotStartedAt': snapshot['snapshotStartedAt']}])


async def run_guarded(session, user, tree, governed):
    from app.common.auth import row_filter
    from app.common.sql_guard import _condition
    condition = _condition(governed, await row_filter(user, governed.scope_object_type), user.attrs)
    statement = select(1).select_from(governed.table).where(condition)
    dialect = postgresql.dialect(paramstyle='named')
    dialect._backslash_escapes = False
    predicate = sqlglot.parse_one(str(statement.compile(dialect=dialect, compile_kwargs={'literal_binds': True})), read='postgres').args['where'].this
    latest = session.info.get('federated_native_latest')
    if latest is not None:
        if not isinstance(latest, dict) or latest.get('object') != governed.object_type or set(latest) != {'object', 'key', 'time'}:
            raise unsupported('最新态势执行标记与当前受控对象不一致')
        latest = {key: latest[key] for key in ('key', 'time')}
    result = await execute(session, governed, tree, predicate, latest=latest)
    return result
