<script setup lang="ts">
/**
 * 指标口径：
 * - 指标定义（既有目录/详情/编辑，由 StaticGate + MetricsBody 承接）
 * - 指标体系画布（Wave 5：指标树 / 指标网络 / 容器关联图 + 容器/关系/跨容器关联创建 + 公式自动提取 + AI 智能推荐一键采纳）
 */
import { computed, nextTick, reactive, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import {
  ApartmentOutlined,
  BulbOutlined,
  DeleteOutlined,
  EditOutlined,
  FolderAddOutlined,
  FunctionOutlined,
  LinkOutlined,
  NodeIndexOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons-vue';
import StaticGate from './parts/StaticGate.vue';
import Body from './MetricsBody.vue';
import MetricGraphCanvas from '@/components/MetricGraphCanvas.vue';
import MetricDrillDrawer from '@/pages/qa/pages/MetricDrillDrawer.vue';
import { currentApiContext, isApiError } from '@/api/http';
import { fetchStaticPage, isStaticReal } from '@/api/static';
import { useReadonly } from '@/composables/useReadonly';
import { useAppStore } from '@/stores/app';
import type { MetricDrillTarget } from '@/api/metricsQuery';
import {
  CONTAINER_LINK_LABEL,
  RELATION_KIND_LABEL,
  createContainerLink,
  createMetricContainer,
  createMetricRelation,
  deleteMetricContainer,
  deleteMetricContainerLink,
  deleteMetricRelation,
  evaluateMetricSystem,
  extractFormulaRelations,
  isMetricSystemsReal,
  listMetricContainerLinks,
  listMetricContainers,
  listMetricRelations,
  recommendMetricSystem,
  updateMetricContainer,
  updateMetricContainerLink,
  updateMetricRelation,
  type MetricContainerDto,
  type MetricContainerLinkDto,
  type MetricEvalPeriod,
  type MetricGraphMode,
  type MetricNodeDto,
  type MetricRelationDto,
  type MetricSystemEvalDto,
  type MetricSystemRecommendDto,
} from '@/api/metricSystems';

const app = useAppStore();
const route = useRoute();
const router = useRouter();
const { readonly } = useReadonly();

type TopView = 'definitions' | 'system';

const topView = computed<TopView>({
  get: () => (route.query.view === 'system' ? 'system' : 'definitions'),
  set: (v) => {
    void router.replace({
      query: { ...route.query, view: v === 'system' ? 'system' : undefined },
    });
  },
});

const canvasMode = shallowRef<MetricGraphMode>('container_map');
const canvasPeriod = shallowRef<MetricEvalPeriod>('all');
const evalLoading = shallowRef(false);
const evalError = shallowRef('');
const evalData = shallowRef<MetricSystemEvalDto | null>(null);
const managedContainers = ref<MetricContainerDto[]>([]);
const managedRelations = ref<MetricRelationDto[]>([]);
const managedLinks = ref<MetricContainerLinkDto[]>([]);
const metricChoices = ref<{ code: string; name: string; group?: string; unit?: string }[]>([]);
const objectChoices = ref<{ code: string; name: string }[]>([]);
const extracting = shallowRef(false);

const activeNode = shallowRef<MetricNodeDto | null>(null);
const drillTarget = shallowRef<{ target: MetricDrillTarget; title: string } | null>(null);

const ctxKey = computed(() =>
  JSON.stringify([currentApiContext().ontologyId, currentApiContext().ver, currentApiContext().previewAs]),
);

let evalController: AbortController | undefined;
let loadSeq = 0;

async function loadSystem() {
  if (!isMetricSystemsReal()) return;
  evalController?.abort();
  const controller = new AbortController();
  evalController = controller;
  const seq = ++loadSeq;
  evalLoading.value = true;
  evalError.value = '';
  try {
    const [evaluated, catalog] = await Promise.all([
      evaluateMetricSystem({ mode: canvasMode.value, period: canvasPeriod.value }, controller.signal),
      listMetricContainers(controller.signal).catch(() => ({ containers: [], relations: [], containerLinks: [] })),
    ]);
    if (seq !== loadSeq || controller.signal.aborted) return;
    evalData.value = evaluated;
    managedContainers.value = catalog.containers;
    managedRelations.value = catalog.relations ?? [];
    managedLinks.value = catalog.containerLinks ?? [];
    metricChoices.value = evaluated.nodes.map((n) => ({
      code: n.code,
      name: n.name,
      group: n.group,
      unit: n.unit,
    }));
  } catch (err) {
    if (seq === loadSeq && !controller.signal.aborted && (err as Error)?.name !== 'AbortError') {
      evalError.value = isApiError(err) ? err.message : '指标体系加载失败';
    }
  } finally {
    if (seq === loadSeq) evalLoading.value = false;
  }
}

watch(canvasPeriod, () => {
  if (topView.value === 'system') void loadSystem();
});

async function loadObjectChoices() {
  if (!isStaticReal()) return;
  try {
    const res = await fetchStaticPage<{ id: string; name: string }>('/object-types', { page: 1, size: 200 });
    objectChoices.value = res.items.map((o) => ({ code: o.id, name: o.name }));
  } catch {
    objectChoices.value = [];
  }
}

watch(
  [topView, ctxKey],
  ([view]) => {
    activeNode.value = null;
    drillTarget.value = null;
    if (view === 'system') {
      void loadSystem();
      void loadObjectChoices();
    }
  },
  { immediate: true },
);

const metricOptions = computed(() =>
  metricChoices.value.map((m) => ({
    value: m.code,
    label: `${m.name}（${m.code}）`,
  })),
);

const containerOptions = computed(() =>
  managedContainers.value.map((c) => ({
    value: c.code,
    label: `${c.name}（${c.code}）`,
  })),
);

// ---- 1. 新建 / 编辑容器弹窗 ----
const containerModalOpen = shallowRef(false);
const containerSaving = shallowRef(false);
const editingContainerCode = shallowRef<string | null>(null);
const containerForm = reactive({
  name: '',
  code: '',
  description: '',
  owner: '',
  boundObjectTypes: [] as string[],
  metricCodes: [] as string[],
  headlineMetricCodes: [] as string[],
  defaultLayout: 'tree' as 'tree' | 'network',
});

function openContainerModal(existing?: MetricContainerDto) {
  editingContainerCode.value = existing ? existing.code : null;
  containerForm.name = existing?.name ?? '';
  containerForm.code = existing?.code ?? '';
  containerForm.description = existing?.description ?? '';
  containerForm.owner = existing?.owner ?? '';
  containerForm.boundObjectTypes = [...(existing?.boundObjectTypes ?? [])];
  containerForm.metricCodes = [...(existing?.metricCodes ?? [])];
  containerForm.headlineMetricCodes = [...(existing?.headlineMetricCodes ?? [])];
  containerForm.defaultLayout = existing?.defaultLayout === 'network' ? 'network' : 'tree';
  containerModalOpen.value = true;
}

async function submitContainer() {
  const name = containerForm.name.trim();
  if (!name) {
    message.warning('请输入容器名称');
    return;
  }
  containerSaving.value = true;
  try {
    // 零断层归并：确保摘要指标也自动纳入容器指标集
    const mergedMetrics = Array.from(new Set([...containerForm.headlineMetricCodes, ...containerForm.metricCodes]));
    const payload = {
      name,
      description: containerForm.description.trim(),
      owner: containerForm.owner.trim(),
      boundObjectTypes: containerForm.boundObjectTypes,
      headlineMetricCodes: containerForm.headlineMetricCodes.slice(0, 4),
      metricCodes: mergedMetrics,
      defaultLayout: containerForm.defaultLayout,
    };
    if (editingContainerCode.value) {
      await updateMetricContainer(editingContainerCode.value, payload);
      containerModalOpen.value = false;
      message.success(`已更新指标容器「${name}」`);
    } else {
      await createMetricContainer({
        ...payload,
        code: containerForm.code.trim() || undefined,
      });
      containerModalOpen.value = false;
      message.success(`已创建指标容器「${name}」`);
    }
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : editingContainerCode.value ? '更新指标容器失败' : '创建指标容器失败');
  } finally {
    containerSaving.value = false;
  }
}

async function removeContainer(c: MetricContainerDto) {
  try {
    await deleteMetricContainer(c.code);
    message.success(`已删除容器「${c.name}」`);
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : '删除容器失败');
  }
}

