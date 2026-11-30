<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { confirmActionRun, getActionRun, type ActionRunDetailDto } from '@/api/dynamic';
import { currentApiContext, isApiError } from '@/api/http';
import {
  executeInstanceAction, instanceActionForm, instanceActions, simulateInstanceAction,
  type InstanceActionInput, type InstanceActionOption, type InstanceActionTarget,
} from '@/api/instanceGraphActions';
import type { ActionWhatIfFormSchema } from '@/api/overview';
import { isScenarioReal, type ScenarioResult, type ScenarioSource } from '@/api/scenarios';
import ActionReview from '@/pages/ops/ActionReview.vue';
import ScenarioActionInputs from '@/pages/qa/scenarios/ScenarioActionInputs.vue';
import ScenarioDrawer from '@/pages/qa/scenarios/ScenarioDrawer.vue';
import ScenarioResults from '@/pages/qa/scenarios/ScenarioResults.vue';
import ScenarioStepEvidence from '@/pages/qa/scenarios/ScenarioStepEvidence.vue';
import { scenarioActionDefaults, scenarioActionPayload } from '@/pages/qa/scenarios/scenarioAction';
import { useReadonly } from '@/composables/useReadonly';

const props = withDefaults(defineProps<{
  node: (InstanceActionTarget & { label: string }) | null;
  mode: 'execute' | 'simulate'; readonly?: boolean; zIndex?: number;
}>(), { zIndex: 1050 });
const emit = defineEmits<{ close: []; settled: []; simulated: [result: ScenarioResult] }>();
const { readonly: workspaceReadonly } = useReadonly();
const readOnly = computed(() => props.readonly || workspaceReadonly.value);
const historical = computed(() => !!currentApiContext().ver);
const scope = computed(() => JSON.stringify(currentApiContext()));
const nodeKey = computed(() => JSON.stringify([scope.value, props.node?.objectType, props.node?.objectId, props.mode]));
const options = shallowRef<InstanceActionOption[]>([]);
const selected = ref<string>();
const selection = computed(() => options.value.find(item => item.id === selected.value));
const schema = shallowRef<ActionWhatIfFormSchema>();
const params = ref<Record<string, unknown>>({});
const outcome = ref<string>();
const loadingOptions = ref(false), loadingForm = ref(false), busy = ref(false);
const listError = ref(''), formError = ref(''), issue = ref('');
const simulation = shallowRef<ScenarioResult>();
const scenarioSource = shallowRef<ScenarioSource>();
const receipt = shallowRef<ActionRunDetailDto>();
const unresolvedRun = ref<string>();
const unresolved = ref(false);
const receiptId = computed(() => receipt.value?.id || unresolvedRun.value);
const submitDisabled = computed(() => !schema.value || busy.value || loadingForm.value || historical.value
  || (props.mode === 'execute' && (readOnly.value || !selection.value?.canExecute || !!receipt.value || unresolved.value)));

const attemptKeys = new Map<string, string>();
let timeout: ReturnType<typeof setTimeout> | undefined, alive = true, generation = 0;
let activeStorage: string | undefined;

function fault(cause: unknown) { return cause instanceof Error ? cause.message : String(cause); }
function stamp() { return JSON.stringify([nodeKey.value, selected.value, generation]); }
function active(token: string) { return alive && token === stamp(); }
function resetRun() {
  generation++;
  issue.value = '';
  simulation.value = undefined;
  scenarioSource.value = undefined;
  receipt.value = undefined;
  unresolvedRun.value = undefined;
  unresolved.value = false;
  activeStorage = undefined;
  busy.value = false;
  clearTimeout(timeout);
}

watch(nodeKey, async (_, __, cleanup) => {
  const node = props.node;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  resetRun();
  options.value = [];
  selected.value = undefined;
  listError.value = '';
  loadingOptions.value = !!node && !historical.value;
  if (!node || historical.value) return;
  try {
    const result = await instanceActions(node, controller.signal);
    if (!controller.signal.aborted) {
      options.value = result.actions;
      const available = result.actions.filter(item => props.mode === 'simulate' || item.canExecute);
      if (available.length === 1) selected.value = available[0].id;
    }
  } catch (cause) {
    if (!controller.signal.aborted) listError.value = fault(cause);
  } finally {
    if (!controller.signal.aborted) loadingOptions.value = false;
  }
}, { immediate: true });

