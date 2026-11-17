<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import dayjs from 'dayjs';
import { message } from 'ant-design-vue';
import { apiClient, currentApiContext, type PageResult } from '@/api/http';
import { applyModelChange, fetchCurrentAfterWrite } from '@/api/static';
import * as goals from '@/api/goals';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import EditableTable, { type EditableColumn } from '@/components/EditableTable.vue';
import FunctionInput from '@/pages/functions/FunctionInput.vue';
import type { FunctionSchema } from '@/api/functions';

interface Effect { field: string; source: Record<string, any> }
interface Outcome { name: string; result: 'success' | 'failure' | 'unknown'; effects: Effect[]; unchanged: boolean; unknownFields: string[] }
interface Simulation { schemaVersion: number; minDurationSeconds: number; maxDurationSeconds: number; notBefore: string | null; deadline: string | null; outcomes: Outcome[] }

const props = defineProps<{ actionId: string; name: string; disabled: boolean; inline?: boolean }>();
const emit = defineEmits<{ saved: [id: string] }>();
const api = apiClient('action');
const confirm = useConfirmStore();
const open = ref(false), busy = ref(false), loading = ref(false), error = ref('');
const blank = (): Simulation => ({ schemaVersion: 1, minDurationSeconds: 0, maxDurationSeconds: 0, notBefore: null, deadline: null, outcomes: [] });
const form = ref<Simulation>(blank()), baseline = ref(''), original = ref<Simulation | null>(null), lockVersion = ref<number>();
const parameters = ref<{ api: string; name: string }[]>([]), properties = ref<{ api: string; name: string; type: string }[]>([]);
const dirty = computed(() => (props.inline || open.value) && !!baseline.value && JSON.stringify(form.value) !== baseline.value);
const guard = useUnsavedGuard(dirty);
const scope = () => JSON.stringify([currentApiContext(), props.actionId]);
let sequence = 0;

const effectColumns: EditableColumn[] = [
  { key: 'field', title: '改变的属性', width: '32%' },
  { key: 'sourceKind', title: '预计取值来源', width: '24%' },
  { key: 'value', title: '取值内容' },
];
const effectKeys = new WeakMap<object, number>();
let nextEffectKey = 1;
const effectRowKey = (row: Effect) => {
  if (!effectKeys.has(row)) effectKeys.set(row, nextEffectKey++);
  return effectKeys.get(row)!;
};
const outcomeKeys = new WeakMap<object, number>();
let nextOutcomeKey = 1;
const outcomeKey = (row: Outcome) => {
  if (!outcomeKeys.has(row)) outcomeKeys.set(row, nextOutcomeKey++);
  return outcomeKeys.get(row)!;
};

function effectSchema(item: Effect): FunctionSchema {
  const type = properties.value.find(p => p.api === item.field)?.type;
  return { type: ['number', 'int', 'integer', 'decimal', 'float', 'double'].includes(type || '') ? 'number' : ['boolean', 'bool'].includes(type || '') ? 'boolean' : 'string' };
}
function effectSourceKind(item: Effect) {
  return item.source.function ? 'function' : item.source.param !== undefined ? 'param' : item.source.value === null ? 'null' : 'value';
}
function changeEffectSource(item: Effect, value: string) {
  const s = effectSchema(item);
  item.source = value === 'param' ? { param: '' } : { value: value === 'null' ? null : s.type === 'number' ? 0 : s.type === 'boolean' ? false : '' };
}
function createEffect(outcome: Outcome): Effect {
  outcome.unchanged = false;
  return { field: '', source: { value: '' } };
}
function cases() {
  form.value.outcomes = [
    { name: '成功', result: 'success', effects: [], unchanged: false, unknownFields: [] },
    { name: '失败', result: 'failure', effects: [], unchanged: false, unknownFields: [] },
    { name: '结果未知', result: 'unknown', effects: [], unchanged: false, unknownFields: [] },
  ];
}
function dateChanged(value: unknown, key: 'notBefore' | 'deadline') { form.value[key] = dayjs.isDayjs(value) ? value.toISOString() : null; }
function setDuration(key: 'minDurationSeconds' | 'maxDurationSeconds', value: unknown) { form.value[key] = Number(value ?? 0); }
function addCase() { form.value.outcomes.push({ name: `新情景 ${form.value.outcomes.length + 1}`, result: 'failure', effects: [], unchanged: false, unknownFields: [] }); }
function removeCase(index: number) { form.value.outcomes.splice(index, 1); }