// ---- 2. 新建 / 编辑 / 管理指标关系 ----
const relationModalOpen = shallowRef(false);
const relationSaving = shallowRef(false);
const editingRelationCode = shallowRef<string | null>(null);
const relationsDrawerOpen = shallowRef(false);
const relationKw = shallowRef('');
const relationForm = reactive({
  fromMetricCode: undefined as string | undefined,
  toMetricCode: undefined as string | undefined,
  relationKind: 'decomposes_into' as 'decomposes_into' | 'drives' | 'constrains' | 'derived_from',
  operator: '',
  polarity: 'positive' as 'positive' | 'negative' | 'neutral',
  weight: undefined as number | undefined,
  expressionNote: '',
});

const relationKindOptions = [
  { value: 'decomposes_into', label: '拆解 (父指标 → 子因子)' },
  { value: 'drives', label: '驱动 (因果影响)' },
  { value: 'constrains', label: '制约 (平衡约束)' },
  { value: 'derived_from', label: '公式派生 (引用依赖)' },
];

const operatorOptions = [
  { value: '×', label: '× 乘积' },
  { value: '+', label: '+ 加总' },
  { value: '−', label: '− 差值' },
  { value: '÷', label: '÷ 比率' },
  { value: '组成', label: '组成' },
  { value: '占比', label: '占比' },
];

const polarityOptions = [
  { value: 'positive', label: '正向 (+)' },
  { value: 'negative', label: '负向 (−)' },
  { value: 'neutral', label: '中性' },
];

const metricNameByCode = computed(() => new Map(metricChoices.value.map((m) => [m.code, m.name])));
const containerNameByCode = computed(() => new Map(managedContainers.value.map((c) => [c.code, c.name])));

const filteredManagedRelations = computed(() => {
  const kw = relationKw.value.trim().toLowerCase();
  if (!kw) return managedRelations.value;
  return managedRelations.value.filter((r) => {
    const fn = metricNameByCode.value.get(r.from) ?? '';
    const tn = metricNameByCode.value.get(r.to) ?? '';
    return `${r.code} ${r.from} ${fn} ${r.to} ${tn} ${r.operator ?? ''} ${r.expressionNote ?? ''}`.toLowerCase().includes(kw);
  });
});

async function openRelationsDrawer() {
  relationKw.value = '';
  relationsDrawerOpen.value = true;
  if (isMetricSystemsReal()) {
    try {
      const fresh = await listMetricRelations();
      if (fresh.length || !managedRelations.value.length) managedRelations.value = fresh;
    } catch {
      /* 使用已有目录缓存 */
    }
  }
}

function openRelationModal(existing?: MetricRelationDto) {
  editingRelationCode.value = existing ? existing.code : null;
  const validKinds = ['decomposes_into', 'drives', 'constrains', 'derived_from'] as const;
  const kind = existing && validKinds.includes(existing.relationKind as 'decomposes_into')
    ? (existing.relationKind as 'decomposes_into' | 'drives' | 'constrains' | 'derived_from')
    : 'decomposes_into';
  relationForm.fromMetricCode = existing?.from;
  relationForm.toMetricCode = existing?.to;
  relationForm.relationKind = kind;
  relationForm.operator = existing?.operator ?? (existing ? '' : '×');
  relationForm.polarity = existing?.polarity ?? 'positive';
  relationForm.weight = existing?.weight ?? undefined;
  relationForm.expressionNote = existing?.expressionNote ?? '';
  relationModalOpen.value = true;
}

