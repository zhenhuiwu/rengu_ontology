<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext, isApiError } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useAuthStore } from '@/stores/auth';
import type { WorkshopObject } from '@/api/qaPages';
import { executeWorkshopBatch, getWorkshopBatch, type WorkshopAction, type WorkshopActionParam,
  type BatchTransport, type WorkshopBatch, type WorkshopBatchInput, type WorkshopReceipt } from '@/api/workshopActions';
import WorkshopObjectSelect from './WorkshopObjectSelect.vue';
import { isWorkshopReference, workshopReferenceTarget } from './workshopReference';

const props = defineProps<{ pageId: string; objectType: string; objectName?: string; objectApi?: string;
  primaryKey?: string; objects?: WorkshopObject[]; actions: WorkshopAction[]; transport?: BatchTransport; zIndex?: number }>();
const emit = defineEmits<{ refresh: [] }>();
const { readonly } = useReadonly();
const auth = useAuthStore();
const shown = ref(false), busy = ref(false), checking = ref(false), error = ref(''), formError = ref('');
const actionId = ref(''), ids = ref<string[]>([]), values = ref<Record<string, unknown>>({}), keys = ref<string[]>([]);
const selectedAction = computed(() => props.actions.find(a => a.id === actionId.value));
const batch = ref<WorkshopBatch | null>(null), batchId = ref(''), batchAction = ref('');
const recovering = ref(false);
const missingAfterReload = ref(false);
let original: WorkshopBatchInput | null = null;
const canRecover = computed(() => {
  const current = batch.value;
  return !busy.value && (recovering.value || !!current && !current.complete)
    && (original !== null || !!current?.items.length);
});
let timer: ReturnType<typeof setTimeout> | undefined, generation = 0, readCounter = 0;
const ctxKey = computed(() => JSON.stringify([currentApiContext(), auth.user?.code, props.pageId, props.objectType]));
const storageKey = () => 'qa-workshop-batch:' + ctxKey.value;
const pageSize = 8;
const tableColumns = [
  { title: '对象主键', dataIndex: 'objectId' }, { title: '状态', dataIndex: 'status' },
  { title: '运行编号', dataIndex: 'runId' }, { title: '处理结果', dataIndex: 'reason' },
];
const isNumeric = (t: string) => ['整数', '金额', '百分比', '小数', '数值'].includes(t);
const isEnum = (t: string) => t === '枚举' || t === '枚举列表';
const isList = (t: string) => t === '枚举列表' || t.startsWith('对象引用列表');
const boolOptions = [{ label: '是', value: 'true' }, { label: '否', value: 'false' }];
function referenceTarget(type: string) {
  return workshopReferenceTarget(type, props.objects ?? [{ id: props.objectType, api: props.objectApi ?? '', name: props.objectName ?? '' }]);
}
function canBindKey(param: WorkshopActionParam) {
  if (isWorkshopReference(param.type)) return referenceTarget(param.type)?.id === props.objectType;
  if (isEnum(param.type)) return !!param.enum?.length && ids.value.every(id => param.enum?.includes(id));
  return isNumeric(param.type) || ['字符串', '文本'].includes(param.type);
}
const processing = (r: WorkshopReceipt) => !!r.dispatchPhase || r.status === '执行中' || r.localEffectsState === 'pending';
const statusOf = (r: WorkshopReceipt) => r.dispatchPhase ? '执行中' : r.localEffectsState === 'pending' ? '效果待刷新' : r.status;
const summary = computed(() => {
  const counts = new Map<string, number>();
  for (const row of batch.value?.items ?? []) counts.set(statusOf(row), (counts.get(statusOf(row)) || 0) + 1);
  return Array.from(counts, ([label, n]) => `${label} ${n}`).join(' · ');
});
function actionUrl(row?: WorkshopReceipt) {
  return { path: '/use/ops/actions', query: { ontology: currentApiContext().ontologyId ?? undefined,
    tab: row?.status === '结果未知' && !row.dispatchPhase ? 'unknown' : row?.status === '待确认' ? 'pending' : 'records',
    ...(row?.runId ? { act: row.runId } : {}) } };
}
function open(id: string, targetIds: string[]) {
  formError.value = ''; error.value = '';
  if (busy.value || readonly.value || !targetIds.length) return;
  const action = props.actions.find(a => a.id === id);
  if (!action || action.canExecute === false || action.policy?.mode === 'suggest') return;
  if (targetIds.length > 200) { error.value = '每批最多可选择 200 个对象'; return; }
  if (recovering.value || (batch.value && !batch.value.complete)) {
    if (original || id !== batchAction.value) { error.value = '请先核对上一批的提交结果'; return; }
  }
  actionId.value = id; ids.value = [...new Set(targetIds)]; values.value = {};
  keys.value = (action.params || []).filter(p =>
    canBindKey(p) && (p.api === props.primaryKey || isWorkshopReference(p.type) && !isList(p.type)))
    .map(p => p.api);
  shown.value = true;
}
defineExpose({ open });

