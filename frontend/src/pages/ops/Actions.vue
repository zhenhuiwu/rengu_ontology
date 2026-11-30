<script setup lang="ts">
import ActionReviewPanel from './ActionReview.vue';
import ActionEffects from '@/components/ActionEffects.vue';
import { reviewFields, type ActionReview } from './actionReview';
import { localEffectsPending, localEffectsText } from './localEffects';
/**
 * 动作中心（动态本体）：左侧动作列表（full 分页），右侧 480px 当前动作详情：参数、来源、幂等键、外部单号、执行记录。
 * 页签写进 ?tab=（pending 待确认 / records 执行记录 / unknown 结果未知与对账），当前选中写进 ?act=，页码 ?page=&size=。
 * 写外部系统的动作（确认提交、重新提交）一律走公共确认卡。结果未知：系统每 15 分钟按幂等键自动查询外部结果，
 * 仍无法确认时人工发起对账；任何情况下都不自动重试写入。
 * 开关 dynamic 走真接口时（src/api/dynamic.ts）：列表 / 页签计数 / 详情（执行记录）/ 动作与外部系统下拉都取后台，
 * 确认提交、撤回、重新提交、对账一一调用对应接口，成功后用返回的详情刷新；否则保持原 mock 逻辑。
 */
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { fitColumns } from '@/tableColumns';
import { QuestionCircleOutlined, ReloadOutlined, CloudDownloadOutlined, EyeOutlined } from '@ant-design/icons-vue';
import ObjRef from '@/components/ObjRef.vue';
import StatusTimeline from '@/components/StatusTimeline.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import AppPagination from '@/components/AppPagination.vue';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';
import { isWorkshopReference, workshopReferenceTarget } from '@/pages/qa/pages/workshopReference';
import { useConfirmStore } from '@/stores/confirm';
import { useReadonly } from '@/composables/useReadonly';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useDebouncedRef } from '@/composables/useDebouncedRef';
import { usePolling } from '@/composables/usePolling';
import { paginate } from '@/mock/paginate';
import {
  ACTIONS, ACTION_META, ACTION_NAMES, ACTION_SYSTEMS, OBJ_KIND_LABEL, hasObjRef, waitingText,
  type ActionRecord as MockActionRecord, type ActionStatus, type ActionLog,
} from '@/mock/actions';
import { useAppStore } from '@/stores/app';
import { apiClient, isApiError } from '@/api/http';
import {
  assignActionReconciliation, type ReconciliationAssignment, dynamicApi, dynamicContextKey, listActionRuns, getActionRun, getActionMeta, confirmActionRun, approveActionRun, withdrawActionRun, resubmitActionRun, reconcileActionRun, queryActionRunResult, restoreActionLocalEffects, deleteActionRun,
  listLaunchActions, listActionTargets, stageActionRun, validateActionLaunch, type LaunchAction, type LaunchParam,
  type ActionMetaDto, type ActionRunDetailDto, type ActionRunDto, type ActionTab, type ActionCan,
} from '@/api/dynamic';
import ReconciliationOwnerSelect from '@/components/ReconciliationOwnerSelect.vue';
import { dryRunFunctionEdits, type DryRunEditDiffItem, type DryRunEditsResult } from '@/api/modelsHub';

interface EnrichedLaunchParam extends LaunchParam {
  enum?: (string | number)[];
  options?: { label: string; value: string | number }[];
  objectType?: string;
}

interface ActionPrefetchSpec {
  alias: string;
  connectorOp: string;
  uiCard?: { title?: string };
}

interface EnrichedLaunchAction extends Omit<LaunchAction, 'params'> {
  params: EnrichedLaunchParam[];
  prefetchEnrichments?: ActionPrefetchSpec[];
  functionCode?: string;
}

interface PrefetchCardDto {
  alias: string;
  title: string;
  ok: boolean;
  degraded?: boolean;
  protocol?: string;
  fetchedAt?: string;
  errorMessage?: string;
  fields?: { label: string; value: unknown; unit?: string }[];
  raw?: unknown;
}

interface ActionPrefetchResult {
  cards: PrefetchCardDto[];
  paramDefaults?: Record<string, unknown>;
  paramOptions?: Record<string, (string | number | { label: string; value: string | number })[]>;
  preFetch?: Record<string, unknown>;
}

const actionTypeApi = apiClient('action');

type ActionRecord = MockActionRecord & ActionReview & ReconciliationAssignment & { lockVersion?: number; typeId?: string; confirmer?: string | null; can?: ActionCan; dispatchPhase?: 'queued' | 'claimed' | null; paramsUnavailable?: string | null; localEffectsState?: 'pending' | 'failed' | 'applied' | null; localEffectsError?: string | null; unknownEventState?: 'pending' | 'failed' | 'applied' | null; unknownEventError?: string | null };

/** 页面内的动作状态（模拟后台：确认、撤回、重新提交、对账都会改它并写执行记录） */
const LIST = ACTIONS;
/** 是否走真接口（开关 dynamic）；构建时确定 */
const REAL_API = dynamicApi.isReal();
const live = computed(() => REAL_API);
const readFail = (e: unknown) => fail(e);
const queryingReceipt = ref(false);
const restoringLocal = ref(false);
async function restoreLocal() {
  const run = current.value, ctx = dynamicContextKey();
  if (!live.value || !run?.can?.restoreLocalEffects || readonly.value || restoringLocal.value) return;
  restoringLocal.value = true;
  try {
    const updated = await restoreActionLocalEffects(run.id);
    if (ctx === dynamicContextKey()) await afterWrite(updated);
  } catch (e) { if (ctx === dynamicContextKey()) fail(e); }
  finally { restoringLocal.value = false; }
}
async function queryReceipt() {
  const run = current.value, ctx = dynamicContextKey();
  if (!live.value || !run || !(run.can?.queryReconciliation ?? run.can?.reconcile) || readonly.value || queryingReceipt.value) return;
  queryingReceipt.value = true;
  try { const result = await queryActionRunResult(run.id); if (ctx === dynamicContextKey()) await afterWrite(result); }
  catch (e) { if (ctx === dynamicContextKey()) fail(e); }
  finally { queryingReceipt.value = false; }
}
const app = useAppStore();
/** 当前用户：mock 固定王敏；真实接口由会话 Cookie 鉴权；前端仅显示当前登录用户，操作权限以服务端结果为准 */
const ME = computed(() => REAL_API ? app.user.name : '王敏');
let tick = 0;
const now = () => { tick += 1; return `2026-10-25 16:${String(40 + tick).padStart(2, '0')}:00`; };
const TERMINAL: ActionStatus[] = ['成功', '已撤回', '已对账'];

const route = useRoute();
const router = useRouter();
const confirm = useConfirmStore();
const { readonly, reason: roReason } = useReadonly();

const TABS: { key: string; title: string; statuses: ActionStatus[] }[] = [
  { key: 'pending', title: '待确认', statuses: ['待确认'] },
  { key: 'records', title: '执行记录', statuses: ['审批中', '执行中', '成功', '失败', '结果未知', '已撤回', '已对账'] },
  { key: 'unknown', title: '结果未知与对账', statuses: ['结果未知', '已对账'] },
];
const tab = computed({
  get: () => (TABS.some((t) => t.key === route.query.tab) ? (route.query.tab as string) : 'pending'),
  set: (v) => router.replace({ query: { ...route.query, tab: v === 'pending' ? undefined : v, act: undefined, page: undefined } }),
});
const curTab = computed(() => TABS.find((t) => t.key === tab.value)!);
const actionName = ref('全部');
const system = ref('全部');
const status = ref('全部');
const kw = ref('');
const searchKw = useDebouncedRef(kw);
watch(tab, () => { status.value = '全部'; pinned.value = undefined; });
const pq = usePagedQuery({ defaultSize: 10, filters: [actionName, system, status, searchKw] });
const listLoading = ref(false);