async function submitRelation() {
  if (!relationForm.fromMetricCode || !relationForm.toMetricCode) {
    message.warning('请选择源指标与目标指标');
    return;
  }
  if (relationForm.fromMetricCode === relationForm.toMetricCode) {
    message.warning('源指标与目标指标不能相同');
    return;
  }
  relationSaving.value = true;
  try {
    const payload = {
      fromMetricCode: relationForm.fromMetricCode,
      toMetricCode: relationForm.toMetricCode,
      relationKind: relationForm.relationKind,
      operator: relationForm.operator,
      polarity: relationForm.polarity,
      weight: relationForm.weight ?? null,
      expressionNote: relationForm.expressionNote.trim(),
    };
    if (editingRelationCode.value) {
      await updateMetricRelation(editingRelationCode.value, payload);
      relationModalOpen.value = false;
      message.success('已更新指标关系');
    } else {
      await createMetricRelation(payload);
      relationModalOpen.value = false;
      message.success('已创建指标关系');
    }
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : editingRelationCode.value ? '更新指标关系失败' : '创建指标关系失败');
  } finally {
    relationSaving.value = false;
  }
}

async function removeRelation(r: MetricRelationDto) {
  try {
    await deleteMetricRelation(r.code);
    message.success('已删除指标关系');
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : '删除指标关系失败');
  }
}

// ---- 3. 公式自动提取 ----
async function handleExtractFormula() {
  if (extracting.value || readonly.value) return;
  extracting.value = true;
  try {
    const res = await extractFormulaRelations();
    message.success(res.extractedCount > 0 ? `已从公式提取 ${res.extractedCount} 条派生关系` : '未发现新的公式引用关系');
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : '公式关系提取失败');
  } finally {
    extracting.value = false;
  }
}

// ---- 4. 建立 / 编辑 / 管理容器关联 ----
const linkModalOpen = shallowRef(false);
const linkSaving = shallowRef(false);
const editingLinkCode = shallowRef<string | null>(null);
const linksDrawerOpen = shallowRef(false);
const linkKw = shallowRef('');
const linkForm = reactive({
  fromContainerCode: undefined as string | undefined,
  toContainerCode: undefined as string | undefined,
  linkKind: 'upstream_supply' as 'upstream_supply' | 'risk_propagation' | 'cost_allocation' | 'goal_alignment' | 'custom',
  polarity: 'positive' as 'positive' | 'negative' | 'neutral',
  label: '',
  description: '',
});

const containerLinkOptions = [
  { value: 'upstream_supply', label: '上游供给' },
  { value: 'risk_propagation', label: '风险传导' },
  { value: 'cost_allocation', label: '成本分摊' },
  { value: 'goal_alignment', label: '目标对齐' },
  { value: 'custom', label: '自定义关联' },
];

const filteredManagedLinks = computed(() => {
  const kw = linkKw.value.trim().toLowerCase();
  if (!kw) return managedLinks.value;
  return managedLinks.value.filter((lk) => {
    const fn = containerNameByCode.value.get(lk.fromContainer) ?? '';
    const tn = containerNameByCode.value.get(lk.toContainer) ?? '';
    return `${lk.code} ${lk.fromContainer} ${fn} ${lk.toContainer} ${tn} ${lk.label ?? ''} ${lk.description ?? ''}`.toLowerCase().includes(kw);
  });
});

async function openLinksDrawer() {
  linkKw.value = '';
  linksDrawerOpen.value = true;
  if (isMetricSystemsReal()) {
    try {
      const fresh = await listMetricContainerLinks();
      if (fresh.length || !managedLinks.value.length) managedLinks.value = fresh;
    } catch {
      /* 使用已有目录缓存 */
    }
  }
}

function openLinkModal(existing?: MetricContainerLinkDto) {
  if (!existing && managedContainers.value.length < 2) {
    message.info('请先创建至少 2 个指标容器，再建立容器关联');
    return;
  }
  editingLinkCode.value = existing ? existing.code : null;
  const validKinds = ['upstream_supply', 'risk_propagation', 'cost_allocation', 'goal_alignment', 'custom'] as const;
  const kind = existing && validKinds.includes(existing.linkKind as 'upstream_supply')
    ? (existing.linkKind as 'upstream_supply' | 'risk_propagation' | 'cost_allocation' | 'goal_alignment' | 'custom')
    : 'upstream_supply';
  linkForm.fromContainerCode = existing?.fromContainer ?? managedContainers.value[0]?.code;
  linkForm.toContainerCode = existing?.toContainer ?? managedContainers.value[1]?.code;
  linkForm.linkKind = kind;
  linkForm.polarity = existing?.polarity ?? 'positive';
  linkForm.label = existing?.label ?? '';
  linkForm.description = existing?.description ?? '';
  linkModalOpen.value = true;
}

async function submitContainerLink() {
  if (!linkForm.fromContainerCode || !linkForm.toContainerCode) {
    message.warning('请选择上游容器与下游容器');
    return;
  }
  if (linkForm.fromContainerCode === linkForm.toContainerCode) {
    message.warning('不能将容器关联到自身');
    return;
  }
  linkSaving.value = true;
  try {
    const payload = {
      fromContainerCode: linkForm.fromContainerCode,
      toContainerCode: linkForm.toContainerCode,
      linkKind: linkForm.linkKind,
      polarity: linkForm.polarity,
      label: linkForm.label.trim(),
      description: linkForm.description.trim(),
    };
    if (editingLinkCode.value) {
      await updateMetricContainerLink(editingLinkCode.value, payload);
      linkModalOpen.value = false;
      message.success('已更新指标容器关联');
    } else {
      await createContainerLink(payload);
      linkModalOpen.value = false;
      message.success('已建立指标容器关联');
      canvasMode.value = 'container_map';
    }
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : editingLinkCode.value ? '更新容器关联失败' : '建立容器关联失败');
  } finally {
    linkSaving.value = false;
  }
}

async function removeContainerLink(lk: MetricContainerLinkDto) {
  try {
    await deleteMetricContainerLink(lk.code);
    message.success('已删除容器关联');
    await loadSystem();
  } catch (err) {
    message.error(isApiError(err) ? err.message : '删除容器关联失败');
  }
}