async function load() {
  const request = ++sequence, key = scope();
  loading.value = true; error.value = ''; lockVersion.value = undefined;
  try {
    const version = await fetchCurrentAfterWrite();
    const definition = await api.get<{ targetKind?: string; simulation?: Simulation }>(`/action-types/${encodeURIComponent(props.actionId)}`);
    if (request !== sequence || key !== scope() || (!open.value && !props.inline)) return;
    original.value = definition.simulation ?? null;
    form.value = { ...blank(), ...JSON.parse(JSON.stringify(original.value || {})) };
    form.value.outcomes = form.value.outcomes.map(o => ({ ...o, unknownFields: o.unknownFields ?? [] }));
    baseline.value = JSON.stringify(form.value);
    const params: { api: string; name: string }[] = [];
    for (let page = 1;; page++) {
      const result = await api.get<PageResult<{ api: string; name: string }>>(`/action-types/${encodeURIComponent(props.actionId)}/params`, { query: { page, size: 200 } });
      if (request !== sequence || key !== scope()) return;
      params.push(...result.items);
      if (params.length >= result.total) break;
      if (!result.items.length) throw Error('参数目录不完整');
    }
    const fields: { api: string; name: string; type: string }[] = [];
    if (definition.targetKind) {
      let offset: number | null = 0;
      do {
        const page = await goals.definition('objects', definition.targetKind, 'properties', offset);
        if (request !== sequence || key !== scope()) return;
        fields.push(...(page.data as { value: { api: string; name: string; type: string } }[]).map(r => r.value));
        offset = page.nextOffset as number | null;
      } while (offset !== null);
    }
    if (request !== sequence || key !== scope()) return;
    parameters.value = params; properties.value = fields; lockVersion.value = version.lockVersion;
  } catch (cause) { if (request === sequence) error.value = cause instanceof Error ? cause.message : '读取失败'; }
  finally { if (request === sequence) loading.value = false; }
}

async function reload() {
  const request = sequence, key = scope();
  await guard(() => { if ((open.value || props.inline) && request === sequence && key === scope() && !busy.value) void load(); });
}

function validateSimulation(): string {
  if (!dirty.value) return '';
  if (loading.value) return '推演合同仍在加载中';
  if (error.value) return error.value;
  if (form.value.maxDurationSeconds && form.value.maxDurationSeconds < form.value.minDurationSeconds) return '最长耗时不能短于最短耗时';
  if (form.value.outcomes.length && new Set(form.value.outcomes.map(o => o.result)).size !== 3) return '情景需要覆盖成功、失败及结果未知';
  if (new Set(form.value.outcomes.map(o => o.name.trim())).size !== form.value.outcomes.length) return '情景名称不能重复';
  if (form.value.outcomes.some(o => o.unknownFields.length > 20)) return '每个情景最多设置20个无法确定的属性';
  if (form.value.outcomes.some(o => !o.name.trim() || (!o.unchanged && !o.effects.length && !o.unknownFields.length) || (o.unchanged && (o.effects.length || o.unknownFields.length)) || o.effects.some(e => !e.field || e.source.param === '' || o.unknownFields.includes(e.field)))) {
    return '请逐项设置情景效果，或明确声明建模字段不变';
  }
  return '';
}

function buildSimulationRow() {
  if (!dirty.value || loading.value || error.value) return null;
  return {
    key: 'simulation',
    op: (original.value === null ? 'add' : 'update') as 'add' | 'update',
    before: original.value,
    after: JSON.parse(JSON.stringify(form.value)) as Simulation,
  };
}

