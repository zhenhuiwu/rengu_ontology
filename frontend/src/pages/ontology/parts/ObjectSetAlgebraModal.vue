<script setup lang="ts">
/**
 * 本体运行时代数推演、双时态账本与反事实沙盘工作台：
 * 基于统一居中 a-modal 契约，支持：
 * 1. 代数推演与时间旅行：业务对象集或共享接口多态超类（UNION ALL 下推） ▷ 关键词/多跳遍历 ▷ 明细或分组统计 ▷ 当前态/双时态 asOf 回放；
 * 2. 双时态账本与 Overlay：查看活跃属性覆盖层与历史版本时间线，支持一键回放变更前/变更后图谱；
 * 3. 反事实沙盘推演：在数据库 SAVEPOINT 零副作用回滚隔离中模拟执行业务动作，预演前置校验、字段变更与下游规则/条件联动影响。
 */
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { Empty } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import {
  evaluateObjectSet,
  fetchActionWhatIfForm,
  fetchObjectBitemporalLedger,
  isOverviewReal,
  simulateActionWhatIf,
  type ActionWhatIfFormSchema,
  type FullOntologyGraph,
  type ObjectBitemporalLedger,
  type ObjectSetEvaluatePayload,
  type ObjectSetEvaluateResult,
  type ObjectSetExprPayload,
  type OntologyInterfaceDto,
  type OntologyObjectNode,
  type WhatIfSimulateResult,
} from '@/api/overview';
import { isScenarioReal, type ScenarioSource } from '@/api/scenarios';
import { useReadonly } from '@/composables/useReadonly';
import AppPagination from '@/components/AppPagination.vue';
import ScenarioResults from '@/pages/qa/scenarios/ScenarioResults.vue';
import ScenarioStepEvidence from '@/pages/qa/scenarios/ScenarioStepEvidence.vue';
import ScenarioDrawer from '@/pages/qa/scenarios/ScenarioDrawer.vue';
import ScenarioActionInputs from '@/pages/qa/scenarios/ScenarioActionInputs.vue';
import { scenarioActionDefaults, scenarioActionPayload } from '@/pages/qa/scenarios/scenarioAction';

const open = defineModel<boolean>('open', { required: true });
const props = defineProps<{
  graph: FullOntologyGraph;
  initialObjectId?: string;
  initialActionId?: string;
  initialView?: 'evaluate' | 'ledger' | 'whatif';
}>();

interface TraverseStepDraft {
  uid: number;
  relationKey: string; // `${relationId}::${direction}`
  recursive: boolean;
  maxHops: number;
}

let uidSeq = 1;
const activeView = shallowRef<'evaluate' | 'ledger' | 'whatif'>('evaluate');
const rootTargetKey = shallowRef(''); // `obj::<id>` or `iface::<id>`
const rootObjectId = shallowRef('');
const rootKeyword = shallowRef('');
const steps = ref<TraverseStepDraft[]>([]);
const outputMode = shallowRef<'rows' | 'aggregate'>('rows');
const aggConfig = reactive({
  groupBy: undefined as string | undefined,
  op: 'count' as 'count' | 'countDistinct' | 'sum' | 'avg' | 'min' | 'max',
  field: undefined as string | undefined,
});

const temporalMode = shallowRef<'current' | 'asOf'>('current');
const includePendingOverlay = shallowRef(false);
const canShowPendingWrites = computed(() => temporalMode.value === 'current' && !currentApiContext().ver);
const selectedAsOf = shallowRef<string | undefined>(undefined);
const customPickerAsOf = shallowRef<string | undefined>(undefined);

const running = shallowRef(false);
const runError = shallowRef('');
const result = shallowRef<ObjectSetEvaluateResult | null>(null);
const evaluated = shallowRef<(ObjectSetEvaluatePayload & { page: number; size: number }) | null>(null);
let evaluationSeq = 0;
watch([open, rootTargetKey, temporalMode, () => temporalMode.value === 'asOf' ? selectedAsOf.value : undefined,
  includePendingOverlay, () => JSON.stringify(currentApiContext())], () => {
  evaluationSeq++;
  running.value = false;
  runError.value = '';
  result.value = null;
  evaluated.value = null;
}, { flush: 'sync' });

const ledgerLoading = shallowRef(false);
const ledgerError = shallowRef('');
const ledgerInstanceFilter = shallowRef('');
const ledger = shallowRef<ObjectBitemporalLedger | null>(null);
let ledgerReqSeq = 0;

/* ── 反事实沙盘推演状态 ── */
const whatIfActionId = shallowRef<string | undefined>(undefined);
const whatIfObjectId = shallowRef<string | undefined>(undefined);
const whatIfOutcome = ref<string>();
const whatIfParams = ref<Record<string, unknown>>({});
const whatIfForm = shallowRef<ActionWhatIfFormSchema | null>(null);
const whatIfFormLoading = shallowRef(false);
const whatIfRunning = shallowRef(false);
const whatIfError = shallowRef('');
const whatIfResult = shallowRef<WhatIfSimulateResult | null>(null);
const scenarioOpen = ref(false);
const scenarioSource = shallowRef<ScenarioSource>();
const { readonly } = useReadonly();
let whatIfFormSeq = 0;
let whatIfRunSeq = 0;
watch([open, whatIfActionId, whatIfObjectId, whatIfParams, whatIfOutcome, () => JSON.stringify(currentApiContext())], () => {
  whatIfRunSeq++;
  whatIfResult.value = null;
  whatIfError.value = '';
  whatIfRunning.value = false;
}, { deep: true, flush: 'sync' });

