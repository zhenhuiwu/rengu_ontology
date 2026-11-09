"""Deterministic continuation of a trusted bounded, single-object-per-read plan."""
from copy import deepcopy
import json

import sqlglot
from sqlglot import exp

from app.core.errors import AppError


def invalid(message, *, details=None):
    return AppError(message, code='FEDERATED_QUERY_INVALID', status_code=422, details=details)


def validate_delta(value):
    keys = {'replace', 'remove', 'shapeChanged', 'latestChanged', 'orderChanged', 'limitChanged'}
    if not isinstance(value, dict) or set(value) != keys:
        raise invalid('多源续问必须提供完整context.delta，明确修改的条件、latest、展示、排序和数量')
    if any(type(value[key]) is not bool for key in ('shapeChanged', 'orderChanged', 'limitChanged')):
        raise invalid('delta变更标记必须为JSON布尔值')
    refs = {}
    for key in ('replace', 'remove'):
        items = value[key]
        if not isinstance(items, list) or len(items) > 100:
            raise invalid('delta条件必须是有界的step/field数组')
        refs[key] = []
        for item in items:
            if (not isinstance(item, dict) or set(item) != {'step', 'field'}
                    or any(not isinstance(item[name], str) or not item[name] or len(item[name]) > 128 for name in ('step', 'field'))):
                raise invalid('delta条件必须引用稳定step id与真实field')
            refs[key].append((item['step'], item['field']))
        if len(set(refs[key])) != len(refs[key]):
            raise invalid('delta条件不能重复')
    if set(refs['replace']) & set(refs['remove']):
        raise invalid('同一条件不能同时替换和取消')
    latest = value['latestChanged']
    if (not isinstance(latest, list) or len(latest) > 12
            or any(not isinstance(item, str) or not item or len(item) > 64 for item in latest)
            or len(set(latest)) != len(latest)):
        raise invalid('latestChanged必须是有界且不重复的稳定step id数组')
    return deepcopy(value)


def _identifier(node):
    return node.name if node.args.get('quoted') else node.name.lower()