// ---- 5. AI 智能推荐指标体系弹窗 + 一键采纳 ----
const recommendModalOpen = shallowRef(false);
const recommendLoading = shallowRef(false);
const recommendAdopting = shallowRef(false);
const recommendGoal = shallowRef('');
const recommendPreviewMode = shallowRef<MetricGraphMode>('tree');
const recommendResult = shallowRef<MetricSystemRecommendDto | null>(null);
const selectedRecContainers = ref<string[]>([]);
const selectedRecEdges = ref<string[]>([]);

watch(ctxKey, () => {
  recommendResult.value = null;
  selectedRecContainers.value = [];
  selectedRecEdges.value = [];
  recommendModalOpen.value = false;
});

const recommendEvalData = computed<MetricSystemEvalDto | null>(() => {
  const rec = recommendResult.value;
  if (!rec) return null;
  const nodeByCode = new Map(rec.nodes.map((n) => [n.code, n]));
  return {
    mode: recommendPreviewMode.value,
    nodes: rec.nodes,
    edges: rec.edges,
    containers: rec.containers.map((c) => ({
      ...c,
      health: 'default',
      metricCount: c.metricCodes.length,
      headlines: c.metricCodes
        .slice(0, 3)
        .map((mc) => nodeByCode.get(mc))
        .filter((n): n is MetricNodeDto => Boolean(n)),
    })),
    containerLinks: rec.containerLinks,
  };
});

async function runRecommend() {
  recommendLoading.value = true;
  try {
    const res = await recommendMetricSystem(recommendGoal.value.trim());
    recommendResult.value = res;
    selectedRecContainers.value = res.containers.map((c) => c.code);
    selectedRecEdges.value = res.edges.map((e) => e.code);
  } catch (err) {
    message.error(isApiError(err) ? err.message : '智能推荐生成失败');
  } finally {
    recommendLoading.value = false;
  }
}

function openRecommendModal() {
  recommendModalOpen.value = true;
  if (!recommendResult.value) {
    void runRecommend();
  }
}

async function adoptRecommendation() {
  const rec = recommendResult.value;
  if (!rec || recommendAdopting.value) return;
  recommendAdopting.value = true;
  let createdContainers = 0;
  let createdRelations = 0;
  let createdLinks = 0;
  const containerErrors: string[] = [];
  const codeRemap = new Map<string, string>();
  const existingMetricCodes = new Set(metricChoices.value.map((m) => m.code));
  const recNodeByCode = new Map(rec.nodes.map((n) => [n.code, n]));

  try {
    const chosenContainers = rec.containers.filter((c) => selectedRecContainers.value.includes(c.code));
    const chosenEdges = rec.edges.filter((e) => selectedRecEdges.value.includes(e.code));

    // 收集所有涉及的「尚未存在的新推荐指标」，避免采纳时静默丢弃
    const newMetricCodes = new Set<string>();
    const containerNewMetrics: { containerName: string; containerCode: string; metrics: MetricNodeDto[] }[] = [];
    for (const c of chosenContainers) {
      const realMetrics = c.metricCodes.filter((mc) => existingMetricCodes.has(mc));
      const newInContainer = c.metricCodes
        .filter((mc) => !existingMetricCodes.has(mc))
        .map((mc) => recNodeByCode.get(mc))
        .filter((n): n is MetricNodeDto => Boolean(n));
      for (const n of newInContainer) newMetricCodes.add(n.code);

      let mappedCode = c.code.replace(/^REC-/, '');
      try {
        const created = await createMetricContainer({
          code: mappedCode,
          name: c.name,
          description: `由智能推荐采纳${rec.goal ? `（${rec.goal}）` : ''}`,
          boundObjectTypes: c.boundObjectTypes ?? [],
          headlineMetricCodes: realMetrics.slice(0, 3),
          metricCodes: realMetrics,
          defaultLayout: 'tree',
        });
        mappedCode = created.code;
        codeRemap.set(c.code, created.code);
        createdContainers += 1;
      } catch (err) {
        if (isApiError(err) && err.status === 409) {
          codeRemap.set(c.code, mappedCode);
        } else {
          containerErrors.push(`${c.name}：${isApiError(err) ? err.message : err instanceof Error ? err.message : '创建失败'}`);
        }
      }
      if (newInContainer.length) {
        containerNewMetrics.push({ containerName: c.name, containerCode: mappedCode, metrics: newInContainer });
      }
    }

    const deferredEdges: MetricRelationDto[] = [];
    for (const e of chosenEdges) {
      if (!existingMetricCodes.has(e.from) || !existingMetricCodes.has(e.to)) {
        const fromNode = recNodeByCode.get(e.from);
        const toNode = recNodeByCode.get(e.to);
        if (fromNode && !existingMetricCodes.has(e.from)) newMetricCodes.add(e.from);
        if (toNode && !existingMetricCodes.has(e.to)) newMetricCodes.add(e.to);
        deferredEdges.push(e);
        continue;
      }
      const validKind = (['decomposes_into', 'drives', 'constrains', 'derived_from'] as const).includes(
        e.relationKind as 'decomposes_into',
      )
        ? (e.relationKind as 'decomposes_into' | 'drives' | 'constrains' | 'derived_from')
        : 'decomposes_into';
      try {
        await createMetricRelation({
          fromMetricCode: e.from,
          toMetricCode: e.to,
          relationKind: validKind,
          operator: e.operator || '组成',
          polarity: e.polarity || 'positive',
        });
        createdRelations += 1;
      } catch {
        // 忽略已存在的关系
      }
    }

    for (const lk of rec.containerLinks) {
      const fromCode = codeRemap.get(lk.fromContainer);
      const toCode = codeRemap.get(lk.toContainer);
      if (!fromCode || !toCode || fromCode === toCode) continue;
      const validLinkKind = (['upstream_supply', 'risk_propagation', 'cost_allocation', 'goal_alignment', 'custom'] as const).includes(
        lk.linkKind as 'upstream_supply',
      )
        ? (lk.linkKind as 'upstream_supply' | 'risk_propagation' | 'cost_allocation' | 'goal_alignment' | 'custom')
        : 'upstream_supply';
      try {
        await createContainerLink({
          fromContainerCode: fromCode,
          toContainerCode: toCode,
          linkKind: validLinkKind,
          label: lk.label || '',
          polarity: lk.polarity || 'positive',
        });
        createdLinks += 1;
      } catch {
        // 忽略已存在的容器关联
      }
    }

    const newMetricsList = [...newMetricCodes]
      .map((code) => recNodeByCode.get(code))
      .filter((n): n is MetricNodeDto => Boolean(n));

    recommendModalOpen.value = false;
    await loadSystem();

    if (containerErrors.length > 0) {
      message.warning(`部分指标容器创建失败（${containerErrors.length} 项）：${containerErrors.slice(0, 2).join('；')}`);
    }

    if (newMetricsList.length > 0) {
      const lines: string[] = [
        `请基于以下指标体系推荐，补齐尚未建模的 ${newMetricsList.length} 项新指标定义，并在发布后挂载到对应指标容器与指标关系中：`,
      ];
      if (rec.goal) lines.push(`业务目标：${rec.goal}`);
      lines.push('', '待新建指标清单：');
      for (const m of newMetricsList) {
        const parts = [
          `- 指标名称：${m.name}`,
          m.group ? `分组：${m.group}` : '',
          m.unit ? `单位：${m.unit}` : '',
          m.objectType ? `关联对象：${m.objectType}` : '',
          m.suggestedFormula ? `建议口径/公式：${m.suggestedFormula}` : '',
        ].filter(Boolean);
        lines.push(parts.join('；'));
      }
      if (containerNewMetrics.length) {
        lines.push('', '归属指标容器：');
        for (const item of containerNewMetrics) {
          lines.push(`- 容器「${item.containerName}」（${item.containerCode}）：纳入 ${item.metrics.map((m) => m.name).join('、')}`);
        }
      }
      if (deferredEdges.length) {
        lines.push('', '待补建指标关系：');
        for (const e of deferredEdges) {
          const fromName = recNodeByCode.get(e.from)?.name ?? metricNameByCode.value.get(e.from) ?? e.from;
          const toName = recNodeByCode.get(e.to)?.name ?? metricNameByCode.value.get(e.to) ?? e.to;
          lines.push(`- ${fromName} → ${toName}（${RELATION_KIND_LABEL[e.relationKind] || e.relationKind}${e.operator ? ` · ${e.operator}` : ''}）`);
        }
      }
      const handoffPrompt = lines.join('\n');
      app.setAssistantOpen(true);
      await nextTick();
      window.dispatchEvent(
        new CustomEvent('build-assistant:prefill', {
          detail: { prompt: handoffPrompt, source: 'metric-recommend' },
        }),
      );
      message.success(
        `已采纳 ${createdContainers} 个容器、${createdRelations} 条关系、${createdLinks} 条关联；${newMetricsList.length} 个新推荐指标已预填至构建助手`,
      );
    } else {
      message.success(
        `已采纳：创建 ${createdContainers} 个容器、${createdRelations} 条指标关系、${createdLinks} 条容器关联`,
      );
    }
  } finally {
    recommendAdopting.value = false;
  }
}

