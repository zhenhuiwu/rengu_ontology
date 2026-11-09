"""Prove query sources and native SQL output concepts before reading business rows."""

from copy import deepcopy

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.scope import traverse_scope

from app.modules.data.elasticsearch_native import Plan, flatten
from app.modules.qa.federated_semantics import (
    explicit_output_terms, field_translations, invalid, requested_concepts, validate_output,
    validate_requirements, validate_translations,
)


_DATE_NAMES = {
    'day': ['日期', '自然日', '日', '天', 'date', 'day'],
    'week': ['周', '星期', 'week'], 'month': ['月份', '月', 'month'],
    'year': ['年份', '年', 'year'], 'hour': ['小时', '时段', 'hour'],
    'minute': ['分钟', 'minute'],
}


def sql_sources(tree, bindings):
    try:
        return {source.name for scope in traverse_scope(tree) for _, source in scope.selected_sources.values()
                if isinstance(source, exp.Table) and source.name in bindings}
    except (OptimizeError, ValueError):
        raise invalid('无法唯一核实查询的真实来源，请使用无重复别名的明确只读查询') from None


def require_sources(requirements, catalog, sources):
    missing = [item['text'] for item in requirements
               if catalog['objects'][item['object']]['table'] not in sources]
    if missing:
        raise invalid('实际查询来源未覆盖请求概念的授权对象，不能改用其他来源回答：' + '、'.join(missing))


def native_output(tree, bindings, catalog):
    """Adapt the native executor's field, aggregate and date-bucket identities to shared semantics."""
    native = {name for name in sql_sources(tree, bindings)
              if getattr(bindings[name], 'storage_kind', None) == 'elasticsearch'}
    if not native:
        return None
    tree = flatten(tree)
    tables = list(tree.find_all(exp.Table))
    candidates = [obj for obj in catalog['objects'].values()
                  if obj['kind'] == 'elasticsearch' and obj['table'] in native]
    if len(native) != 1 or len(tables) != 1 or len(candidates) != 1:
        raise invalid('原生SQL的展示概念须绑定唯一授权对象，跨来源查询请使用本体关系计划')
    obj = deepcopy(candidates[0])
    binding = bindings[obj['table']]
    aliases = {item.alias for item in tree.selects if item.alias}
    if any(column.name not in obj['fields'] and not (
            column.find_ancestor(exp.Order) is not None and not column.table and column.name in aliases)
           for column in tree.find_all(exp.Column)):
        raise invalid('展示或筛选引用缺少当前授权定义的真实属性')
    kinds = {'int': 'integer', 'number': 'decimal', 'enum': 'string', 'datetime': 'timestamp'}
    specs = {field: {'kind': kinds.get(prop['type'], prop['type']),
                     'exact': field if set(prop.get('operations', [])) - {'read'} else None,
                     'json': prop['type'] in ('json', 'object', 'array')}
             for field, prop in obj['fields'].items()}
    plan = Plan(binding, specs, tree)
    finish = {'fields': [], 'aggregates': []}
    for item in tree.selects:
        node = item.this if isinstance(item, exp.Alias) else item
        if isinstance(node, exp.Star):
            if set(binding.projection) - obj['fields'].keys():
                raise invalid('通配展示包含缺少当前授权定义的字段，请明确选择展示列')
            finish['fields'].extend({'step': 'native', 'field': field, 'label': field}
                                    for field in sorted(obj['fields']))
            continue
        operation = None
        if isinstance(node, exp.AggFunc):
            _, native_operation, field = plan.aggregate(node, '')
            operation = {'count_all': 'count', 'distinct': 'countDistinct'}.get(native_operation, native_operation)
            if isinstance(node, exp.Count) and isinstance(node.this, exp.Distinct):
                field, _ = plan.column(node.this.expressions[0], exact=True)
                operation = 'countDistinct'
            elif isinstance(node, exp.Count) and isinstance(node.this, exp.Column):
                field, _ = plan.column(node.this, exact=True)
            if field is None and not obj.get('countStar'):
                raise invalid('当前对象没有授权的计数口径')
            if field is not None and operation not in obj['fields'][field].get('operations', []):
                raise invalid('展示统计缺少当前属性的聚合授权与类型依据')
            label = item.alias or node.sql(dialect='postgres')
        elif isinstance(node, exp.Column):
            field, _ = plan.column(node)
            label = item.alias_or_name
        else:
            group, _, temporal = plan.group(node)
            columns = list(node.find_all(exp.Column))
            if temporal is None or len(columns) != 1:
                raise invalid('展示表达式缺少可核验的真实属性或受控日期桶')
            field, _ = plan.column(columns[0], exact=True)
            if 'group' not in obj['fields'][field].get('operations', []):
                raise invalid('日期展示缺少当前时间属性的分组授权')
            grain = group['date_histogram']['calendar_interval']
            prop = obj['fields'][field]
            # These names describe a validated temporal bucket, never an arbitrary numeric field.
            prop['semanticAliases'] = [*prop.get('semanticAliases', []), *_DATE_NAMES[grain]]
            label = item.alias or prop['name']
        finish['aggregates' if operation else 'fields'].append({
            'step': 'native', 'field': field, 'label': label,
            **({'op': operation} if operation else {}),
        })
    scoped = {**catalog, 'objects': {obj['id']: obj}}
    return scoped, finish, [{'id': 'native', 'object': obj['id']}]