async function save(clear = false) {
  if ((!open.value && !props.inline) || busy.value || loading.value || props.disabled || lockVersion.value === undefined) return;
  if (!clear) {
    const issue = validateSimulation();
    if (issue) { error.value = issue; return; }
  }
  const key = scope(), id = props.actionId;
  busy.value = true; error.value = '';
  try {
    await applyModelChange({ kind: 'action', id, name: props.name }, [{ section: 'def', rows: [{ key: 'simulation', op: original.value === null ? 'add' : 'update', before: original.value, after: clear ? null : form.value }] }], lockVersion.value);
    if (key !== scope()) return;
    if (clear) {
      original.value = null;
      form.value = blank();
    } else {
      original.value = JSON.parse(JSON.stringify(form.value));
    }
    baseline.value = JSON.stringify(form.value);
    open.value = false;
    emit('saved', id);
    message.success(clear ? '推演合同已移除' : '推演合同已保存');
  } catch (cause) { if (key === scope()) error.value = cause instanceof Error ? cause.message : '保存失败'; }
  finally { busy.value = false; }
}

async function removeContract() {
  const key = scope(), request = sequence;
  if ((!open.value && !props.inline) || busy.value || props.disabled) return;
  if (await confirm.ask({ title: '移除推演合同', target: props.name, impact: '移除当前推演合同，保留原动作和历史推演记录。', danger: true, okText: '移除' })
    && (open.value || props.inline) && key === scope() && request === sequence) {
    await save(true);
  }
}

watch(() => [open.value, props.inline, props.actionId], ([isOpen, isInline, id]) => {
  if ((isOpen || isInline) && id) void load();
}, { immediate: true });
watch(scope, () => {
  sequence++; open.value = false; loading.value = false; form.value = blank(); original.value = null;
  parameters.value = []; properties.value = []; baseline.value = ''; lockVersion.value = undefined; error.value = '';
  if (props.inline && props.actionId) void load();
});
onBeforeUnmount(() => { sequence++; });

defineExpose({ dirty, validateSimulation, buildSimulationRow, reload, removeContract, original });
</script>

