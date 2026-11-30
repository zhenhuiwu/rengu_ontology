<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { ArrowDownOutlined, ArrowUpOutlined, CopyOutlined, DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons-vue';
import { onBeforeRouteUpdate } from 'vue-router';
import { currentApiContext } from '@/api/http';
import {
  cloneScenario, compareScenarios, continueScenarioBatch, createScenario, getScenario, getScenarioBatch,
  importScenario, listScenarios, previewScenario, recalculateScenario, submitScenario, updateScenario,
  type Scenario, type ScenarioBatch, type ScenarioComparison, type ScenarioSource, type ScenarioStep, type ScenarioSummary,
} from '@/api/scenarios';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import ScenarioResults from './ScenarioResults.vue';
import ScenarioStepEditor from './ScenarioStepEditor.vue';
import ScenarioStepEvidence from './ScenarioStepEvidence.vue';

const props = withDefaults(defineProps<{ initialId?: string; source?: ScenarioSource; disabled?: boolean; zIndex?: number }>(), { zIndex: 1060 });
const emit = defineEmits<{ close: []; select: [id?: string] }>();
const { readonly } = useReadonly();
const confirm = useConfirmStore();
const context = computed(() => JSON.stringify(currentApiContext()));
const records = shallowRef<ScenarioSummary[]>([]);
const current = shallowRef<Scenario>();
const name = ref(''), steps = ref<ScenarioStep[]>([]);
const listPage = ref(1), listTotal = ref(0), listLoading = ref(false), loading = ref(false);
const issue = ref(''), busy = ref(false), consumed = ref(false);
const activeOperation = ref('');
const editor = ref<InstanceType<typeof ScenarioStepEditor>>();
const editIndex = ref<number>();
const copyDraft = ref<ScenarioStep>();
const comparison = shallowRef<ScenarioComparison>();
const comparisonId = ref<string>(), comparedName = ref('');
const executionSide = ref<'left' | 'right'>();
const cloneOpen = ref(false), cloneName = ref('');
const batch = shallowRef<ScenarioBatch>();
const batchError = ref('');
const importIssues = ref<NonNullable<Scenario['importIssues']>>([]);
const sourceContext = ref(context.value);
let attached = true;
let generation = 0, listGeneration = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
const duplicateSteps = (value: ScenarioStep[]) => JSON.parse(JSON.stringify(value)) as ScenarioStep[];
const stepLimit = 40;

const sourcePending = computed(() => consumed.value || sourceContext.value !== context.value ? undefined : props.source);
const sourceName = computed(() => sourcePending.value?.name.slice(0, 100) ?? '');
const historical = computed(() => !!currentApiContext().ver);
const draftReceipt = shallowRef<Awaited<ReturnType<typeof previewScenario>>>();
watch([steps, current, sourcePending, comparisonId, context], () => { draftReceipt.value = undefined; }, { deep: true, flush: 'sync' });
const stepsChanged = computed(() => JSON.stringify(steps.value) !== JSON.stringify(current.value?.steps ?? []));
const attributesChanged = computed(() => current.value
  ? name.value.trim() !== current.value.name || stepsChanged.value
  : name.value !== sourceName.value || steps.value.length > 0);
const dirty = computed(() => attributesChanged.value || editIndex.value !== undefined);
useUnsavedGuard(dirty);
onBeforeRouteUpdate((to, from) => to.query.ontology === from.query.ontology
  && to.query.scenario !== from.query.scenario && dirty.value ? confirmDiscard() : true);
const writeDisabled = computed(() => props.disabled || readonly.value || current.value?.canEdit === false || busy.value || loading.value);
const batchActive = computed(() => batch.value && ['queued', 'running', 'waiting_confirmation', 'unknown'].includes(batch.value.state));
const versionSubmitted = computed(() => !!batch.value && batch.value.scenarioVersion === current.value?.version
  && !dirty.value && !sourcePending.value);
const savedResult = computed(() => comparison.value?.leftResult ?? current.value?.result);
const displayResult = computed(() => editIndex.value !== undefined ? undefined
  : draftReceipt.value?.leftResult ?? (dirty.value || sourcePending.value ? undefined : savedResult.value));
const comparisonTargets = computed(() => {
  const pair = comparison.value, saved = current.value;
  if (draftReceipt.value || !pair?.rightResult || !saved || !comparisonId.value || !displayResult.value) return [];
  return [
    { side: 'left' as const, id: saved.id, version: pair.leftVersion, name: saved.name, result: pair.leftResult, canExecute: pair.leftCanExecute },
    { side: 'right' as const, id: comparisonId.value, version: pair.rightVersion, name: comparedName.value, result: pair.rightResult, canExecute: pair.rightCanExecute },
  ];
});
const selectedTarget = computed(() => comparisonTargets.value.find(item => item.side === executionSide.value));
const targetBatchActive = computed(() => !!batchActive.value
  && (!selectedTarget.value || selectedTarget.value.id === batch.value?.scenarioId));
const submitDisabled = computed(() => writeDisabled.value || targetBatchActive.value || !name.value.trim()
  || (comparisonTargets.value.length
    ? !selectedTarget.value?.version || selectedTarget.value.canExecute === false
      || (selectedTarget.value.id === current.value?.id && versionSubmitted.value)
    : versionSubmitted.value || current.value?.canExecute === false));
const editStep = computed(() => copyDraft.value ?? (editIndex.value !== undefined ? steps.value[editIndex.value] : undefined));
const stepResult = computed(() => {
  if (draftReceipt.value) return new Map(draftReceipt.value.leftResult.steps.map(step => [step.id, step]));
  const results = new Map((savedResult.value?.steps ?? []).map(step => [step.id, step]));
  const original = current.value?.steps ?? [];
  const prefix = new Set<string>();
  for (const [index, step] of steps.value.entries()) {
    if (JSON.stringify(step) !== JSON.stringify(original[index])) break;
    prefix.add(step.id);
  }
  return new Map([...results].filter(([id]) => prefix.has(id)));
});
const earlierSteps = computed(() => steps.value.slice(0, editIndex.value === -1 ? steps.value.length : editIndex.value)
  .map((step, index) => ({ value: step.id, label: `${index + 1}. ${stepResult.value.get(step.id)?.actionName || step.actionId}` })));
const referencedSteps = computed(() => new Set(steps.value.flatMap(step => step.dependsOn ?? [])));
const hypotheticalChanges = computed(() => {
  const earlier = steps.value.slice(0, editIndex.value === undefined || editIndex.value === -1 ? steps.value.length : editIndex.value);
  const created = new Map<string, NonNullable<Scenario['result']>['changes'][number]>();
  for (const step of earlier) {
    if (step.enabled === false) continue;
    for (const item of stepResult.value.get(step.id)?.changes ?? []) {
      const key = JSON.stringify([item.objectType, item.objectId]);
      if (item.operation === 'create') created.set(key, item);
      else if (item.operation === 'delete') created.delete(key);
    }
  }
  return [...created.values()];
});
const statusText: Record<string, string> = {
  queued: '排队中', running: '执行中', waiting_confirmation: '待审批', unknown: '结果未知',
  blocked: '待处理', failed: '失败', completed: '已完成', succeeded: '成功', disabled: '已停用', receipt_unavailable: '回执不可读取',
};
const simulationText = { simulated: '推演完成', rejected: '未通过', disabled: '已停用' } as const;

function errorText(cause: unknown) { return cause instanceof Error ? cause.message : String(cause); }
function same(token: number, scope: string) { return attached && token === generation && scope === context.value; }
function keep(record: Scenario) {
  records.value = [record, ...records.value.filter(item => item.id !== record.id)];
}
function setBatch(value?: ScenarioBatch | null) {
  batch.value = value ?? undefined;
  batchError.value = '';
  clearTimeout(timer);
  if (value && ['queued', 'running', 'waiting_confirmation'].includes(value.state)) timer = setTimeout(() => void refreshBatch(), 3500);
}
function show(record?: Scenario) {
  const changed = record?.id !== current.value?.id;
  current.value = record;
  if (record) keep(record);
  name.value = record?.name ?? sourceName.value;
  steps.value = duplicateSteps(record?.steps ?? []);
  cancelEditor();
  comparison.value = undefined;
  if (changed) {
    comparisonId.value = undefined;
    importIssues.value = [];
  }
  if (record?.importIssues) importIssues.value = record.importIssues;
  if (changed || record?.lastBatch) setBatch(record?.lastBatch);
}

async function loadList(page = 1) {
  const token = ++listGeneration, scope = context.value;
  listLoading.value = true;
  try {
    const value = await listScenarios(page);
    if (!attached || token !== listGeneration || scope !== context.value) return;
    listPage.value = value.page;
    listTotal.value = value.total;
    records.value = [...new Map([...(page === 1 ? [] : records.value), ...value.items]
      .map(item => [item.id, item])).values()];
    if (current.value && !records.value.some(item => item.id === current.value?.id)) keep(current.value);
  } catch (cause) {
    if (attached && token === listGeneration && scope === context.value) issue.value = errorText(cause);
  } finally {
    if (attached && token === listGeneration && scope === context.value) listLoading.value = false;
  }
}

async function load(id?: string) {
  const token = ++generation, scope = context.value;
  show();
  issue.value = '';
  loading.value = !!id;
  if (!id) return;
  try {
    const loaded = await getScenario(id);
    if (same(token, scope)) show(loaded);
  } catch (cause) {
    if (same(token, scope)) issue.value = errorText(cause);
  } finally {
    if (same(token, scope)) loading.value = false;
  }
}

async function choose(id?: string) {
  if (busy.value || loading.value || (id && current.value?.id === id)) return;
  if (dirty.value && !(await confirmDiscard())) return;
  const scope = context.value;
  await load(id);
  if (attached && scope === context.value) emit('select', id);
}
async function close() {
  if (busy.value || (dirty.value && !(await confirmDiscard()))) return;
  show(current.value);
  emit('close');
}
watch(() => props.source, () => { sourceContext.value = context.value; consumed.value = false; });
watch(context, () => {
  consumed.value = false;
  busy.value = false;
  records.value = [];
  void load(props.initialId);
  void loadList();
}, { immediate: true });
watch(() => props.initialId, id => {
  if (id !== current.value?.id) void load(id);
});
watch(comparisonId, () => { comparison.value = undefined; executionSide.value = undefined; }, { flush: 'sync' });
onBeforeUnmount(() => { attached = false; clearTimeout(timer); });

function putEditor() {
  const index = editIndex.value;
  if (index === undefined) return;
  if (!editor.value) throw new Error('请完成当前步骤');
  const step = editor.value.draft();
  if (index === -1) steps.value.push(step);
  else steps.value.splice(index, copyDraft.value ? 0 : 1, step);
  cancelEditor();
  comparison.value = undefined;
}
function cancelEditor() {
  editIndex.value = undefined;
  copyDraft.value = undefined;
}
function addEditor() {
  if (steps.value.length >= stepLimit) return;
  try { putEditor(); issue.value = ''; editIndex.value = -1; }
  catch (cause) { issue.value = errorText(cause); }
}
function applyEditor() {
  try { putEditor(); issue.value = ''; }
  catch (cause) { issue.value = errorText(cause); }
}
function reorder(index: number, shift: number) {
  const next = [...steps.value];
  const moved = next.splice(index, 1)[0];
  next.splice(index + shift, 0, moved);
  const seen = new Set<string>();
  for (const step of next) {
    if (step.dependsOn?.some(id => !seen.has(id))) {
      issue.value = '依赖步骤须排在使用它的步骤之前，请先调整依赖关系。';
      return;
    }
    seen.add(step.id);
  }
  issue.value = '';
  steps.value = next;
  comparison.value = undefined;
}

function copyStep(index: number) {
  if (steps.value.length >= stepLimit) return;
  const [copy] = duplicateSteps([steps.value[index]]);
  copyDraft.value = { ...copy, id: crypto.randomUUID() };
  editIndex.value = index + 1;
}

async function operation(kind: string, callback: (valid: () => boolean) => Promise<void>) {
  if (busy.value || loading.value) return;
  const token = generation, scope = context.value;
  const valid = () => same(token, scope);
  busy.value = true;
  activeOperation.value = kind;
  issue.value = '';
  try { await callback(valid); }
  catch (cause) { if (valid()) issue.value = errorText(cause); }
  finally { if (valid()) { busy.value = false; activeOperation.value = ''; } }
}
function accept(record: Scenario) {
  show(record);
  emit('select', record.id);
}
async function persist(valid: () => boolean) {
  putEditor();
  if (!name.value.trim()) throw new Error('请填写方案名称');
  const source = sourcePending.value;
  if (source && 'step' in source && !steps.value.some(step => step.id === source.step.id)) {
    if (steps.value.length >= stepLimit) throw new Error(`方案最多保存 ${stepLimit} 步，请先移除一步。`);
    steps.value.push(source.step);
  }
  let record = current.value;
  const input = { name: name.value.trim(), steps: duplicateSteps(steps.value) };
  if (record && attributesChanged.value) {
    record = await updateScenario(record.id, { ...input, expectedVersion: record.version });
    if (!valid()) return;
    accept(record);
  }
  if (source && !('step' in source)) {
    record = await importScenario({ ...source, name: input.name, scenarioId: record?.id, expectedVersion: record?.version });
  } else if (!record) {
    record = await createScenario(input);
  }
  if (valid()) {
    consumed.value = true;
    accept(record);
    return record;
  }
}
function preview() {
  return operation('preview', async valid => {
    putEditor();
    const pending = sourcePending.value;
    if (pending && 'step' in pending && !steps.value.some(step => step.id === pending.step.id)) {
      if (steps.value.length >= stepLimit) throw new Error(`方案最多预演 ${stepLimit} 步`);
      steps.value.push(duplicateSteps([pending.step])[0]);
    }
    if (pending && 'step' in pending) consumed.value = true;
    const source = pending && 'turnId' in pending ? { turnId: pending.turnId, evidenceIndex: pending.evidenceIndex }
      : pending && 'taskId' in pending ? { taskId: pending.taskId } : undefined;
    comparison.value = undefined;
    draftReceipt.value = undefined;
    const result = await previewScenario(duplicateSteps(steps.value), comparisonId.value, source);
    if (valid()) {
      if (source) {
        steps.value = duplicateSteps(result.steps);
        consumed.value = true;
      }
      draftReceipt.value = result;
      importIssues.value = result.importIssues ?? [];
    }
  });
}
function save() { return operation('save', async valid => { await persist(valid); }); }
function recalculate() {
  return operation('recalculate', async valid => {
    const saved = await persist(valid);
    if (!saved) return;
    const result = await recalculateScenario(saved.id, saved.version);
    if (valid()) accept(result);
  });
}
function compare() {
  return operation('compare', async valid => {
    const other = comparisonId.value;
    const selected = dirty.value || sourcePending.value ? await persist(valid) : current.value;
    if (!selected || !valid()) return;
    const result = await compareScenarios(selected.id, other);
    if (valid()) {
      comparison.value = result;
      executionSide.value = undefined;
      comparedName.value = records.value.find(record => record.id === other)?.name || '对比方案';
    }
  });
}
function openClone() {
  cloneName.value = (current.value?.name.slice(0, 95) || '方案') + ' 副本';
  cloneOpen.value = true;
}
function clone() {
  return operation('clone', async valid => {
    const saved = await persist(valid);
    if (!saved) return;
    if (!cloneName.value.trim()) throw new Error('请填写新方案名称');
    const result = await cloneScenario(saved.id, cloneName.value.trim(), saved.version);
    if (valid()) {
      cloneOpen.value = false;
      accept(result);
      comparisonId.value = saved.id;
    }
  });
}
function executionKey(record: Scenario) {
  const scope = currentApiContext();
  const storageKey = `qa.scenario.submit:${scope.ontologyId}:${scope.demoAs}:${scope.dataPurpose ?? ''}:${record.id}:${record.version}`;
  const existing = sessionStorage.getItem(storageKey);
  if (existing) return existing;
  const key = crypto.randomUUID();
  sessionStorage.setItem(storageKey, key);
  return key;
}
function submit() {
  return operation('submit', async valid => {
    const target = selectedTarget.value;
    if (comparisonTargets.value.length && !target) return;
    let saved = target ? await getScenario(target.id) : await persist(valid);
    if (!saved || !valid() || targetBatchActive.value || saved.canExecute === false || target?.canExecute === false) return;
    if (target && saved.version !== target.version) throw new Error('所选方案已更新，请重新对比后提交。');
    const prior = saved.lastBatch;
    if (prior && (prior.scenarioVersion === saved.version || ['queued', 'running', 'waiting_confirmation', 'unknown'].includes(prior.state))) {
      accept(saved);
      setBatch(prior);
      return;
    }
    if (current.value?.id === saved.id && batch.value?.scenarioVersion === saved.version) return;
    const enabled = saved.steps.filter(item => item.enabled !== false);
    if (!enabled.length) throw new Error('请启用至少一个步骤');
    if (!target && !saved.result) {
      saved = await recalculateScenario(saved.id, saved.version);
      if (!valid()) return;
      accept(saved);
    }
    const result = target?.result ?? saved.result;
    const ready = result?.steps.filter(step => step.status === 'simulated' && step.actionVersion
      && (!step.outcome || step.outcome.result === 'success')).length ?? 0;
    if (!ready) throw new Error('没有通过推演的启用步骤可提交');
    const accepted = await confirm.ask({
      title: '提交沙盘方案执行', target: saved.name, okText: '提交执行',
      fields: [{ label: '通过推演', value: `${ready} / ${enabled.length} 步` }],
      impact: '按当前发布动作策略进入审批或执行，实际写入以动作回执为准。',
    });
    if (!accepted || !valid() || readonly.value) return;
    const execution = await submitScenario(saved.id, saved.version, executionKey(saved), target?.result.baseline.fingerprint);
    if (valid()) {
      if (target) accept(saved);
      setBatch(execution);
    }
  });
}
async function refreshBatch() {
  const existing = batch.value, token = generation, scope = context.value;
  if (!existing) return;
  clearTimeout(timer);
  try {
    const result = await getScenarioBatch(existing.scenarioId, existing.id);
    if (same(token, scope) && batch.value === existing) setBatch(result);
  } catch (cause) {
    if (same(token, scope) && batch.value === existing) batchError.value = errorText(cause);
  }
}
function continueBatch() {
  return operation('continueBatch', async valid => {
    const existing = batch.value;
    if (!existing || readonly.value) return;
    const result = await continueScenarioBatch(existing.scenarioId, existing.id);
    if (valid()) setBatch(result);
  });
}
</script>

<template>
  <a-drawer open title="Scenario 沙盘" :width="'min(1060px, 98vw)'" :z-index="zIndex" :push="false"
    :mask-closable="!dirty && !busy" :keyboard="!busy" @close="close">
    <div class="scenario-layout">
      <nav class="scenario-list" aria-label="方案">
        <a-button block :disabled="readonly || disabled || busy || loading" @click="choose()"><PlusOutlined /> 新建方案</a-button>
        <div v-if="listLoading && !records.length" class="scenario-empty"><a-spin size="small" /></div>
        <button v-for="record in records" :key="record.id" type="button" class="scenario-list-item"
          :aria-current="current?.id === record.id ? 'true' : undefined" :disabled="busy || loading"
          @click="choose(record.id)">{{ record.name }}</button>
        <a-button v-if="listPage * 30 < listTotal" type="link" block :loading="listLoading" @click="loadList(listPage + 1)">读取更多</a-button>
      </nav>
      <section class="scenario-main" aria-label="方案详情">
        <a-alert v-if="issue" type="error" :message="issue" show-icon />
        <a-spin v-if="loading" />
        <template v-else>
          <div class="scenario-toolbar">
            <a-input v-model:value="name" :disabled="writeDisabled" :maxlength="100" placeholder="方案名称" aria-label="方案名称" />
            <a-button v-if="current" :disabled="writeDisabled || !!sourcePending" @click="openClone">克隆</a-button>
            <a-button type="primary" :loading="busy && activeOperation === 'save'" :disabled="writeDisabled || !name.trim()" @click="save">
              {{ sourcePending ? (current ? '保存并追加' : '创建并加入') : '保存' }}
            </a-button>
          </div>
          <div v-if="sourcePending" class="scenario-source">{{ sourcePending.name }}</div>
          <ul v-if="importIssues.length" class="scenario-import-issues" aria-label="未导入的步骤">
            <li v-for="item in importIssues" :key="item.stepId">{{ item.stepId }} · {{ item.reason }}</li>
          </ul>
          <section class="scenario-section" aria-label="假设动作步骤">
            <div class="scenario-heading"><h3>假设动作 <small v-if="steps.length">{{ steps.length }} 步</small></h3><a-button type="link" :disabled="writeDisabled || steps.length >= stepLimit" @click="addEditor"><PlusOutlined /> 添加步骤</a-button></div>
            <ol v-if="steps.length" class="scenario-steps scenario-plan-steps" aria-label="动作顺序" tabindex="0">
              <li v-for="(step, index) in steps" :key="step.id" class="scenario-step">
                <div class="scenario-step-row">
                  <div class="scenario-step-target">
                    <strong>{{ stepResult.get(step.id)?.actionName || step.actionId }}</strong>
                    <small>{{ step.objectId === '__new__' ? '新建对象' : step.objectId }}</small>
                  </div>
                  <div class="scenario-step-status" v-if="stepResult.get(step.id)">
                    <span>{{ simulationText[stepResult.get(step.id)!.status] }}</span>
                  </div>
                  <a-switch :checked="step.enabled !== false" :disabled="writeDisabled || editIndex !== undefined" size="small"
                    :aria-label="`启停第 ${index + 1} 步`" @update:checked="step.enabled = $event; comparison = undefined" />
                  <a-button type="text" size="small" :disabled="writeDisabled || editIndex !== undefined || index === 0" :aria-label="`上移第 ${index + 1} 步`" @click="reorder(index, -1)"><ArrowUpOutlined /></a-button>
                  <a-button type="text" size="small" :disabled="writeDisabled || editIndex !== undefined || index === steps.length - 1" :aria-label="`下移第 ${index + 1} 步`" @click="reorder(index, 1)"><ArrowDownOutlined /></a-button>
                  <a-button type="text" size="small" :disabled="writeDisabled || editIndex !== undefined" :aria-label="`编辑第 ${index + 1} 步`" @click="editIndex = index"><EditOutlined /></a-button>
                  <a-button type="text" size="small" :disabled="writeDisabled || editIndex !== undefined || steps.length >= stepLimit" :aria-label="`复制第 ${index + 1} 步`" @click="copyStep(index)"><CopyOutlined /></a-button>
                  <a-tooltip :title="referencedSteps.has(step.id) ? '请先解除其他步骤对它的依赖' : undefined">
                    <a-button type="text" size="small" :disabled="writeDisabled || editIndex !== undefined || referencedSteps.has(step.id)" :aria-label="`删除第 ${index + 1} 步`" @click="steps.splice(index, 1); comparison = undefined"><DeleteOutlined /></a-button>
                  </a-tooltip>
                </div>
                <ScenarioStepEvidence v-if="stepResult.get(step.id)" :step="stepResult.get(step.id)!" />
              </li>
            </ol>
            <a-empty v-else-if="editIndex === undefined && !sourcePending" description="尚未添加动作" />
            <div v-if="editIndex !== undefined" class="scenario-edit">
              <ScenarioStepEditor :key="editStep?.id || 'new'" ref="editor" :step="editStep" :hypotheses="hypotheticalChanges" :earlier-steps="earlierSteps" :disabled="writeDisabled" />
              <a-space>
                <a-button :disabled="writeDisabled" @click="cancelEditor">取消</a-button>
                <a-button :disabled="writeDisabled" @click="applyEditor">应用步骤</a-button>
              </a-space>
            </div>
          </section>
          <section class="scenario-section" aria-label="基线与方案对比">
            <div class="scenario-heading scenario-result-heading">
              <h3>推演结果</h3>
              <a-space wrap>
                <a-button :disabled="writeDisabled || !name.trim()" @click="recalculate">{{ dirty || sourcePending || !current ? '保存并重算' : '按当前基线重算' }}</a-button>
                <a-select v-model:value="comparisonId" class="scenario-compare-picker" placeholder="选择方案 B" aria-label="选择方案 B" show-search option-filter-prop="label" allow-clear
                  :disabled="busy || loading" :options="records.filter(item => item.id !== current?.id).map(item => ({ value: item.id, label: item.name }))" />
                <a-button :disabled="historical || busy || loading || (!steps.length && editIndex === undefined && !sourcePending)" :loading="busy && activeOperation === 'preview'" @click="preview">预演草稿</a-button>
                <a-button :disabled="historical || busy || !current || ((dirty || sourcePending) && writeDisabled)" @click="compare">{{ dirty || sourcePending ? '保存并对比' : '对比' }}</a-button>
              </a-space>
            </div>
            <div v-if="displayResult" class="scenario-baseline">
              <span v-if="displayResult.baseline.releaseVersion">版本 {{ displayResult.baseline.releaseVersion }}</span>
              <span v-if="displayResult.baseline.observedAt">{{ new Date(displayResult.baseline.observedAt).toLocaleString() }}</span>
              <a-tag v-if="comparison?.baselineChanged" color="orange">基线有变化</a-tag>
            </div>
            <ScenarioResults v-if="displayResult" :left="displayResult" :right="draftReceipt?.rightResult ?? comparison?.rightResult"
              :left-name="draftReceipt ? (name || '草稿') : current?.name || name" :right-name="draftReceipt?.rightName || comparedName" />
          </section>
          <section v-if="batch" class="scenario-section" aria-label="执行回执">
            <div class="scenario-heading scenario-result-heading">
              <h3>执行回执 · {{ statusText[batch.state] || batch.state }}</h3>
              <a-space wrap>
                <a-button :disabled="busy" @click="refreshBatch">刷新回执</a-button>
                <a-button v-if="batchActive" :disabled="readonly || disabled || busy || current?.canExecute === false || batch.state === 'running'" @click="continueBatch">{{ batch.state === 'unknown' ? '核对原运行' : '继续执行' }}</a-button>
              </a-space>
            </div>
            <a-alert v-if="batchError" type="error" :message="batchError" show-icon />
            <ol class="scenario-steps"><li v-for="step in batch.steps" :key="step.id" class="scenario-step">
              <div class="scenario-step-row">
                <div class="scenario-step-target"><strong>{{ stepResult.get(step.id)?.actionName || step.actionId }}</strong><small>{{ step.resolvedObjectId || step.objectId }}</small></div>
                <span>{{ statusText[step.state] || step.state }}</span>
                <router-link v-if="step.runId" :to="{ path: '/use/ops/actions', query: { ontology: currentApiContext().ontologyId, act: step.runId, tab: step.state === 'unknown' ? 'unknown' : undefined } }">
                  {{ step.state === 'unknown' ? '去对账 · ' : '' }}{{ step.runId }}
                </router-link>
                <router-link v-else-if="step.state === 'unknown'" :to="{ path: '/use/ops/actions', query: { ontology: currentApiContext().ontologyId, tab: 'unknown' } }">去对账</router-link>
              </div>
              <span v-if="step.message" class="scenario-source">{{ step.message }}</span>
            </li></ol>
          </section>
        </template>
      </section>
    </div>
    <template #footer><div class="scenario-footer">
      <a-button :disabled="busy" @click="close">关闭</a-button>
      <a-select v-if="comparisonTargets.length" v-model:value="executionSide" class="scenario-compare-picker" placeholder="选择执行方案" aria-label="选择执行方案"
        :disabled="writeDisabled" :options="comparisonTargets.map(item => ({ value: item.side,
          label: `${item.side === 'left' ? 'A' : 'B'} · ${item.name}`,
          disabled: !item.version || item.canExecute === false || (!!batchActive && item.id === batch?.scenarioId) }))" />
      <a-button type="primary" :loading="busy && activeOperation === 'submit'" :disabled="submitDisabled" @click="submit">提交执行</a-button>
    </div></template>
  </a-drawer>
  <a-modal v-model:open="cloneOpen" title="克隆方案" :z-index="zIndex + 20" ok-text="克隆" :confirm-loading="busy"
    :ok-button-props="{ disabled: readonly || !cloneName.trim() }" @ok="clone">
    <a-input v-model:value="cloneName" :maxlength="100" aria-label="副本名称" @pressEnter="clone" />
  </a-modal>