watch([nodeKey, selected], async ([, action], _, cleanup) => {
  const node = props.node;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  resetRun();
  schema.value = undefined;
  outcome.value = undefined;
  params.value = {};
  formError.value = '';
  loadingForm.value = !!node && !!action;
  if (!node || !action) return;
  try {
    const form = await instanceActionForm(action, node, controller.signal);
    if (!controller.signal.aborted) {
      schema.value = form;
      params.value = scenarioActionDefaults(form);
    }
  } catch (cause) {
    if (!controller.signal.aborted) formError.value = fault(cause);
  } finally {
    if (!controller.signal.aborted) loadingForm.value = false;
  }
});

watch([params, outcome], () => { simulation.value = undefined; }, { deep: true });

function formInput() {
  const form = schema.value, node = props.node;
  if (!form || !node || form.targetObjectType !== node.objectType || form.createOnly) {
    throw new Error('动作适用对象已变化，请重新选择');
  }
  const { actionId, actionVersion, params: values } = scenarioActionPayload(form, node.objectId, params.value);
  if (!actionVersion || selection.value?.version !== actionVersion) throw new Error('动作版本已变化，请重新打开动作');
  return { actionId, input: { objectType: node.objectType, objectId: node.objectId, actionVersion, params: values } };
}

async function executionKey(actionId: string, input: InstanceActionInput) {
  const target = [scope.value, actionId, input.objectType, input.objectId, input.actionVersion];
  const values = Object.entries(input.params).sort(([left], [right]) => left.localeCompare(right));
  const tag = crypto.subtle ? await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify([...target, values]))) : null;
  const storage = `rg.instance-action.${tag ? new Uint8Array(tag).join('.') : JSON.stringify(target)}`;
  const key = sessionStorage.getItem(storage) || attemptKeys.get(storage) || crypto.randomUUID();
  attemptKeys.set(storage, key);
  sessionStorage.setItem(storage, key);
  return { key, storage };
}

function setReceipt(detail: ActionRunDetailDto, token: string) {
  receipt.value = detail;
  unresolvedRun.value = undefined;
  unresolved.value = false;
  clearTimeout(timeout);
  if (detail.dispatchPhase || detail.localEffectsState === 'pending' || ['待确认', '审批中', '执行中'].includes(detail.status)) {
    timeout = setTimeout(() => { if (active(token)) void refreshReceipt(); }, 2800);
    return;
  }
  if (activeStorage && detail.status !== '结果未知' && detail.localEffectsState !== 'failed') {
    sessionStorage.removeItem(activeStorage);
    attemptKeys.delete(activeStorage);
  }
  if (['成功', '已对账', '失败', '已撤回', '结果未知'].includes(detail.status)) emit('settled');
}

async function refreshReceipt(confirm = false) {
  const id = receiptId.value;
  if (!id || busy.value) return;
  const token = stamp();
  busy.value = true;
  issue.value = '';
  try {
    const value = confirm ? await confirmActionRun(id) : await getActionRun(id);
    if (active(token)) setReceipt(value, token);
  } catch (cause) {
    if (active(token)) issue.value = fault(cause);
  } finally {
    if (active(token)) busy.value = false;
  }
}

async function run() {
  if (submitDisabled.value) return;
  const token = stamp();
  issue.value = '';
  busy.value = true;
  try {
    const { actionId, input } = formInput();
    if (props.mode === 'simulate') {
      const result = await simulateInstanceAction(actionId, { ...input, outcome: outcome.value });
      if (active(token)) {
        simulation.value = result;
        emit('simulated', result);
      }
    } else {
      const { key, storage } = await executionKey(actionId, input);
      if (!active(token)) return;
      activeStorage = storage;
      const result = await executeInstanceAction(actionId, input, key);
      if (active(token)) setReceipt(result.detail, token);
    }
  } catch (cause) {
    if (!active(token)) return;
    issue.value = fault(cause);
    if (isApiError(cause) && cause.code === 'ACTION_RECONCILE_REQUIRED') {
      const original = (cause.details as { runId?: string } | null)?.runId;
      unresolvedRun.value = original;
      unresolved.value = true;
    }
  } finally {
    if (active(token)) busy.value = false;
  }
}

function enterScenario() {
  if (readOnly.value) return;
  try {
    const { actionId, input } = formInput();
    scenarioSource.value = { name: schema.value!.actionName,
      step: { id: crypto.randomUUID(), actionId, actionVersion: input.actionVersion,
        objectId: input.objectId, params: input.params, outcome: outcome.value, enabled: true } };
  } catch (cause) { issue.value = fault(cause); }
}

onBeforeUnmount(() => { alive = false; clearTimeout(timeout); });
</script>

