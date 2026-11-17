<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import type { DefinitionProperty } from '@/api/definitionForms';
import ConditionReferencePicker from '../ConditionReferencePicker.vue';

const props = defineProps<{ value: string; kind: 'guard' | 'effect'; fields: DefinitionProperty[]; stateField: string; objectType?:string; params?: { api: string; name: string }[] }>();
const shared=computed(()=>{try{const data=JSON.parse(props.value);return props.kind==='guard'&&data?.v===2&&!!data.condition;}catch{return false;}});
const emit = defineEmits<{ 'update:value': [value: string]; problem: [message: string] }>();
type Row = { field: string; op: string; source: 'value' | 'param'; param: string; type: 'string' | 'number' | 'boolean' | 'null'; value: string | number | boolean | null; values: string[] };
const rows = ref<Row[]>([]), note = ref(''), legacy = ref(false), hydrating = ref(false);
const operations = [
  ['eq', '等于'], ['ne', '不等于'], ['gt', '大于'], ['gte', '大于等于'], ['lt', '小于'], ['lte', '小于等于'],
  ['in', '属于集合'], ['notIn', '不属于集合'], ['isNull', '为空'], ['notNull', '非空'],
].map(([value, label]) => ({ value, label }));
const types = [{ value: 'string', label: '文本' }, { value: 'number', label: '数值' }, { value: 'boolean', label: '布尔' }, { value: 'null', label: '空值' }];
const choices = computed(() => props.fields.filter(p => !p.sensitive && p.visibility !== 'hidden' && (props.kind === 'guard' || !p.pk && p.api !== props.stateField))
  .map(p => ({ value: p.api, label: `${p.name} · ${p.api}` })));
const isSet = (row: Row) => props.kind === 'guard' && ['in', 'notIn'].includes(row.op);
const noValue = (row: Row) => props.kind === 'guard' && ['isNull', 'notNull'].includes(row.op);
function scalar(row: Row, value = row.value) {
  if (row.type === 'null') return null;
  if (row.type === 'boolean') return value === true || value === 'true';
  if (row.type === 'number') return typeof value === 'number' ? value : Number(value);
  return String(value ?? '');
}
const problem = computed(() => {
  if (legacy.value) return '';
  if (rows.value.some(row => !choices.value.some(p => p.value === row.field))) return '请选择有效的公开属性';
  if (new Set(rows.value.map(row => row.field)).size !== rows.value.length && props.kind === 'effect') return '结果属性不能重复';
  if (rows.value.some(row => row.source === 'param' && !(props.params ?? []).some(p => p.api === row.param))) return '请选择当前动作的参数';
  if (rows.value.some(row => isSet(row) && (!row.values.length || row.values.length > 32))) return '集合须包含1至32个值';
  if (rows.value.some(row => row.type === 'number' && !noValue(row) && row.source !== 'param' &&
    (isSet(row) ? row.values.some(v => !v.trim() || !Number.isFinite(Number(v))) : row.value === null || row.value === '' || !Number.isFinite(scalar(row) as number)))) return '请填写有效数值';
  return '';
});
function encode() {
  if (legacy.value || shared.value) return;
  const body = props.kind === 'guard'
    ? { all: rows.value.map(row => ({ field: row.field, op: row.op, ...(!noValue(row) ? { value: isSet(row) ? row.values.map(v => scalar(row, v)) : scalar(row) } : {}) })) }
    : { set: Object.fromEntries(rows.value.map(row => [row.field, row.source === 'param' ? { param: row.param } : { value: scalar(row) }])) };
  const value = rows.value.length || note.value ? JSON.stringify({ v: 1, ...body, ...(note.value ? { note: note.value } : {}) }) : '';
  if (value !== props.value) emit('update:value', value);
}
function hydrate() {
  hydrating.value = true;
  let data: Record<string, unknown> | undefined;
  try { const parsed = JSON.parse(props.value); if (parsed?.v === 1 || props.kind==='guard'&&parsed?.v===2&&parsed.condition) data = parsed; } catch { /* Existing explanations remain visible until explicitly converted. */ }
  legacy.value = !!props.value && props.value !== '—' && !data;
  note.value = typeof data?.note === 'string' ? data.note : legacy.value ? props.value : '';
  const entries = props.kind === 'guard' ? Array.isArray(data?.all) ? data.all : []
    : data?.set && typeof data.set === 'object' ? Object.entries(data.set).map(([field, source]) => ({ field, ...(source as object) })) : [];
  rows.value = entries.map(item => {
    const value = item.value, first = Array.isArray(value) ? value[0] : value;
    return { field: item.field ?? '', op: item.op ?? 'eq', source: 'param' in item ? 'param' : 'value', param: item.param ?? '',
      type: first === null ? 'null' : typeof first === 'number' ? 'number' : typeof first === 'boolean' ? 'boolean' : 'string',
      value: Array.isArray(value) ? '' : value ?? '', values: Array.isArray(value) ? value.map(String) : [] };
  });
  hydrating.value = false;
}
watch(() => props.value, hydrate, { immediate: true });
watch([rows, note], () => { if (!hydrating.value) encode(); }, { deep: true, flush: 'sync' });
watch(problem, value => emit('problem', value), { immediate: true });
function add() {
  rows.value.push({ field: '', op: 'eq', source: 'value', param: '', type: 'string', value: '', values: [] });
}
function convert() { legacy.value = false; encode(); }
function valueType(row: Row) { row.value = row.type === 'number' ? 0 : row.type === 'boolean' ? false : row.type === 'null' ? null : ''; row.values = []; }
</script>