const readyObjects = computed<OntologyObjectNode[]>(() =>
  props.graph.objects.filter((o) => o.dataReady),
);

const availableInterfaces = computed<OntologyInterfaceDto[]>(() => props.graph.interfaces ?? []);

const actionCapNodes = computed(() =>
  props.graph.capabilityNodes.filter((c) => c.kind === 'action'),
);

const actionOptions = computed(() =>
  actionCapNodes.value.map((a) => ({
    value: a.rawId,
    label: a.name,
  })),
);

const objectsMap = computed(() => new Map(props.graph.objects.map((o) => [o.id, o])));
const interfacesMap = computed(() => new Map(availableInterfaces.value.map((i) => [i.id, i])));

const isInterfaceRoot = computed(() => rootTargetKey.value.startsWith('iface::'));
const selectedInterface = computed<OntologyInterfaceDto | undefined>(() =>
  isInterfaceRoot.value ? interfacesMap.value.get(rootTargetKey.value.slice(7)) : undefined,
);

const rootTargetOptions = computed(() => {
  const objOpts = readyObjects.value.map((o) => ({
    value: `obj::${o.id}`,
    label: o.name,
  }));
  if (!availableInterfaces.value.length) return objOpts;
  return [
    { label: '业务对象集', options: objOpts },
    {
      label: '共享对象接口（多态 UNION ALL）',
      options: availableInterfaces.value.map((i) => ({
        value: `iface::${i.id}`,
        label: `${i.name}（合并 ${i.implementations.length} 个对象）`,
      })),
    },
  ];
});

const ledgerObjectOptions = computed(() =>
  readyObjects.value.map((o) => ({
    value: o.id,
    label: o.name,
  })),
);

const checkpointOptions = computed(() =>
  (ledger.value?.checkpoints ?? []).map((cp) => ({
    value: cp.asOf,
    label: cp.label,
  })),
);

async function loadLedger(objId: string, instancePk?: string) {
  if (!objId || !isOverviewReal()) {
    ledger.value = null;
    return;
  }
  const seq = ++ledgerReqSeq;
  ledgerLoading.value = true;
  ledgerError.value = '';
  try {
    const res = await fetchObjectBitemporalLedger(objId, {
      objectId: instancePk?.trim() || undefined,
      limit: 40,
    });
    if (seq !== ledgerReqSeq) return;
    ledger.value = res;
    if (!selectedAsOf.value && res.checkpoints.length) {
      selectedAsOf.value = res.checkpoints[0]?.asOf;
    }
  } catch (e) {
    if (seq !== ledgerReqSeq) return;
    ledgerError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === ledgerReqSeq) {
      ledgerLoading.value = false;
    }
  }
}

async function loadWhatIfForm(actId: string | undefined) {
  const seq = ++whatIfFormSeq;
  whatIfForm.value = null;
  whatIfOutcome.value = undefined;
  whatIfFormLoading.value = false;
  if (!actId || !isOverviewReal()) {
    return;
  }
  whatIfFormLoading.value = true;
  whatIfError.value = '';
  whatIfResult.value = null;
  try {
    const schema = await fetchActionWhatIfForm(actId);
    if (seq !== whatIfFormSeq) return;
    whatIfForm.value = schema;
    whatIfObjectId.value = undefined;
    whatIfParams.value = scenarioActionDefaults(schema);
  } catch (e) {
    if (seq !== whatIfFormSeq) return;
    whatIfError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === whatIfFormSeq) {
      whatIfFormLoading.value = false;
    }
  }
}

function resetModal(preferredObjId?: string, preferredView?: 'evaluate' | 'ledger' | 'whatif', preferredActId?: string) {
  const validPreferred = preferredObjId && readyObjects.value.some((o) => o.id === preferredObjId)
    ? preferredObjId
    : (readyObjects.value[0]?.id ?? '');
  activeView.value = preferredView ?? 'evaluate';
  rootObjectId.value = validPreferred;
  rootTargetKey.value = validPreferred ? `obj::${validPreferred}` : '';
  rootKeyword.value = '';
  steps.value = [];
  outputMode.value = 'rows';
  aggConfig.groupBy = undefined;
  aggConfig.op = 'count';
  aggConfig.field = undefined;
  temporalMode.value = 'current';
  includePendingOverlay.value = false;
  selectedAsOf.value = undefined;
  customPickerAsOf.value = undefined;
  ledgerInstanceFilter.value = '';
  runError.value = '';
  result.value = null;

  // Pick matching action if initialActionId or action attached to preferredObjId exists
  let defaultAct = preferredActId && actionCapNodes.value.some((a) => a.rawId === preferredActId)
    ? preferredActId
    : undefined;
  if (!defaultAct && validPreferred) {
    const edgeHit = props.graph.capabilityEdges.find(
      (e) => e.from === validPreferred && e.kind === 'action',
    );
    if (edgeHit) {
      const cap = props.graph.capabilityNodes.find((c) => c.id === edgeHit.to);
      if (cap) defaultAct = cap.rawId;
    }
  }
  if (!defaultAct) defaultAct = actionCapNodes.value[0]?.rawId;
  whatIfActionId.value = defaultAct;
  whatIfResult.value = null;
  whatIfError.value = '';

  if (validPreferred) {
    void loadLedger(validPreferred);
  }
  if (defaultAct) {
    void loadWhatIfForm(defaultAct);
  }
}

