"""One-request, relation-driven reads and deterministic bounded result composition."""
import hashlib
import json
import math
import re
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import islice

from sqlglot import exp

from app.common.ontology import require_ontology_id
from app.common.sql_guard import assert_single_select, ensure_governed_tables, governed_tables, normalize_read_identifiers, run_guarded
from app.core.clock import now
from app.core.errors import AppError, Forbidden

MAX_ROWS = 10000
DISPLAY_ROWS = 200
MAX_READS = 12


def invalid(message, code='FEDERATED_QUERY_INVALID'):
    return AppError(message, code=code, status_code=422)


def _text(value, maximum=128):
    return isinstance(value, str) and 0 < len(value) <= maximum and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)


def _key(value):
    if value is None:
        return None
    if type(value) not in (str, int):
        raise invalid('关联键必须是原始文本或整数标量，不能自动转换类型', 'FEDERATED_RELATION_INVALID')
    return type(value).__name__, value


def _declared_key(value, kind):
    if value is None:
        return None
    expected = str if kind in ('string', 'enum') else int if kind in ('int', 'integer') else None
    if expected is None or type(value) is not expected:
        raise invalid('实际关联键类型与本体声明不一致，请修正来源映射；不能隐式转换后关联', 'FEDERATED_RELATION_TYPE_MISMATCH')
    return _key(value)


def _sample(value):
    if isinstance(value, Decimal) and not value.is_finite():
        raise invalid('来源返回了非有限数值，不能作为完整结果', 'FEDERATED_QUERY_INCOMPLETE')
    if isinstance(value, (Decimal, date, datetime)):
        return str(value)
    if value is None or type(value) in (str, int, float, bool):
        if type(value) is float and not math.isfinite(value):
            raise invalid('来源返回了非有限数值，不能作为完整结果', 'FEDERATED_QUERY_INCOMPLETE')
        return value
    raise invalid('来源返回了不支持的值类型')


def _number_value(value):
    if type(value) not in (int, float, Decimal):
        raise invalid('聚合仅接受明确的有限数值')
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise invalid('聚合字段包含非数值，不能隐式转换') from None
    if not number.is_finite():
        raise invalid('聚合字段包含非有限数值')
    return number


def _sort(rows, orders, value_of):
    for field, descending, nulls_first in reversed(orders):
        populated = [row for row in rows if value_of(row, field) is not None]
        missing = [row for row in rows if value_of(row, field) is None]
        try:
            populated.sort(key=lambda row: value_of(row, field), reverse=descending)
        except TypeError:
            raise invalid('排序字段包含不一致的值类型') from None
        rows[:] = missing + populated if nulls_first else populated + missing


def _typed(value, kind):
    if value is None:
        return None
    if kind in ('int', 'integer', 'decimal', 'number'):
        return _number_value(value)
    if kind == 'boolean':
        if type(value) is not bool:
            raise invalid('布尔过滤值必须保持 JSON 布尔类型')
        return value
    if kind in ('timestamp', 'datetime', 'date'):
        from app.core.schema import _tz
        try:
            if kind == 'date':
                return value if type(value) is date else date.fromisoformat(value)
            moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
            return moment if moment.tzinfo else moment.replace(tzinfo=_tz())
        except (TypeError, ValueError):
            raise invalid('日期过滤值必须是明确的 ISO 日期或时间') from None
    if not isinstance(value, str):
        raise invalid('文本过滤值必须保持原始文本类型')
    return value