// ---- 节点点击与下钻 ----
function onCanvasNodeClick(node: MetricNodeDto) {
  activeNode.value = node;
}

function jumpToMetricDefinition(node: MetricNodeDto) {
  activeNode.value = null;
  void router.push({
    query: { ...route.query, view: undefined, mode: undefined, metric: node.code },
  });
}

function openNodeDrill(node: MetricNodeDto) {
  if (node.denied || !node.drill) return;
  drillTarget.value = { title: `${node.name} · 贡献对象下钻`, target: node.drill };
}
</script>

<template>
  <div class="mp">
    <div class="mp-viewbar">
      <a-segmented
        v-model:value="topView"
        :options="[
          { label: '指标定义', value: 'definitions' },
          { label: '指标体系画布', value: 'system' },
        ]"
      >
        <template #label="{ value, label }">
          <span class="mp-tab-item">
            <UnorderedListOutlined v-if="value === 'definitions'" />
            <ApartmentOutlined v-else />
            <span>{{ label }}</span>
          </span>
        </template>
      </a-segmented>

      <div v-if="topView === 'system'" class="mp-actions">
        <a-button size="small" :disabled="readonly" @click="openContainerModal()">
          <FolderAddOutlined />新建容器
        </a-button>
        <a-button size="small" :disabled="readonly" @click="openRelationModal()">
          <NodeIndexOutlined />新建指标关系
        </a-button>
        <a-button size="small" :loading="extracting" :disabled="readonly" @click="handleExtractFormula">
          <FunctionOutlined />公式提取关系
        </a-button>
        <a-button size="small" :disabled="readonly" @click="openLinkModal()">
          <LinkOutlined />建立容器关联
        </a-button>
        <a-popover v-if="managedContainers.length && !readonly" trigger="click" placement="bottomRight">
          <template #content>
            <div class="mp-container-mgr">
              <div v-for="c in managedContainers" :key="c.code" class="mp-container-row">
                <span class="mp-ell">{{ c.name }} <span class="t-12 c-3">{{ c.code }}</span></span>
                <span class="mp-row-ops">
                  <a-button size="small" type="text" aria-label="编辑容器" @click="openContainerModal(c)"><EditOutlined /></a-button>
                  <a-popconfirm title="确认删除此指标容器？" ok-text="删除" cancel-text="取消" @confirm="removeContainer(c)">
                    <a-button size="small" type="text" danger aria-label="删除容器"><DeleteOutlined /></a-button>
                  </a-popconfirm>
                </span>
              </div>
            </div>
          </template>
          <a-button size="small">管理容器 ({{ managedContainers.length }})</a-button>
        </a-popover>
        <a-button v-if="!readonly" size="small" @click="openRelationsDrawer">
          管理关系 ({{ managedRelations.length }})
        </a-button>
        <a-button v-if="!readonly" size="small" @click="openLinksDrawer">
          管理关联 ({{ managedLinks.length }})
        </a-button>
        <a-button size="small" type="primary" :disabled="readonly" @click="openRecommendModal">
          <BulbOutlined />智能推荐指标体系
        </a-button>
      </div>
    </div>

    <div v-if="topView === 'definitions'" class="mp-body">
      <StaticGate v-slot="{ verKey }" paged :sets="['metrics']"><Body :key="verKey" /></StaticGate>
    </div>

    <div v-else class="mp-system">
      <a-alert v-if="evalError" type="warning" show-icon :message="evalError" class="ui-mb-8">
        <template #action><a-button size="small" @click="loadSystem">重试</a-button></template>
      </a-alert>
      <div class="mp-canvas-wrap">
        <MetricGraphCanvas
          v-model:mode="canvasMode"
          v-model:period="canvasPeriod"
          :data="evalData"
          :loading="evalLoading"
          height="100%"
          @refresh="loadSystem"
          @node-click="onCanvasNodeClick"
        />
      </div>
    </div>

    <!-- 节点点击速览抽屉（支持跳转定义 & 下钻贡献对象） -->
    <a-drawer
      :open="!!activeNode"
      :title="activeNode?.name || '指标详情'"
      :width="'min(420px, 92vw)'"
      @close="activeNode = null"
    >
      <template v-if="activeNode">
        <a-descriptions :column="1" size="small" bordered>
          <a-descriptions-item label="指标编码"><span class="num">{{ activeNode.code }}</span></a-descriptions-item>
          <a-descriptions-item label="业务分组">{{ activeNode.group || '—' }}</a-descriptions-item>
          <a-descriptions-item label="实时取值">
            <span v-if="activeNode.denied || activeNode.access === 'denied'" class="c-3">无权查看</span>
            <span v-else class="t-16 fw-600 num">
              {{ activeNode.value != null ? activeNode.value : '—' }} {{ activeNode.unit || '' }}
            </span>
          </a-descriptions-item>
          <a-descriptions-item v-if="activeNode.momPct != null && !activeNode.denied" label="环比">
            <span :class="activeNode.momPct < 0 ? 'c-error' : 'c-success'" class="num fw-600">
              {{ activeNode.momPct > 0 ? '+' : '' }}{{ activeNode.momPct }}%
            </span>
          </a-descriptions-item>
          <a-descriptions-item v-if="activeNode.formula" label="计算公式">
            <code class="t-12">{{ activeNode.formula }}</code>
          </a-descriptions-item>
        </a-descriptions>
        <div class="mp-node-actions">
          <a-button type="primary" :disabled="activeNode.denied || !activeNode.drill" @click="openNodeDrill(activeNode)">
            下钻贡献对象
          </a-button>
          <a-button v-if="!activeNode.recommended" @click="jumpToMetricDefinition(activeNode)">查看口径定义</a-button>
        </div>
      </template>
    </a-drawer>

    <MetricDrillDrawer
      v-if="drillTarget"
      :target="drillTarget.target"
      :title="drillTarget.title"
      :readonly="readonly"
      @close="drillTarget = null"
      @refresh="loadSystem"
    />

    <!-- 新建 / 编辑指标容器 -->
    <a-modal
      v-model:open="containerModalOpen"
      :title="editingContainerCode ? `编辑指标容器 · ${editingContainerCode}` : '新建指标容器'"
      :width="'min(560px, 94vw)'"
      :confirm-loading="containerSaving"
      :ok-text="editingContainerCode ? '保存' : '创建'"
      cancel-text="取消"
      @ok="submitContainer"
    >
      <a-form layout="vertical">
        <a-form-item label="容器名称" required>
          <a-input v-model:value="containerForm.name" placeholder="如：门店履约容器、财务毛利容器" :maxlength="128" />
        </a-form-item>
        <div class="mp-form-row">
          <a-form-item label="容器编码（可选）" class="mp-form-col">
            <a-input v-model:value="containerForm.code" :disabled="!!editingContainerCode" placeholder="留空自动生成如 MC-001" :maxlength="64" />
          </a-form-item>
          <a-form-item label="默认布局" class="mp-form-col">
            <a-radio-group v-model:value="containerForm.defaultLayout" button-style="solid">
              <a-radio-button value="tree">指标树</a-radio-button>
              <a-radio-button value="network">指标网络</a-radio-button>
            </a-radio-group>
          </a-form-item>
        </div>
        <a-form-item label="包含指标">
          <a-select
            v-model:value="containerForm.metricCodes"
            mode="multiple"
            show-search
            option-filter-prop="label"
            placeholder="选择归属此容器的指标"
            :options="metricOptions"
          />
        </a-form-item>
        <a-form-item label="核心摘要指标（折叠卡片展示，最多 4 项）">
          <a-select
            v-model:value="containerForm.headlineMetricCodes"
            mode="multiple"
            show-search
            option-filter-prop="label"
            placeholder="选择卡片顶部突出展示的核心指标"
            :options="metricOptions"
            :max-tag-count="4"
          />
        </a-form-item>
        <a-form-item label="关联对象类型">
          <a-select
            v-model:value="containerForm.boundObjectTypes"
            mode="multiple"
            show-search
            option-filter-prop="label"
            placeholder="选择业务域关联的对象类型"
            :options="objectChoices.map((o) => ({ value: o.code, label: `${o.name}（${o.code}）` }))"
          />
        </a-form-item>
        <a-form-item label="说明">
          <a-input v-model:value="containerForm.description" placeholder="可选：指标容器业务职责说明" :maxlength="500" />
        </a-form-item>
        <a-form-item label="责任人">
          <a-input v-model:value="containerForm.owner" placeholder="留空默认当前用户" :maxlength="64" />
        </a-form-item>
      </a-form>
    </a-modal>

    <!-- 管理指标关系抽屉 -->
    <a-drawer
      v-model:open="relationsDrawerOpen"
      title="管理指标关系"
      :width="'min(560px, 94vw)'"
    >
      <template #extra>
        <a-button size="small" type="primary" :disabled="readonly" @click="openRelationModal()">新建关系</a-button>
      </template>
      <div class="mp-drawer-body">
        <a-input-search v-model:value="relationKw" placeholder="搜索指标编码、名称或说明" allow-clear />
        <div v-if="filteredManagedRelations.length" class="mp-mgr-list">
          <div v-for="r in filteredManagedRelations" :key="r.code" class="mp-mgr-card">
            <div class="mp-mgr-main">
              <div class="mp-mgr-title">
                <span class="fw-600">{{ metricNameByCode.get(r.from) || r.from }}</span>
                <span class="c-3">→</span>
                <span class="fw-600">{{ metricNameByCode.get(r.to) || r.to }}</span>
              </div>
              <div class="mp-mgr-meta t-12 c-2">
                <a-tag color="blue">{{ RELATION_KIND_LABEL[r.relationKind] || r.relationKind }}</a-tag>
                <a-tag v-if="r.operator">{{ r.operator }}</a-tag>
                <a-tag v-if="r.polarity === 'negative'" color="orange">负向</a-tag>
                <a-tag v-if="r.autoDerived">公式提取</a-tag>
                <span v-if="r.weight != null" class="num c-3">权重 {{ r.weight }}</span>
                <span class="num c-3">{{ r.code }}</span>
              </div>
              <p v-if="r.expressionNote" class="mp-mgr-note t-12 c-3">{{ r.expressionNote }}</p>
            </div>
            <div class="mp-row-ops">
              <a-button size="small" type="text" aria-label="编辑指标关系" @click="openRelationModal(r)"><EditOutlined /></a-button>
              <a-popconfirm title="确认删除此指标关系？" ok-text="删除" cancel-text="取消" @confirm="removeRelation(r)">
                <a-button size="small" type="text" danger aria-label="删除指标关系"><DeleteOutlined /></a-button>
              </a-popconfirm>
            </div>
          </div>
        </div>
        <a-empty v-else description="暂无指标关系" />
      </div>
    </a-drawer>

    <!-- 管理容器关联抽屉 -->
    <a-drawer
      v-model:open="linksDrawerOpen"
      title="管理跨容器关联"
      :width="'min(560px, 94vw)'"
    >
      <template #extra>
        <a-button size="small" type="primary" :disabled="readonly" @click="openLinkModal()">建立关联</a-button>
      </template>
      <div class="mp-drawer-body">
        <a-input-search v-model:value="linkKw" placeholder="搜索容器名、标签或说明" allow-clear />
        <div v-if="filteredManagedLinks.length" class="mp-mgr-list">
          <div v-for="lk in filteredManagedLinks" :key="lk.code" class="mp-mgr-card">
            <div class="mp-mgr-main">
              <div class="mp-mgr-title">
                <span class="fw-600">{{ containerNameByCode.get(lk.fromContainer) || lk.fromContainer }}</span>
                <span class="c-3">→</span>
                <span class="fw-600">{{ containerNameByCode.get(lk.toContainer) || lk.toContainer }}</span>
              </div>
              <div class="mp-mgr-meta t-12 c-2">
                <a-tag color="blue">{{ CONTAINER_LINK_LABEL[lk.linkKind] || lk.linkKind }}</a-tag>
                <a-tag v-if="lk.polarity === 'negative'" color="orange">负向</a-tag>
                <span v-if="lk.label">{{ lk.label }}</span>
                <span class="num c-3">{{ lk.code }}</span>
              </div>
              <p v-if="lk.description" class="mp-mgr-note t-12 c-3">{{ lk.description }}</p>
            </div>
            <div class="mp-row-ops">
              <a-button size="small" type="text" aria-label="编辑容器关联" @click="openLinkModal(lk)"><EditOutlined /></a-button>
              <a-popconfirm title="确认删除此容器关联？" ok-text="删除" cancel-text="取消" @confirm="removeContainerLink(lk)">
                <a-button size="small" type="text" danger aria-label="删除容器关联"><DeleteOutlined /></a-button>
              </a-popconfirm>
            </div>
          </div>
        </div>
        <a-empty v-else description="暂无跨容器关联" />
      </div>
    </a-drawer>

    <!-- 新建 / 编辑指标关系 -->
    <a-modal
      v-model:open="relationModalOpen"
      :title="editingRelationCode ? `编辑指标关系 · ${editingRelationCode}` : '新建指标关系'"
      :width="'min(540px, 94vw)'"
      :confirm-loading="relationSaving"
      :ok-text="editingRelationCode ? '保存' : '创建'"
      cancel-text="取消"
      @ok="submitRelation"
    >
      <a-form layout="vertical">
        <a-form-item label="源指标（父 / 驱动方）" required>
          <a-select v-model:value="relationForm.fromMetricCode" show-search option-filter-prop="label" placeholder="选择源指标" :options="metricOptions" />
        </a-form-item>
        <a-form-item label="目标指标（子 / 受影响方）" required>
          <a-select v-model:value="relationForm.toMetricCode" show-search option-filter-prop="label" placeholder="选择目标指标" :options="metricOptions" />
        </a-form-item>
        <div class="mp-form-row">
          <a-form-item label="关系类型" class="mp-form-col">
            <a-select v-model:value="relationForm.relationKind" :options="relationKindOptions" />
          </a-form-item>
          <a-form-item label="影响极性" class="mp-form-col">
            <a-select v-model:value="relationForm.polarity" :options="polarityOptions" />
          </a-form-item>
        </div>
        <div class="mp-form-row">
          <a-form-item label="拆解算符" class="mp-form-col">
            <a-select v-model:value="relationForm.operator" allow-clear placeholder="如 × / + / 组成" :options="operatorOptions" />
          </a-form-item>
          <a-form-item label="权重（可选）" class="mp-form-col">
            <a-input-number v-model:value="relationForm.weight" :step="0.1" class="ui-full" placeholder="如 0.5" />
          </a-form-item>
        </div>
        <a-form-item label="说明">
          <a-input v-model:value="relationForm.expressionNote" placeholder="可选：拆解或驱动说明" :maxlength="300" />
        </a-form-item>
      </a-form>
    </a-modal>

    <!-- 建立 / 编辑容器关联 -->
    <a-modal
      v-model:open="linkModalOpen"
      :title="editingLinkCode ? `编辑指标容器关联 · ${editingLinkCode}` : '建立指标容器关联'"
      :width="'min(520px, 94vw)'"
      :confirm-loading="linkSaving"
      :ok-text="editingLinkCode ? '保存' : '建立关联'"
      cancel-text="取消"
      @ok="submitContainerLink"
    >
      <a-form layout="vertical">
        <a-form-item label="上游容器" required>
          <a-select v-model:value="linkForm.fromContainerCode" show-search option-filter-prop="label" :options="containerOptions" />
        </a-form-item>
        <a-form-item label="下游容器" required>
          <a-select v-model:value="linkForm.toContainerCode" show-search option-filter-prop="label" :options="containerOptions" />
        </a-form-item>
        <div class="mp-form-row">
          <a-form-item label="传导类型" class="mp-form-col">
            <a-select v-model:value="linkForm.linkKind" :options="containerLinkOptions" />
          </a-form-item>
          <a-form-item label="影响极性" class="mp-form-col">
            <a-select v-model:value="linkForm.polarity" :options="polarityOptions" />
          </a-form-item>
        </div>
        <a-form-item label="连线标签">
          <a-input v-model:value="linkForm.label" placeholder="留空默认「上游 → 下游」" :maxlength="128" />
        </a-form-item>
        <a-form-item label="说明">
          <a-input v-model:value="linkForm.description" placeholder="可选：传导逻辑说明" :maxlength="500" />
        </a-form-item>
      </a-form>
    </a-modal>

    <!-- AI 智能推荐指标体系 -->
    <a-modal
      v-model:open="recommendModalOpen"
      title="智能推荐指标体系"
      :width="'min(920px, 95vw)'"
      :confirm-loading="recommendAdopting"
      ok-text="一键采纳"
      cancel-text="关闭"
      :ok-button-props="{ disabled: !recommendResult || (!selectedRecContainers.length && !selectedRecEdges.length) }"
      @ok="adoptRecommendation"
    >
      <div class="mp-rec-head">
        <a-input-search
          v-model:value="recommendGoal"
          placeholder="可选：输入业务目标（如：提升履约及时率、降低库存周转天数）"
          enter-button="重新推荐"
          :loading="recommendLoading"
          @search="runRecommend"
        />
      </div>

      <a-spin :spinning="recommendLoading">
        <template v-if="recommendEvalData">
          <div class="mp-rec-canvas">
            <MetricGraphCanvas
              v-model:mode="recommendPreviewMode"
              :data="recommendEvalData"
              :show-period-filter="false"
              compact
              height="340px"
              @refresh="runRecommend"
            />
          </div>

          <div class="mp-rec-lists">
            <div class="mp-rec-col">
              <div class="t-12 fw-600 c-2 ui-mb-8">推荐容器（{{ selectedRecContainers.length }}/{{ recommendResult?.containers.length ?? 0 }}）</div>
              <a-checkbox-group v-model:value="selectedRecContainers" class="mp-rec-checks">
                <a-checkbox v-for="c in recommendResult?.containers" :key="c.code" :value="c.code">
                  {{ c.name }} <span class="t-12 c-3">({{ c.metricCodes.length }} 项指标)</span>
                </a-checkbox>
              </a-checkbox-group>
            </div>
            <div class="mp-rec-col">
              <div class="t-12 fw-600 c-2 ui-mb-8">推荐指标关系（{{ selectedRecEdges.length }}/{{ recommendResult?.edges.length ?? 0 }}）</div>
              <a-checkbox-group v-model:value="selectedRecEdges" class="mp-rec-checks">
                <a-checkbox v-for="e in recommendResult?.edges" :key="e.code" :value="e.code">
                  <span class="t-12">{{ e.from }} → {{ e.to }}</span>
                  <a-tag class="mp-rec-tag">{{ RELATION_KIND_LABEL[e.relationKind] || e.relationKind }}</a-tag>
                </a-checkbox>
              </a-checkbox-group>
            </div>
            <div v-if="recommendResult?.containerLinks.length" class="mp-rec-col">
              <div class="t-12 fw-600 c-2 ui-mb-8">推荐跨容器关联（{{ recommendResult.containerLinks.length }}）</div>
              <div v-for="lk in recommendResult.containerLinks" :key="lk.code" class="t-12 c-2 mp-rec-link">
                {{ lk.label || `${lk.fromContainer} → ${lk.toContainer}` }}
                <a-tag class="mp-rec-tag">{{ CONTAINER_LINK_LABEL[lk.linkKind] || lk.linkKind }}</a-tag>
              </div>
            </div>
          </div>
        </template>
      </a-spin>
    </a-modal>
  </div>