watch(
  [open, () => JSON.stringify(currentApiContext()), () => props.graph],
  ([isOpen, scope, graph], [wasOpen, priorScope, priorGraph]) => {
    if (isOpen) {
      if (!wasOpen || scope !== priorScope || (graph !== priorGraph && (!whatIfActionId.value || !rootTargetKey.value))) {
        resetModal(props.initialObjectId, props.initialView, props.initialActionId);
      }
    } else {
      whatIfFormSeq++;
      scenarioOpen.value = false;
      scenarioSource.value = undefined;
    }
  },
);

const stepChainMeta = computed(() => {
  const chain: {
    step: TraverseStepDraft;
    sourceObjId: string;
    options: { value: string; label: string; targetObjId: string; supportsRecursive: boolean }[];
    targetObjId: string;
    supportsRecursive: boolean;
  }[] = [];

  if (isInterfaceRoot.value) {
    return { chain, terminalObjectId: '' };
  }

  let currentObj = rootObjectId.value;
  for (const step of steps.value) {
    const opts: { value: string; label: string; targetObjId: string; supportsRecursive: boolean }[] = [];
    for (const rel of props.graph.relations) {
      if (rel.from === currentObj && objectsMap.value.get(rel.to)?.dataReady) {
        const targetName = objectsMap.value.get(rel.to)?.name ?? rel.to;
        opts.push({
          value: `${rel.id}::forward`,
          label: `${rel.name}（正向 → ${targetName}）`,
          targetObjId: rel.to,
          supportsRecursive: Boolean(rel.supportsRecursiveClosure),
        });
      }
      if (rel.to === currentObj && rel.from !== rel.to && objectsMap.value.get(rel.from)?.dataReady) {
        const targetName = objectsMap.value.get(rel.from)?.name ?? rel.from;
        opts.push({
          value: `${rel.id}::reverse`,
          label: `${rel.name}（反向 → ${targetName}）`,
          targetObjId: rel.from,
          supportsRecursive: false,
        });
      } else if (rel.to === currentObj && rel.from === rel.to && objectsMap.value.get(rel.from)?.dataReady) {
        const targetName = objectsMap.value.get(rel.from)?.name ?? rel.from;
        opts.push({
          value: `${rel.id}::reverse`,
          label: `${rel.name}（反向回溯 → ${targetName}）`,
          targetObjId: rel.from,
          supportsRecursive: Boolean(rel.supportsRecursiveClosure),
        });
      }
    }
    const chosen = opts.find((o) => o.value === step.relationKey) ?? opts[0];
    const nextObj = chosen?.targetObjId ?? currentObj;
    chain.push({
      step,
      sourceObjId: currentObj,
      options: opts,
      targetObjId: nextObj,
      supportsRecursive: Boolean(chosen?.supportsRecursive),
    });
    currentObj = nextObj;
  }
  return { chain, terminalObjectId: currentObj };
});

const terminalObject = computed<OntologyObjectNode | undefined>(() =>
  objectsMap.value.get(stepChainMeta.value.terminalObjectId),
);

const availableNextRelations = computed(() => {
  if (isInterfaceRoot.value) return [];
  const cur = stepChainMeta.value.terminalObjectId;
  if (!cur) return [];
  return props.graph.relations.filter(
    (r) =>
      (r.from === cur && objectsMap.value.get(r.to)?.dataReady) ||
      (r.to === cur && objectsMap.value.get(r.from)?.dataReady),
  );
});

const groupablePropertyOptions = computed(() => {
  if (selectedInterface.value) {
    return [
      { value: 'objectName', label: '实现业务对象' },
      ...selectedInterface.value.properties.map((p) => ({ value: p.id, label: p.name })),
    ];
  }
  return (terminalObject.value?.properties ?? [])
    .filter((p) => p.filterable || p.pk || p.title)
    .map((p) => ({ value: p.api, label: p.name }));
});

const numericPropertyOptions = computed(() => {
  if (selectedInterface.value) {
    return selectedInterface.value.properties
      .filter((p) => ['int', 'integer', 'bigint', 'float', 'double', 'decimal', 'number'].includes(p.type.toLowerCase()))
      .map((p) => ({ value: p.id, label: p.name }));
  }
  return (terminalObject.value?.properties ?? [])
    .filter((p) => ['int', 'integer', 'bigint', 'float', 'double', 'decimal', 'number'].includes(p.type.toLowerCase()))
    .map((p) => ({ value: p.api, label: p.name }));
});

const allPropertyOptions = computed(() => {
  if (selectedInterface.value) {
    return selectedInterface.value.properties.map((p) => ({ value: p.id, label: p.name }));
  }
  return (terminalObject.value?.properties ?? []).map((p) => ({ value: p.api, label: p.name }));
});

const aggOpOptions = [
  { value: 'count', label: '记录计数' },
  { value: 'countDistinct', label: '去重计数' },
  { value: 'sum', label: '数值求和' },
  { value: 'avg', label: '数值均值' },
  { value: 'max', label: '最大值' },
  { value: 'min', label: '最小值' },
] as const;

function onRootTargetChange(val: string) {
  rootTargetKey.value = val;
  steps.value = [];
  aggConfig.groupBy = undefined;
  aggConfig.field = undefined;
  result.value = null;
  if (val.startsWith('obj::')) {
    const objId = val.slice(5);
    rootObjectId.value = objId;
    selectedAsOf.value = undefined;
    customPickerAsOf.value = undefined;
    ledgerInstanceFilter.value = '';
    void loadLedger(objId);
  }
}