<template>
  <a-drawer v-if="node" open :title="mode === 'execute' ? '执行实例动作' : '实例沙盘推演'"
    :width="'min(680px, 98vw)'" :z-index="zIndex" :push="false" :mask-closable="!busy" :keyboard="!busy"
    @close="!busy && emit('close')">
    <div class="instance-action-target">
      <strong>{{ node.label }}</strong>
      <span v-if="node.objectId !== node.label" class="t-12 c-3">{{ node.objectId }}</span>
    </div>
    <a-alert v-if="listError || formError || issue" type="error" show-icon :message="listError || formError || issue" />
    <a-empty v-if="!loadingOptions && !listError && !options.length" :description="historical ? '切回当前版本以查看可用动作' : '此实例没有可用动作'" />
    <template v-else>
      <div class="instance-action-chooser">
        <a-select v-model:value="selected" aria-label="选择已发布动作" placeholder="选择动作" show-search option-filter-prop="label"
          :disabled="busy || !!receipt || unresolved" :loading="loadingOptions" :options="options.map(item => ({ value: item.id, label: item.name,
            disabled: mode === 'execute' && !item.canExecute }))" />
        <span v-if="selection?.policyMode === 'confirm' && mode === 'execute'" class="t-12 c-3">按策略待确认</span>
      </div>
      <a-spin v-if="loadingForm" />
      <ScenarioActionInputs v-else-if="schema" :form="schema" hide-target v-model:params="params"
        :simulate="mode === 'simulate' && !!schema.scenarioPreviewVersion" v-model:outcome="outcome"
        :disabled="busy || !!receipt || unresolved || (mode === 'execute' && !!readOnly)" />
    </template>

    <section v-if="simulation" class="instance-action-output" aria-label="推演结果">
      <ScenarioStepEvidence v-if="simulation.steps[0]" :step="simulation.steps[0]" />
      <ScenarioResults v-if="simulation.steps[0]?.status === 'simulated'" :left="simulation" :left-name="selection?.name || '推演结果'" />
    </section>

    <section v-if="receipt || unresolved" class="instance-action-output" aria-label="执行回执">
      <div class="instance-action-receipt">
        <strong>{{ receipt?.dispatchPhase || receipt?.localEffectsState === 'pending' ? '执行中'
          : receipt?.localEffectsState === 'failed' ? '本地效果待核对' : receipt?.status || '结果未知' }}</strong>
        <RouterLink :to="{ path: '/use/ops/actions', query: {
          ontology: currentApiContext().ontologyId,
          tab: unresolved || receipt?.status === '结果未知' ? 'unknown' : receipt?.status === '待确认' ? undefined : 'records',
          act: receiptId,
        } }">{{ unresolved || receipt?.status === '结果未知' ? '核对原运行' : '动作中心' }}<template v-if="receiptId"> · {{ receiptId }}</template></RouterLink>
        <a-button v-if="receiptId" size="small" :loading="busy" @click="refreshReceipt()">刷新回执</a-button>
        <a-button v-if="receipt?.can.confirm && !readOnly" type="primary" size="small" :loading="busy" @click="refreshReceipt(true)">确认执行</a-button>
      </div>
      <p v-if="receipt?.failReason || receipt?.unknownReason || receipt?.localEffectsError" class="t-12 c-2">
        {{ receipt.failReason || receipt.unknownReason || receipt.localEffectsError }}
      </p>
      <ActionReview v-if="receipt" :human-checks="receipt.humanChecks" :declared-edits="receipt.declaredEdits"
        :review-unavailable="receipt.reviewUnavailable" :http-lifecycle="receipt.httpLifecycle" />
    </section>

    <template #footer>
      <div class="instance-action-footer">
        <a-button :disabled="busy" @click="emit('close')">关闭</a-button>
        <a-button v-if="mode === 'simulate' && isScenarioReal()" :disabled="!schema || busy || !!readOnly" @click="enterScenario">加入沙盘</a-button>
        <a-button type="primary" :loading="busy" :disabled="submitDisabled" @click="run">
          {{ mode === 'simulate' ? '运行推演' : '提交动作' }}
        </a-button>
      </div>
    </template>
  </a-drawer>
  <ScenarioDrawer v-if="scenarioSource" :source="scenarioSource" :z-index="zIndex + 10" @close="scenarioSource = undefined" />
</template>

<style scoped>
.instance-action-target{display:flex;align-items:baseline;gap:10px;padding-bottom:12px;overflow-wrap:anywhere}
.instance-action-chooser{display:flex;align-items:center;gap:8px;margin:12px 0}
.instance-action-chooser :deep(.ant-select){flex:1;min-width:0}
.instance-action-output{border-top:var(--border);margin-top:14px;padding-top:12px}
.instance-action-receipt,.instance-action-footer{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.instance-action-footer{justify-content:flex-end}
</style>
