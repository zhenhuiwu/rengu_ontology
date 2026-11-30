<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { definitionProperties, definitionContext, type DefinitionOption, type DefinitionProperty, type RelationMetricPlan } from '@/api/definitionForms';
const props = defineProps<{ plan: RelationMetricPlan; objects: DefinitionOption[]; links: DefinitionOption[]; disabled?: boolean }>();
const emit = defineEmits<{ fields: [fields: { value: string; label: string; type: string }[]]; invalid: [message: string] }>();
const properties = ref<Record<string, DefinitionProperty[]>>({});
const section = ref('paths'), selectedMeasure = ref(0), expressionMode = ref('basic');
const visibleMeasures = computed(() => props.plan.measures.map((measure, index) => ({ measure, index })).filter(entry => entry.index === selectedMeasure.value));
watch(() => props.plan.measures.length, length => { selectedMeasure.value = Math.min(selectedMeasure.value, Math.max(0, length - 1)); });
const error = ref(''), loading = ref(false);
const parent = ref(props.plan.root.alias), relation = ref(''), joinKind = ref<'inner' | 'left'>('left');
const publishedObjects = computed(() => props.objects.filter(o => o.status === '已发布'));
const nodes = computed(() => {
  const rows = [{ ...props.plan.root, depth: 0 }];
  for (const join of props.plan.joins) {
    const source = rows.find(n => n.alias === join.parent), link = props.links.find(l => l.id === join.relation);
    rows.push({ alias: join.alias, objectType: String(link?.[join.direction === 'forward' ? 'to' : 'from'] ?? ''), depth: source ? source.depth + 1 : 5 });
  }
  return rows;
});
const nodeOptions = computed(() => nodes.value.map(n => ({ value: n.alias, label: `${n.alias} · ${props.objects.find(o => o.id === n.objectType)?.name ?? n.objectType}` })));
const relationOptions = computed(() => {
  const source = nodes.value.find(n => n.alias === parent.value);
  if (!source || source.depth >= 4) return [];
  return props.links.filter(l => l.status === '已发布').flatMap(l => {
    const options = [];
    if (l.from === source.objectType) options.push({ value: `forward:${l.id}`, label: `${l.name} → ${props.objects.find(o => o.id === l.to)?.name ?? l.to}（正向）` });
    if (l.to === source.objectType) options.push({ value: `reverse:${l.id}`, label: `${l.reverse || l.name} → ${props.objects.find(o => o.id === l.from)?.name ?? l.from}（反向）` });
    return options;
  });
});
const fields = computed(() => nodes.value.flatMap(n => (properties.value[n.objectType] ?? []).map(p => ({ value: `${n.alias}.${p.api}`, label: `${n.alias} · ${p.name}（${p.api}）`, type: p.type }))));
const numericFields = computed(() => fields.value.filter(f => ['int', 'integer', 'decimal', 'float', 'double', 'number', '整数', '小数', '金额', '百分比'].includes(f.type)));
const aggregations = [['sum', '合计'], ['count', '计数'], ['avg', '平均'], ['min', '最小'], ['max', '最大'], ['count_distinct', '去重计数']].map(([value, label]) => ({ value, label }));
let seq = 0;
watch(() => JSON.stringify([definitionContext().key, nodes.value.map(n => n.objectType)]), async () => {
  const my = ++seq; error.value = ''; loading.value = true; properties.value = {};
  try {
    const ids = [...new Set(nodes.value.map(n => n.objectType).filter(Boolean))];
    const rows = await Promise.all(ids.map(async id => [id, await definitionProperties(id)] as const));
    if (my === seq) properties.value = Object.fromEntries(rows);
  } catch (e) { if (my === seq) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === seq) loading.value = false; }
}, { immediate: true });
onBeforeUnmount(() => { ++seq; });
watch(fields, value => emit('fields', value), { immediate: true });
const validation = computed(() => {
  const plan = props.plan, aliases = nodes.value.map(n => n.alias);
  if (!publishedObjects.value.some(o => o.id === plan.root.objectType)) return '请选择已发布的起始对象';
  if (plan.joins.length > 7 || nodes.value.some(n => n.depth > 4)) return '关系图最多8个对象、4跳';
  if (new Set(aliases).size !== aliases.length || aliases.some(a => !/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(a))) return '对象别名须唯一、以字母开头并仅含字母、数字或下划线';
  for (const join of plan.joins) {
    const source = nodes.value.find(n => n.alias === join.parent), link = props.links.find(l => l.id === join.relation && l.status === '已发布');
    if (!source || !link || link[join.direction === 'forward' ? 'from' : 'to'] !== source.objectType) return '关系路径已变化，请重新选择关联';
  }
  if (!plan.measures.length || plan.measures.length > 16) return '请配置1至16个度量';
  if (new Set(plan.measures.map(m => m.id)).size !== plan.measures.length) return '度量编码不能重复';
  for (const measure of plan.measures) {
    if (!/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(measure.id)) return '度量编码须以字母开头，仅含字母、数字和下划线';
    if (measure.aggregation !== 'count' && !measure.expression?.trim()) return '请选择度量字段或填写行表达式';
    if (!measure.grain.length || measure.grain.length > 4 || measure.grain.some(a => !aliases.includes(a))) return '每个度量须选择1至4个贡献对象';
  }
  if (plan.dimensions.length > 6 || new Set(plan.dimensions.map(d => d.id)).size !== plan.dimensions.length) return '分组字段最多6项，编码不能重复';
  if (plan.dimensions.some(d => !/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(d.id) || !d.label.trim() || !fields.value.some(f => f.value === d.field))) return '请补全分组编码、名称和真实字段';
  return error.value || (loading.value ? '正在加载关系字段' : '');
});
watch(validation, value => emit('invalid', value), { immediate: true });
function addJoin() {
  if (props.disabled || props.plan.joins.length >= 7 || !relationOptions.value.some(o => o.value === relation.value)) return;
  const split = relation.value.indexOf(':'), direction = relation.value.slice(0, split) as 'forward' | 'reverse';
  let index = 2;
  while (nodes.value.some(n => n.alias === `obj${index}`)) index++;
  props.plan.joins.push({ alias: `obj${index}`, parent: parent.value, relation: relation.value.slice(split + 1), direction, kind: joinKind.value });
  relation.value = '';
}
function removeJoin(alias: string) {
  const removed = new Set([alias]);
  for (const join of props.plan.joins) if (removed.has(join.parent)) removed.add(join.alias);
  props.plan.joins.splice(0, props.plan.joins.length, ...props.plan.joins.filter(j => !removed.has(j.alias)));
  if (removed.has(parent.value)) parent.value = props.plan.root.alias;
}
function addMeasure() {
  let index = 1;
  while (props.plan.measures.some(m => m.id === `m${index}`)) index++;
  props.plan.measures.push({ id: `m${index}`, aggregation: 'sum', expression: '', grain: [props.plan.root.alias], allocation: 'exclusive' });
  selectedMeasure.value = props.plan.measures.length - 1; section.value = 'measures';
}
function addDimension() {
  let index = 1;
  while (props.plan.dimensions.some(d => d.id === `d${index}`)) index++;
  props.plan.dimensions.push({ id: `d${index}`, label: '', field: '' });
  section.value = 'dimensions';
}
function focusInvalid() {
  if (!props.plan.root.objectType) { section.value = 'paths'; return; }
  const measureIndex = props.plan.measures.findIndex((measure, index) =>
    !/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(measure.id)
    || props.plan.measures.findIndex(other => other.id === measure.id) !== index
    || (measure.aggregation !== 'count' && !measure.expression?.trim())
    || !measure.grain.length || measure.grain.length > 4
    || measure.grain.some(alias => !nodes.value.some(node => node.alias === alias)));
  if (!props.plan.measures.length || props.plan.measures.length > 16 || measureIndex >= 0) {
    section.value = 'measures'; selectedMeasure.value = Math.max(0, measureIndex); expressionMode.value = 'basic';
    return;
  }
  if (props.plan.dimensions.length > 6 || props.plan.dimensions.some((dimension, index) =>
    !/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(dimension.id) || !dimension.label.trim()
    || props.plan.dimensions.findIndex(other => other.id === dimension.id) !== index
    || !fields.value.some(field => field.value === dimension.field))) {
    section.value = 'dimensions';
    return;
  }
  section.value = 'paths';
}