function onLedgerObjectChange(val: string) {
  rootObjectId.value = val;
  rootTargetKey.value = `obj::${val}`;
  steps.value = [];
  selectedAsOf.value = undefined;
  customPickerAsOf.value = undefined;
  ledgerInstanceFilter.value = '';
  void loadLedger(val);
}

function onWhatIfActionChange(val: string) {
  whatIfActionId.value = val;
  void loadWhatIfForm(val);
}

function onCheckpointSelect(val: string) {
  selectedAsOf.value = val;
  customPickerAsOf.value = undefined;
}

function onCustomDateChange(val: unknown) {
  const s = typeof val === 'string' && val.trim() ? val.trim() : undefined;
  customPickerAsOf.value = s;
  if (s) {
    selectedAsOf.value = s;
  }
}

function addTraverseStep() {
  if (isInterfaceRoot.value) return;
  const cur = stepChainMeta.value.terminalObjectId;
  if (!cur || steps.value.length >= 3) return;
  const rel = availableNextRelations.value[0];
  if (!rel) return;
  const dir = rel.from === cur ? 'forward' : 'reverse';
  steps.value = [
    ...steps.value,
    {
      uid: uidSeq++,
      relationKey: `${rel.id}::${dir}`,
      recursive: false,
      maxHops: 2,
    },
  ];
  aggConfig.groupBy = undefined;
  aggConfig.field = undefined;
}

function removeTraverseStep(index: number) {
  steps.value = steps.value.slice(0, index);
  aggConfig.groupBy = undefined;
  aggConfig.field = undefined;
}

function onStepRelationChange(index: number, newKey: string) {
  const updated = steps.value.slice(0, index + 1);
  updated[index] = { ...updated[index], relationKey: newKey, recursive: false };
  steps.value = updated;
  aggConfig.groupBy = undefined;
  aggConfig.field = undefined;
}

function buildExpression(): ObjectSetExprPayload {
  let expr: ObjectSetExprPayload = isInterfaceRoot.value
    ? {
        kind: 'interface',
        interfaceId: rootTargetKey.value.slice(7),
      }
    : {
        kind: 'base',
        objectType: rootObjectId.value,
      };
  if (rootKeyword.value.trim()) {
    expr = {
      kind: 'filter',
      source: expr,
      kw: rootKeyword.value.trim(),
    };
  }
  for (const item of stepChainMeta.value.chain) {
    const [relationId, direction] = item.step.relationKey.split('::') as [string, 'forward' | 'reverse'];
    expr = {
      kind: 'traverse',
      source: expr,
      relationId,
      direction,
      ...(item.supportsRecursive && item.step.recursive
        ? { recursive: true, maxHops: item.step.maxHops }
        : {}),
    };
  }
  return expr;
}

const tableColumns = computed(() =>
  (result.value?.columns ?? []).map((col) => {
    const title = col.title === 'value' ? '统计结果' : col.title;
    return {
      key: col.key,
      dataIndex: ['values', col.key],
      title,
      width: Math.max(124, Math.min(220, title.length * 14 + 36)),
      ellipsis: true,
    };
  }),
);

const tableRows = computed(() => {
  const pk = result.value?.primaryKey;
  return (result.value?.rows ?? []).map((r, idx) => {
    const id = pk && r[pk] != null ? String(r[pk]) : undefined;
    return {
      values: r,
      pendingFields: result.value?.rowPendingFields?.[idx] ?? [],
      __rowKey: `${id ?? 'row'}::${idx}`,
    };
  });
});

function formatScalar(val: unknown): string {
  if (val === null || val === undefined || val === '') return '空';
  return String(val);
}

function runEvaluation() {
  if (!rootTargetKey.value || running.value) return;
  runError.value = '';
  if (temporalMode.value === 'asOf' && !selectedAsOf.value) {
    runError.value = '请选择一个历史回放时点或自定义回放时间';
    return;
  }
  const termProps = selectedInterface.value
    ? selectedInterface.value.properties.slice(0, 7).map((p) => p.id)
    : (terminalObject.value?.properties ?? []).slice(0, 7).map((p) => p.api);
  const isAgg = outputMode.value === 'aggregate';
  if (isAgg && aggConfig.op !== 'count' && !aggConfig.field) {
    runError.value = '请选择需要聚合统计的业务属性';
    return;
  }
  void loadEvaluation({
    expression: buildExpression(),
    fields: isAgg ? [] : termProps,
    groupBy: isAgg && aggConfig.groupBy ? [aggConfig.groupBy] : [],
    aggregates: isAgg ? [{
      op: aggConfig.op,
      ...(aggConfig.op !== 'count' && aggConfig.field ? { field: aggConfig.field } : {}),
      name: 'value',
    }] : [],
    page: 1,
    size: evaluated.value?.size ?? 20,
    ...(canShowPendingWrites.value && includePendingOverlay.value ? { includePendingOverlay: true } : {}),
    ...(temporalMode.value === 'asOf' && selectedAsOf.value ? { asOf: selectedAsOf.value } : {}),
  });
}

async function loadEvaluation(payload: NonNullable<typeof evaluated.value>) {
  if (running.value) return;
  const request = ++evaluationSeq;
  running.value = true;
  runError.value = '';
  try {
    const res = await evaluateObjectSet(payload);
    if (request === evaluationSeq) {
      result.value = res;
      evaluated.value = payload;
    }
  } catch (e) {
    if (request === evaluationSeq) runError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (request === evaluationSeq) running.value = false;
  }
}

function changeEvaluationPage(page: number, size = evaluated.value?.size) {
  if (evaluated.value && size && page >= 1) void loadEvaluation({ ...evaluated.value, page, size });
}

