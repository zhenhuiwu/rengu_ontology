<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import dayjs from 'dayjs';
import { message } from 'ant-design-vue';
import { apiClient, currentApiContext, type PageResult } from '@/api/http';
import { applyModelChange, fetchCurrentAfterWrite } from '@/api/static';
import * as goals from '@/api/goals';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import FunctionInput from '@/pages/functions/FunctionInput.vue';
import type { FunctionSchema } from '@/api/functions';

interface Effect { field: string; source: Record<string, any> }
interface Outcome { name: string; result: 'success' | 'failure' | 'unknown'; effects: Effect[]; unchanged: boolean; unknownFields: string[] }
interface Simulation { schemaVersion: number; minDurationSeconds: number; maxDurationSeconds: number; notBefore: string | null; deadline: string | null; outcomes: Outcome[] }
const props = defineProps<{ actionId: string; name: string; disabled: boolean }>();
const emit = defineEmits<{ saved: [id: string] }>();
const api = apiClient('action');
const confirm = useConfirmStore();
const open = ref(false), busy = ref(false), loading = ref(false), error = ref(''), tab = ref('time');
const blank = (): Simulation => ({ schemaVersion: 1, minDurationSeconds: 0, maxDurationSeconds: 0, notBefore: null, deadline: null, outcomes: [] });
const form = ref<Simulation>(blank()), baseline = ref(''), original = ref<Simulation | null>(null), lockVersion = ref<number>();
const parameters = ref<{ api: string; name: string }[]>([]), properties = ref<{ api: string; name: string; type: string }[]>([]);
const selectedCase = ref(0), selectedEffect = ref(0);
const currentCase = computed(() => form.value.outcomes[selectedCase.value]);
const effect = computed(() => currentCase.value?.effects[selectedEffect.value]);
const dirty = computed(() => open.value && JSON.stringify(form.value) !== baseline.value);
const guard = useUnsavedGuard(dirty);
const scope = () => JSON.stringify([currentApiContext(), props.actionId]);
let sequence = 0;
const schema = computed<FunctionSchema>(() => {
  const type = properties.value.find(p => p.api === effect.value?.field)?.type;
  return { type: ['number', 'int', 'integer', 'decimal', 'float', 'double'].includes(type || '') ? 'number' : ['boolean', 'bool'].includes(type || '') ? 'boolean' : 'string' };
});
const sourceKind = computed(() => effect.value?.source.function ? 'function' : effect.value?.source.param !== undefined ? 'param' : effect.value?.source.value === null ? 'null' : 'value');
function changeSource(value: string) { if (effect.value) effect.value.source = value === 'param' ? { param: '' } : { value: value === 'null' ? null : schema.value.type === 'number' ? 0 : schema.value.type === 'boolean' ? false : '' }; }
function cases() { form.value.outcomes = [{ name: '成功', result: 'success', effects: [], unchanged: false, unknownFields: [] }, { name: '失败', result: 'failure', effects: [], unchanged: false, unknownFields: [] }, { name: '结果未知', result: 'unknown', effects: [], unchanged: false, unknownFields: [] }]; selectedCase.value = 0; }
function addEffect() { if (!currentCase.value) return; currentCase.value.unchanged = false; currentCase.value.effects.push({ field: '', source: { value: '' } }); selectedEffect.value = currentCase.value.effects.length - 1; }
function removeEffect() { currentCase.value?.effects.splice(selectedEffect.value, 1); selectedEffect.value = Math.max(0, selectedEffect.value - 1); }
function dateChanged(value: unknown, key: 'notBefore' | 'deadline') { form.value[key] = dayjs.isDayjs(value) ? value.toISOString() : null; }
function setDuration(key: 'minDurationSeconds' | 'maxDurationSeconds', value: unknown) { form.value[key] = Number(value ?? 0); }
function addCase() { form.value.outcomes.push({ name: `新情景 ${form.value.outcomes.length + 1}`, result: 'failure', effects: [], unchanged: false, unknownFields: [] }); selectedCase.value = form.value.outcomes.length - 1; }
function removeCase() { form.value.outcomes.splice(selectedCase.value, 1); selectedCase.value = Math.max(0, selectedCase.value - 1); }
async function load() {
  const request = ++sequence, key = scope();
  loading.value = true; error.value = ''; lockVersion.value = undefined;
  try {
    const version = await fetchCurrentAfterWrite();
    const definition = await api.get<{ targetKind?: string; simulation?: Simulation }>(`/action-types/${encodeURIComponent(props.actionId)}`);
    if (request !== sequence || key !== scope() || !open.value) return;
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
async function edit() { if (props.disabled || busy.value) return; open.value = true; tab.value = 'time'; selectedCase.value = 0; selectedEffect.value = 0; await load(); }
async function close() {
  if (busy.value) return;
  const request = sequence, key = scope();
  await guard(() => { if (request === sequence && key === scope() && !busy.value) { open.value = false; sequence++; } });
}
async function reload() {
  const request = sequence, key = scope();
  await guard(() => { if (open.value && request === sequence && key === scope() && !busy.value) void load(); });
}
async function removeContract() {
  const key = scope(), request = sequence;
  if (!open.value || busy.value || props.disabled) return;
  if (await confirm.ask({ title: '移除推演合同', target: props.name, impact: '移除当前推演合同，保留原动作和历史推演记录。', danger: true, okText: '移除' }) && open.value && key === scope() && request === sequence) await save(true);
}
async function save(clear = false) {
  if (!open.value || busy.value || loading.value || props.disabled || lockVersion.value === undefined) return;
  if (!clear && form.value.maxDurationSeconds && form.value.maxDurationSeconds < form.value.minDurationSeconds) { error.value = '最长耗时不能短于最短耗时'; return; }
  if (!clear && form.value.outcomes.length && new Set(form.value.outcomes.map(o => o.result)).size !== 3) { error.value = '情景需要覆盖成功、失败及结果未知'; tab.value = 'external'; return; }
  if (!clear && new Set(form.value.outcomes.map(o => o.name.trim())).size !== form.value.outcomes.length) { error.value = '情景名称不能重复'; tab.value = 'external'; return; }
  if (!clear && form.value.outcomes.some(o => o.unknownFields.length > 20)) { error.value = '每个情景最多设置20个无法确定的属性'; tab.value = 'external'; return; }
  if (!clear && form.value.outcomes.some(o => !o.name.trim() || (!o.unchanged && !o.effects.length && !o.unknownFields.length) || (o.unchanged && (o.effects.length || o.unknownFields.length)) || o.effects.some(e => !e.field || e.source.param === '' || o.unknownFields.includes(e.field)))) { error.value = '请逐项设置情景效果，或明确声明建模字段不变'; tab.value = 'external'; return; }
  const key = scope(), id = props.actionId;
  busy.value = true; error.value = '';
  try {
    await applyModelChange({ kind: 'action', id, name: props.name }, [{ section: 'def', rows: [{ key: 'simulation', op: original.value === null ? 'add' : 'update', before: original.value, after: clear ? null : form.value }] }], lockVersion.value);
    if (key !== scope()) return;
    baseline.value = JSON.stringify(form.value); open.value = false; emit('saved', id); message.success('推演合同已保存');
  } catch (cause) { if (key === scope()) error.value = cause instanceof Error ? cause.message : '保存失败'; }
  finally { busy.value = false; }
}
watch(scope, () => {
  sequence++; open.value = false; loading.value = false; form.value = blank(); original.value = null;
  parameters.value = []; properties.value = []; baseline.value = ''; lockVersion.value = undefined; error.value = '';
});
watch(selectedCase, () => { selectedEffect.value = 0; });
onBeforeUnmount(() => { sequence++; });
</script>

<template>
  <a-button :disabled="disabled" @click="edit">推演合同</a-button>
  <a-modal :open="open" title="推演合同" :width="'min(760px, 94vw)'" :mask-closable="false" :closable="!busy" :keyboard="!busy" @cancel="close">
    <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" :disabled="busy || loading" @click="reload">重新读取</a-button></template></a-alert>
    <a-spin :spinning="loading">
      <a-tabs v-model:active-key="tab"><a-tab-pane key="time" tab="耗时与窗口" /><a-tab-pane key="external" tab="外部结果情景" /></a-tabs>
      <a-form layout="vertical" :disabled="disabled || busy || loading">
        <div v-if="tab === 'time'" class="simulation-grid">
          <a-form-item label="最短耗时（秒）"><a-input-number :value="form.minDurationSeconds" :min="0" :max="604800" :precision="0" @update:value="(value: unknown) => setDuration('minDurationSeconds', value)" /></a-form-item>
          <a-form-item label="最长耗时（秒，0为未建模）"><a-input-number :value="form.maxDurationSeconds" :min="0" :max="604800" :precision="0" @update:value="(value: unknown) => setDuration('maxDurationSeconds', value)" /></a-form-item>
          <a-form-item label="最早开始时间"><a-date-picker :value="form.notBefore ? dayjs(form.notBefore) : null" show-time format="YYYY-MM-DD HH:mm:ss" @change="(value: unknown) => dateChanged(value, 'notBefore')" /></a-form-item>
          <a-form-item label="最晚完成时间"><a-date-picker :value="form.deadline ? dayjs(form.deadline) : null" show-time format="YYYY-MM-DD HH:mm:ss" @change="(value: unknown) => dateChanged(value, 'deadline')" /></a-form-item>
        </div>
        <template v-else>
          <a-button v-if="!form.outcomes.length" @click="cases">配置成功、失败及未知情景</a-button>
          <template v-else>
            <div class="simulation-tools"><a-select v-model:value="selectedCase" aria-label="选择结果情景" :options="form.outcomes.map((o, i) => ({ value: i, label: o.name }))" /><a-button :disabled="disabled || busy || loading || form.outcomes.length >= 8" @click="addCase">添加情景</a-button><a-button danger :disabled="disabled || busy || loading" @click="removeCase">删除情景</a-button></div>
            <template v-if="currentCase">
              <a-form-item label="情景名称"><a-input v-model:value="currentCase.name" :maxlength="80" /></a-form-item>
              <a-form-item label="结果类别"><a-select v-model:value="currentCase.result" :options="[{ value: 'success', label: '成功' }, { value: 'failure', label: '失败' }, { value: 'unknown', label: '结果未知' }]" /></a-form-item>
              <a-form-item><a-checkbox v-model:checked="currentCase.unchanged" :disabled="disabled || busy || loading || (currentCase.effects.length > 0 || currentCase.unknownFields.length > 0)">此情景下，建模字段保持不变</a-checkbox></a-form-item>
              <a-form-item label="无法确定的属性"><a-select v-model:value="currentCase.unknownFields" mode="multiple" :max-tag-count="2" :disabled="disabled || busy || loading || currentCase.unchanged" :options="properties.map(p => ({ value: p.api, label: p.name }))" /></a-form-item>
              <div class="simulation-tools"><a-select v-if="currentCase.effects.length" v-model:value="selectedEffect" aria-label="选择效果" :options="currentCase.effects.map((e, i) => ({ value: i, label: properties.find(p => p.api === e.field)?.name || '待配置效果' }))" /><a-button :disabled="disabled || busy || loading || currentCase.unchanged || currentCase.effects.length >= 20" @click="addEffect">添加效果</a-button><a-button v-if="effect" danger :disabled="disabled || busy || loading" @click="removeEffect">删除效果</a-button></div>
              <template v-if="effect">
                <a-form-item label="改变的属性"><a-select v-model:value="effect.field" show-search option-filter-prop="label" :options="properties.map(p => ({ value: p.api, label: p.name }))" /></a-form-item>
                <a-form-item label="预计取值"><a-select :value="sourceKind" :options="[{ value: 'value', label: '固定值' }, { value: 'param', label: '动作参数' }, { value: 'null', label: '空值' }, ...(sourceKind === 'function' ? [{ value: 'function', label: '原已绑定函数' }] : [])]" @change="changeSource" /></a-form-item>
                <a-form-item v-if="sourceKind === 'param'" label="参数"><a-select v-model:value="effect.source.param" :options="parameters.map(p => ({ value: p.api, label: p.name }))" /></a-form-item>
                <FunctionInput v-else-if="sourceKind === 'value'" v-model="effect.source.value" :schema="schema" :disabled="disabled || busy || loading" />
              </template>
            </template>
          </template>
        </template>
      </a-form>
    </a-spin>
    <template #footer><div class="simulation-footer"><a-button v-if="original" danger :disabled="busy || loading || disabled || lockVersion === undefined" @click="removeContract">移除合同</a-button><span /><a-button :disabled="busy" @click="close">取消</a-button><a-button type="primary" :loading="busy" :disabled="disabled || loading || lockVersion === undefined || !dirty" @click="save()">保存</a-button></div></template>
  </a-modal>
</template>

<style scoped>
.simulation-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0 16px; }
.simulation-grid :deep(.ant-input-number), .simulation-grid :deep(.ant-picker) { width: 100%; }
.simulation-tools, .simulation-footer { display: flex; gap: 8px; align-items: center; margin-bottom: 16px; flex-wrap: wrap; }
.simulation-tools :deep(.ant-select) { flex: 1; min-width: 160px; }
.simulation-footer { margin: 0; }.simulation-footer > span { flex: 1; }
@media (max-width: 600px) { .simulation-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