defineExpose({ focusInvalid });
</script>

<template>
  <div class="relation-metric-editor">
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <a-tabs v-model:active-key="section" class="relation-editor-tabs">
      <a-tab-pane key="paths" tab="关系路径">
    <a-form-item label="起始对象" required><a-select v-model:value="plan.root.objectType" :disabled="disabled || !!plan.joins.length" show-search option-filter-prop="label" placeholder="选择已发布对象" :options="publishedObjects.map(o => ({ value: o.id, label: `${o.name}（${o.api}）` }))" /></a-form-item>
    <div class="rm-heading"><strong>关系路径</strong><span class="t-12 c-3">根对象 {{ plan.root.alias }} · 最多4跳、8个对象</span></div>
    <p class="t-12 c-3">自关系按不同对象角色配置；多对多按贡献身份去重，含中间对象的关系须逐跳添加。ES明细沿已发布关系的有界父键读取，每项度量独立聚合。</p>
    <div v-for="join in plan.joins" :key="join.alias" class="rm-path">
      <span :title="`${join.parent} → ${links.find(link => link.id === join.relation)?.name || join.relation} → ${join.alias}`">{{ join.parent }} → {{ links.find(l => l.id === join.relation)?.name ?? join.relation }} · {{ join.direction === 'forward' ? '正向' : '反向' }} → {{ nodeOptions.find(n => n.value === join.alias)?.label }}</span>
      <a-select v-model:value="join.kind" aria-label="关联方式" :disabled="disabled" :options="[{ value: 'left', label: '保留未关联对象' }, { value: 'inner', label: '只保留匹配对象' }]" />
      <a-button size="small" :disabled="disabled" @click="removeJoin(join.alias)">移除分支</a-button>
    </div>
    <div class="rm-add-path">
      <a-select v-model:value="parent" aria-label="从哪个对象关联" :disabled="disabled" :options="nodeOptions" @change="relation = ''" />
      <a-select v-model:value="relation" aria-label="已发布关系及方向" :disabled="disabled" show-search option-filter-prop="label" placeholder="选择已发布关系及方向" :options="relationOptions" />
      <a-select v-model:value="joinKind" aria-label="新增关联方式" :disabled="disabled" :options="[{ value: 'left', label: '保留未关联对象' }, { value: 'inner', label: '只保留匹配对象' }]" />
      <a-button :disabled="disabled || !relation || plan.joins.length >= 7" @click="addJoin">添加关联</a-button>
    </div>
      </a-tab-pane>
      <a-tab-pane key="measures" tab="度量与粒度">
    <div class="rm-heading"><strong>度量与贡献粒度</strong><a-button size="small" :disabled="disabled || plan.measures.length >= 16" @click="addMeasure">新增度量</a-button></div>
    <p class="t-12 c-3">按贡献对象主键组合去重后聚合。跨组归属决定同一贡献记录能否在不同分组重复计入。</p>
    <a-select v-model:value="selectedMeasure" aria-label="编辑度量" :options="plan.measures.map((measure,index) => ({value:index,label:measure.id}))" class="rm-measure-choice" />
    <div v-for="entry in visibleMeasures" :key="entry.index" class="rm-card">
      <a-radio-group v-model:value="expressionMode" :options="[{value:'basic',label:'度量设置'},{value:'expression',label:'行表达式'}]" class="rm-expression-mode" />
      <template v-if="expressionMode === 'basic'">
      <div class="rm-grid">
        <a-form-item label="度量编码" required><a-input v-model:value="entry.measure.id" :disabled="disabled" :maxlength="32" /></a-form-item>
        <a-form-item label="聚合方式"><a-select v-model:value="entry.measure.aggregation" :disabled="disabled" :options="aggregations" /></a-form-item>
        <a-form-item label="贡献对象" required><a-select v-model:value="entry.measure.grain" mode="multiple" max-tag-count="responsive" :disabled="disabled" :options="nodeOptions" /></a-form-item>
        <a-form-item label="跨组归属"><a-select v-model:value="entry.measure.allocation" :disabled="disabled" :options="[{ value: 'exclusive', label: '禁止跨组' }, { value: 'per_group', label: '每组独立' }]" /></a-form-item>
      </div>
      <a-form-item label="度量字段" :extra="entry.measure.aggregation === 'count' ? '留空时按贡献粒度计数' : undefined"><a-select :value="fields.some(f => f.value === entry.measure.expression) ? entry.measure.expression : undefined" allow-clear show-search option-filter-prop="label" :disabled="disabled" placeholder="选择真实对象属性" :options="['count', 'count_distinct', 'min', 'max'].includes(entry.measure.aggregation) ? fields : numericFields" @change="(value: string | undefined) => entry.measure.expression = value || ''" /></a-form-item>
            </template>
      <div v-else class="rm-expression-editor"><a-form-item label="表达式"><a-textarea v-model:value="entry.measure.expression" :disabled="disabled" :rows="2" placeholder="选择字段，或填写由字段和算术运算组成的行表达式" /></a-form-item><a-select :value="undefined" show-search option-filter-prop="label" :disabled="disabled" placeholder="插入字段" :options="fields" @change="(value: string) => entry.measure.expression = `${entry.measure.expression || ''}${value}`" /></div>
      <a-form-item label="度量过滤" tooltip="此条件仅筛选本度量的贡献对象。">
        <a-textarea v-model:value="entry.measure.filter" :disabled="disabled" :rows="2" :maxlength="4000"
          placeholder="按需填写使用对象别名和属性的条件表达式" />
      </a-form-item>
      <a-select :value="undefined" show-search option-filter-prop="label" aria-label="向度量过滤插入字段"
        :disabled="disabled" placeholder="向度量过滤插入字段" :options="fields"
        @change="(value: string) => entry.measure.filter = `${entry.measure.filter || ''}${value}`" />
      <a-button size="small" :disabled="disabled" @click="plan.measures.splice(entry.index, 1)">移除度量</a-button>
    </div>
      </a-tab-pane>
      <a-tab-pane key="dimensions" tab="查询分组">
    <div class="rm-heading"><strong>可查询分组</strong><a-button size="small" :disabled="disabled || plan.dimensions.length >= 6" @click="addDimension">新增分组</a-button></div>
    <div v-for="(dimension, i) in plan.dimensions" :key="i" class="rm-dimension">
      <a-input v-model:value="dimension.id" aria-label="分组编码" :disabled="disabled" placeholder="分组编码" :maxlength="32" />
      <a-input v-model:value="dimension.label" aria-label="分组名称" :disabled="disabled" placeholder="分组名称" :maxlength="64" />
      <a-select v-model:value="dimension.field" aria-label="分组字段" :disabled="disabled" show-search option-filter-prop="label" placeholder="真实对象属性" :options="fields" />
      <a-button size="small" :disabled="disabled" @click="plan.dimensions.splice(i, 1)">移除</a-button>
    </div>
      </a-tab-pane>
    </a-tabs>
    <a-alert v-if="validation && !loading && !error" type="warning" :message="validation" show-icon />
  </div>