function useKey(api: string, checked: boolean) {
  keys.value = checked ? [...new Set([...keys.value, api])] : keys.value.filter(k => k !== api);
}
function selectedValue(api: string): string | string[] | undefined {
  const val = values.value[api];
  return typeof val === 'string' || Array.isArray(val) ? val : undefined;
}
function numberValue(api: string): number | undefined {
  const val = values.value[api];
  return typeof val === 'number' ? val : undefined;
}
function receiptKey(r: WorkshopReceipt, index?: number) { return r.runId || r.objectId || String(index); }
function applyReceipt(result: WorkshopBatch) {
  const previous = batch.value;
  batch.value = result; recovering.value = false; missingAfterReload.value = false;
  if (result.complete) original = null;
  if (!previous || JSON.stringify(previous.items) !== JSON.stringify(result.items)) emit('refresh');
  clearTimeout(timer);
  if (!result.complete || result.items.some(r => processing(r) || r.status === '审批中' || r.status === '待确认')) {
    timer = setTimeout(() => void refreshReceipt(), !result.complete || result.items.some(processing) ? 1800 : 8000);
  }
}
async function refreshReceipt() {
  const id = batchId.value, epoch = generation, sequence = ++readCounter;
  if (!id) return;
  checking.value = true;
  try {
    const result = await (props.transport?.receipt(id) ?? getWorkshopBatch(props.pageId, id));
    if (epoch === generation && id === batchId.value && sequence === readCounter) {
      error.value = ''; applyReceipt(result);
    }
  } catch (cause) {
    if (epoch !== generation || id !== batchId.value || sequence !== readCounter) return;
    if (isApiError(cause) && [401, 403].includes(cause.status)) batch.value = null;
    if (isApiError(cause) && cause.status === 404 && !original && !busy.value) {
      // A lost response can precede the first committed receipt. Reuse this key for the same action.
      batch.value = null; recovering.value = false; missingAfterReload.value = true;
    }
    error.value = cause instanceof Error ? cause.message : '读取回执失败';
  } finally { if (epoch === generation && sequence === readCounter) checking.value = false; }
}
function remember(id: string, action: string) {
  batchId.value = id; batchAction.value = action;
  try { sessionStorage.setItem(storageKey(), JSON.stringify({ id, action })); } catch { /* The active component retains the key. */ }
}
async function dispatch(input: WorkshopBatchInput, action: string) {
  if (busy.value || readonly.value) return;
  clearTimeout(timer); ++readCounter; checking.value = false;
  const epoch = generation;
  busy.value = true; error.value = '';
  original = input; remember(input.batchRequestId, action);
  try {
    const result = await (props.transport?.execute(action, input) ?? executeWorkshopBatch(props.pageId, action, input));
    if (epoch === generation) applyReceipt(result);
  } catch (cause) {
    if (epoch !== generation) return;
    if (isApiError(cause) && cause.status === 422 && cause.code === 'VALIDATION_FAILED' && !batch.value) {
      error.value = cause.message;
      original = null; recovering.value = false; batchId.value = '';
      try { sessionStorage.removeItem(storageKey()); } catch { /* Storage can be unavailable. */ }
      return;
    }
    recovering.value = true;
    error.value = cause instanceof Error ? cause.message : '提交结果未知，请核对原批次';
    // The POST may have committed some rows before its response was lost.
    await refreshReceipt();
  } finally { if (epoch === generation) busy.value = false; }
}
function submit() {
  const action = selectedAction.value;
  if (!action || action.canExecute === false || readonly.value || busy.value) return;
  const params: Record<string, unknown> = {};
  for (const p of action.params ?? []) {
    if (keys.value.includes(p.api)) continue;
    const val = values.value[p.api];
    if (val == null || val === '' || Array.isArray(val) && val.length === 0) {
      if (p.required) {
        formError.value = `请${p.type === '布尔' || isEnum(p.type) || isWorkshopReference(p.type) ? '选择' : '填写'}「${p.name}」`;
        return;
      }
    } else params[p.api] = p.type === '布尔' ? val === 'true' : val;
  }
  const reuse = recovering.value || batch.value && !batch.value.complete || missingAfterReload.value && batchAction.value === action.id;
  const id = reuse ? batchId.value : crypto.randomUUID();
  const input = { batchRequestId: id, objectType: props.objectType, expectedTypeVersion: action.version,
    objectIds: [...ids.value], params, targetParams: [...keys.value] };
  shown.value = false; batch.value = null;
  values.value = {}; keys.value = []; ids.value = []; missingAfterReload.value = false;
  void dispatch(input, action.id);
}
function recoverForm() {
  if (readonly.value || busy.value) return;
  if (original) { void dispatch(original, batchAction.value); return; }
  // For partial batches the backend verifies all re-entered parameters against the retained digest.
  actionId.value = batchAction.value;
  ids.value = (batch.value?.items ?? []).flatMap(row => row.objectId ? [row.objectId] : []);
  values.value = {}; keys.value = []; formError.value = '';
  if (ids.value.length && selectedAction.value) shown.value = true;
}
watch(ctxKey, () => {
  ++generation; ++readCounter; clearTimeout(timer); original = null;
  batch.value = null; batchId.value = ''; batchAction.value = ''; recovering.value = false;
  missingAfterReload.value = false; values.value = {}; keys.value = []; ids.value = [];
  busy.value = false; checking.value = false; shown.value = false; error.value = '';
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey()) || 'null');
    if (saved && typeof saved.id === 'string' && typeof saved.action === 'string') {
      batchId.value = saved.id; batchAction.value = saved.action; void refreshReceipt();
    }
  } catch { /* No recoverable receipt in this browser session. */ }
}, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { ++generation; clearTimeout(timer); });
</script>