<template>
  <div class="sim-panel">
    <a-alert v-if="error" type="error" :message="error" show-icon class="sim-alert">
      <template #action><a-button size="small" :disabled="busy || loading" @click="reload">重新读取</a-button></template>
    </a-alert>

    <a-spin :spinning="loading">
      <a-form layout="vertical" :disabled="disabled || busy || loading" class="sim-form">
        <div class="sim-subhead">
          <span class="sim-label">耗时与时间窗口</span>
          <a-button v-if="original" danger type="link" size="small" :disabled="busy || loading || disabled || lockVersion === undefined" @click="removeContract">移除合同</a-button>
        </div>
        <div class="simulation-grid">
          <a-form-item label="最短耗时（秒）"><a-input-number :value="form.minDurationSeconds" :min="0" :max="604800" :precision="0" @update:value="value => setDuration('minDurationSeconds', value)" /></a-form-item>
          <a-form-item label="最长耗时（秒，0 为未建模）"><a-input-number :value="form.maxDurationSeconds" :min="0" :max="604800" :precision="0" @update:value="value => setDuration('maxDurationSeconds', value)" /></a-form-item>
          <a-form-item label="最早开始时间"><a-date-picker :value="form.notBefore ? dayjs(form.notBefore) : null" show-time format="YYYY-MM-DD HH:mm:ss" @change="value => dateChanged(value, 'notBefore')" /></a-form-item>
          <a-form-item label="最晚完成时间"><a-date-picker :value="form.deadline ? dayjs(form.deadline) : null" show-time format="YYYY-MM-DD HH:mm:ss" @change="value => dateChanged(value, 'deadline')" /></a-form-item>
        </div>

        <div class="sim-subhead sim-outcomes-head">
          <span class="sim-label">外部结果情景</span>
          <a-button v-if="!form.outcomes.length" :disabled="disabled || busy || loading" @click="cases">配置成功、失败及未知情景</a-button>
          <a-button v-else :disabled="disabled || busy || loading || form.outcomes.length >= 8" @click="addCase">+ 添加情景</a-button>
        </div>

        <div v-if="!form.outcomes.length" class="sim-empty">未配置结果推演情景</div>
        <div v-for="(item, idx) in form.outcomes" :key="outcomeKey(item)" class="sim-outcome">
          <div class="sim-outcome-head">
            <span class="sim-outcome-title">{{ item.name || `情景 ${idx + 1}` }}</span>
            <button type="button" class="ui-text-btn sim-remove" :disabled="disabled || busy || loading" @click="removeCase(idx)">删除情景</button>
          </div>
          <div class="simulation-grid">
            <a-form-item label="情景名称"><a-input v-model:value="item.name" :maxlength="80" /></a-form-item>
            <a-form-item label="结果类别"><a-select v-model:value="item.result" :options="[{ value: 'success', label: '成功' }, { value: 'failure', label: '失败' }, { value: 'unknown', label: '结果未知' }]" /></a-form-item>
          </div>
          <a-form-item class="sim-check-item">
            <a-checkbox v-model:checked="item.unchanged" :disabled="disabled || busy || loading || (item.effects.length > 0 || item.unknownFields.length > 0)">此情景下，建模字段保持不变</a-checkbox>
          </a-form-item>
          <a-form-item label="无法确定的属性">
            <a-select v-model:value="item.unknownFields" mode="multiple" :max-tag-count="4" :disabled="disabled || busy || loading || item.unchanged" :options="properties.map(p => ({ value: p.api, label: p.name }))" />
          </a-form-item>

          <EditableTable v-model:rows="item.effects" :columns="effectColumns" :row-key="row => effectRowKey(row)"
            :create-row="() => createEffect(item)" :max="20" add-text="添加属性效果" empty-text="暂无属性变化效果"
            :disabled="disabled || busy || loading || item.unchanged">
            <template #cell-field="{ row }">
              <a-select v-model:value="row.field" show-search option-filter-prop="label" placeholder="选择属性"
                :disabled="disabled || busy || loading" :options="properties.map(p => ({ value: p.api, label: p.name }))" />
            </template>
            <template #cell-sourceKind="{ row }">
              <a-select :value="effectSourceKind(row)" :disabled="disabled || busy || loading"
                :options="[{ value: 'value', label: '固定值' }, { value: 'param', label: '动作参数' }, { value: 'null', label: '空值' }, ...(effectSourceKind(row) === 'function' ? [{ value: 'function', label: '原已绑定函数' }] : [])]"
                @change="val => changeEffectSource(row, val)" />
            </template>
            <template #cell-value="{ row }">
              <a-select v-if="effectSourceKind(row) === 'param'" v-model:value="row.source.param" placeholder="选择参数"
                :disabled="disabled || busy || loading" :options="parameters.map(p => ({ value: p.api, label: p.name }))" />
              <FunctionInput v-else-if="effectSourceKind(row) === 'value'" v-model="row.source.value"
                :schema="effectSchema(row)" :disabled="disabled || busy || loading" />
              <span v-else class="sim-empty">{{ effectSourceKind(row) === 'null' ? '置为空值' : '保持原函数绑定' }}</span>
            </template>
          </EditableTable>
        </div>
      </a-form>
    </a-spin>
  </div>
</template>

<style scoped>
.sim-panel { display: flex; flex-direction: column; gap: 12px; }
.sim-alert { margin-bottom: 4px; }
.sim-form :deep(.ant-form-item) { margin-bottom: 12px; }
.sim-subhead { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.sim-outcomes-head { padding-top: 12px; border-top: 1px solid var(--line-subtle, var(--g4)); }
.sim-label { font-weight: 500; color: var(--text-1); }
.simulation-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0 24px; }
.simulation-grid :deep(.ant-input-number), .simulation-grid :deep(.ant-picker) { width: 100%; }
.sim-empty { color: var(--text-3); padding: 4px 0; }
.sim-outcome { padding: 12px 0; border-top: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 6px; }
.sim-outcome-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.sim-outcome-title { font-weight: 500; color: var(--text-1); }
.sim-remove { color: var(--text-3); }
.sim-remove:hover:not(:disabled) { color: var(--error); }
.sim-check-item { margin-bottom: 6px !important; }
@media (max-width: 720px) { .simulation-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