</template>

<style scoped>
.relation-metric-editor { display: flex; flex-direction: column; height: 100%; min-height: 0; gap: var(--space-3); }
.relation-editor-tabs { flex: 1; min-height: 0; }
.relation-editor-tabs :deep(.ant-tabs-content-holder) { flex: 1; min-height: 0; }
.relation-editor-tabs :deep(.ant-tabs-content), .relation-editor-tabs :deep(.ant-tabs-tabpane) { height: 100%; min-height: 0; }
.rm-expression-mode { margin-bottom: var(--space-3); }
.rm-expression-editor { display: grid; gap: var(--space-3); }
.rm-measure-choice { width: min(400px, 100%); margin-bottom: var(--space-3); }

.rm-heading, .rm-path { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.rm-path { padding: 10px 12px; border: var(--border); border-radius: var(--radius); }
.rm-path > span { flex: 1; min-width: 180px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rm-path .ant-select { min-width: 170px; }
.rm-add-path { display: grid; grid-template-columns: minmax(120px, 1fr) minmax(180px, 2fr) 170px auto; gap: 8px; }
.rm-card { border: var(--border); border-radius: var(--radius); padding: 12px; background: var(--g2); }
.rm-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 12px; }
.rm-dimension { display: grid; grid-template-columns: 100px 140px minmax(160px, 1fr) auto; gap: 8px; }
.rm-add-path > *, .rm-dimension > * { min-width: 0; }
@media (max-width: 760px) { .rm-add-path, .rm-dimension { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