def _read(command, obj):
    try:
        statements = sqlglot.parse(command['sql'], read='postgres')
    except (ValueError, sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        raise invalid('续问读取SQL无法安全解析') from None
    if (len(statements) != 1 or not isinstance(statements[0], exp.Select)
            or len(list(statements[0].find_all(exp.Select))) != 1):
        raise invalid('续问每步只能读取一个对象，不能改变查询拓扑')
    tree = statements[0]
    if (any(tree.args.get(key) for key in ('joins', 'with_', 'group', 'having', 'distinct', 'qualify'))
            or tree.args.get('limit') is not None or tree.args.get('offset') is not None
            or tree.find(exp.AggFunc, exp.Window, exp.Subquery, exp.Union)):
        raise invalid('续问read仅支持真实列与筛选，不能聚合、关联或截断来源')
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1:
        raise invalid('续问每步必须保持原来的唯一对象来源')
    table = tables[0]
    actual = table.name if table.this.args.get('quoted') else table.name.lower()
    expected = obj['table'] if table.this.args.get('quoted') else obj['table'].lower()
    if actual != expected or table.catalog or table.db not in ('', 'public'):
        raise invalid('续问SQL不能换来源')
    if not tree.selects or any(not isinstance(node, exp.Column) for node in tree.selects):
        raise invalid('续问read投影必须是原始真实列')
    alias = table.args.get('alias')
    qualifiers = {_identifier(table.this)} | ({_identifier(alias.this)} if alias is not None else set())
    fields = obj['fields']
    for column in tree.find_all(exp.Column):
        qualifier = column.args.get('table')
        if column.catalog or column.db not in ('', 'public') or qualifier is not None and _identifier(qualifier) not in qualifiers:
            raise invalid('续问条件包含其他来源的字段')
        candidates = [name for name in fields if name == column.name] if column.this.args.get('quoted') else [
            name for name in fields if name.lower() == column.name.lower()]
        if len(candidates) != 1:
            raise invalid('续问条件未唯一对应目录中的真实字段')
        column.set('this', exp.to_identifier(candidates[0], quoted=True))
        for key in ('table', 'db', 'catalog'):
            column.set(key, None)
    table.set('this', exp.to_identifier(obj['table'], quoted=True))
    table.set('alias', None)
    table.set('db', None)
    return tree


def _terms(node):
    terms, pending = [], [node] if node is not None else []
    while pending:
        current = pending.pop()
        while isinstance(current, exp.Paren):
            current = current.this
        if isinstance(current, exp.And):
            pending.extend((current.expression, current.this))
        else:
            terms.append(current)
    return terms


def _fields(term):
    return {column.name for column in term.find_all(exp.Column)}


def _filter_key(item):
    try:
        return json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise invalid('finish筛选必须保持严格JSON类型') from None


def _finish_shape(finish):
    shape = []
    for key, identity in (('fields', ('step', 'field')), ('groupBy', ('step', 'field')),
                          ('aggregates', ('op', 'step', 'field'))):
        items = finish.get(key, [])
        if not isinstance(items, list) or len(items) > 100 or any(not isinstance(item, dict) for item in items):
            raise invalid('展示、分组与统计必须为有界对象数组')
        shape.append(tuple(tuple(item.get(name) for name in identity) for item in items))
    return tuple(shape)


def merge_plan(plan, previous, catalog):
    """Merge each raw plan against the trusted previous plan, never against read-result SQL."""
    delta = validate_delta(plan['context'].get('delta'))
    old = (previous or {}).get('plan')
    if not isinstance(old, dict) or not isinstance(old.get('steps'), list) or not isinstance(old.get('finish'), dict):
        raise invalid('可信旧计划缺少完整拓扑，请明确为新问题')
    old_steps = {step['id']: step for step in old['steps']}
    new_steps = {step['id']: step for step in plan['steps']}
    if len(old_steps) != len(old['steps']) or set(old_steps) != set(new_steps) or not isinstance(plan['finish'], dict):
        raise invalid('续问执行前必须提供全部稳定step id及完整finish；需要新拓扑或候选重命名时请澄清或开始新问题')
    old_finish, new_finish = old['finish'], plan['finish']
    if (new_finish.get('baseStep') != old_finish.get('baseStep')
            or new_finish.get('attachments', []) != old_finish.get('attachments', [])):
        raise invalid('续问不能静默改变主体、关联路径或left/inner，请明确为新问题')
    if not delta['shapeChanged'] and _finish_shape(new_finish) != _finish_shape(old_finish):
        raise invalid('新finish改变了输出列或列序、分组或统计，请按用户真实要求修正shapeChanged；不能静默恢复旧形状', details={'repair': 'shapeChanged'})
    replaced = {(item['step'], item['field']) for item in delta['replace']}
    removed = {(item['step'], item['field']) for item in delta['remove']}
    for step, field in replaced | removed:
        if step not in old_steps or field not in catalog['objects'][old_steps[step]['object']]['fields']:
            raise invalid('delta必须引用可信旧步骤中的真实字段')
    if set(delta['latestChanged']) - old_steps.keys():
        raise invalid('latestChanged必须引用可信旧步骤')
    old_filters, new_filters = old_finish.get('filters', []), new_finish.get('filters', [])
    if any(not isinstance(items, list) or len(items) > 100 for items in (old_filters, new_filters)):
        raise invalid('finish.filters必须是条件数组')
    for item in [*old_filters, *new_filters]:
        if (not isinstance(item, dict) or not isinstance(item.get('step'), str) or item['step'] not in old_steps
                or not isinstance(item.get('field'), str)
                or item['field'] not in catalog['objects'][old_steps[item['step']]['object']]['fields']):
            raise invalid('finish筛选必须引用可信步骤的真实字段')
    old_post = {(item['step'], item['field']) for item in old_filters}
    new_post = {(item['step'], item['field']) for item in new_filters} & replaced
    old_filter_keys = {_filter_key(item) for item in old_filters}
    undeclared = {(item['step'], item['field']) for item in new_filters
                  if (item['step'], item['field']) not in replaced | removed and _filter_key(item) not in old_filter_keys}
    unscoped_condition = False
    seen_replacements = set(new_post)
    output = deepcopy(plan)
    output_steps = []
    for step_id, original in old_steps.items():
        current = new_steps[step_id]
        if any(current.get(key) != original.get(key) for key in ('object', 'navigation')):
            raise invalid('续问必须保持稳定步骤的对象和navigation，换拓扑请明确为新问题')
        obj = catalog['objects'][original['object']]
        old_tree, new_tree = _read(original, obj), _read(current, obj)
        if not delta['shapeChanged'] and [node.name for node in new_tree.selects] != [node.name for node in old_tree.selects]:
            raise invalid('新read改变了读取列或列序，请按用户真实要求修正shapeChanged；不能静默恢复旧投影', details={'repair': 'shapeChanged'})
        changed = {field for step, field in replaced | removed if step == step_id}
        replacing = {field for step, field in replaced if step == step_id}
        removing = {field for step, field in removed if step == step_id}
        old_terms = _terms(old_tree.args['where'].this) if old_tree.args.get('where') else []
        new_terms = _terms(new_tree.args['where'].this) if new_tree.args.get('where') else []
        retained = []
        new_pre = set()
        old_pre = set().union(*(_fields(term) for term in old_terms)) if old_terms else set()
        old_term_keys = {term.sql(dialect='postgres', comments=False) for term in old_terms}
        for term in old_terms:
            fields = _fields(term)
            if fields & changed and fields - changed:
                raise invalid('变更只命中跨字段复合条件的一部分，请明确完整条件，不能拆掉OR扩大范围')
            if not fields & changed:
                retained.append(term)
        for term in new_terms:
            fields = _fields(term)
            if not fields & replacing:
                if fields & removing:
                    if fields - removing:
                        raise invalid('新复合条件混合了取消字段与未变字段，不能安全拆分，请明确完整条件')
                elif term.sql(dialect='postgres', comments=False) not in old_term_keys:
                    undeclared.update((step_id, field) for field in fields)
                    unscoped_condition |= not fields
                continue
            if fields - replacing:
                raise invalid('新复合条件涉及未声明replace的字段，请明确完整条件')
            if any((step_id, field) in old_post and field not in old_pre for field in fields):
                raise invalid('旧finish过滤必须留在latest之后，不能移到来源SQL先筛历史')
            retained.append(term)
            new_pre.update(fields)
            seen_replacements.update((step_id, field) for field in fields)
        for field in replacing:
            if (step_id, field) in old_post and (step_id, field) not in new_post:
                raise invalid('替换旧finish条件必须在finish.filters给出完整新条件')
            if field in old_pre and field not in new_pre:
                raise invalid('替换旧来源条件必须仍在来源where中提供，不能移到关联或latest之后')
        target = new_tree if delta['shapeChanged'] else old_tree
        ordering = new_tree.args.get('order') if delta['orderChanged'] else old_tree.args.get('order')
        target.set('order', ordering.copy() if ordering is not None else None)
        unique = {term.sql(dialect='postgres'): term for term in retained}
        target.set('where', exp.Where(this=exp.and_(*(term.copy() for term in unique.values()))) if unique else None)
        output_steps.append({**deepcopy(current), 'sql': target.sql(dialect='postgres'),
                             'latest': deepcopy(current['latest'] if step_id in delta['latestChanged'] else original['latest'])})
    if unscoped_condition:
        raise invalid('新SQL包含无法对应真实字段的未声明条件，不能静默忽略，请明确完整条件或澄清')
    if undeclared:
        raise invalid('新SQL或finish筛选与旧条件不同，但未声明delta.replace；请按原问题补齐变更字段或恢复原条件，不能静默忽略',
                      details={'repair': 'filterDelta', 'fields': [{'step': step, 'field': field} for step, field in sorted(undeclared)]})
    if replaced - seen_replacements:
        raise invalid('每个replace字段必须在新where或finish.filters中提供完整条件')
    output['steps'] = output_steps
    finish = deepcopy(new_finish)
    finish['filters'] = [deepcopy(item) for item in old_filters if (item['step'], item['field']) not in replaced | removed]
    finish['filters'] += [deepcopy(item) for item in new_filters if (item['step'], item['field']) in replaced]
    for key, flag in (('order', 'orderChanged'), ('limit', 'limitChanged')):
        if not delta[flag]:
            finish[key] = deepcopy(old_finish.get(key, [] if key == 'order' else None))
    if not delta['shapeChanged'] and not delta['orderChanged']:
        def outputs(value):
            return value.get('groupBy', []) + value.get('aggregates', []) if value.get('groupBy') or value.get('aggregates') else value.get('fields', [])
        labels = {before.get('label'): after.get('label') for before, after in zip(outputs(old_finish), outputs(new_finish))}
        for item in finish['order']:
            item['label'] = labels.get(item['label'], item['label'])
    output['finish'] = finish
    return output