async function runWhatIfSimulation() {
  if (!whatIfForm.value || whatIfFormLoading.value || whatIfRunning.value) return;
  const seq = ++whatIfRunSeq;
  whatIfResult.value = null;
  whatIfError.value = '';
  whatIfRunning.value = true;
  try {
    const input = scenarioActionPayload(whatIfForm.value, whatIfObjectId.value, whatIfParams.value);
    const result = await simulateActionWhatIf(whatIfForm.value.scenarioPreviewVersion
      ? { ...input, outcome: whatIfOutcome.value }
      : { actionId: input.actionId, objectId: input.objectId, params: input.params });
    if (seq === whatIfRunSeq) whatIfResult.value = result;
  } catch (e) {
    if (seq === whatIfRunSeq) whatIfError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === whatIfRunSeq) whatIfRunning.value = false;
  }
}
function openScenario(append: boolean) {
  if (!isScenarioReal()) return;
  scenarioSource.value = undefined;
  if (append) {
    if (readonly.value || !whatIfForm.value || whatIfFormLoading.value) return;
    try {
      const step = scenarioActionPayload(whatIfForm.value, whatIfObjectId.value, whatIfParams.value);
      scenarioSource.value = { step: { ...step, outcome: whatIfOutcome.value, id: crypto.randomUUID(), enabled: true }, name: whatIfForm.value.actionName };
    } catch (cause) {
      whatIfError.value = cause instanceof Error ? cause.message : String(cause);
      return;
    }
  }
  whatIfError.value = '';
  scenarioOpen.value = true;
}

function replayAtCheckpoint(asOfIso: string | null | undefined, objectPk?: string) {
  if (!asOfIso) return;
  activeView.value = 'evaluate';
  rootTargetKey.value = `obj::${rootObjectId.value}`;
  temporalMode.value = 'asOf';
  selectedAsOf.value = asOfIso;
  customPickerAsOf.value = undefined;
  if (objectPk && !steps.value.length) {
    rootKeyword.value = objectPk;
  }
  void runEvaluation();
}
</script>