/** 真接口状态：当前页、总数、页签计数、当前详情、动作元数据（动作 / 外部系统下拉、调用接口名） */
const remote = reactive({
  items: [] as ActionRecord[], total: 0, counts: { pending: 0, records: 0, unknown: 0 } as Record<string, number>,
  detail: null as ActionRecord | null, meta: null as ActionMetaDto | null,
});
const actionCatalog = ref<EnrichedLaunchAction[]>([]);
const hasActiveFilters = computed(
  () => actionName.value !== '全部' || system.value !== '全部' || status.value !== '全部' || kw.value.trim() !== '',
);
function clearFilters() {
  actionName.value = '全部';
  system.value = '全部';
  status.value = '全部';
  kw.value = '';
}
function formatActionParams(a: ActionRecord): string {
  if (a.paramsUnavailable) return a.paramsUnavailable;
  const raw = (a.params ?? '').trim();
  if (!raw || raw === '{}') return '无参数';
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return raw;
    const entries = Object.entries(parsed as Record<string, unknown>);
    if (!entries.length) return '无参数';
    const def = actionCatalog.value.find((item) => (a.typeId && item.id === a.typeId) || item.name === a.action);
    const labelMap = new Map((def?.params ?? []).map((p) => [p.api, p.name]));
    return entries
      .map(([k, v]) => `${labelMap.get(k) || k}：${v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
      .join(' · ');
  } catch {
    return raw;
  }
}
const toRec = (a: ActionRunDto | ActionRunDetailDto): ActionRecord => ({ ...a, log: 'log' in a ? a.log : [] } as ActionRecord);
const fail = (e: unknown) => { if ((e as Error)?.name !== 'DynamicContextChanged') message.error(isApiError(e) ? e.message || e.code : String(e)); };
const actionNames = computed<string[]>(() => (live.value ? remote.meta?.actionNames ?? [] : ACTION_NAMES));
const actionSystems = computed<{ id: string; name: string }[]>(() => (live.value ? remote.meta?.actionSystems ?? [] : ACTION_SYSTEMS));
const callOf = (name: string, typeId?: string) => (live.value ? remote.meta?.actionMeta[typeId || name]?.call ?? '--' : ACTION_META[name as keyof typeof ACTION_META]?.call ?? '--');
const systemText = (a: ActionRecord) => a.system || a.sysId || '—';
const executionImpact = (a: ActionRecord) => {
  return `执行前会重新校验权限、参数和动作定义，结果以动作记录为准。${a.sysId ? '涉及外部系统的写入需等待执行结果，结果未知时按幂等键对账，不自动重发写入。' : ''}`;
};

const rows = computed(() => {
  if (live.value) return remote.items;
  const t = curTab.value;
  const k = searchKw.value.trim();
  const list = LIST.filter((a) =>
    t.statuses.includes(a.status) &&
    (status.value === '全部' || a.status === status.value) &&
    (actionName.value === '全部' || a.action === actionName.value) &&
    (system.value === '全部' || a.sysId === system.value) &&
    (!k || a.id.includes(k) || a.objLabel.includes(k) || a.idemKey.includes(k.toLowerCase()) || (a.extRef ?? '').includes(k) || (a.source.alertId ?? '').includes(k) || (a.source.ruleId ?? '') === k || (a.source.session ?? '') === k));
  // 对账页签：待对账的排在前面
  return t.key === 'unknown' ? [...list].sort((a, b) => Number(b.status === '结果未知') - Number(a.status === '结果未知')) : list;
});
const paged = computed(() => (live.value ? { items: remote.items, total: remote.total } : paginate(rows.value, { page: pq.page.value, size: pq.size.value })));

/** 刚处理过的动作即使离开当前页签也继续显示在右侧，避免详情突然换成别的动作 */
const pinned = ref<string>();
const selectedId = computed(() => (route.query.act as string) || pinned.value || paged.value.items[0]?.id);
const current = computed<ActionRecord | undefined>(() => live.value ? (remote.detail && remote.detail.id === selectedId.value ? remote.detail : undefined) : LIST.find((a) => a.id === selectedId.value) ?? paged.value.items[0]);
const transferOwner = ref(''), assignmentBusy = ref(false);
const transfer = ref<{ id: string; owner: string | null }>();
function beginTransfer(run: ActionRecord) {
  transferOwner.value = '';
  transfer.value = {id:run.id, owner:run.reconciliationOwner ?? null};
}
watch([selectedId, dynamicContextKey], () => { transfer.value = undefined; });
async function setReconciliationOwner(to?: string) {
  const run = current.value, ctx = dynamicContextKey();
  if (!live.value || !run || readonly.value || assignmentBusy.value) return;
  if (to ? !run.can?.transferReconciliation || transfer.value?.id !== run.id : !run.can?.claimReconciliation) return;
  assignmentBusy.value = true;
  try {
    const updated = await assignActionReconciliation(run.id, to ? transfer.value!.owner : null, to);
    if (dynamicContextKey() === ctx && selectedId.value === run.id) {
      transfer.value = undefined;
      await afterWrite(updated);
    }
  } catch (e) {
    if (dynamicContextKey() === ctx && selectedId.value === run.id) {
      fail(e);
      transfer.value = undefined;
      await loadDetail(run.id);
    }
  } finally { assignmentBusy.value = false; }
}

const inList = computed(() => !!current.value && rows.value.some((a) => a.id === current.value!.id));
const pick = (a: Pick<ActionRecord, 'id'>) => { pinned.value = a.id; router.replace({ query: { ...route.query, act: a.id } }); };
const actionRowClass = (r: ActionRecord) => (r.id === current.value?.id ? 'ac-row-active' : '');
const actionCustomRow = (r: ActionRecord) => ({ onClick: () => pick(r) });
function setWithdrawOpen(v: boolean) { if (!withdrawing.value) withdrawOpen.value = v; }
function pickRetried() { if (current.value?.retriedAs) pick({ id: current.value.retriedAs }); }
const deleting = ref('');
const deleteReason = computed(() => readonly.value ? roReason.value || '当前为只读，不能删除'
  : !current.value?.can?.delete ? current.value?.can?.reasons.delete || '当前动作记录不能删除'
  : !Number.isSafeInteger(current.value.lockVersion) ? '请重新加载当前记录后删除' : '');
async function removeCurrent() {
  const record = current.value, ctx = dynamicContextKey();
  if (!live.value || !record || deleting.value || deleteReason.value || record.lockVersion == null) return;
  const id = record.id, version = record.lockVersion;
  const accepted = await confirm.ask({ title: '删除动作记录', target: `${id} · ${record.action}`, okText: '删除', danger: true, irreversible: true,
    dangerLabel: '我确认删除此记录，已产生的业务结果不会撤销',
    fields: [{ label: '状态', value: record.status }, { label: '幂等键', value: record.idemKey }],
    impact: '删除后记录不再显示在动作列表中。已产生的业务结果不会撤销，关联对象和独立审计留痕保留。' });
  if (!accepted || ctx !== dynamicContextKey() || current.value !== record || record.lockVersion !== version || deleteReason.value || deleting.value) return;
  deleting.value = id;
  try {
    await deleteActionRun(id, version);
    if (ctx !== dynamicContextKey()) return;
    ++detailSeq;
    if (remote.detail?.id === id) remote.detail = null;
    if (pinned.value === id) pinned.value = undefined;
    remote.items = [];
    if (route.query.act === id) await router.replace({ query: { ...route.query, act: undefined } });
    if (ctx !== dynamicContextKey()) return;
    await loadList();
    if (ctx !== dynamicContextKey()) return;
    const last = Math.max(1, Math.ceil(remote.total / pq.size.value));
    if (pq.page.value > last) pq.page.value = last;
    message.success('动作记录已删除');
  } catch (e) { if (ctx === dynamicContextKey()) fail(e); }
  finally { if (deleting.value === id) deleting.value = ''; }
}

// ---- 真接口：取列表 / 详情 / 元数据 ----
let listSeq = 0; let detailSeq = 0;
let detailInFlightId = '';
let mounted = true;
let listRequest: AbortController | undefined, detailRequest: AbortController | undefined, metaRequest: AbortController | undefined;
onBeforeUnmount(() => { mounted = false; ++listSeq; ++detailSeq; detailInFlightId = ''; listRequest?.abort(); detailRequest?.abort(); metaRequest?.abort(); prefetchController?.abort(); });
async function loadList(forceDetail = false) {
  const seq = ++listSeq, ctx = dynamicContextKey();
  const selected = selectedId.value;
  listRequest?.abort();
  if (!mounted) return;
  listRequest = new AbortController();
  listLoading.value = true;
  try {
    const r = await listActionRuns({ tab: tab.value as ActionTab, status: status.value, action: actionName.value, sysId: system.value, kw: searchKw.value, page: pq.page.value, size: pq.size.value }, listRequest.signal);
    if (!mounted || seq !== listSeq || ctx !== dynamicContextKey()) return;
    remote.items = r.items.map(toRec); remote.total = r.total; remote.counts = r.counts;
    if (r.page !== pq.page.value) pq.page.value = r.page;
    if (selected && selected === selectedId.value && (forceDetail || (remote.detail?.id !== selected && detailInFlightId !== selected))) {
      await loadDetail(selected);
    }
  } catch (e) { if (mounted && seq === listSeq && ctx === dynamicContextKey() && (e as Error)?.name !== 'AbortError') { remote.items = []; remote.total = 0; readFail(e); } }
  finally { if (mounted && seq === listSeq) listLoading.value = false; }
}
async function loadDetail(id = selectedId.value) {
  const seq = ++detailSeq, ctx = dynamicContextKey();
  detailRequest?.abort();
  detailInFlightId = '';
  if (!mounted) return;
  if (!id) { remote.detail = null; return; }
  detailInFlightId = id;
  detailRequest = new AbortController();
  try {
    const d = await getActionRun(id, detailRequest.signal);
    if (mounted && seq === detailSeq && ctx === dynamicContextKey() && id === selectedId.value) remote.detail = toRec(d);
  } catch (e) { if (mounted && seq === detailSeq && ctx === dynamicContextKey() && (e as Error)?.name !== 'AbortError') { remote.detail = null; readFail(e); } }
  finally { if (seq === detailSeq && detailInFlightId === id) detailInFlightId = ''; }
}
const shouldPollDetail = computed(() => {
  const run = current.value;
  return Boolean(
    mounted &&
      live.value &&
      run &&
      (run.status === '执行中' || run.dispatchPhase === 'queued' || run.dispatchPhase === 'claimed'),
  );
});
usePolling(
  async () => {
    if (!listLoading.value) await loadList(true);
  },
  {
    intervalMs: 2500,
    enabled: shouldPollDetail,
    resetKey: () => `${dynamicContextKey()}:${selectedId.value ?? ''}`,
  },
);
/** 写操作成功后：用返回的详情直接刷新右侧，再重拉列表（状态、计数、页签都可能变） */
async function afterWrite(d?: ActionRunDetailDto) {
  const ctx = dynamicContextKey();
  if (d) { ++detailSeq; remote.detail = toRec(d); }
  await loadList();
  if (ctx !== dynamicContextKey()) { const changed = new Error('操作时上下文已切换'); changed.name = 'DynamicContextChanged'; throw changed; }
}
if (live.value) {
  watch(dynamicContextKey, () => { ++listSeq; ++detailSeq; listRequest?.abort(); detailRequest?.abort(); metaRequest?.abort(); remote.items = []; remote.total = 0; remote.detail = null; remote.meta = null; actionCatalog.value = []; pinned.value = undefined; }, { flush: 'sync' });
  watch([dynamicContextKey, () => JSON.stringify([tab.value, actionName.value, system.value, status.value, searchKw.value]), pq.page, pq.size], (next, previous) => {
    if (previous?.length && next[0] === previous[0] && next[1] !== previous[1] && pq.page.value !== 1) { ++listSeq; listRequest?.abort(); return; }
    void loadList();
  }, { immediate: true });
  watch([dynamicContextKey, selectedId], () => { loadDetail(); }, { immediate: true });
  watch(dynamicContextKey, async (ctx) => {
    metaRequest?.abort(); const request = new AbortController(); metaRequest = request;
    try {
      const [m, catalog] = await Promise.all([
        getActionMeta(request.signal),
        listLaunchActions().catch(() => [] as LaunchAction[]),
      ]);
      if (mounted && !request.signal.aborted && ctx === dynamicContextKey()) {
        remote.meta = m;
        actionCatalog.value = catalog;
      }
    }
    catch (e) { if (mounted && !request.signal.aborted && ctx === dynamicContextKey() && (e as Error)?.name !== 'AbortError') readFail(e); }
  }, { immediate: true });
}

/** 状态点：待确认橙（需要关注）、失败红，其余灰；结果未知单独显示橙色问号 + “结果未知 · 待对账” */
const badge = (s: ActionStatus) => (s === '待确认' ? 'warning' : s === '失败' ? 'error' : 'default');
/** 对象类型显示名：真接口取 /actions/meta 的对象类型目录，mock 取 OBJ_KIND_LABEL；未登记的类型显示编号 */
const kindLabel = (k: ActionRecord['objKind']) => (live.value ? remote.meta?.objKindLabel?.[k] : (OBJ_KIND_LABEL as Record<string, string>)[k]) ?? k;
const hasObjectRef = (kind: ActionRecord['objKind']) => live.value ? !!kind : hasObjRef(kind);
const sourceText = (a: ActionRecord) =>
  typeof a.source === 'string' ? a.source
  : a.source.type === '规则' ? `规则 ${a.source.ruleId}${a.source.alertId ? ` · 告警 ${a.source.alertId}` : ''}`
  : a.source.type === '告警' ? `告警 ${a.source.alertId}`
  : a.source.type === '问数' ? `问数 · ${a.source.session} ${a.source.sessionTitle}`
  : a.source.type === '推演' ? `情景推演 · ${a.source.scenarioId} ${a.source.scenarioName}`
  : a.retryOf ? `重新提交 · ${a.retryOf}` : '手动';
/** 规则暂存的动作由规则指定的确认人确认 / 撤回；其他人只能查看 */
const confirmerOf = (a: ActionRecord) => a.confirmer ?? a.source.confirmer ?? a.initiator;
const notMine = (a: ActionRecord) => live.value ? !a.can?.confirm : !!a.source.confirmer && a.source.confirmer !== ME.value;
const notMineText = (a: ActionRecord) => live.value ? a.can?.reasons.confirm || '当前身份不能确认此动作' : `该动作由规则 ${a.source.ruleId} 暂存，指定确认人为 ${a.source.confirmer}，只有确认人可以确认提交或撤回`;
const phaseText = (a: ActionRecord) => localEffectsPending(a) ? '外部成功 · 本体后续处理待核' : a.dispatchPhase === 'queued' ? '待执行' : a.dispatchPhase === 'claimed' ? '调用中' : a.status === '结果未知' ? '结果未知 · 待对账' : a.status === '审批中' ? '历史待处理' : a.status;
const timeline = computed(() => (current.value?.log ?? []).map((l: ActionLog) => ({ time: l.desc ? `${l.time} · ${l.desc}` : l.time, text: l.text, status: l.status })));

const columns = fitColumns([
  { title: '动作', dataIndex: 'action', key: 'action', width: 152, ellipsis: true },
  { title: '对象', key: 'obj', width: 164, ellipsis: true },
  { title: '外部系统', dataIndex: 'system', key: 'system', width: 96, ellipsis: true },
  { title: '状态', key: 'status', width: 120 },
  { title: '发起人', dataIndex: 'initiator', key: 'initiator', width: 92, ellipsis: { showTitle: false } },
  { title: '提交时间', key: 'submittedAt', width: 112 },
]);

function push(a: ActionRecord, l: ActionLog) { a.log.push(l); }

async function approve() {
  const ctx = dynamicContextKey();
  const a = current.value;
  if (!live.value || !a?.can?.approve) return;
  const ok = await confirm.ask({ title: a.action, tag: '历史待处理', okText: '确认并执行',
    target: `${kindLabel(a.objKind)} ${a.objLabel}`, fields: [{ label: '参数', value: formatActionParams(a) },
      { label: '幂等键', value: a.idemKey }, ...reviewFields(a)], impact: '确认后按已发布定义执行；如涉及外部系统，将进入真实执行队列。' });
  if (!ok || ctx !== dynamicContextKey()) return;
  try { await afterWrite(await approveActionRun(a.id)); message.success('已确认，执行结果以动作记录为准'); }
  catch (e) { fail(e); }
}

// 待确认 → 确认提交（写外部系统前的确认卡）
async function submit() {
  const ctx = dynamicContextKey();
  const a = current.value; if (!a || a.status !== '待确认') return;
  const ok = await confirm.ask({
    title: a.action, tag: '待确认', okText: '确认并执行',
    target: `${kindLabel(a.objKind)} ${a.objLabel}`,
    fields: [
      { label: '参数', value: formatActionParams(a) },
      { label: '来源', value: a.source.type === '告警' ? `${a.source.alertId}（${a.source.ruleId}）` : sourceText(a) },
      { label: '确认人', value: confirmerOf(a) },
      { label: '外部系统', value: systemText(a) },
      { label: '幂等键', value: a.idemKey },
      ...reviewFields(a),
    ],
    blocked: notMine(a) ? notMineText(a) : undefined,
    impact: executionImpact(a),
  });
  if (!ok || ctx !== dynamicContextKey()) return;
  pinned.value = a.id;
  if (REAL_API) {
    try { const d = await confirmActionRun(a.id); await afterWrite(d); message.success(`已确认：${d.action}，${phaseText(toRec(d))}`); } catch (e) { fail(e); }
    return;
  }
  a.status = '执行中';
  push(a, { time: now(), text: '确认并执行（演示）', desc: `确认人 ${ME.value}` });
  message.success(`演示动作已确认：${a.action}`);
}

// 待确认 → 撤回（不写外部系统，只需填原因）
const withdrawOpen = ref(false);
const withdrawing = ref(false);
const withdrawReason = ref('');
async function doWithdraw() {
  const ctx = dynamicContextKey();
  const a = current.value; if (withdrawing.value || !a || !withdrawReason.value.trim() || notMine(a)) return;
  withdrawing.value = true;
  try {
  pinned.value = a.id;
  if (REAL_API) {
    try { await afterWrite(await withdrawActionRun(a.id, withdrawReason.value.trim())); withdrawOpen.value = false; withdrawReason.value = ''; message.success(`已撤回 ${a.id}`); } catch (e) { fail(e); }
    return;
  }
  a.status = '已撤回';
  push(a, { time: now(), text: `撤回：${withdrawReason.value.trim()}`, desc: ME.value });
  withdrawOpen.value = false; withdrawReason.value = '';
  message.success(`已撤回 ${a.id}`);
  } finally { withdrawing.value = false; }
}

// 失败 → 重新提交：生成新动作、新幂等键，原记录保留
async function resubmit() {
  const ctx = dynamicContextKey();
  const a = current.value; if (!a || a.status !== '失败' || a.retriedAs) return;
  const n = (a.idemKey.match(/-r(\d+)$/)?.[1] ?? '0');
  const newKey = `${a.idemKey.replace(/-r\d+$/, '')}-r${Number(n) + 1}`;
  // 真接口时新编号由后台生成，确认卡里不预先显示
  const newId = REAL_API ? '' : `ACT-20261025-${String(Math.max(...LIST.map((x) => Number(x.id.slice(-4)))) + 1).padStart(4, '0')}`;
  const ok = await confirm.ask({
    title: `重新提交：${a.action}`, okText: '重新提交', irreversible: true,
    target: `${kindLabel(a.objKind)} ${a.objLabel}`,
    fields: [
      { label: '上次失败', value: a.failReason ?? '--' },
      { label: '参数', value: formatActionParams(a) },
      { label: '外部系统', value: systemText(a) },
      { label: '新幂等键', value: newKey },
    ],
    impact: `生成新动作${newId ? ` ${newId}` : ''}和新幂等键，重新校验执行条件；原动作 ${a.id} 保留为失败，便于追溯。结果以新动作记录为准。`,
  });
  if (!ok || ctx !== dynamicContextKey()) return;
  if (REAL_API) {
    try {
      const r = await resubmitActionRun(a.id);
      await afterWrite(r.action);
      pick({ id: r.id }); // 选中新生成的动作（原动作保留为失败）
      message.success(`已重新提交为 ${r.id}`);
    } catch (e) { fail(e); }
    return;
  }
  const t = now();
  const rec: ActionRecord = reactive({
    ...a, id: newId, idemKey: newKey, status: '执行中', submittedAt: t, extRef: null, failReason: undefined,
    initiator: ME.value, retryOf: a.id, retriedAs: undefined, source: a.source.type === '告警' || a.source.type === '规则' ? { ...a.source, confirmer: undefined } : { type: '手动' },
    log: [
      { time: t, text: `重新提交自 ${a.id}（上次失败：${a.failReason ?? '--'}）`, desc: ME.value },
      { time: t, text: `生成动作「${a.action}」`, desc: `发起人 ${ME.value} · 幂等键 ${newKey}` },
      { time: t, text: `调用 ${a.system}：${ACTION_META[a.action].call}`, desc: `沿用原审批 ${a.approver}` },
      { time: t, text: `等待 ${a.system} 返回`, desc: waitingText(a.sysId), status: 'warn' },
    ],
  });
  LIST.unshift(rec);
  a.retriedAs = newId;
  push(a, { time: t, text: `已重新提交为 ${newId}`, desc: `${ME.value} · 新幂等键 ${newKey}` });
  pick({ id: newId });
  message.success(`已重新提交为 ${newId}`);
}

// 结果未知 → 发起对账：自动查询仍无法确认时，人工核对外部系统后选结论并写说明；不自动重试写入
const reconOpen = ref(false);
const reconciling = ref(false);
const reconAs = ref<'外部已成功' | '外部未执行' | '仍无法确认'>();
const reconNote = ref('');
async function doReconcile() {
  const a = current.value; if (reconciling.value || !a || a.status !== '结果未知' || !reconAs.value || !reconNote.value.trim()) return;
  reconciling.value = true;
  try {
  pinned.value = a.id;
  const note = reconNote.value.trim();
  if (REAL_API) {
    try {
      const as = reconAs.value;
      await afterWrite(await reconcileActionRun(a.id, as, note));
      if (as === '仍无法确认') message.info('已记录对账，仍为结果未知'); else message.success(`已对账：${as}`);
      reconOpen.value = false; reconAs.value = undefined; reconNote.value = '';


    } catch (e) { fail(e); }
    return;
  }
  if (reconAs.value === '仍无法确认') {
    push(a, { time: now(), text: `对账：仍无法确认（${note}）`, desc: `${ME.value} · 保持结果未知，系统继续每 15 分钟按幂等键查询`, status: 'unknown' });
    message.info('已记录对账，仍为结果未知');
  } else {
    a.status = '已对账'; a.reconcile = reconAs.value;
    push(a, {
      time: now(),
      text: reconAs.value === '外部已成功' ? `对账：外部已成功（${note}）` : `对账：外部未执行，动作未生效（${note}）`,
      desc: `${ME.value} · ${a.system} 外部单号 ${a.extRef ?? '--'}`,
    });
    message.success(`已对账：${reconAs.value}`);
  }
  reconOpen.value = false; reconAs.value = undefined; reconNote.value = '';
  } finally { reconciling.value = false; }

}
watch([dynamicContextKey, selectedId], () => { reconOpen.value = false; withdrawOpen.value = false; reconAs.value = undefined; reconNote.value = ''; withdrawReason.value = ''; });

const launchOpen = ref(false), launchLoading = ref(false), launchSaving = ref(false);
const launchChecking = ref(false);
const launchErrors = ref<string[]>([]);
const launchReview = ref<ActionReview>();
function launchFailure(error: unknown) {
  if ((error as Error)?.name === 'DynamicContextChanged') return;
  const details = isApiError(error) ? error.details as { failed?: { name?: string; fail?: string }[]; fields?: { field?: string; message?: string }[] } | null : null;
  launchErrors.value = [...(details?.failed ?? []).map((row) => `${row.name || '参数'}：${row.fail || '未通过'}`), ...(details?.fields ?? []).map((row) => `${row.field || '参数'}：${row.message || '无效'}`)];
  if (!launchErrors.value.length) launchErrors.value = [isApiError(error) ? error.message : String(error)];
  fail(error);
}
const launchOptions = ref<EnrichedLaunchAction[]>([]);
const launchType = ref<string>(), launchObject = ref<string>();
const launchParams = ref('{}');
const launchInputMode = ref<'form' | 'json'>('form');
const launchFormValues = reactive<Record<string, unknown>>({});
const prefetchLoading = ref(false);
const prefetchError = ref('');
const prefetchCards = ref<PrefetchCardDto[]>([]);
const prefetchParamOptions = reactive<Record<string, { label: string; value: string | number }[]>>({});
let prefetchController: AbortController | undefined;
let prefetchSeq = 0;

const numericParamTypes = new Set(['整数', '小数', '金额', '百分比', '数值', 'integer', 'int', 'number', 'decimal', 'float']);
const booleanParamTypes = new Set(['布尔', '是/否', 'boolean', 'bool']);
const dateParamTypes = new Set(['日期', 'date']);
const dateTimeParamTypes = new Set(['日期时间', '时间', 'datetime', 'timestamp']);

const isNumericParam = (type: string) => numericParamTypes.has(type.toLowerCase()) || numericParamTypes.has(type);
const isBooleanParam = (type: string) => booleanParamTypes.has(type.toLowerCase()) || booleanParamTypes.has(type);
const isDateParam = (type: string) => dateParamTypes.has(type.toLowerCase()) || dateParamTypes.has(type);
const isDateTimeParam = (type: string) => dateTimeParamTypes.has(type.toLowerCase()) || dateTimeParamTypes.has(type);
const isReferenceParam = (p: EnrichedLaunchParam) => Boolean(p.objectType || isWorkshopReference(p.type));
const isMultiParam = (type: string) => type === '枚举列表' || type.startsWith('对象引用列表');

const objectMetaEntries = computed(() =>
  Object.entries(remote.meta?.objKindLabel ?? {}).map(([id, name]) => ({ id, api: id, name })),
);

function referenceTargetOf(p: EnrichedLaunchParam): string | undefined {
  if (p.objectType) return p.objectType;
  const target = workshopReferenceTarget(p.type, objectMetaEntries.value);
  return target?.id ?? launchAction.value?.kind;
}

function enumOptionsOf(p: EnrichedLaunchParam): { label: string; value: string | number }[] {
  if (prefetchParamOptions[p.api]?.length) return prefetchParamOptions[p.api];
  if (p.options?.length) return p.options;
  if (p.enum?.length) return p.enum.map((v) => ({ label: String(v), value: v }));
  if (p.rule) {
    const bracket = p.rule.match(/(?:枚举|可选|取值|范围)[：:\s]*[\[（(]?([^\]）)\n]+)[\]）)]?/);
    if (bracket?.[1]) {
      const items = bracket[1]
        .split(/[、,，/|]+/)
        .map((s) => s.trim())
        .filter((s) => s.length > 0 && s.length <= 40);
      if (items.length >= 2) return items.map((v) => ({ label: v, value: v }));
    }
  }
  return [];
}

const isEnumParam = (p: EnrichedLaunchParam) =>
  p.type === '枚举' || p.type === '枚举列表' || p.type.toLowerCase() === 'enum' || enumOptionsOf(p).length > 0;

const paramTextValue = (apiKey: string) => (launchFormValues[apiKey] == null ? '' : String(launchFormValues[apiKey]));
const paramSelectValue = (apiKey: string, multi: boolean) => {
  const val = launchFormValues[apiKey];
  if (multi) return Array.isArray(val) ? val : val != null && val !== '' ? [val] : [];
  return val == null || val === '' ? undefined : (val as string | number);
};
const paramRefValue = (apiKey: string, multi: boolean): string | string[] | undefined => {
  const val = launchFormValues[apiKey];
  if (multi) return Array.isArray(val) ? val.map(String) : val != null && val !== '' ? [String(val)] : [];
  return val == null || val === '' ? undefined : String(val);
};
const paramNumberValue = (apiKey: string) => (typeof launchFormValues[apiKey] === 'number' ? (launchFormValues[apiKey] as number) : undefined);
const paramBoolValue = (apiKey: string) => Boolean(launchFormValues[apiKey]);
const paramDateValue = (apiKey: string) => (typeof launchFormValues[apiKey] === 'string' && launchFormValues[apiKey] ? String(launchFormValues[apiKey]) : undefined);

function formatPrefetchValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

function resetPrefetchState() {
  prefetchController?.abort();
  prefetchLoading.value = false;
  prefetchError.value = '';
  prefetchCards.value = [];
  for (const k of Object.keys(prefetchParamOptions)) delete prefetchParamOptions[k];
}

async function loadActionPrefetch() {
  const action = launchAction.value;
  if (!launchOpen.value || !action || !action.prefetchEnrichments?.length || !actionTypeApi.isReal()) {
    resetPrefetchState();
    return;
  }
  if (!action.createOnly && !launchObject.value) {
    prefetchCards.value = [];
    prefetchError.value = '';
    return;
  }
  prefetchController?.abort();
  const controller = new AbortController();
  prefetchController = controller;
  const seq = ++prefetchSeq;
  prefetchLoading.value = true;
  prefetchError.value = '';
  try {
    let parsedParams: Record<string, unknown> = {};
    try {
      const p = JSON.parse(launchParams.value);
      if (p && typeof p === 'object' && !Array.isArray(p)) parsedParams = p as Record<string, unknown>;
    } catch { /* ignore invalid draft json */ }
    const res = await actionTypeApi.post<ActionPrefetchResult>(
      `/action-types/${encodeURIComponent(action.id)}:prefetch`,
      {
        objectId: launchObject.value || undefined,
        objId: launchObject.value || undefined,
        objKind: action.kind,
        params: parsedParams,
      },
      { signal: controller.signal },
    );
    if (seq !== prefetchSeq || controller.signal.aborted) return;
    prefetchCards.value = res.cards ?? [];
    for (const k of Object.keys(prefetchParamOptions)) delete prefetchParamOptions[k];
    for (const [pname, opts] of Object.entries(res.paramOptions ?? {})) {
      prefetchParamOptions[pname] = opts.map((item) =>
        typeof item === 'object' && item !== null && 'value' in item
          ? { label: String(item.label ?? item.value), value: item.value }
          : { label: String(item), value: item },
      );
    }
    if (res.paramDefaults) {
      let updated = false;
      for (const [k, v] of Object.entries(res.paramDefaults)) {
        if (launchFormValues[k] === undefined && v !== undefined && v !== null) {
          launchFormValues[k] = v;
          updated = true;
        }
      }
      if (updated) launchParams.value = JSON.stringify({ ...launchFormValues }, null, 2);
    }
  } catch (err) {
    if (seq === prefetchSeq && !controller.signal.aborted && (err as Error)?.name !== 'AbortError') {
      prefetchError.value = isApiError(err) ? err.message : '决策辅助信息获取失败';
    }
  } finally {
    if (seq === prefetchSeq) prefetchLoading.value = false;
  }
}
function syncFormFromJson(text: string) {
  for (const key of Object.keys(launchFormValues)) delete launchFormValues[key];
  try {
    const parsed: unknown = JSON.parse(text);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      Object.assign(launchFormValues, parsed as Record<string, unknown>);
    }
  } catch { /* Preserve raw JSON input until valid JSON object is entered. */ }
}
function seedBooleanParamDefaults() {
  const action = launchAction.value;
  if (!action) return;
  let changed = false;
  for (const p of action.params ?? []) {
    if (isBooleanParam(p.type) && launchFormValues[p.api] === undefined) {
      launchFormValues[p.api] = false;
      changed = true;
    }
  }
  if (changed) launchParams.value = JSON.stringify({ ...launchFormValues }, null, 2);
}
function mergeFormBooleanDefaults(params: Record<string, unknown>): Record<string, unknown> {
  if (launchInputMode.value !== 'form') return params;
  const action = launchAction.value;
  if (!action) return params;
  let next = params;
  for (const p of action.params ?? []) {
    if (isBooleanParam(p.type) && next[p.api] === undefined) {
      if (next === params) next = { ...params };
      next[p.api] = false;
    }
  }
  return next;
}
function updateLaunchParam(apiKey: string, value: unknown) {
  if (value === undefined || value === null || value === '') delete launchFormValues[apiKey];
  else launchFormValues[apiKey] = value;
  launchParams.value = JSON.stringify({ ...launchFormValues }, null, 2);
}
function setLaunchInputMode(mode: 'form' | 'json') {
  if (mode === 'form') {
    syncFormFromJson(launchParams.value);
    seedBooleanParamDefaults();
  }
  launchInputMode.value = mode;
}
const launchKey = ref('');
const targetKw = ref(''), targetPage = ref(1), targetTotal = ref(0);
const targetOptions = ref<{ id: string; label: string }[]>([]);
const targetLoading = ref(false);
const launchAction = computed(() => launchOptions.value.find((a) => a.id === launchType.value));
const launchReady = computed(() => Boolean(launchAction.value?.available && (launchAction.value.createOnly || launchObject.value)));
async function openLaunch() {
  const ctx = dynamicContextKey();
  launchOpen.value = true; launchLoading.value = true; launchErrors.value = []; launchOptions.value = [...actionCatalog.value]; launchType.value = undefined; launchObject.value = undefined; launchParams.value = '{}'; launchInputMode.value = 'form'; syncFormFromJson('{}'); launchKey.value = crypto.randomUUID();
  targetKw.value = ''; targetPage.value = 1;
  try { const rows = await listLaunchActions(); if (ctx === dynamicContextKey()) { actionCatalog.value = rows; if (launchOpen.value) launchOptions.value = rows; } }
  catch (e) { if (ctx === dynamicContextKey()) fail(e); }
  finally { if (ctx === dynamicContextKey()) launchLoading.value = false; }
}
/** 告警「AI 处置建议」交接：?launch=动作类型&launchObj=对象&launchParams=JSON → 打开发起弹窗并预填，仍由人确认提交 */
async function launchFromQuery() {
  const q = route.query;
  if (!REAL_API || typeof q.launch !== 'string' || readonly.value) return;
  const type = q.launch, obj = typeof q.launchObj === 'string' ? q.launchObj : undefined, params = typeof q.launchParams === 'string' ? q.launchParams : '{}';
  router.replace({ query: { ...q, launch: undefined, launchObj: undefined, launchParams: undefined } });
  await openLaunch();
  if (!launchOptions.value.some((a) => a.id === type)) { launchErrors.value = [`建议的动作 ${type} 当前不可发起`]; return; }
  launchType.value = type;
  await nextTick(); // 等 launchType 的重置 watcher 跑完再填对象和参数
  launchObject.value = obj;
  try { launchParams.value = JSON.stringify(JSON.parse(params), null, 2); } catch { launchParams.value = '{}'; }
  syncFormFromJson(launchParams.value);
  seedBooleanParamDefaults();
}
watch(() => route.query.launch, () => { launchFromQuery(); }, { immediate: true });
let targetSeq = 0;
watch([launchType, targetKw, targetPage], async () => {
  const ctx = dynamicContextKey(), seq = ++targetSeq, code = launchType.value;
  targetOptions.value = []; targetTotal.value = 0;
  if (!code || !launchAction.value?.available || launchAction.value.createOnly) return;
  targetLoading.value = true;
  try { const r = await listActionTargets(code, targetKw.value, targetPage.value); if (seq === targetSeq && ctx === dynamicContextKey()) { targetOptions.value = r.items; targetTotal.value = r.total; if (r.page !== targetPage.value) targetPage.value = r.page; } }
  catch (e) { if (seq === targetSeq && ctx === dynamicContextKey()) fail(e); }
  finally { if (seq === targetSeq) targetLoading.value = false; }
});
watch([launchType, targetKw], () => { targetPage.value = 1; launchObject.value = undefined; });
watch(launchType, () => { launchParams.value = '{}'; launchInputMode.value = 'form'; syncFormFromJson('{}'); seedBooleanParamDefaults(); launchKey.value = crypto.randomUUID(); resetPrefetchState(); });
watch([launchOpen, launchType, launchObject], () => { void loadActionPrefetch(); });
watch([launchType, launchObject, launchParams, dynamicContextKey], () => { launchErrors.value = []; launchReview.value = undefined; });
watch(dynamicContextKey, () => { ++targetSeq; launchOpen.value = false; launchOptions.value = []; targetOptions.value = []; launchType.value = undefined; launchObject.value = undefined; resetPrefetchState(); }, { flush: 'sync' });
async function launch(confirmNow = false) {
  if (launchSaving.value || readonly.value || !launchAction.value || !launchReady.value) return;
  const objId = launchAction.value.createOnly ? '__new__' : (launchObject.value ?? '');
  const objLabel = launchAction.value.createOnly ? '新建对象' : objId;
  let params: Record<string, unknown>;
  try { const value: unknown = JSON.parse(launchParams.value); if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(); params = mergeFormBooleanDefaults(value as Record<string, unknown>); }
  catch { launchErrors.value = ['参数须为 JSON 对象']; return; }
  launchSaving.value = true;
  try {
    const d = await stageActionRun({ typeId: launchType.value, objKind: launchAction.value.kind, objId, objLabel, params: JSON.stringify(params), source: { type: '手动' }, idempotencyKey: launchKey.value });
    if (confirmNow && d.status === '待确认' && d.can?.confirm !== false) {
      try {
        const confirmed = await confirmActionRun(d.id);
        const nextTab = confirmed.status === '待确认' ? undefined : confirmed.status === '结果未知' ? 'unknown' : 'records';
        launchOpen.value = false;
        await router.replace({ query: { ...route.query, tab: nextTab, act: confirmed.id, page: undefined } });
        await afterWrite(confirmed);
        message.success(`已提交并执行：${confirmed.action}，${phaseText(toRec(confirmed))}`);
        return;
      } catch (confirmErr) {
        launchOpen.value = false;
        await afterWrite(d);
        await router.replace({ query: { ...route.query, tab: undefined, act: d.id, page: undefined } });
        fail(confirmErr);
        return;
      }
    }
    launchOpen.value = false; await afterWrite(d);
    await router.replace({ query: { ...route.query, tab: undefined, act: d.id, page: undefined } });
    message.success(`已暂存 ${d.id}，等待确认提交`);
  } catch (e) { launchFailure(e); }
  finally { launchSaving.value = false; }
}
async function checkLaunch() {
  if (launchChecking.value || readonly.value || !launchAction.value || !launchReady.value) return;
  const objId = launchAction.value.createOnly ? '__new__' : (launchObject.value ?? '');
  let params: Record<string, unknown>;
  try { const value: unknown = JSON.parse(launchParams.value); if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(); params = mergeFormBooleanDefaults(value as Record<string, unknown>); }
  catch { launchErrors.value = ['参数须为 JSON 对象']; return; }
  launchChecking.value = true;
  const requestKey = () => JSON.stringify([dynamicContextKey(), launchType.value, objId, launchParams.value]);
  const key = requestKey();
  try {
    const result = await validateActionLaunch(launchAction.value.id, { objKind: launchAction.value.kind, objId, params });
    if (!launchOpen.value || key !== requestKey()) return;
    launchReview.value = result; message.success(result.message);
  }
  catch (e) { if (launchOpen.value && key === requestKey()) launchFailure(e); }
  finally { launchChecking.value = false; }
}

const currentActionDef = computed(() => {
  const a = current.value;
  if (!a) return undefined;
  return actionCatalog.value.find((item) => (a.typeId && item.id === a.typeId) || item.name === a.action);
});

// ---------- 函数型动作变更预检 (Dry-Run Edits) ----------
interface BoundActionFunction {
  code: string;
  version?: string;
  inputs?: Record<string, unknown>;
}
const launchBoundFunction = ref<BoundActionFunction | null>(null);
const launchDryRunLoading = ref(false);
const launchDryRunError = ref('');
const launchDryRunResult = ref<DryRunEditsResult | null>(null);
let boundFnController: AbortController | undefined;
let boundFnSeq = 0;
let dryRunSeq = 0;
let dryRunTimer: ReturnType<typeof setTimeout> | undefined;

function resetLaunchDryRun() {
  if (dryRunTimer !== undefined) { clearTimeout(dryRunTimer); dryRunTimer = undefined; }
  ++dryRunSeq;
  launchDryRunLoading.value = false;
  launchDryRunError.value = '';
  launchDryRunResult.value = null;
}

async function detectLaunchBoundFunction() {
  boundFnController?.abort();
  launchBoundFunction.value = null;
  resetLaunchDryRun();
  const action = launchAction.value;
  if (!launchOpen.value || !action || !actionTypeApi.isReal()) return;
  if (action.functionCode?.trim()) {
    launchBoundFunction.value = { code: action.functionCode.trim() };
    return;
  }
  const controller = new AbortController();
  boundFnController = controller;
  const seq = ++boundFnSeq;
  try {
    const wb = await actionTypeApi.get<{ edits?: { op?: string; field?: string | Record<string, unknown> }[] }>(
      `/action-types/${encodeURIComponent(action.id)}/writeback`,
      { signal: controller.signal },
    );
    if (seq !== boundFnSeq || controller.signal.aborted) return;
    for (const edit of wb?.edits ?? []) {
      if (edit?.op !== '函数') continue;
      let parsedField: Record<string, unknown> | null = null;
      if (typeof edit.field === 'string') {
        try {
          const obj = JSON.parse(edit.field);
          if (obj && typeof obj === 'object' && !Array.isArray(obj)) parsedField = obj as Record<string, unknown>;
        } catch { /* ignore */ }
      } else if (edit.field && typeof edit.field === 'object') {
        parsedField = edit.field;
      }
      const fnCode = typeof parsedField?.function === 'string' ? parsedField.function.trim() : '';
      if (fnCode) {
        launchBoundFunction.value = {
          code: fnCode,
          version: typeof parsedField?.version === 'string' && parsedField.version.trim() ? parsedField.version.trim() : undefined,
          inputs: parsedField?.inputs && typeof parsedField.inputs === 'object' && !Array.isArray(parsedField.inputs)
            ? (parsedField.inputs as Record<string, unknown>)
            : undefined,
        };
        return;
      }
    }
  } catch {
    /* Non-function action or writeback config unavailable */
  }
}

function buildDryRunPayload(bound: BoundActionFunction, params: Record<string, unknown>): Record<string, unknown> {
  const objId = launchAction.value?.createOnly ? undefined : (launchObject.value || undefined);
  if (bound.inputs && Object.keys(bound.inputs).length) {
    const mapped: Record<string, unknown> = {};
    for (const [key, binding] of Object.entries(bound.inputs)) {
      if (typeof binding === 'string') {
        if (binding.startsWith('params.')) mapped[key] = params[binding.slice(7)];
        else if (binding === 'objectId' || binding === 'target.id' || binding === 'object.id') mapped[key] = objId;
        else mapped[key] = binding;
      } else if (binding && typeof binding === 'object' && 'source' in binding) {
        const b = binding as { source?: string; param?: string; field?: string; value?: unknown };
        if (b.source === 'param' && b.param) mapped[key] = params[b.param];
        else if (b.source === 'literal') mapped[key] = b.value;
        else if (b.source === 'object' && (!b.field || b.field === 'id')) mapped[key] = objId;
      } else {
        mapped[key] = binding;
      }
    }
    return mapped;
  }
  return {
    ...(objId ? { objectId: objId, targetId: objId } : {}),
    ...params,
  };
}

async function runLaunchDryRun() {
  const bound = launchBoundFunction.value;
  if (!bound || !launchOpen.value || !launchReady.value) return;
  let params: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(launchParams.value);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return;
    params = parsed as Record<string, unknown>;
  } catch {
    return;
  }
  const seq = ++dryRunSeq;
  const ctx = dynamicContextKey();
  launchDryRunLoading.value = true;
  launchDryRunError.value = '';
  try {
    const res = await dryRunFunctionEdits(bound.code, buildDryRunPayload(bound, params), {}, bound.version);
    if (seq === dryRunSeq && launchOpen.value && ctx === dynamicContextKey()) {
      launchDryRunResult.value = res;
    }
  } catch (err) {
    if (seq === dryRunSeq && launchOpen.value && ctx === dynamicContextKey()) {
      launchDryRunError.value = isApiError(err) ? `${err.message}（${err.code}）` : err instanceof Error ? err.message : '变更预检失败';
    }
  } finally {
    if (seq === dryRunSeq) launchDryRunLoading.value = false;
  }
}

function dryRunRowsOf(item: DryRunEditDiffItem): { field: string; before: unknown; after: unknown; changed: boolean }[] {
  const before = item.before ?? {};
  const after = item.after ?? item.values ?? {};
  const keys = Array.from(new Set([...Object.keys(before), ...Object.keys(after)]));
  return keys.map((field) => {
    const b = Object.prototype.hasOwnProperty.call(before, field) ? before[field] : undefined;
    const a = Object.prototype.hasOwnProperty.call(after, field) ? after[field] : undefined;
    return { field, before: b, after: a, changed: JSON.stringify(b) !== JSON.stringify(a) };
  });
}

function formatDryRunCell(v: unknown): string {
  if (v === undefined) return '—';
  return typeof v === 'string' ? v : JSON.stringify(v);
}

watch([launchOpen, launchType, dynamicContextKey], () => { void detectLaunchBoundFunction(); });
watch([launchBoundFunction, launchReady, launchObject, launchParams], () => {
  if (dryRunTimer !== undefined) { clearTimeout(dryRunTimer); dryRunTimer = undefined; }
  if (!launchOpen.value || !launchBoundFunction.value || !launchReady.value) {
    launchDryRunResult.value = null;
    launchDryRunError.value = '';
    return;
  }
  dryRunTimer = setTimeout(() => {
    dryRunTimer = undefined;
    void runLaunchDryRun();
  }, 350);
});
onBeforeUnmount(() => {
  boundFnController?.abort();
  if (dryRunTimer !== undefined) clearTimeout(dryRunTimer);
});

const terminalText = computed(() => {
  const a = current.value; if (!a) return '';
  if (a.status === '成功') return a.sysId ? `已完成 · ${a.system} 外部单号 ${a.extRef ?? '未记录'}` : '本体内部动作已完成';
  if (a.status === '已撤回') return '已撤回，不再执行';
  if (a.status === '已对账') return a.reconcile === '外部未执行' ? `已对账 · 外部未执行${a.failReason ? `：${a.failReason}` : ''}，如仍需执行请重新发起` : `已对账 · 外部已成功（${a.extRef ?? '未记录外部单号'}）`;
  return '';
});
</script>

<template>
  <div class="ac">
    <div class="panel ac-list" :class="{ 'ac-list-solo': !current }">
      <div class="ac-head">
        <div class="ac-head-top">
          <a-radio-group v-model:value="tab" size="small" button-style="solid">
            <a-radio-button v-for="t in TABS" :key="t.key" :value="t.key">
              <span>{{ t.title }}</span>
              <span v-if="live && t.key === 'pending' && remote.counts.pending > 0" class="ac-tab-count num">{{ remote.counts.pending }}</span>
              <span v-else-if="live && t.key === 'unknown' && remote.counts.unknown > 0" class="ac-tab-count ac-tab-warn num">{{ remote.counts.unknown }}</span>
            </a-radio-button>
          </a-radio-group>
          <div class="ac-head-actions">
            <a-button v-if="live && remote.meta?.canManage" size="small" type="primary" :disabled="readonly" @click="openLaunch">发起动作</a-button>
            <a-button v-if="live" size="small" :loading="listLoading" @click="loadList()">刷新</a-button>
          </div>
        </div>
        <div class="ac-filters">
          <a-select v-model:value="actionName" size="small" class="ac-w140"
            :options="[{ value: '全部', label: '全部动作' }, ...actionNames.map((v) => ({ value: v, label: v }))]" />
          <a-select v-model:value="system" size="small" class="ac-w120"
            :options="[{ value: '全部', label: '全部外部系统' }, ...actionSystems.map((v) => ({ value: v.id, label: v.name }))]" />
          <a-select v-if="curTab.statuses.length > 1" v-model:value="status" size="small" class="ac-w120"
            :options="[{ value: '全部', label: '全部状态' }, ...curTab.statuses.map((v) => ({ value: v, label: v === '审批中' ? '历史待处理' : v }))]" />
          <a-input-search v-model:value="kw" size="small" placeholder="编号 / 对象 / 幂等键 / 外部单号" class="ac-w240" allow-clear />
          <button v-if="hasActiveFilters" type="button" class="ui-text-btn t-12" @click="clearFilters">清除筛选</button>
        </div>
      </div>
      <div class="ac-table paged-scroll">
        <a-table :columns="columns" :data-source="paged.items" :loading="listLoading" row-key="id" size="middle" :pagination="false"
          :row-class-name="actionRowClass"
          :custom-row="actionCustomRow">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'obj'">
              <ObjRef v-if="record.objKind && record.objId && (live || hasObjectRef(record.objKind))" :kind="record.objKind" :id="record.objId" @click.stop>{{ record.objLabel }}</ObjRef><span v-else>{{ record.objLabel }}</span>
            </template>
            <template v-else-if="column.key === 'initiator'"><a-tooltip :title="record.initiator" placement="topLeft"><span class="ac-nowrap">{{ record.initiator }}</span></a-tooltip></template>
            <template v-else-if="column.key === 'status'"><span v-if="record.status === '结果未知' && !record.dispatchPhase" class="tl-attention ac-unk"><QuestionCircleOutlined /> {{ phaseText(record) }}</span><a-badge v-else :status="badge(record.status)" :text="phaseText(record)" /></template>
            <template v-else-if="column.key === 'submittedAt'"><span class="num" :title="record.submittedAt">{{ record.submittedAt?.length >= 16 ? record.submittedAt.slice(5, 16) : record.submittedAt }}</span></template>
          </template>
        </a-table>
      </div>
      <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" class="ac-pager"
        variant="full" :total="paged.total" :default-size="pq.defaultSize" :empty="false" />
    </div>

    <div v-if="current" class="panel ac-detail">
      <div class="panel-head">
        <span class="t-16 fw-600">{{ current.action }}</span>
        <a-space><span v-if="current.status === '结果未知' && !current.dispatchPhase" class="tl-attention ac-unk"><QuestionCircleOutlined /> {{ phaseText(current) }}</span><a-badge v-else :status="badge(current.status)" :text="phaseText(current)" /><a-tooltip v-if="live" :title="deleteReason"><a-button size="small" danger :disabled="!!deleteReason || !!deleting" :loading="deleting === current.id" @click="removeCurrent">删除</a-button></a-tooltip></a-space>
      </div>
      <div class="ac-body scroll-area">
        <ActionReviewPanel v-if="live" v-bind="current" :prefetch-enrichments="currentActionDef?.prefetchEnrichments" />
        <ActionEffects v-if="live && !['待确认', '审批中', '已撤回'].includes(current.status)" :run-id="current.id" />
        <div v-if="!inList" class="t-12 c-3 ac-out">此动作已移出当前筛选（现为{{ phaseText(current) }}）</div>
        <a-descriptions :column="2" size="small" bordered :label-style="{ width: '96px' }">
          <a-descriptions-item label="编号" :span="2"><span class="num">{{ current.id }}</span><span class="c-3 num"> · {{ current.submittedAt }}</span></a-descriptions-item>
          <a-descriptions-item label="动作" :span="2">{{ current.action }}</a-descriptions-item>
          <a-descriptions-item label="参数" :span="2">{{ formatActionParams(current) }}</a-descriptions-item>
          <a-descriptions-item label="对象" :span="2">
            <span class="c-3">{{ kindLabel(current.objKind) }} · </span><ObjRef v-if="current.objKind && current.objId && (live || hasObjectRef(current.objKind))" :kind="current.objKind" :id="current.objId">{{ current.objLabel }}</ObjRef><span v-else class="c-1">{{ current.objLabel }}</span>
          </a-descriptions-item>
          <a-descriptions-item label="来源" :span="2">
            <template v-if="current.source.type === '告警'"><span class="num">告警 {{ current.source.alertId }}</span><span class="c-3"> · 规则 {{ current.source.ruleId }}</span></template>
            <template v-else-if="current.source.type === '规则'"><span class="num">规则 {{ current.source.ruleId }}</span><span v-if="current.source.alertId" class="c-3 num"> · 告警 {{ current.source.alertId }}</span><span class="c-3"> · 命中后自动暂存</span></template>
            <template v-else>{{ sourceText(current) }}</template>
          </a-descriptions-item>
          <a-descriptions-item label="发起人"><span class="ac-nowrap">{{ current.initiator }}</span></a-descriptions-item>
          <a-descriptions-item label="确认人">{{ confirmerOf(current) }}</a-descriptions-item>
          <a-descriptions-item label="幂等键" :span="2"><span class="num">{{ current.idemKey }}</span></a-descriptions-item>
          <a-descriptions-item label="外部系统"><span class="ac-nowrap">{{ systemText(current) }}</span></a-descriptions-item>
          <a-descriptions-item label="外部单号"><span class="num ac-nowrap">{{ current.extRef ?? '--' }}</span></a-descriptions-item>
          <a-descriptions-item v-if="live && current.sysId && (current.status === '结果未知' || current.status === '已对账')" label="对账负责人" :span="2">
            <a-space wrap>
              <span>{{ current.reconciliationOwnerName || current.reconciliationOwner || (current.status === '结果未知' ? '待认领' : '无认领记录') }}</span>
              <span v-if="current.reconciliationAssignedAt" class="c-3 num">{{current.reconciliationAssignedAt}}</span>
              <a-button v-if="current.can?.claimReconciliation" size="small" :disabled="readonly || assignmentBusy" @click="setReconciliationOwner()">认领对账</a-button>
              <a-button v-if="current.can?.transferReconciliation" size="small" :disabled="readonly || assignmentBusy" @click="beginTransfer(current)">{{current.reconciliationOwner ? '移交' : '指派'}}</a-button>
            </a-space>
          </a-descriptions-item>
          <a-descriptions-item v-if="live && current.reconciledBy" label="结清人">{{current.reconciledBy}}</a-descriptions-item>
          <a-descriptions-item v-if="current.localEffectsState" label="本体后续处理" :span="2"><span :class="localEffectsPending(current) ? 'c-warning' : 'c-2'">{{ localEffectsText(current) }}</span></a-descriptions-item>
          <a-descriptions-item v-if="current.unknownEventState" label="未知结果事件" :span="2">
            <span>{{ current.unknownEventState === 'applied' ? '原未知结果事件已保留' : `原未知结果事件待恢复${current.unknownEventError ? `（${current.unknownEventError}）` : ''}` }}</span>
            <a-button v-if="current.unknownEventState !== 'applied'" type="link" :disabled="readonly || !current.can?.restoreLocalEffects || restoringLocal" :loading="restoringLocal" @click="restoreLocal">恢复原未知事件</a-button>
          </a-descriptions-item>
        </a-descriptions>

        <div class="t-14 fw-600 ac-sub">执行记录</div>
        <StatusTimeline class="ac-tl" :items="timeline" />
      </div>

      <div class="ac-foot">
        <template v-if="readonly">
          <span class="t-14 c-3 ac-foot-note">{{ roReason }}，不能处理动作</span>
          <a-tooltip :title="roReason"><a-button disabled>{{ current.status === '结果未知' ? '发起对账' : current.status === '失败' ? '重新提交' : '确认并执行' }}</a-button></a-tooltip>
        </template>

        <template v-else-if="current.status === '待确认' && notMine(current)">
          <span class="t-14 c-3 ac-foot-note">{{ live ? notMineText(current) : `确认人为 ${confirmerOf(current)}，你只能查看` }}</span>
          <a-tooltip :title="current.can?.reasons.withdraw || notMineText(current)"><a-button disabled>撤回</a-button></a-tooltip>
          <a-tooltip :title="notMineText(current)"><a-button type="primary" disabled>确认并执行</a-button></a-tooltip>
        </template>

        <template v-else-if="current.status === '待确认'">
          <a-popover :open="withdrawOpen" trigger="click" placement="topRight" @update:open="setWithdrawOpen">
            <template #content>
              <div class="ac-pop">
                <div class="t-14 c-2">撤回后该动作不再执行，也不会写外部系统。</div>
                <a-textarea v-model:value="withdrawReason" :rows="3" :disabled="withdrawing" placeholder="撤回原因（必填）" />
                <div class="ac-pop-foot"><a-button size="small" type="primary" :loading="withdrawing" :disabled="!withdrawReason.trim() || withdrawing" @click="doWithdraw">撤回</a-button></div>
              </div>
            </template>
            <a-button>撤回</a-button>
          </a-popover>
          <a-button type="primary" :disabled="live && !current.can?.confirm" @click="submit">确认并执行</a-button>
        </template>

        <template v-else-if="current.status === '审批中'">
          <span class="t-14 c-3">历史待处理记录，旧流程已停用；请根据当前配置重新发起动作。</span>
        </template>
        <span v-else-if="current.status === '执行中'" class="t-14 c-3">{{ live ? '执行结果尚未返回' : `等待 ${current.system} 返回，${waitingText(current.sysId)}` }}</span>

        <template v-else-if="current.status === '失败'">
          <span v-if="current.retriedAs" class="t-14 c-3">已重新提交为 <button type="button" class="ui-text-btn num" @click="pickRetried">{{ current.retriedAs }}</button></span>
          <template v-else>
            <a-popover trigger="click" placement="topRight">
              <template #content>
                <div class="ac-pop">
                  <div class="t-14 fw-600">{{ current.system }} 返回失败</div>
                  <div class="t-14 c-error">{{ current.failReason }}</div>
                  <div class="t-12"><span class="c-2">外部单号</span> <span class="c-1 num">{{ current.extRef ?? '--' }}</span><span class="c-2 ac-pop-gap">幂等键</span> <span class="c-1 num">{{ current.idemKey }}</span></div>
                </div>
              </template>
              <a-button>查看原因</a-button>
            </a-popover>
            <a-button type="primary" :disabled="live && !current.can?.resubmit" @click="resubmit">重新提交</a-button>
          </template>
        </template>

        <template v-else-if="current.status === '结果未知'">
          <span class="t-14 c-3 ac-foot-note">{{ current.dispatchPhase === 'queued' ? '已排队，等待执行' : current.dispatchPhase === 'claimed' ? '正在调用外部系统' : '按幂等键查询外部结果，可登记人工核对结论' }}</span>
          <a-tooltip :title="current.can?.reasons.reconcile"><a-button type="primary" :disabled="live && !current.can?.reconcile" @click="reconOpen = true">{{ current.can?.claimReconciliation ? '接手并对账' : '发起对账' }}</a-button></a-tooltip>
          <a-button v-if="live && (current.can?.queryReconciliation ?? current.can?.reconcile)" :disabled="readonly || queryingReceipt" :loading="queryingReceipt" @click="queryReceipt">{{ current.can?.claimReconciliation ? '接手并查询回执' : '查询幂等回执' }}</a-button>
        </template>

        <template v-else-if="live && localEffectsPending(current)">
          <span class="t-14 c-3 ac-foot-note">{{ localEffectsText(current) }}；仅恢复原动作的后续处理。</span>
          <a-tooltip :title="current.can?.reasons.restoreLocalEffects"><a-button type="primary" :disabled="!current.can?.restoreLocalEffects || restoringLocal" :loading="restoringLocal" @click="restoreLocal">恢复本体后续处理</a-button></a-tooltip>
        </template>
        <span v-else class="t-14 c-3">{{ terminalText }}</span>
      </div>
    </div>

    <a-modal :open="!!transfer" title="选择对账负责人" :confirm-loading="assignmentBusy" :ok-button-props="{disabled: readonly || !transferOwner || transferOwner === transfer?.owner}"
      ok-text="确定" cancel-text="取消" @ok="setReconciliationOwner(transferOwner)" @cancel="!assignmentBusy && (transfer = undefined)">
      <ReconciliationOwnerSelect v-model:value="transferOwner" :disabled="assignmentBusy || readonly" />
    </a-modal>
    <!-- 发起对账：与公共确认卡（ConfirmActionModal）同样式；公共卡只挂一个且不能放单选 + 必填说明，所以在页内单独实现 -->
    <a-modal v-if="current" :open="reconOpen" centered :width="'min(520px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :mask-closable="false" :closable="!reconciling" :keyboard="!reconciling" :confirm-loading="reconciling" ok-text="提交对账" cancel-text="取消"
      :ok-button-props="{ disabled: reconciling || readonly || (live && !current.can?.reconcile) || !reconAs || !reconNote.trim() }" :cancel-button-props="{ disabled: reconciling }" @ok="doReconcile" @cancel="!reconciling && (reconOpen = false)">
      <template #title><span class="t-16 fw-600">发起对账：{{ current.action }}</span><a-tag class="ca-tag">结果未知</a-tag></template>
      <div class="ca-target t-14 c-2">作用对象：<span class="c-1">{{ kindLabel(current.objKind) }} {{ current.objLabel }}</span></div>
      <a-descriptions :column="1" size="small" bordered :label-style="{ width: '96px' }">
        <a-descriptions-item label="动作编号"><span class="num">{{ current.id }}</span></a-descriptions-item>
        <a-descriptions-item label="外部系统"><span class="num">{{ current.system }} · {{ callOf(current.action, current.typeId) }}</span></a-descriptions-item>
        <a-descriptions-item label="外部单号"><span class="num ac-nowrap">{{ current.extRef ?? '--' }}</span></a-descriptions-item>
        <a-descriptions-item label="幂等键"><span class="num">{{ current.idemKey }}</span></a-descriptions-item>
      </a-descriptions>
      <div class="ca-impact t-14 c-2">请按幂等键核对 {{ current.system }} 的执行结果后选择结论；对账不会重试写入外部系统。</div>
      <div class="ca-row">
        <span class="t-14 c-2 ca-label">对账结论<span class="c-error">*</span></span>
        <a-radio-group v-model:value="reconAs" :disabled="reconciling" class="ac-radios">
          <a-radio value="外部已成功">外部已成功<span class="c-3">（标记为已对账）</span></a-radio>
          <a-radio value="外部未执行">外部未执行<span class="c-3">（标记为已对账，动作未生效）</span></a-radio>
          <a-radio value="仍无法确认">仍无法确认<span class="c-3">（保持结果未知，继续自动查询）</span></a-radio>
        </a-radio-group>
      </div>
      <div class="ca-row">
        <span class="t-14 c-2 ca-label">对账说明<span class="c-error">*</span></span>
        <a-textarea v-model:value="reconNote" :rows="3" :disabled="reconciling" placeholder="如核对人、外部查询结果" />
      </div>
    </a-modal>
    <a-modal :open="launchOpen" centered title="发起动作" :width="'min(640px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :mask-closable="false" :closable="!launchSaving" :keyboard="!launchSaving"
      @cancel="!launchSaving && (launchOpen = false)">
      <a-form layout="vertical" :disabled="launchSaving">
        <a-form-item label="动作类型">
          <a-select v-model:value="launchType" show-search option-filter-prop="label" :loading="launchLoading" placeholder="选择已发布动作" :options="launchOptions.map((a) => ({ value: a.id, label: `${a.name}${a.reason ? ` · ${a.reason}` : ''}`, disabled: !a.available }))" />
        </a-form-item>
        <a-form-item v-if="launchAction && !launchAction.createOnly" label="目标对象">
          <a-input-search v-model:value="targetKw" placeholder="按对象编号或名称查找" :disabled="targetLoading || launchSaving" />
          <a-select v-model:value="launchObject" :loading="targetLoading" placeholder="选择有权操作的对象" class="ui-full ui-mt-8" :options="targetOptions.map((o) => ({ value: o.id, label: o.label }))" />
          <a-pagination v-if="targetTotal > 10" v-model:current="targetPage" size="small" :page-size="10" :total="targetTotal" :show-size-changer="false" class="ui-mt-8" />
        </a-form-item>
        <div v-if="launchAction?.prefetchEnrichments?.length && (prefetchLoading || prefetchCards.length || prefetchError)" class="ac-prefetch">
          <div class="ac-prefetch-head">
            <span class="t-12 fw-600"><CloudDownloadOutlined /> 决策辅助上下文</span>
            <a-button size="small" type="text" :loading="prefetchLoading" @click="loadActionPrefetch"><ReloadOutlined /></a-button>
          </div>
          <a-skeleton v-if="prefetchLoading" active :paragraph="{ rows: 2 }" />
          <a-alert v-else-if="prefetchError" type="warning" show-icon :message="prefetchError" />
          <div v-else class="ac-prefetch-grid">
            <div v-for="card in prefetchCards" :key="card.alias" class="ac-prefetch-card" :class="{ degraded: card.degraded || !card.ok }">
              <div class="ac-prefetch-card-head">
                <span class="fw-600 t-12">{{ card.title }}</span>
                <a-tag v-if="card.degraded || !card.ok" color="orange">已降级</a-tag>
                <a-tag v-else-if="card.protocol" color="blue">{{ card.protocol }}</a-tag>
              </div>
              <div v-if="card.errorMessage" class="t-12 c-warning">{{ card.errorMessage }}</div>
              <div v-else-if="card.fields?.length" class="ac-prefetch-fields">
                <div v-for="(f, idx) in card.fields" :key="idx" class="ac-prefetch-kv t-12">
                  <span class="c-3">{{ f.label }}</span>
                  <span class="num fw-600 c-1">{{ formatPrefetchValue(f.value) }}<span v-if="f.unit" class="c-3"> {{ f.unit }}</span></span>
                </div>
              </div>
              <div v-else-if="card.raw != null" class="t-12 c-2 ac-prefetch-raw">{{ formatPrefetchValue(card.raw) }}</div>
            </div>
          </div>
        </div>
        <template v-if="launchAction && launchAction.params.length">
          <div class="ac-param-head">
            <span class="t-12 c-3">参数填写方式</span>
            <div class="ac-sub-pills" role="tablist" aria-label="参数填写方式">
              <button type="button" role="tab" :aria-selected="launchInputMode === 'form'" class="ac-sub-pill" :class="{ on: launchInputMode === 'form' }" @click="setLaunchInputMode('form')">表单填写</button>
              <button type="button" role="tab" :aria-selected="launchInputMode === 'json'" class="ac-sub-pill" :class="{ on: launchInputMode === 'json' }" @click="setLaunchInputMode('json')">JSON 原文</button>
            </div>
          </div>
          <template v-if="launchInputMode === 'form'">
            <a-form-item
              v-for="p in launchAction.params"
              :key="p.api"
              :label="p.name"
              :required="p.required"
              :extra="p.rule || (p.def ? `默认：${p.def}` : undefined)"
            >
              <a-input-number
                v-if="isNumericParam(p.type)"
                :value="paramNumberValue(p.api)"
                :step="p.type === '整数' || p.type === 'integer' ? 1 : 0.01"
                class="ui-full"
                :placeholder="`输入${p.type}`"
                @update:value="updateLaunchParam(p.api, $event)"
              />
              <a-switch
                v-else-if="isBooleanParam(p.type)"
                :checked="paramBoolValue(p.api)"
                checked-children="是"
                un-checked-children="否"
                @update:checked="updateLaunchParam(p.api, $event)"
              />
              <a-date-picker
                v-else-if="isDateParam(p.type) || isDateTimeParam(p.type)"
                :value="paramDateValue(p.api)"
                :show-time="isDateTimeParam(p.type)"
                :value-format="isDateTimeParam(p.type) ? 'YYYY-MM-DD HH:mm:ss' : 'YYYY-MM-DD'"
                class="ui-full"
                :placeholder="`选择${p.name}`"
                @update:value="updateLaunchParam(p.api, $event)"
              />
              <WorkshopObjectSelect
                v-else-if="isReferenceParam(p)"
                :object-type="referenceTargetOf(p)"
                :value="paramRefValue(p.api, isMultiParam(p.type))"
                :multiple="isMultiParam(p.type)"
                @update:value="updateLaunchParam(p.api, $event)"
              />
              <a-select
                v-else-if="isEnumParam(p)"
                :value="paramSelectValue(p.api, isMultiParam(p.type))"
                :mode="isMultiParam(p.type) ? 'multiple' : undefined"
                :options="enumOptionsOf(p)"
                show-search
                allow-clear
                option-filter-prop="label"
                :placeholder="`选择${p.name}`"
                @update:value="updateLaunchParam(p.api, $event)"
              />
              <a-input
                v-else
                :value="paramTextValue(p.api)"
                :placeholder="`输入${p.name}`"
                @update:value="updateLaunchParam(p.api, $event)"
              />
            </a-form-item>
          </template>
          <template v-else>
            <a-descriptions size="small" :column="1">
              <a-descriptions-item v-for="p in launchAction.params" :key="p.api" :label="p.name">{{ p.type }}{{ p.required ? ' · 必填' : '' }}<span v-if="p.rule"> · {{ p.rule }}</span></a-descriptions-item>
            </a-descriptions>
            <a-form-item label="参数 JSON"><a-textarea v-model:value="launchParams" :rows="6" spellcheck="false" /></a-form-item>
          </template>
        </template>
        <div v-if="launchBoundFunction && (launchDryRunLoading || launchDryRunResult || launchDryRunError)" class="ac-dryrun">
          <div class="ac-prefetch-head">
            <span class="t-12 fw-600"><EyeOutlined /> 变更预检（未写库） · <span class="num">{{ launchBoundFunction.code }}</span></span>
            <a-space :size="6">
              <span v-if="launchDryRunResult?.ms != null" class="t-12 num c-3">{{ launchDryRunResult.ms }} ms</span>
              <a-button size="small" type="text" :loading="launchDryRunLoading" :disabled="!launchReady" @click="runLaunchDryRun">
                <template #icon><ReloadOutlined /></template>
              </a-button>
            </a-space>
          </div>
          <a-skeleton v-if="launchDryRunLoading" active :paragraph="{ rows: 2 }" />
          <a-alert v-else-if="launchDryRunError" type="warning" show-icon :message="launchDryRunError" />
          <template v-else-if="launchDryRunResult">
            <div v-if="!launchDryRunResult.edits.length" class="t-12 c-3">预检未产生对象字段修改。</div>
            <div v-else class="ac-diff-list">
              <div v-for="(item, idx) in launchDryRunResult.edits" :key="idx" class="ac-diff-card">
                <div class="ac-diff-head">
                  <TypeBadge :text="item.operation || item.op" />
                  <span class="fw-600 c-1">{{ item.objectType || item.obj }}</span>
                  <span v-if="item.objectId || item.target" class="num c-2">#{{ item.objectId || item.target }}</span>
                </div>
                <div v-if="dryRunRowsOf(item).length" class="ac-diff-table-wrap">
                  <table class="ac-diff-table">
                    <thead>
                      <tr><th>字段</th><th>变更前</th><th>变更后</th></tr>
                    </thead>
                    <tbody>
                      <tr v-for="row in dryRunRowsOf(item)" :key="row.field" :class="{ 'ac-diff-changed': row.changed }">
                        <td class="num c-2">{{ row.field }}</td>
                        <td class="num ac-diff-before">{{ formatDryRunCell(row.before) }}</td>
                        <td class="num ac-diff-after">{{ formatDryRunCell(row.after) }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </template>
        </div>
        <a-alert v-if="launchErrors.length" type="error" show-icon class="ui-mb-12"><template #message><div v-for="(error, index) in launchErrors" :key="index">{{ error }}</div></template></a-alert>
        <ActionReviewPanel v-if="launchReview" v-bind="launchReview" :show-prefetch="false" />
      </a-form>
      <template #footer>
        <div class="ac-launch-foot">
          <a-button v-if="launchAction" :loading="launchChecking" :disabled="readonly || !launchReady || launchSaving" @click="checkLaunch">校验参数与条件</a-button>
          <a-button v-if="launchBoundFunction" :loading="launchDryRunLoading" :disabled="readonly || !launchReady || launchSaving" @click="runLaunchDryRun">
            <template #icon><EyeOutlined /></template>
            变更预检
          </a-button>
          <span class="ac-launch-spacer" />
          <a-button :disabled="launchSaving" @click="launchOpen = false">取消</a-button>
          <a-button :loading="launchSaving" :disabled="launchSaving || readonly || !launchReady" @click="launch(false)">暂存待确认</a-button>
          <a-button type="primary" :loading="launchSaving" :disabled="launchSaving || readonly || !launchReady" @click="launch(true)">提交并立即执行</a-button>
        </div>
      </template>
    </a-modal>
  </div>
</template>

<style scoped>
.ac { flex: 1; min-height: 0; min-width: 0; display: flex; gap: var(--gap); }
.ac-launch-foot { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ac-launch-spacer { flex: 1; }
.ac-list { flex: 1; min-width: 0; overflow: hidden; }
.ac-head { flex: none; display: flex; flex-direction: column; gap: 8px; padding: 10px 16px; border-bottom: 1px solid var(--divider-subtle); }
.ac-head-top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.ac-head-actions { display: flex; align-items: center; gap: 8px; }
.ac-tab-count { margin-left: 4px; padding: 0 5px; border-radius: 999px; background: var(--soft-chip-bg); font-size: var(--font-caption); line-height: 16px; }
.ac-tab-warn { background: var(--warning-chip-bg); color: var(--warning); }
.ac-filters { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-width: 0; max-width: 100%; }
.ac-prefetch { margin-bottom: 14px; padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); }
.ac-prefetch-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; color: var(--text-1); }
.ac-prefetch-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; }
.ac-prefetch-card { padding: 8px 10px; border: var(--border); border-radius: var(--radius); background: var(--surface-panel); display: flex; flex-direction: column; gap: 6px; }
.ac-prefetch-card.degraded { border-color: var(--warning-border); background: var(--warning-bg); }
.ac-prefetch-card-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.ac-prefetch-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 10px; }
.ac-prefetch-kv { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.ac-prefetch-raw { max-height: 72px; overflow: auto; font-family: var(--font-mono); word-break: break-all; }
.ac-dryrun { margin: 10px 0 12px; padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); }
.ac-diff-list { display: flex; flex-direction: column; gap: 8px; }
.ac-diff-card { padding: 8px 10px; border: var(--border); border-radius: var(--radius); background: var(--surface-panel); display: flex; flex-direction: column; gap: 6px; }
.ac-diff-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.ac-diff-table-wrap { overflow-x: auto; border: var(--border); border-radius: 4px; }
.ac-diff-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.ac-diff-table th, .ac-diff-table td { padding: 5px 8px; border-bottom: 1px solid var(--divider-subtle); text-align: left; word-break: break-word; }
.ac-diff-table tbody tr:last-child td { border-bottom: 0; }
.ac-diff-table th { background: var(--table-head-bg); color: var(--text-3); font-weight: 500; }
.ac-diff-changed { background: var(--brand-bg); }
.ac-diff-before { color: var(--text-3); text-decoration: line-through; }
.ac-diff-after { color: var(--success); font-weight: 500; }
.ac-filters > * { flex-shrink: 0; }
.ac-w120 { width: 132px; }
.ac-w140 { width: 140px; }
.ac-w240 { width: 240px; }
.ac-table { flex: 1; min-height: 0; padding: 0 16px; }
.ac-table :deep(.ant-table-row) { cursor: pointer; }
.ac-table :deep(.ant-table-tbody > tr.ac-row-active > td),
.ac-table :deep(.ant-table-tbody > tr.ac-row-active:hover > td) { background: var(--brand-bg) !important; }
.ac-pager { padding: 4px 16px 8px; }
.ac-detail { width: clamp(340px, 28vw, 412px); flex: none; }
.ac-body { flex: 1; padding: 12px 16px 0; overflow-wrap: anywhere; }
.ac-detail :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.ac-detail :deep(.ant-descriptions-item-label) { width: 96px; white-space: nowrap; }
.ac-detail :deep(.ant-descriptions-item-content) { overflow-wrap: anywhere; word-break: break-word; }
.ac-detail .ac-nowrap { white-space: normal; }
.ac-out { margin-bottom: 8px; }
.ac-sub { margin: 16px 0 4px; }
.ac-tl :deep(.ant-timeline-item) { padding-bottom: 12px; }
.ac-tl :deep(.stl-row) { display: block; white-space: normal; overflow-wrap: anywhere; }
.ac-tl :deep(.stl-ell), .ac-tl :deep(.stl-time) { max-width: none; overflow: visible; text-overflow: clip; }
.ac-pop { width: 300px; display: flex; flex-direction: column; gap: 8px; }
.ac-radios { display: flex; flex-direction: column; gap: 4px; }
.ac-unk { white-space: nowrap; }
.ac-nowrap { white-space: nowrap; }
.ca-tag { margin-inline-start: 8px; vertical-align: 2px; }
.ca-target { margin: 8px 0 12px; }
.ca-impact { margin: 12px 0; padding: 8px 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); }
.ca-row { display: flex; align-items: flex-start; gap: 8px; margin: 12px 0; }
.ca-label { width: 96px; flex: none; }
.ac-pop-foot { display: flex; justify-content: flex-end; }
.ac-foot { flex: none; flex-wrap: wrap; min-height: 57px; display: flex; align-items: center; justify-content: flex-end; gap: 8px; padding: 12px 16px; border-top: var(--border); }
.ac-foot-note { margin-right: auto; }
.ac-pop-gap { margin-left: 16px; }
.ac-param-head { display: flex; align-items: center; justify-content: space-between; margin: 4px 0 10px; }
.ac-sub-pills { display: inline-flex; align-items: center; gap: 4px; }
.ac-sub-pill { height: 26px; padding: 0 10px; border: 1px solid transparent; border-radius: var(--radius); background: transparent; color: var(--text-2); font: inherit; font-size: var(--font-caption); cursor: pointer; }
.ac-sub-pill:hover { color: var(--text-1); background: var(--surface-subtle); }
.ac-sub-pill.on { color: var(--brand-chip-text, var(--brand)); background: var(--brand-bg); border-color: color-mix(in srgb, var(--brand) 30%, transparent); font-weight: 500; }
@media (max-width: 1100px) {
  .ac { flex-direction: column; overflow: auto; }
  .ac-list, .ac-detail { flex: 1 0 auto; width: 100%; }
  .ac-list.ac-list-solo { flex: 1 1 0; min-height: 0; }
  .ac-table { flex: 1 0 auto; overflow-x: auto; }
  .ac-list.ac-list-solo .ac-table { flex: 1; min-height: 0; overflow: auto; }
  .ac-body { flex: none; overflow: visible; }
}
</style>