class Executor:
    def __init__(self, session, conn, user, catalog, on_status=None):
        self.session, self.conn, self.user, self.catalog = session, conn, user, catalog
        self.on_status = on_status
        self.results, self.cache, self.commands = {}, {}, {}
        self.read_count, self.probed_signatures = 0, set()
        self._spool = None

    @property
    def spool(self):
        if self._spool is None:
            from app.modules.qa.query_spool import Spool
            self._spool = Spool()
        return self._spool

    def close(self):
        if self._spool is not None:
            self._spool.close()

    def _object(self, code):
        if not _text(code, 64):
            raise invalid('查询对象必须是目录中的稳定编码')
        obj = self.catalog.get('objects', {}).get(code)
        if not isinstance(obj, dict):
            raise invalid('查询对象不在当前已授权本体目录内')
        return obj

    def _complete_source(self, obj):
        from app.modules.data.external_mirror import mirror_sources

        mirrors = list(mirror_sources([obj['source']]))
        if ((obj['kind'] == 'mirror' and not mirrors)
                or any(source.get('mirrorCompleteness') != 'full' or not source.get('deletionsAligned')
                       or source.get('baselinePending') for source in mirrors)):
            raise invalid('关系型来源镜像尚未完整同步并对齐删除，不能据此完成跨源计算', 'FEDERATED_QUERY_INCOMPLETE')

    def _relation(self, relation_id, left, right, *, direction=None):
        if not _text(relation_id, 64):
            raise invalid('关系必须是目录中的稳定编码', 'FEDERATED_RELATION_INVALID')
        relation = self.catalog.get('relations', {}).get(relation_id)
        if not isinstance(relation, dict):
            raise invalid('关系不存在、尚未授权或导航方向不唯一', 'FEDERATED_RELATION_INVALID')
        if relation.get('from') == relation.get('to') == left == right:
            if direction == 'reverse':
                a, b = relation['cardinality'].split(':')
                return relation, relation['toField'], relation['fromField'], f'{b.strip()} : {a.strip()}'
            return relation, relation['fromField'], relation['toField'], relation['cardinality']
        if (relation['from'], relation['to']) == (left, right):
            return relation, relation['fromField'], relation['toField'], relation['cardinality']
        if (relation['to'], relation['from']) == (left, right):
            a, b = relation['cardinality'].split(':')
            return relation, relation['toField'], relation['fromField'], f'{b.strip()} : {a.strip()}'
        raise invalid('指定关系没有连接这两个步骤对象，不能猜测关联键', 'FEDERATED_RELATION_INVALID')

    def _summary(self, result, *, reused=None):
        summary = {key: result[key] for key in ('id', 'object', 'columns', 'rowCount', 'complete', 'source', 'readAt', 'elapsedMs', 'signature')} | {
            'reused': result['reused'] if reused is None else reused,
            'sample': [{field: _sample(value) for field, value in row.items()} for row in result['rows'][:3]],
            'coverage': 'requested_limit' if result['explicitLimit'] is not None else 'complete_query',
        }
        if result.get('valueCandidates'):
            summary['valueCandidates'] = result['valueCandidates']
            summary['valueCandidateScope'] = 'authorized_object'
        return summary

    def summaries(self):
        return [self._summary(result) for result in self.results.values()]

    def _count_read(self):
        if self.read_count >= MAX_READS:
            raise invalid('一轮最多12次真实来源读取（含空结果取值候选），请缩小问题范围', 'FEDERATED_QUERY_LIMIT')
        self.read_count += 1

    async def validate_catalog(self):
        if getattr(self.user, 'ontology_id', None) != require_ontology_id(self.session):
            raise AppError('查询身份与本体不一致', code='ONTOLOGY_SCOPE_CONFLICT', status_code=403)
        from app.modules.qa.federated_catalog import build_catalog
        fresh = await build_catalog(self.session, self.user,object_codes=self.catalog.get('objectScope'),
                                    metric_codes=self.catalog.get('metricScope'))
        if fresh.get('fingerprint') != self.catalog.get('fingerprint'):
            raise AppError('目录、来源或权限已变化，请重新规划本轮查询', code='FEDERATED_CATALOG_CHANGED', status_code=409)
        self.catalog = fresh
        for result in self.results.values():
            self._complete_source(self._object(result['object']))

    async def _permissions(self, obj, columns):
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity
        permissions = {'filter': set(), 'aggregate': set(), 'aggregateObject': False}
        async def allowed(resources, operation):
            try:
                await enforce(self.session, self.user, resources, operation, unmasked=True)
                return True
            except Forbidden as exc:
                if exc.code != 'GOVERNANCE_DENIED':
                    raise
                return False
        resource = identity('object', obj['id'])
        permissions['aggregateObject'] = await allowed([resource], 'aggregate')
        for operation in ('filter', 'aggregate'):
            for name in columns:
                resources = [resource, identity('property', obj['id'], obj['fields'][name]['api'])]
                if await allowed(resources, operation):
                    permissions[operation].add(name)
        return permissions

    async def query(self, command):
        if not isinstance(command, dict) or set(command) - {'id', 'object', 'sql', 'navigation', 'latest'}:
            raise invalid('查询步骤字段不符合受控合同')
        step_id, code, sql = command.get('id'), command.get('object'), command.get('sql')
        if not isinstance(step_id, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', step_id):
            raise invalid('步骤编号必须是字母开头的稳定标识')
        if not isinstance(sql, str) or not sql.strip() or len(sql) > 12000:
            raise invalid('每步须提供有界的单源 SELECT')
        self._object(code)
        canonical_command = {'id': step_id, 'object': code, 'sql': sql, 'navigation': command.get('navigation'), 'latest': command.get('latest')}
        await self.validate_catalog()
        obj = self._object(code)
        self._complete_source(obj)
        if step_id in self.commands:
            if self.commands[step_id] != canonical_command:
                raise invalid('已执行步骤编号不能覆盖；修正查询请使用新的步骤编号')
            return self._summary(self.results[step_id], reused=True)
        await ensure_governed_tables(self.session)
        bound = governed_tables(self.user.ontology_id, self.session)
        governed = bound.get(obj['table'])
        if governed is None or governed.object_type != code:
            raise invalid('步骤对象的当前读取绑定已经不可用')
        tree = assert_single_select(sql)
        normalize_read_identifiers(tree, bound)
        if (not isinstance(tree, exp.Select) or len(list(tree.find_all(exp.Select))) != 1
                or any(tree.args.get(k) for k in ('joins', 'with_', 'group', 'having', 'distinct', 'qualify'))
                or tree.find(exp.AggFunc, exp.Window, exp.Subquery, exp.Union)):
            raise invalid('单步只支持真实列投影与筛选；关联和聚合必须交给 finish')
        if tree.args.get('limit') is not None or tree.args.get('offset') is not None:
            raise invalid('来源步骤不允许 LIMIT、OFFSET 或 FETCH；用户 TopN 请放在 finish.limit，避免截断后误算')
        tables = list(tree.find_all(exp.Table))
        if len(tables) != 1 or tables[0].name != obj['table']:
            raise invalid('单步 SQL 必须且只能查询指定对象的受控表')
        qualifiers = {'', tables[0].name, tables[0].alias_or_name}
        fields = obj['fields']
        columns = []
        for selected in tree.selects:
            if (not isinstance(selected, exp.Column) or selected.table not in qualifiers or selected.name not in fields
                    or selected.catalog or selected.db not in ('', 'public')):
                raise invalid('投影只允许当前对象真实授权字段，不接受别名、星号或表达式')
            if selected.name in columns:
                raise invalid('投影字段名称不能重复')
            columns.append(selected.name)
        if not columns:
            raise invalid('每步至少选择一个真实字段')
        original_projection_count = len(columns)
        for column in tree.find_all(exp.Column):
            if column.table not in qualifiers or column.name not in fields or column.catalog or column.db not in ('', 'public'):
                raise invalid('查询使用了目录之外的字段或来源')
        primary = [name for name, field in fields.items() if field.get('pk')]
        if len(primary) != 1:
            raise invalid('多源读取需要明确且唯一的公开主键')
        pk = primary[0]
        if pk not in columns:
            tree.select(exp.column(pk, table=tables[0].alias_or_name, quoted=True), append=True, copy=False)
            columns.append(pk)
        explicit_limit = None
        latest = canonical_command['latest']
        if latest is not None:
            if (not isinstance(latest, dict) or set(latest) != {'key', 'time'}
                    or any(not isinstance(latest[k], str) or latest[k] not in fields for k in ('key', 'time'))):
                raise invalid('latest 必须使用当前对象目录中的 key 与 time 字段')
            if fields[latest['time']]['type'] not in ('date', 'timestamp', 'datetime'):
                raise invalid('latest.time 必须是真实日期或时间字段')
            for name in latest.values():
                if name not in columns:
                    tree.select(exp.column(name, table=tables[0].alias_or_name, quoted=True), append=True, copy=False)
                    columns.append(name)
        ordering = []
        for entry in (tree.args.get('order') or exp.Order()).expressions:
            field = entry.this
            if isinstance(field, exp.Literal) and not field.is_string and str(field.this).isdigit():
                position = int(field.this) - 1
                if not 0 <= position < original_projection_count:
                    raise invalid('排序序号超出投影字段')
                name = columns[position]
            elif isinstance(field, exp.Column) and field.name in fields and field.table in qualifiers:
                name = field.name
                if latest and name not in columns:
                    raise invalid('latest 排序字段必须包含在真实投影中')
            else:
                raise invalid('步骤排序只能使用真实授权列或有效投影序号')
            ordering.append((name, bool(entry.args.get('desc')), bool(entry.args.get('nulls_first'))))
        navigation = canonical_command['navigation']
        key_values = None
        if navigation is not None:
            if not isinstance(navigation, dict) or not {'fromStep', 'relationId'} <= set(navigation) or set(navigation) - {'fromStep', 'relationId', 'direction'}:
                raise invalid('导航只能引用已完成步骤和目录关系', 'FEDERATED_RELATION_INVALID')
            if not _text(navigation['fromStep'], 64):
                raise invalid('导航必须引用稳定的前序步骤编号', 'FEDERATED_RELATION_INVALID')
            previous = self.results.get(navigation['fromStep'])
            if previous is None:
                raise invalid('导航前序步骤尚未成功完成', 'FEDERATED_RELATION_INVALID')
            rel_meta, source_field, target_field, _ = self._relation(
                navigation['relationId'], previous['object'], code, direction=navigation.get('direction')
            )
            if source_field not in previous['columns']:
                raise invalid(f'前序步骤必须投影关系键 {source_field}', 'FEDERATED_RELATION_INVALID')
            if target_field not in columns:
                tree.select(exp.column(target_field, table=tables[0].alias_or_name, quoted=True), append=True, copy=False)
                columns.append(target_field)
            source_kind = self._object(previous['object'])['fields'][source_field]['type']
            from app.modules.qa.query_spool import Rows
            if not isinstance(previous['rows'], Rows):
                previous['rows'] = self.spool.rows(previous['rows'])
            key_values = previous['rows'].distinct(lambda row: _declared_key(row[source_field], source_kind))
            if rel_meta.get('via'):
                via_obj = self._object(rel_meta['via'])
                forward_dir = (rel_meta['from'], rel_meta['to']) == (previous['object'], code) and navigation.get('direction') != 'reverse'
                via_in = rel_meta['viaFromField'] if forward_dir else rel_meta['viaToField']
                via_out = rel_meta['viaToField'] if forward_dir else rel_meta['viaFromField']
                via_out_kind = via_obj['fields'][via_out]['type']
                bridged: list[tuple[str, int | str]] = []
                seen_bridged: set[tuple[str, int | str]] = set()
                src_iter = iter(key_values)
                while True:
                    chunk = list(islice(src_iter, 500))
                    if not chunk:
                        break
                    lits = [exp.Literal.string(v) if k == 'str' else exp.Literal.number(v) for k, v in chunk]
                    via_sql = exp.select(exp.column(via_out, table=via_obj['table'], quoted=True)).from_(
                        exp.Table(this=exp.Identifier(this=via_obj['table'], quoted=True))
                    ).where(exp.In(this=exp.column(via_in, table=via_obj['table'], quoted=True), expressions=lits)).distinct()
                    res = await run_guarded(self.conn, via_sql.sql(dialect='postgres'), self.user, session=self.session)
                    for r in res.scalars().all():
                        dk = _declared_key(r, via_out_kind)
                        if dk is not None and dk not in seen_bridged:
                            seen_bridged.add(dk)
                            bridged.append(dk)
                key_values = bridged
        if latest and obj['kind'] == 'elasticsearch' and navigation is None:
            raise invalid('ES 最新态势读取必须先沿已发布关系取得有界实体键，不能扫描全部历史')
        signature_data = [code, tree.sql(dialect='postgres'), latest, navigation, self.catalog['fingerprint']]
        signature = hashlib.sha256(json.dumps(signature_data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if signature in self.cache:
            result = {**self.cache[signature], 'id': step_id, 'reused': True, 'command': canonical_command}
            self.results[step_id], self.commands[step_id] = result, canonical_command
            return self._summary(result)
        if len(self.cache) >= MAX_READS or self.read_count >= MAX_READS:
            raise invalid('一轮最多执行12个不同读取步骤，请缩小问题范围', 'FEDERATED_QUERY_LIMIT')
        if self.on_status:
            self.on_status('executing', f'正在读取本体对象：{obj["name"]}')
        started = time.monotonic()
        permissions = await self._permissions(obj, columns)
        if latest and (not {latest['key'], latest['time']} <= permissions['filter']
                       or not permissions['aggregateObject'] or latest['key'] not in permissions['aggregate']):
            raise Forbidden('最新态势的实体键和时间字段需要明文筛选与实体分组授权', code='GOVERNANCE_DENIED')
        rows = self.spool.rows()
        probe_tree, navigation_batches = tree, 0
        marker = self.session.info.get('federated_native_latest')
        if latest and obj['kind'] == 'elasticsearch':
            self.session.info['federated_native_latest'] = {'object': code, **latest}
        try:
            self._count_read()
            pending_keys = iter(key_values) if navigation is not None else None
            first = True
            while first or pending_keys is not None:
                initial_batch = first
                first = False
                query_tree = tree.copy()
                if pending_keys is not None:
                    batch_keys = list(islice(pending_keys, 500))
                    if not batch_keys:
                        if not initial_batch:
                            break
                        pending_keys = None
                    literals = [exp.Literal.string(value) if kind == 'str' else exp.Literal.number(value) for kind, value in batch_keys]
                    predicate = exp.In(this=exp.column(target_field, table=tables[0].alias_or_name, quoted=True), expressions=literals) if literals else exp.false()
                    query_tree.where(predicate, append=True, copy=False)
                    navigation_batches += 1
                    # shortcut: multi-batch empty reads omit suggestions until probes can merge all key batches.
                    probe_tree = query_tree.copy() if navigation_batches == 1 else None
                if obj['kind'] != 'elasticsearch':
                    query_tree.order_by(exp.Ordered(this=exp.column(pk, table=tables[0].alias_or_name, quoted=True)), append=True, copy=False)
                offset = 0
                while True:
                    page = query_tree.copy()
                    page.set('limit', exp.Limit(expression=exp.Literal.number(1000)))
                    if offset:
                        page.set('offset', exp.Offset(expression=exp.Literal.number(offset)))
                    result = await run_guarded(self.conn, page.sql(dialect='postgres'), self.user, session=self.session)
                    batch = [dict(row) for row in result.mappings().all()]
                    rows.extend(batch)
                    offset += len(batch)
                    if len(batch) < 1000 or latest and obj['kind'] == 'elasticsearch':
                        break
        finally:
            if marker is None:
                self.session.info.pop('federated_native_latest', None)
            else:
                self.session.info['federated_native_latest'] = marker
        read_at = now().isoformat()
        source_empty = not rows
        for row in rows:
            for item in row.values():
                _sample(item)
            identity = _declared_key(row[pk], fields[pk]['type'])
            if identity is None:
                raise invalid('来源主键为空或重复，不能可靠关联', 'FEDERATED_CARDINALITY_VIOLATION')
            if navigation is not None:
                _declared_key(row[target_field], fields[target_field]['type'])
        rows.indexed(lambda row: _declared_key(row[pk], fields[pk]['type']), unique=True)
        if latest and obj['kind'] != 'elasticsearch':
            tie_order = [order for order in ordering if order[0] not in (latest['key'], latest['time'])]
            def tie_value(row, field):
                return _typed(row[field], fields[field]['type'])
            chosen = self.spool.rows()
            ordered_rows = rows.sorted([(latest['key'], False, False), (latest['time'], True, False), *tie_order], tie_value)
            previous_key, previous_row = None, None
            for row in ordered_rows:
                key = _declared_key(row[latest['key']], fields[latest['key']]['type'])
                if key is None or row[latest['time']] is None:
                    continue
                if key != previous_key:
                    chosen.append(row)
                    previous_key, previous_row = key, row
                elif tie_value(previous_row, latest['time']) == tie_value(row, latest['time']):
                    if not tie_order or all(tie_value(previous_row, field) == tie_value(row, field) for field, _, _ in tie_order):
                        raise invalid('同一对象最大时间及指定排序依据仍并列，请明确额外唯一业务排序字段', 'FEDERATED_LATEST_AMBIGUOUS')
            rows.discard()
            ordered_rows.discard()
            rows = chosen
        if latest:
            ordered_rows = rows.sorted(ordering, lambda row, name: row[name])
            rows.discard()
            rows = ordered_rows
        candidates = []
        if source_empty and probe_tree is not None and signature not in self.probed_signatures:
            from app.modules.qa.federated_values import probe_empty_values
            self.probed_signatures.add(signature)
            # Candidate values describe the authorized object, not this query's filtered result set.
            probe_command = {**canonical_command, 'sql': probe_tree.sql(dialect='postgres')}
            candidates = await probe_empty_values(self.session, self.conn, self.user, self.catalog, probe_command,
                on_read=self._count_read, max_reads=min(2, MAX_READS - self.read_count))
        source = dict(obj['source'])
        for actual in self.session.info.get('last_guarded_sources', []):
            if actual.get('objectType') == code:
                source.update(actual)
        self._complete_source({**obj, 'source': source})
        result = {'id': step_id, 'object': code, 'columns': columns, 'pk': pk, 'rows': rows, 'rowCount': len(rows),
                  'complete': True, 'source': source, 'readAt': read_at,
                  'elapsedMs': int((time.monotonic() - started) * 1000), 'reused': False,
                  'signature': signature, 'explicitLimit': explicit_limit, 'command': canonical_command}
        result['permissions'] = permissions
        result['valueCandidates'] = candidates
        self.cache[signature] = result
        self.results[step_id], self.commands[step_id] = result, canonical_command
        return self._summary(result)

    def finish(self, command):
        if self.catalog.get('semanticVersion') in (1, 2):
            from app.modules.qa.federated_semantics import validate_output
            validate_output(command, self.commands.values(), self.catalog,
                            getattr(self, 'semantic_requirements', None),
                            translations=getattr(self, 'semantic_translations', ()),
                            exclusive=getattr(self, 'semantic_exclusive', False))
        if not isinstance(command, dict) or set(command) - {'baseStep', 'attachments', 'fields', 'filters', 'groupBy', 'aggregates', 'order', 'limit'}:
            raise invalid('最终组合字段不符合合同')
        try:
            json.dumps(command, allow_nan=False)
        except (TypeError, ValueError):
            raise invalid('最终组合必须保持严格 JSON 原始类型，不能含 NaN 或 Infinity') from None
        if not _text(command.get('baseStep'), 64):
            raise invalid('基础步骤必须是稳定标识')
        base = self.results.get(command.get('baseStep'))
        if base is None:
            raise invalid('最终结果必须引用一个成功且完整的基础步骤')
        records = self.spool.rows({base['id']: row} for row in base['rows'])
        included, relations = {base['id']}, []
        attachments = command.get('attachments', [])
        if not isinstance(attachments, list) or len(attachments) > MAX_READS - 1:
            raise invalid('附件关系须为有界数组')
        for attachment in attachments:
            if not isinstance(attachment, dict) or set(attachment) != {'step', 'relationId', 'kind'} or attachment['kind'] not in ('left', 'inner'):
                raise invalid('附件只支持声明关系上的 left 或 inner 关联')
            if not _text(attachment['step'], 64) or not _text(attachment['relationId'], 64):
                raise invalid('附件步骤和关系必须是稳定编码')
            child = self.results.get(attachment['step'])
            relation = self.catalog.get('relations', {}).get(attachment['relationId'])
            if child is None or child['id'] in included or not relation:
                raise invalid('附件步骤尚未完成、重复或没有目录关系')
            candidates = [step for step in included if {self.results[step]['object'], child['object']} == {relation['from'], relation['to']}]
            if len(candidates) != 1:
                raise invalid('附件关系不能唯一确定已纳入的父步骤', 'FEDERATED_RELATION_INVALID')
            parent_id = candidates[0]
            parent = self.results[parent_id]
            _, left_key, right_key, cardinality = self._relation(attachment['relationId'], parent['object'], child['object'])
            if left_key not in parent['columns'] or right_key not in child['columns']:
                raise invalid('关联两端缺少真实键投影，请补查目录指定字段', 'FEDERATED_RELATION_INVALID')
            left_side, right_side = (part.strip() for part in cardinality.split(':'))
            if left_side == 'N' and right_side == 'M':
                raise invalid('多对多关系须通过明确中间对象逐步导航', 'FEDERATED_RELATION_INVALID')
            for result, field, unique in ((parent, left_key, left_side == '1'), (child, right_key, right_side == '1')):
                kind = self._object(result['object'])['fields'][field]['type']
                from app.modules.qa.query_spool import Rows
                if not isinstance(result['rows'], Rows):
                    result['rows'] = self.spool.rows(result['rows'])
                result['rows'].indexed(lambda row: _declared_key(row[field], kind), unique=unique, skip_null=True)
            combined = self.spool.rows()
            for record in records:
                parent_row = record.get(parent_id)
                key = _key(parent_row[left_key]) if parent_row else None
                found = False
                for row in child['rows'].lookup(key) if key is not None else ():
                    found = True
                    combined.append({**record, child['id']: row})
                if not found and attachment['kind'] == 'left':
                    combined.append({**record, child['id']: None})
            records.discard()
            records, included = combined, included | {child['id']}
            relations.append({'relationId': attachment['relationId'], 'fromStep': parent_id, 'step': child['id'], 'kind': attachment['kind']})

        def reference(spec, *, nullable=False):
            if not isinstance(spec, dict) or not _text(spec.get('step'), 64) or spec.get('step') not in included:
                raise invalid('字段必须引用已纳入结果的成功步骤')
            field = spec.get('field')
            if field is None and nullable:
                return spec['step'], None
            if not _text(field) or field not in self.results[spec['step']]['columns']:
                raise invalid('最终结果字段未由指定步骤真实读取')
            return spec['step'], field

        def value(record, ref):
            row = record.get(ref[0])
            return row.get(ref[1]) if row is not None else None

        def authorize(ref, operation):
            permission = self.results[ref[0]]['permissions']
            permitted = permission['aggregateObject'] if ref[1] is None else ref[1] in permission[operation]
            if not permitted:
                raise Forbidden('最终组合使用了未获授权的筛选、排序或聚合属性', code='GOVERNANCE_DENIED')

        filters = command.get('filters', [])
        if not isinstance(filters, list) or len(filters) > 100:
            raise invalid('最终过滤须为有界条件数组')
        for condition in filters:
            if not isinstance(condition, dict) or set(condition) - {'step', 'field', 'op', 'value'}:
                raise invalid('最终过滤条件字段无效')
            ref = reference(condition)
            authorize(ref, 'filter')
            op, target = condition.get('op'), condition.get('value')
            if op not in ('eq', 'ne', 'gt', 'ge', 'lt', 'le', 'in', 'notIn', 'isNull', 'notNull'):
                raise invalid('不支持该最终过滤比较符')
            if op in ('in', 'notIn') and (not isinstance(target, list) or len(target) > MAX_ROWS):
                raise invalid('成员过滤必须是有界原始标量列表')
            kind = self._object(self.results[ref[0]]['object'])['fields'][ref[1]]['type']
            if op not in ('isNull', 'notNull'):
                target = [_typed(item, kind) for item in target] if op in ('in', 'notIn') else _typed(target, kind)
            def matches(record):
                actual = value(record, ref)
                if op == 'isNull':
                    return actual is None
                if op == 'notNull':
                    return actual is not None
                if actual is None or target is None:
                    return False
                actual = _typed(actual, kind)
                try:
                    if op == 'in':
                        return actual in target
                    if op == 'notIn':
                        return None not in target and actual not in target
                    return {'eq': lambda: actual == target, 'ne': lambda: actual != target,
                            'gt': lambda: actual > target, 'ge': lambda: actual >= target,
                            'lt': lambda: actual < target, 'le': lambda: actual <= target}[op]()
                except TypeError:
                    raise invalid('最终过滤值类型与实际字段不兼容') from None
            filtered = self.spool.rows(record for record in records if matches(record))
            records.discard()
            records = filtered
        fields, groups, aggregates = command.get('fields', []), command.get('groupBy', []), command.get('aggregates', [])
        if any(not isinstance(items, list) or len(items) > 100 for items in (fields, groups, aggregates)):
            raise invalid('输出、分组与聚合须为有界数组')
        if any(not isinstance(item, dict) or set(item) != {'step', 'field', 'label'} for item in [*fields, *groups]):
            raise invalid('普通输出和分组必须包含 step、field、label')
        field_refs = [(reference(item), item.get('label')) for item in fields]
        group_refs = [(reference(item), item.get('label')) for item in groups]
        for ref, _ in group_refs:
            authorize(ref, 'filter')
        agg_refs = []
        for item in aggregates:
            if (not isinstance(item, dict) or set(item) != {'op', 'step', 'field', 'label'}
                    or item.get('op') not in ('count', 'countDistinct', 'sum', 'avg', 'min', 'max')):
                raise invalid('聚合操作不在受支持目录内')
            ref = reference(item, nullable=item['op'] == 'count')
            if ref[1] is None and ref[0] != base['id']:
                raise invalid('COUNT(*) 仅用于基础步骤；子步骤计数必须明确指定其主键或 countDistinct')
            authorize(ref, 'aggregate')
            if item['op'] in ('sum', 'avg'):
                typ = self._object(self.results[ref[0]]['object'])['fields'][ref[1]]['type']
                if typ not in ('int', 'integer', 'decimal', 'number'):
                    raise invalid('SUM/AVG 只接受真实数值字段，不能把文本或布尔隐式转换')
            agg_refs.append((ref, item['op'], item.get('label')))
        if groups or aggregates:
            if any(ref not in {group for group, _ in group_refs} for ref, _ in field_refs):
                raise invalid('聚合输出中的普通字段必须是明确分组键')
            keys = [label for _, label in group_refs] + [label for _, _, label in agg_refs]
        else:
            keys = [label for _, label in field_refs]
        if not keys or any(not _text(label) for label in keys) or len(keys) != len(set(keys)):
            raise invalid('每个输出列须有唯一有效名称')
        rows = self.spool.rows()
        if groups or aggregates:
            def grouping_key(record):
                values = [value(record, ref) for ref, _ in group_refs]
                if any(isinstance(item, (dict, list)) for item in values):
                    raise invalid('分组字段必须是标量，不能按对象或数组隐式分组')
                return values
            buckets = records.groups(grouping_key)
            if not groups and not records:
                buckets = [((), ())]
            from app.modules.qa.query_aggregates import aggregate_group
            for group_values, members in buckets:
                output = list(group_values)
                output.extend(aggregate_group(self.spool, members, agg_refs, value, self.results, self._object))
                rows.append(output)
        else:
            rows.extend([value(record, ref) for ref, _ in field_refs] for record in records)
        records.discard()
        order = command.get('order', [])
        if not isinstance(order, list) or len(order) > 100:
            raise invalid('最终排序须为有界数组')
        orders = []
        for item in order:
            if not isinstance(item, dict) or set(item) != {'label', 'direction'} or item['label'] not in keys or item['direction'] not in ('asc', 'desc'):
                raise invalid('最终排序必须引用真实输出名称与 asc/desc')
            orders.append((keys.index(item['label']), item['direction'] == 'desc', False))
            label_refs = [ref for ref, label in [*field_refs, *group_refs] if label == item['label']]
            label_refs += [ref for ref, _, label in agg_refs if label == item['label']]
            for ref in label_refs:
                authorize(ref, 'filter' if ref[1] is not None else 'aggregate')
        if orders:
            ordered_rows = rows.sorted(orders, lambda row, field: row[field])
            rows.discard()
            rows = ordered_rows
        matched_total = len(rows)
        limit = command.get('limit')
        if limit is not None:
            if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
                raise invalid('最终 limit 必须为用户明确要求的1至10000整数')
        total = min(len(rows), limit) if limit is not None else len(rows)
        truncated = total > DISPLAY_ROWS
        sources = [{**self.results[step]['source'], 'readAt': self.results[step]['readAt']} for step in self.results if step in included]
        from app.modules.data.external_mirror import read_consistency
        consistency = read_consistency(sources)
        plan = {'steps': list(self.commands.values()), 'finish': command}
        execution = {'kind': 'ontology-query-plan-v1', 'catalogFingerprint': self.catalog['fingerprint'],
                     'steps': [{key: value for key, value in self._summary(result).items() if key not in ('sample', 'valueCandidates', 'valueCandidateScope')}
                               for result in self.results.values()],
                     'relations': relations, 'readCount': self.read_count, 'complete': True, 'truncated': truncated, 'plan': plan,
                     'consistency': consistency}
        output = rows[:min(DISPLAY_ROWS, total)]
        rows.discard()
        return {'keys': keys, 'rows': output, 'dataSources': sources, 'execution': execution,
                'plan': plan, 'total': total, 'matchedTotal': matched_total, 'truncated': truncated, 'consistency': consistency}