</template>

<style scoped>
.mp {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mp-viewbar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.mp-tab-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.mp-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.mp-body {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.mp-system {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.mp-canvas-wrap {
  flex: 1;
  min-height: 440px;
  display: flex;
}
.mp-form-row {
  display: flex;
  gap: 12px;
}
.mp-form-col {
  flex: 1;
  min-width: 0;
}
.mp-container-mgr {
  width: 268px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.mp-container-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.mp-row-ops {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: none;
}
.mp-drawer-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.mp-mgr-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.mp-mgr-card {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
}
.mp-mgr-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.mp-mgr-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--text-1);
}
.mp-mgr-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.mp-mgr-meta :deep(.ant-tag) {
  margin-inline-end: 0;
}
.mp-mgr-note {
  margin: 0;
}
.mp-ell {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.mp-node-actions {
  display: flex;
  gap: 8px;
  margin-top: 16px;
}
.mp-rec-head {
  margin-bottom: 12px;
}
.mp-rec-canvas {
  margin-bottom: 14px;
}
.mp-rec-lists {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
  max-height: 220px;
  overflow-y: auto;
  padding: 10px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
}
.mp-rec-checks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.mp-rec-tag {
  margin-inline: 6px 0;
}
.mp-rec-link {
  margin-bottom: 6px;
}
</style>