<template>
  <a-modal
    v-model:open="open"
    centered
    title="本体代数下推 · 双时态账本 · 反事实沙盘"
    :width="'min(940px, 95vw)'"
    :footer="null"
    destroy-on-close
  >
    <div class="osa">
      <div v-if="!readyObjects.length && !actionCapNodes.length" class="osa-empty">
        <a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="当前本体暂无已就绪的数据源对象或可执行动作" />
      </div>

      <template v-else>
        <!-- 顶栏三大引擎能力模式切换 -->
        <div class="osa-top-switch">
          <a-radio-group v-model:value="activeView" button-style="solid" size="small">
            <a-radio-button value="evaluate">代数推演与时间旅行</a-radio-button>
            <a-radio-button value="ledger">
              双时态账本与 Overlay{{ ledger?.activeOverlays?.length ? `（${ledger.activeOverlays.length}）` : '' }}
            </a-radio-button>
            <a-radio-button v-if="actionCapNodes.length" value="whatif">
              反事实沙盘推演
            </a-radio-button>
          </a-radio-group>

          <span class="osa-spacer" />

          <span
            v-if="activeView !== 'whatif' && ledger"
            class="osa-tag"
            :class="ledger.conflictStrategy === 'user_edit_wins' ? 'brand' : 'subtle'"
          >
            {{ ledger.conflictStrategyLabel }}
          </span>
        </div>

        <!-- 视图 A：代数表达式组装、接口多态展开与时间旅行推演 -->
        <template v-if="activeView === 'evaluate'">
          <div class="osa-builder">
            <div class="osa-row">
              <div class="osa-field">
                <span class="t-12 c-2">起点业务对象集 / 共享接口</span>
                <a-select
                  :value="rootTargetKey"
                  :options="rootTargetOptions"
                  class="osa-select-md"
                  aria-label="选择起点业务对象或共享接口"
                  @change="onRootTargetChange(String($event))"
                />
              </div>
              <div class="osa-field osa-grow">
                <span class="t-12 c-2">关键词筛选（可选）</span>
                <a-input
                  v-model:value="rootKeyword"
                  allow-clear
                  placeholder="输入单号、名称或状态关键词过滤对象集"
                  @press-enter="runEvaluation"
                />
              </div>
            </div>

            <!-- 双时态快照锚点控制条 -->
            <div class="osa-temporal-bar">
              <div class="osa-field">
                <span class="t-12 c-2">状态时态</span>
                <a-radio-group v-model:value="temporalMode" size="small" button-style="solid" :disabled="running">
                  <a-radio-button value="current">当前融合态</a-radio-button>
                  <a-radio-button value="asOf">双时态历史回放</a-radio-button>
                </a-radio-group>
              </div>
              <a-checkbox v-if="canShowPendingWrites" v-model:checked="includePendingOverlay" :disabled="running">包含在途写回</a-checkbox>

              <template v-if="temporalMode === 'asOf'">
                <div class="osa-field osa-grow">
                  <span class="t-12 c-2">历史变更时点快选</span>
                  <a-select
                    :value="selectedAsOf"
                    :options="checkpointOptions"
                    :loading="ledgerLoading"
                    placeholder="选择动作写回前/后快照或受控基线"
                    class="osa-full"
                    aria-label="选择历史变更回放时点"
                    @change="onCheckpointSelect(String($event))"
                  />
                </div>
                <div class="osa-field">
                  <span class="t-12 c-2">自定义时刻</span>
                  <a-date-picker
                    :value="customPickerAsOf"
                    show-time
                    value-format="YYYY-MM-DDTHH:mm:ssZ"
                    placeholder="指定精确时刻"
                    @change="onCustomDateChange"
                  />
                </div>
              </template>
            </div>

            <!-- 多跳关系遍历链 -->
            <div v-if="stepChainMeta.chain.length" class="osa-hops">
              <div v-for="(item, idx) in stepChainMeta.chain" :key="item.step.uid" class="osa-hop-row">
                <span class="osa-hop-badge num">第 {{ idx + 1 }} 跳遍历</span>
                <a-select
                  :value="item.step.relationKey"
                  :options="item.options"
                  class="osa-hop-select"
                  @change="onStepRelationChange(idx, String($event))"
                />
                <template v-if="item.supportsRecursive">
                  <a-checkbox v-model:checked="item.step.recursive">递归多级穿透</a-checkbox>
                  <a-input-number
                    v-if="item.step.recursive"
                    v-model:value="item.step.maxHops"
                    :min="2"
                    :max="6"
                    size="small"
                    addon-after="层"
                    class="osa-hop-depth"
                  />
                </template>
                <a-button size="small" type="text" danger @click="removeTraverseStep(idx)">移除</a-button>
              </div>
            </div>

            <div class="osa-actions-bar">
              <a-button
                v-if="!isInterfaceRoot && steps.length < 3 && availableNextRelations.length"
                size="small"
                type="dashed"
                @click="addTraverseStep"
              >
                + 沿关联关系继续遍历下一跳
              </a-button>

              <span class="osa-spacer" />

              <a-radio-group v-model:value="outputMode" size="small" button-style="solid">
                <a-radio-button value="rows">查看目标对象集明细</a-radio-button>
                <a-radio-button value="aggregate">下推分组统计</a-radio-button>
              </a-radio-group>

              <a-button type="primary" :loading="running" @click="runEvaluation">执行下推推演</a-button>
            </div>

            <!-- 聚合配置行 -->
            <div v-if="outputMode === 'aggregate'" class="osa-agg-bar">
              <div class="osa-field">
                <span class="t-12 c-2">分组属性（可选）</span>
                <a-select
                  v-model:value="aggConfig.groupBy"
                  allow-clear
                  placeholder="不分组（全集汇总）"
                  :options="groupablePropertyOptions"
                  class="osa-select"
                />
              </div>
              <div class="osa-field">
                <span class="t-12 c-2">聚合函数</span>
                <a-select v-model:value="aggConfig.op" :options="aggOpOptions" class="osa-select-sm" />
              </div>
              <div v-if="aggConfig.op !== 'count'" class="osa-field">
                <span class="t-12 c-2">统计目标属性</span>
                <a-select
                  v-model:value="aggConfig.field"
                  placeholder="选择属性"
                  :options="aggConfig.op === 'countDistinct' ? allPropertyOptions : numericPropertyOptions"
                  class="osa-select"
                />
              </div>
            </div>
          </div>

          <a-alert v-if="runError" type="error" :message="runError" show-icon />

          <!-- 推演结果与编译计划展示 -->
          <div v-if="result" class="osa-result">
            <div class="osa-result-head">
              <span class="t-13 fw-600 c-1">目标集合：{{ result.objectName }}</span>
              <span v-if="result.bitemporalDisplay" class="t-12 c-2 num">
                历史时点：{{ result.bitemporalDisplay }}
              </span>
              <span class="t-12 c-2 num">{{ result.totalExact === false ? '已读取' : '命中' }} {{ result.total }} 项 · {{ result.executionMs }} ms</span>
              <span v-if="result.totalExact === false" class="t-12 c-2">部分来源数据不完整</span>
            </div>

            <div class="osa-plan-chain" aria-label="代数编译执行链路">
              <template v-for="(stepText, sIdx) in result.algebraSteps" :key="sIdx">
                <span v-if="sIdx > 0" class="t-12 c-3">→</span>
                <span class="osa-plan-step t-12">{{ stepText }}</span>
              </template>
            </div>

            <a-table
              size="small"
              :columns="tableColumns"
              :data-source="tableRows"
              :loading="running"
              :pagination="false"
              :scroll="{ x: 'max-content', y: 250 }"
              row-key="__rowKey"
            >
              <template #bodyCell="{ column, record, text }">
                {{ text }}
                <a-tag v-if="record.pendingFields.includes(column.key)" color="blue" class="osa-pending-tag">在途</a-tag>
              </template>
            </a-table>
            <AppPagination v-if="evaluated && (result.total > evaluated.size || evaluated.page > 1)"
              :variant="result.totalExact === false ? 'cursor' : 'full'"
              :page="evaluated.page" :size="evaluated.size" :total="result.total" :empty="false"
              :has-prev="evaluated.page > 1" :has-next="evaluated.page * evaluated.size < result.total"
              @update:page="changeEvaluationPage($event)" @update:size="changeEvaluationPage(1, $event)"
              @prev="changeEvaluationPage(evaluated.page - 1)" @next="changeEvaluationPage(evaluated.page + 1)" />
          </div>
        </template>

        <!-- 视图 B：双时态变更账本与 Writeback Overlay 覆盖详情 -->
        <template v-else-if="activeView === 'ledger'">
          <div class="osa-ledger-filter">
            <div class="osa-field">
              <span class="t-12 c-2">查看对象</span>
              <a-select
                :value="rootObjectId"
                :options="ledgerObjectOptions"
                class="osa-select"
                aria-label="选择查看账本的业务对象"
                @change="onLedgerObjectChange(String($event))"
              />
            </div>
            <div class="osa-field osa-grow">
              <span class="t-12 c-2">按实例主键筛选（可选）</span>
              <a-input
                v-model:value="ledgerInstanceFilter"
                allow-clear
                placeholder="输入具体业务单号精确筛选变更时间线"
                @press-enter="loadLedger(rootObjectId, ledgerInstanceFilter)"
              />
            </div>
            <div class="osa-field osa-btn-end">
              <a-button :loading="ledgerLoading" @click="loadLedger(rootObjectId, ledgerInstanceFilter)">
                查询账本
              </a-button>
            </div>
          </div>

          <a-alert v-if="ledgerError" type="error" :message="ledgerError" show-icon />

          <div v-if="ledger" class="osa-ledger-body">
            <div v-if="ledger.activeOverlays.length" class="osa-ledger-sec">
              <div class="t-13 fw-600 c-1">
                当前活跃 Writeback Overlay 覆盖项（{{ ledger.activeOverlays.length }}）
              </div>
              <div class="osa-ov-list">
                <div v-for="ov in ledger.activeOverlays" :key="ov.objectPk" class="osa-ov-card">
                  <div class="osa-ov-head">
                    <span class="t-13 fw-600 c-1 num">{{ ov.objectPk }}</span>
                    <span class="osa-tag brand">{{ ov.opLabel }}</span>
                    <span v-if="ov.actionRunCode" class="t-12 c-2 num">动作单号：{{ ov.actionRunCode }}</span>
                    <span class="osa-spacer" />
                    <span class="t-12 c-3 num">{{ ov.updatedAt }}</span>
                  </div>
                  <div v-if="ov.fields.length" class="osa-diff-chips">
                    <span v-for="f in ov.fields" :key="f.propertyName" class="osa-diff-chip">
                      <span class="c-2">{{ f.propertyName }}：</span>
                      <template v-if="ov.op === 'create'">
                        <strong class="c-1">{{ formatScalar(f.currentValue) }}</strong>
                      </template>
                      <template v-else>
                        <span class="c-3">{{ formatScalar(f.beforeValue) }}</span>
                        <span class="c-3">→</span>
                        <strong class="c-1">{{ formatScalar(f.currentValue) }}</strong>
                      </template>
                    </span>
                  </div>
                </div>
              </div>
            </div>

            <div class="osa-ledger-sec">
              <div class="t-13 fw-600 c-1">
                双时态实例版本账本（{{ ledger.versions.length }}）
              </div>
              <div v-if="!ledger.versions.length" class="osa-empty">
                <a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="暂无历史版本快照记录" />
              </div>
              <div v-else class="osa-ver-list">
                <div v-for="ver in ledger.versions" :key="ver.versionId" class="osa-ver-card">
                  <div class="osa-ver-head">
                    <span class="t-13 fw-600 c-1 num">{{ ver.objectPk }}</span>
                    <span
                      class="osa-tag"
                      :class="ver.sourceKind === 'baseline' ? 'subtle' : ver.isDeleted ? 'warn' : 'ok'"
                    >
                      {{ ver.sourceLabel }} · {{ ver.opLabel }}
                    </span>
                    <span v-if="ver.sourceRef" class="t-12 c-2 num">{{ ver.sourceRef }}</span>
                    <span class="t-12 c-3 num">
                      生效区间：{{ ver.validFromDisplay }} ~ {{ ver.validToDisplay }}
                    </span>
                    <span class="osa-spacer" />
                    <template v-if="ver.sourceKind !== 'baseline'">
                      <a-button
                        v-if="ver.beforeAsOf"
                        size="small"
                        type="link"
                        @click="replayAtCheckpoint(ver.beforeAsOf, ver.objectPk)"
                      >
                        回放变更前
                      </a-button>
                      <a-button
                        size="small"
                        type="link"
                        @click="replayAtCheckpoint(ver.afterAsOf, ver.objectPk)"
                      >
                        回放此版本
                      </a-button>
                    </template>
                  </div>
                  <div v-if="ver.changes.length" class="osa-diff-chips">
                    <span v-for="ch in ver.changes" :key="ch.propertyName" class="osa-diff-chip">
                      <span class="c-2">{{ ch.propertyName }}：</span>
                      <span class="c-3">{{ formatScalar(ch.before) }}</span>
                      <span class="c-3">→</span>
                      <strong class="c-1">{{ formatScalar(ch.after) }}</strong>
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- 视图 C：反事实动作沙盘推演（零副作用 SAVEPOINT + 下游监控规则与条件影响） -->
        <template v-else>
          <div class="osa-builder">
            <div class="osa-row">
              <div class="osa-field">
                <span class="t-12 c-2">推演业务动作</span>
                <a-select
                  :value="whatIfActionId"
                  :options="actionOptions"
                  :loading="whatIfFormLoading"
                  class="osa-select-md"
                  aria-label="选择要推演的业务动作"
                  @change="onWhatIfActionChange(String($event))"
                />
              </div>

            </div>
            <ScenarioActionInputs v-if="whatIfForm && !whatIfFormLoading" :form="whatIfForm" v-model:object-id="whatIfObjectId"
              v-model:params="whatIfParams" :simulate="!!whatIfForm.scenarioPreviewVersion" v-model:outcome="whatIfOutcome" :disabled="whatIfRunning" />

            <div class="osa-actions-bar">
              <span class="osa-spacer" />
              <a-button v-if="isScenarioReal()" @click="openScenario(false)">打开沙盘</a-button>
              <a-button v-if="isScenarioReal() && !readonly" :disabled="!whatIfForm || whatIfFormLoading || whatIfRunning" @click="openScenario(true)">加入沙盘</a-button>
              <a-button type="primary" :disabled="!whatIfForm || whatIfFormLoading" :loading="whatIfRunning" @click="runWhatIfSimulation">
                单步推演
              </a-button>
            </div>
          </div>

          <a-alert v-if="whatIfError" type="error" :message="whatIfError" show-icon />

          <section v-if="whatIfResult" class="osa-result" aria-label="推演结果">
            <div class="osa-result-head">
              <strong>{{ whatIfResult.actionName }}</strong>
              <span class="t-12 c-2 num">{{ whatIfResult.targetObjectId && whatIfResult.targetObjectId !== '__new__' ? whatIfResult.targetObjectId + ' · ' : '' }}{{ whatIfResult.executionMs }} ms</span>
            </div>
            <ScenarioStepEvidence v-if="whatIfResult.scenario?.steps[0]" :step="whatIfResult.scenario.steps[0]" />
            <ScenarioResults v-if="whatIfResult.passed && whatIfResult.scenario"
              :left="whatIfResult.scenario" left-name="推演后" />
            <template v-if="!whatIfResult.scenario">
              <span>{{ whatIfResult.modeLabel }}</span>
              <p v-for="failure in whatIfResult.preconditionChecks.failedItems" :key="failure.name">{{ failure.name }} · {{ failure.reason }}</p>
              <div v-for="item in whatIfResult.entityDiffs" :key="item.objectName + item.objectPk">
                <strong>{{ item.objectName }} · {{ item.objectPk }} · {{ item.opLabel }}</strong>
                <p v-for="field in item.changes" :key="field.propertyName">{{ field.propertyName }} · {{ formatScalar(field.before) }} → {{ formatScalar(field.after) }}</p>
              </div>
              <p v-for="(item, i) in whatIfResult.downstreamImpacts" :key="i">{{ item.name }} · {{ item.impactLabel }}</p>
              <p v-for="(item, i) in whatIfResult.declaredExternalEffects" :key="'ext'+i">{{ item.kind }} · {{ item.note || item.field }}</p>
            </template>
          </section>
        </template>
      </template>
    </div>
  </a-modal>
  <ScenarioDrawer v-if="scenarioOpen" :source="scenarioSource" @close="scenarioOpen = false" />