<template>
  <div class="lcc">
    <div class="lcc-heading"><span class="fw-600">{{ kind === 'guard' ? '执行条件（全部满足）' : '执行结果（同对象属性）' }}</span>
      <a-button v-if="!legacy&&!shared" size="small" @click="add">{{ kind === 'guard' ? '添加条件' : '添加结果' }}</a-button></div>
    <ConditionReferencePicker v-if="kind==='guard'" :value="value" :object-type="objectType" @update:value="emit('update:value',$event)" />
    <div v-if="shared" class="lcc-note"><p>当前迁移复用固定版本的业务条件；使用实际对象属性核验。</p><a-button size="small" @click="emit('update:value','')">改为本地属性条件</a-button></div>
    <a-alert v-else-if="legacy" type="warning" show-icon message="旧说明尚未转换，相关状态迁移将被阻止；其他属性编辑可继续。">
      <template #description><div class="lcc-note">{{ note }}</div><a-button size="small" @click="convert">保留说明并配置执行规则</a-button></template>
    </a-alert>
    <template v-else>
      <div v-if="!rows.length" class="t-12 c-3">{{ kind === 'guard' ? '无附加执行条件' : '无附加属性写入' }}</div>
      <div v-for="(row, index) in rows" :key="index" class="lcc-row">
        <a-select v-model:value="row.field" :aria-label="`${kind === 'guard' ? '条件' : '结果'}属性 ${index + 1}`" :options="choices" show-search option-filter-prop="label" placeholder="公开属性" />
        <a-select v-if="kind === 'guard'" v-model:value="row.op" :options="operations" aria-label="比较方式" />
        <a-select v-else v-model:value="row.source" :options="[{ value: 'value', label: '固定值' }, { value: 'param', label: '动作参数', disabled: !params?.length }]" aria-label="结果值来源" />
        <a-select v-if="row.source === 'param'" v-model:value="row.param" :options="(params ?? []).map(p => ({ value: p.api, label: `${p.name} · ${p.api}` }))" placeholder="选择参数" aria-label="结果参数" class="lcc-value" />
        <template v-else-if="!noValue(row)">
          <a-select v-model:value="row.type" :options="types" aria-label="值类型" @change="valueType(row)" />
          <a-select v-if="isSet(row)" v-model:value="row.values" mode="tags" :token-separators="[]" placeholder="输入值后按回车" aria-label="条件集合" />
          <a-input-number v-else-if="row.type === 'number'" v-model:value="row.value" aria-label="数值" />
          <a-select v-else-if="row.type === 'boolean'" v-model:value="row.value" :options="[{ value: true, label: 'true' }, { value: false, label: 'false' }]" aria-label="布尔值" />
          <a-input v-else-if="row.type === 'string'" v-model:value="row.value" :maxlength="512" placeholder="文本值" aria-label="文本值" />
          <span v-else class="c-3">null</span>
        </template>
        <a-button type="text" danger :aria-label="`移除${kind === 'guard' ? '条件' : '结果'} ${index + 1}`" @click="rows.splice(index, 1)">移除</a-button>
      </div>
      <a-input v-if="note" v-model:value="note" :maxlength="2000" aria-label="保留的说明" addon-before="说明" class="lcc-note" />
      <div v-if="problem" class="t-12 c-danger">{{ problem }}</div>
    </template>
  </div>
</template>

<style scoped>
.lcc { border-top: var(--border); padding: 12px 0 16px; }
.lcc-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 10px; }
.lcc-row { display: grid; grid-template-columns: minmax(170px, 1.4fr) 120px 90px minmax(130px, 1fr) 60px; gap: 8px; margin-bottom: 8px; align-items: start; }
.lcc-row > * { min-width: 0; width: 100%; }
.lcc-value { grid-column: span 2; }
.lcc-note { margin: 8px 0; white-space: pre-wrap; }
@media (max-width: 900px) { .lcc-row { grid-template-columns: 1fr 110px; } .lcc-row > :last-child { width: auto; justify-self: end; } }
</style>