async def validate_native_sql(llm, tree, bindings, catalog, question, *, budget, cache, previous=None):
    if not any(obj['kind'] == 'elasticsearch' for obj in catalog['objects'].values()):
        return False
    output = native_output(tree, bindings, catalog)
    current = {**catalog, 'objects': {**catalog['objects'], **output[0]['objects']}} if output else catalog
    # A syntax-only repair reuses the request's independent proof within the same generation budget.
    key = (catalog['fingerprint'], repr(output[0]['objects'][output[2][0]['object']]['fields']) if output else None,
           question, repr(previous))
    if cache.get('key') != key:
        inherited = (previous or {}).get('nativeSqlSemantics')
        previous_requirements = None
        exclusive = bool(explicit_output_terms(question))
        if isinstance(inherited, dict) and inherited.get('version') == 1:
            if inherited.get('catalogFingerprint') != catalog['fingerprint']:
                raise invalid('上一查询的字段定义或授权目录已变化，请按当前本体重新明确完整查询')
            old_tree = sqlglot.parse_one(previous['sql'], read='postgres')
            old_output = native_output(old_tree, bindings, catalog)
            if type(inherited.get('exclusive')) is not bool:
                raise invalid('上一查询缺少完整可复核的展示概念依据')
            old_catalog = {**catalog, 'objects': {**catalog['objects'], **old_output[0]['objects']}} if old_output else catalog
            translations = validate_translations(inherited.get('translations'), old_catalog)
            previous_requirements = validate_requirements(
                {'requirements': inherited.get('requirements'), 'missing': []}, old_catalog, previous['question'],
                inherited=inherited.get('requirements'), translations=translations)
            require_sources(previous_requirements, old_catalog, sql_sources(old_tree, bindings))
            if old_output:
                validate_output(old_output[1], old_output[2], old_catalog, previous_requirements,
                                translations=translations, exclusive=inherited['exclusive'])
            exclusive = exclusive or inherited['exclusive']
            requirements = await requested_concepts(llm, current, question, previous['question'],
                budget=budget, inherited=previous_requirements, translations=translations)
        else:
            translations = await field_translations(llm, current, budget)
            requirements = await requested_concepts(llm, current, question, (previous or {}).get('question'),
                                                   budget=budget, translations=translations)
        cache.update(key=key, translations=translations, requirements=requirements, exclusive=exclusive)
    require_sources(cache['requirements'], current, sql_sources(tree, bindings))
    if output:
        validate_output(output[1], output[2], current, cache['requirements'], translations=cache['translations'],
                        exclusive=cache['exclusive'])
    return {'version': 1, 'catalogFingerprint': catalog['fingerprint'],
            'requirements': deepcopy(cache['requirements']), 'translations': deepcopy(cache['translations']),
            'exclusive': cache['exclusive']}