</template>

<style scoped>
.osa {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 4px;
}

.osa-empty {
  padding: 20px 0;
}

.osa-top-switch {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.osa-builder,
.osa-ledger-filter {
  padding: 12px 16px;
  border-radius: 8px;
  background: var(--surface-subtle);
  border: var(--border);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.osa-ledger-filter {
  flex-direction: row;
  align-items: flex-end;
  flex-wrap: wrap;
}

.osa-row {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}

.osa-whatif-params {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 12px;
  padding-top: 8px;
  border-top: 1px dashed var(--line-subtle);
}

.osa-req {
  color: var(--error);
  margin-left: 2px;
}

.osa-param-input {
  width: 100%;
}

.osa-temporal-bar {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 8px;
  border-top: 1px dashed var(--line-subtle);
}
.osa-pending-tag { margin-inline: 8px 0; }

.osa-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.osa-btn-end {
  justify-content: flex-end;
}

.osa-grow {
  flex: 1;
  min-width: 220px;
}

.osa-full {
  width: 100%;
}

.osa-select {
  width: 210px;
}

.osa-select-md {
  width: 260px;
}

.osa-select-sm {
  width: 140px;
}

.osa-hops {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--surface-panel);
  border: 1px dashed var(--line-subtle);
}

.osa-hop-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.osa-hop-badge {
  font-size: 12px;
  font-weight: 600;
  color: var(--brand-chip-text);
  background: var(--brand-chip-bg);
  padding: 2px 8px;
  border-radius: 4px;
}

.osa-hop-select {
  min-width: 260px;
  flex: 1;
}

.osa-hop-depth {
  width: 90px;
}

.osa-actions-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 2px;
}