<template>
  <section v-if="busy || batch || error" class="wk-receipts" aria-label="动作回执" :aria-busy="busy">
    <div class="wk-receipt-head">
      <strong>动作回执</strong><span>{{ busy ? '正在提交…' : summary }}</span>
      <a-button v-if="batchId" type="link" size="small" :loading="checking" :disabled="busy" @click="refreshReceipt">刷新回执</a-button>
      <router-link :to="actionUrl()">动作中心</router-link>
    </div>
    <a-alert v-if="error" type="warning" :message="error" show-icon />
    <a-button v-if="canRecover"
      size="small" :disabled="readonly" @click="recoverForm">继续原批次</a-button>
    <a-table v-if="batch" size="small" :columns="tableColumns" :data-source="batch.items" :row-key="receiptKey"
      :pagination="batch.items.length > pageSize ? { pageSize, showSizeChanger: false } : false">
      <template #bodyCell="{ column, record }">
        <template v-if="column.dataIndex==='status'">{{ statusOf(record) }}</template>
        <template v-if="column.dataIndex==='runId'"><router-link v-if="record.runId" :to="actionUrl(record)">{{ record.runId }}</router-link><span v-else>—</span></template>
        <template v-if="column.dataIndex==='reason'">{{ record.reconcile || record.reason || '—' }}
          <router-link v-if="record.status==='结果未知' && !record.dispatchPhase" :to="actionUrl(record)">去对账</router-link>
          <router-link v-else-if="record.status==='失败'" :to="actionUrl(record)">动作中心</router-link>
        </template>
      </template>
    </a-table>
  </section>
  <a-modal v-model:open="shown" :title="selectedAction?.name || '执行动作'" :width="510" :z-index="zIndex" ok-text="确认执行"
    :ok-button-props="{ disabled: readonly || busy || !selectedAction || selectedAction.canExecute === false }" @ok="submit">
    <a-form layout="vertical">
      <a-form-item :label="`目标对象（${ids.length}）`">
        <a-select :value="ids" mode="multiple" disabled :max-tag-count="3" :options="ids.map(value => ({ value }))" />
      </a-form-item>
      <a-form-item v-for="p in selectedAction?.params || []" :key="p.api" :label="p.name" :required="p.required">
        <template v-if="keys.includes(p.api)"><a-input disabled :value="ids.length === 1 ? ids[0] : '每行的目标主键'" /></template>
        <WorkshopObjectSelect v-else-if="isWorkshopReference(p.type)" :object-type="referenceTarget(p.type)?.id"
          :value="selectedValue(p.api)" :multiple="isList(p.type)" :aria-label="p.name" @update:value="values[p.api]=$event" />
        <a-select v-else-if="isEnum(p.type)" :value="selectedValue(p.api)" @update:value="values[p.api]=$event"
          :mode="isList(p.type) ? 'multiple' : undefined" allow-clear show-search option-filter-prop="label"
          placeholder="选择枚举值" not-found-content="没有可选值" :options="p.enum?.map(value => ({ label: value, value })) ?? []" />
        <a-select v-else-if="p.type==='布尔'" :value="selectedValue(p.api)" @update:value="values[p.api]=$event" allow-clear placeholder="选择是或否" :options="boolOptions" />
        <a-input-number v-else-if="isNumeric(p.type)" :value="numberValue(p.api)" @update:value="values[p.api]=$event" :precision="p.type==='整数' ? 0 : undefined" class="wk-full" />
        <a-input v-else :value="typeof values[p.api] === 'string' ? String(values[p.api]) : ''" @update:value="values[p.api]=$event" :type="p.type==='日期' ? 'date' : p.type==='日期时间' ? 'datetime-local' : 'text'" />
        <a-checkbox v-if="canBindKey(p)" :checked="keys.includes(p.api)" @update:checked="useKey(p.api, $event)">使用目标主键</a-checkbox>
      </a-form-item>
    </a-form>
    <a-alert v-if="formError" type="error" :message="formError" show-icon />
  </a-modal>
</template>

<style scoped>
.wk-receipts { border-top: var(--border); padding: 12px 0; min-width: 0; }
.wk-receipt-head { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 8px; }
.wk-receipt-head > span { color: var(--text-2); font-size: var(--font-caption); }
.wk-receipt-head > :last-child { margin-left: auto; }
.wk-full { width: 100%; }
</style>