</template>

<style scoped>
.scenario-layout{display:grid;grid-template-columns:minmax(140px,196px) minmax(0,1fr);gap:16px}
.scenario-list{display:flex;flex-direction:column;align-items:stretch;gap:4px;border-right:var(--border);padding-right:12px}
.scenario-list-item{border:0;border-radius:6px;background:transparent;color:var(--text-2);font:inherit;text-align:left;padding:9px 10px;cursor:pointer;overflow-wrap:anywhere}
.scenario-list-item[aria-current=true]{color:var(--brand-text);background:var(--brand-bg);font-weight:600}
.scenario-list-item:hover,.scenario-list-item:focus-visible{background:var(--surface-canvas)}
.scenario-list-item:disabled{cursor:default}
.scenario-main,.scenario-edit{display:grid;align-content:start;gap:12px;min-width:0}
.scenario-toolbar,.scenario-heading,.scenario-step-row,.scenario-footer,.scenario-baseline{display:flex;align-items:center;gap:8px}
.scenario-toolbar :deep(.ant-input){max-width:440px}
.scenario-heading{justify-content:space-between;margin-bottom:10px}
.scenario-heading h3{margin:0;font-size:var(--font-section)}
.scenario-heading h3 small{color:var(--text-3);font-size:var(--font-caption);font-weight:400}
.scenario-result-heading{flex-wrap:wrap}
.scenario-section{background:var(--surface-panel);border:var(--border);border-radius:var(--radius-panel);padding:12px}
.scenario-steps{margin:0;padding-left:22px}
.scenario-plan-steps{max-height:45vh;overflow:auto}
.scenario-step{padding:6px 0;border-bottom:var(--border)}
.scenario-step:last-child{border-bottom:0}
.scenario-step-row{flex-wrap:wrap}
.scenario-step-target{flex:1 1 160px;overflow-wrap:anywhere}
.scenario-step-target strong,.scenario-step-target small{display:block}
.scenario-step-target small,.scenario-source,.scenario-baseline{color:var(--text-3);font-size:var(--font-caption)}
.scenario-import-issues{margin:0;color:var(--text-2);font-size:var(--font-caption)}
.scenario-step-status{display:flex;align-items:center;gap:5px}
.scenario-edit{margin-top:12px}
.scenario-compare-picker{min-width:132px}
.scenario-footer{justify-content:flex-end;flex-wrap:wrap}
.scenario-empty{padding:10px;text-align:center}
@media(max-width:680px){.scenario-layout{grid-template-columns:1fr}.scenario-list{border-right:0;border-bottom:var(--border);padding:0 0 10px;max-height:155px;overflow-y:auto}.scenario-toolbar{flex-wrap:wrap}}
</style>