.osa-spacer {
  flex: 1;
}

.osa-agg-bar {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 8px;
  border-top: var(--border);
}

.osa-result {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 16px;
  border-radius: 8px;
  border: var(--border);
  background: var(--surface-panel);
  max-height: 400px;
  overflow-y: auto;
}

.osa-result-head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.osa-tag {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 4px;
}

.osa-tag.ok {
  color: var(--success);
  background: var(--success-bg);
}

.osa-tag.brand {
  color: var(--brand-chip-text);
  background: var(--brand-chip-bg);
}

.osa-tag.warn {
  color: var(--warning);
  background: var(--warning-chip-bg);
}

.osa-tag.subtle {
  color: var(--text-2);
  background: var(--soft-chip-bg);
}

.osa-plan-chain {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--surface-subtle);
}

.osa-plan-step {
  color: var(--text-1);
  background: var(--surface-panel);
  border: var(--border);
  padding: 2px 8px;
  border-radius: 4px;
}

.osa-ledger-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-height: 430px;
  overflow-y: auto;
  padding-right: 2px;
}

.osa-ledger-sec {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.osa-ov-list,
.osa-ver-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.osa-ov-card,
.osa-ver-card {
  padding: 12px;
  border-radius: 8px;
  border: var(--border);
  background: var(--surface-panel);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.osa-ov-head,
.osa-ver-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.osa-diff-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.osa-diff-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--surface-subtle);
  border: var(--border);
}
</style>
