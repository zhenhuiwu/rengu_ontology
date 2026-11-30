<script setup lang="ts">
import { createDefinitionCode } from '@/utils/definitionCode';

/** 系统列表 → 基本信息 / 接口 / 调用；接口编辑使用独立全量版本快照，未知结果只对账。 */
import { computed, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { fitColumns } from '@/tableColumns';
import { QuestionCircleOutlined, PlusOutlined, DeleteOutlined, EditOutlined, PlayCircleOutlined, ApiOutlined, CloudDownloadOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import FormModal from '@/components/layout/FormModal.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import ActionHttpMappingEditor from '@/pages/ontology/ActionHttpMappingEditor.vue';
import SourceDatabaseBindingModal from './SourceDatabaseBindingModal.vue';
import { getHttpEndpoints, queryHttpEndpoints, saveHttpEndpoints, type HttpEndpoint, type HttpEndpointSet } from '@/api/integration';
import {
  saveConnectorProtocolConfig,
  listConnectorOperations,
  createConnectorOperation,
  updateExtOperation,
  deleteExtOperation,
  executeConnectorOperation,
  getConnectorReceipt,
  reconcileConnectorRun,
  discoverMcpTools,
  importMcpTools,
  type ConnectorProtocol,
  type ConnectorDataBoundary,
  type OperationPurpose,
  type OperationFallbackPolicy,
  type ExtOperation,
  type ExtOperationExecResult,
  type McpDiscoveredTool,
} from '@/api/connectors';
import { listOntologyObjectTypesBrief } from '@/api/modelsHub';
import { useConfirmStore } from '@/stores/confirm';
import { useAuthStore } from '@/stores/auth';
import { useReadonly } from '@/composables/useReadonly';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { paginate, EMPTY } from '@/mock';
import { EXT_SYSTEMS, extCalls, type CallResult, type ExtCall, type ExtOp, type ExtSample, type ExtSystem } from '@/mock/extsys';
import { ACTION_TYPES, runsOf, type ActionType, type ActionRun } from '@/mock/actionEvent';
import { ACTIONS, RULE_CONFIRMER, OBJ_KIND_LABEL, type ActionRecord } from '@/mock/actions';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import { integrationApi, queryExtSystems, getExtSystem, createExtSystem, updateExtSystem, testExtSystem, listExtCalls, getWritebackCall, markWritebackChecked, type ExtCallPage, type ExtSystemDto, type LinkedActionTypeDto } from '@/api/integration';
import { getActionAuthorizations, saveActionAuthorizations } from '@/api/integration';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const { readonly, reason } = useReadonly();
const selectedId = computed(() => q('sys'));
type DetailTab = 'overview' | 'operations' | 'endpoints' | 'calls';
const activeTab = computed<DetailTab>(() => q('call') ? 'calls' : ['operations', 'endpoints', 'calls'].includes(q('tab')) ? q('tab') as DetailTab : 'overview');
const openSystem = (id: string) => setQuery({ sys: id, tab: 'overview', call: undefined, edit: undefined, result: undefined });
const backToList = () => setQuery({ sys: undefined, tab: undefined, call: undefined, edit: undefined, result: undefined });
const changeTab = (tab: unknown) => setQuery({ tab: String(tab || 'overview'), call: undefined });
const detailTabs = [
  { key: 'overview', label: '基本信息' },
  { key: 'operations', label: '操作目录' },
  { key: 'endpoints', label: '系统接口' },
  { key: 'calls', label: '调用记录' },
];
const sysTone = (status?: string): StatusTone => status === '正常' ? 'normal' : status === '降级' ? 'warning' : 'draft';

// 系统列表：直接包装共享的 EXT_SYSTEMS（本次会话里新建 / 编辑后，动作类型页的写回目标也能看到）
// 真接口：列表取后台（不改共享的 mock 数组），加载前用空表单占位
const real = integrationApi.isReal();
const systems = real ? reactive<(ExtSystem & Pick<ExtSystemDto, 'actionCount'>)[]>([]) : reactive(EXT_SYSTEMS);
const apiFail = (e: unknown) => { message.error(isApiError(e) ? `${e.message}（${e.code}）` : String(e)); };
const authorization = ref<Awaited<ReturnType<typeof getActionAuthorizations>> | null>(null);
const authorizationSystem = ref('');
const authorizationBusy = ref(false);
async function openAuthorization() {
  if (!real || readonly.value || !selected.value.id || authorizationBusy.value) return;
  const id = selected.value.id, key = JSON.stringify(currentApiContext()); authorizationBusy.value = true;
  try { const data = await getActionAuthorizations(id); if (key !== JSON.stringify(currentApiContext()) || id !== selected.value.id || readonly.value) return; authorizationSystem.value = id; authorization.value = data; } catch (e) { if (key === JSON.stringify(currentApiContext()) && id === selected.value.id) apiFail(e); }
  finally { authorizationBusy.value = false; }
}
function toggleAuthorization(action: { id: string; version: string }, checked: boolean) {
  if (!authorization.value) return;
  authorization.value.selected = authorization.value.selected.filter(a => a.id !== action.id);
  if (checked) authorization.value.selected.push({ id: action.id, version: action.version, path: authorization.value.paths[0] ?? '' });
}
function renewAuthorization(action: { id: string; version: string }) {
  const entry = authorization.value?.selected.find(s => s.id === action.id);
  if (entry) entry.version = action.version;
}
function setAuthPath(actionId: string, path: unknown) {
  const row = authorization.value?.selected.find(s => s.id === actionId);
  if (row) row.path = String(path ?? '');
}
async function saveAuthorization() {
  if (!authorization.value || readonly.value || authorizationBusy.value || authorizationSystem.value !== selectedId.value) return;
  if (authorization.value.selected.some(s => authorization.value!.actions.some(a => a.id === s.id && a.version !== s.version))) { message.warning('存在旧版本动作授权，请逐项更新至当前版本后再保存'); return; }
  const id = authorizationSystem.value, key = JSON.stringify(currentApiContext()); authorizationBusy.value = true;
  try { await saveActionAuthorizations(id, { version: authorization.value.version, actions: authorization.value.selected.filter(s => authorization.value!.actions.some(a => a.id === s.id)) }); if (key === JSON.stringify(currentApiContext()) && id === selectedId.value) { authorization.value = null; message.success('动作授权已保存'); } } catch (e) { if (key === JSON.stringify(currentApiContext()) && id === selectedId.value) apiFail(e); }
  finally { authorizationBusy.value = false; }
}
/** 真实读取失败保留错误态，不切换为演示数据。 */
const live = computed(() => real);
const contextKey = () => JSON.stringify(currentApiContext());
watch(contextKey, () => { authorization.value = null; authorizationSystem.value = ''; });
const systemPage = ref(1), systemTotal = ref(0), systemsContext = ref('');
const systemViewport = ref<HTMLElement | null>(null);
const { size: systemSize, mode: systemSizeMode } = useAdaptivePageSize({ container: systemViewport, rowHeight: 56, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40 });
const systemKeyword = ref(''), systemSearch = ref(''), systemsLoading = ref(false), systemsError = ref('');
const errorText = (e: unknown) => isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e);
const isDbEndpoint = (endpoint?: string) => !!endpoint?.startsWith('database://');
const switcherItems = computed<EntitySwitcherItem[]>(() =>
  systems.map((s) => ({
    id: s.id,
    name: s.name,
    group: s.category,
    countText: s.env,
    statusText: s.status,
    statusTone: sysTone(s.status),
  })),
);
function searchSystems() { systemKeyword.value = systemSearch.value.trim(); systemPage.value = 1; }
const filteredSystems = computed(() => systems.filter(s => !systemKeyword.value || [s.name, s.id, s.vendor].some(v => v.toLowerCase().includes(systemKeyword.value.toLowerCase()))));
const systemRows = computed(() => real ? systems : paginate(filteredSystems.value, { page: systemPage.value, size: systemSize.value }).items);
const systemCount = computed(() => real ? systemTotal.value : filteredSystems.value.length);
watch(systemSize, () => { systemPage.value = 1; });
let systemSeq = 0;
async function loadSystems() {
  const seq = ++systemSeq, key = contextKey();
  if (!real) return;
  const contextChanged = systemsContext.value !== key;
  if (contextChanged) { systems.splice(0); systemTotal.value = 0; systemsContext.value = key; }
  systemsLoading.value = false;
  if (selectedId.value && !contextChanged && systems.length) return;
  systemsLoading.value = true; systemsError.value = '';
  try { const result = await queryExtSystems(systemPage.value, systemSize.value, { kw: systemKeyword.value });
    if (seq !== systemSeq || key !== contextKey()) return;
    systems.splice(0, systems.length, ...result.items); systemTotal.value = result.total;
    if (result.page !== systemPage.value) systemPage.value = result.page;
  } catch (e) { if (seq === systemSeq && key === contextKey()) { systemsError.value = errorText(e); systems.splice(0); } }
  finally { if (seq === systemSeq && key === contextKey()) systemsLoading.value = false; }
}
if (real) watch([contextKey, selectedId, systemPage, systemSize, systemKeyword], loadSystems, { immediate: true });
const LOADING: ExtSystem = { id: '', name: '', vendor: '', category: '', endpoint: '', auth: '', authDetail: '', idempotent: false, idemKey: '-', timeoutMs: 0, maxRetry: 0, retry: '', rateLimit: '', owner: '', status: '正常', env: '' };
const realDetail = ref<{ key: string; system: ExtSystem }>();
const selected = computed<ExtSystem>(() => real ? realDetail.value?.key === contextKey() && realDetail.value.system.id === selectedId.value ? realDetail.value.system : LOADING : systems.find((s) => s.id === selectedId.value) ?? LOADING);
const realLinked = ref<{ key: string; sysId: string; items: LinkedActionTypeDto[] } | null>(null);
const detailLoading = ref(false), detailError = ref('');
let linkedSeq = 0;
async function loadLinked(id: string) {
  const seq = ++linkedSeq, key = contextKey(); realLinked.value = null; realDetail.value = undefined;
  detailLoading.value = false; detailError.value = '';
  if (!real || !id) return;
  detailLoading.value = true;
  try { const d = await getExtSystem(id); if (seq !== linkedSeq || key !== contextKey() || selectedId.value !== id) return;
    realLinked.value = { key, sysId: d.id, items: d.actionTypes }; realDetail.value = { key, system: d };
  } catch (e) { if (seq === linkedSeq && key === contextKey() && selectedId.value === id) detailError.value = errorText(e); }
  finally { if (seq === linkedSeq && key === contextKey()) detailLoading.value = false; }
}
if (real) watch([selectedId, contextKey], ([id]) => loadLinked(id ?? ''), { immediate: true });
/** 关联动作：动作类型里 sysId 指向该系统的（名称与动作类型页完全一致） */
const linked = computed<{ id: string; name: string }[]>(() => (live.value
  ? (realLinked.value?.key === contextKey() && realLinked.value.sysId === selected.value.id ? realLinked.value.items : [])
  : ACTION_TYPES.filter((a) => a.sysId === selected.value.id)));
const linkedViewport = ref<HTMLElement | null>(null), linkedPage = ref(1);
const { size: linkedSize } = useAdaptivePageSize({ container: linkedViewport, rowHeight: 38, rowSelector: '.ex-action-link', reserve: 0, min: 1, max: 30 });
watch([selectedId, linkedSize], () => { linkedPage.value = 1; });
const opsOf = (sys: ExtSystem): ExtOp[] => {
  const acts = ACTION_TYPES.filter((a) => a.sysId === sys.id);
  // 草稿动作没有执行过，不产生调用记录
  if (acts.length) return acts.filter((a) => a.status !== '草稿').map((a) => { const [method, path] = a.endpoint.split(' '); return { name: a.name, method, path, samples: samplesOf(a) }; });
  return (sys.usage?.ops ?? []).map((name) => ({ name }));
};
/**
 * 调用记录的对象 / 发起人取自动作执行记录：优先动作中心（mock/actions.ts，结果未知可按 ACT 编号跳去对账），
 * 动作中心未收录的动作类型取动作类型页的执行记录（只取已有结果的，不产生结果未知）。
 * 对象类型 = 动作类型的目标对象；发起人是人，或“规则 R-027 · 确认人 吴佳”（规则只暂存动作，由固定确认人提交；R-021 只告警）。
 */
const ruleActor = (rule: string) => `规则 ${rule} · 确认人 ${RULE_CONFIRMER[rule] ?? '—'}`;
const withType = (type: string, label: string) => (label.includes(type) ? label : `${type} ${label}`);
const fromCenter = (x: ActionRecord): ExtSample => ({
  obj: withType(OBJ_KIND_LABEL[x.objKind], x.objLabel), actor: x.source.ruleId ? ruleActor(x.source.ruleId) : x.initiator,
  runId: x.id, idemKey: x.idemKey, unknown: x.status === '结果未知',
  time: x.log.find((l) => l.text.startsWith('调用'))?.time ?? x.submittedAt,
});
const fromRun = (a: ActionType, x: ActionRun): ExtSample => ({
  obj: withType(a.target, x.objLabel.replace(/^分群 · /, '')), actor: x.ruleId ? ruleActor(x.ruleId) : x.initiator,
  runId: x.id, idemKey: x.idemKey, unknown: false,
});
const DONE = ['成功', '失败', '结果未知', '已对账', '执行中'];
function samplesOf(a: ActionType): ExtSample[] {
  const center = ACTIONS.filter((x) => x.action === a.name && DONE.includes(x.status));
  if (center.length) return center.map(fromCenter);
  return runsOf(a.id).filter((x) => DONE.includes(x.status)).map((x) => fromRun(a, x));
}
const actionCount = (sys: ExtSystem & Pick<ExtSystemDto, 'actionCount'>) => (live.value ? sys.actionCount ?? 0 : ACTION_TYPES.filter((a) => a.sysId === sys.id).length);
const resultText = (r: CallResult) => (r === '结果未知' ? '结果未知 · 待对账' : r);

// 调用记录：本页内可改（重试 / 核对后结果会变）
const overrides = ref<Record<string, Partial<ExtCall>>>({});
const calls = computed(() => (real ? [] : extCalls(selected.value, opsOf(selected.value))).map((c) => ({ ...c, ...overrides.value[c.id] })));
const result = computed({ get: () => q('result') || '全部', set: (v: string) => setQuery({ result: v === '全部' ? undefined : v }) });
const filtered = computed(() => calls.value.filter((c) => result.value === '全部' || c.result === result.value));
const page = ref(1);
const callsViewport = ref<HTMLElement | null>(null);
const { size: callsSize, mode: callsSizeMode } = useAdaptivePageSize({ container: callsViewport, rowHeight: 48, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40 });
watch([selectedId, result, callsSize], () => { page.value = 1; });
const paged = computed(() => (live.value ? { items: realPage.value?.key === contextKey() && realPage.value.sysId === selected.value.id ? realPage.value.items : [] } : paginate(filtered.value, { page: page.value, size: callsSize.value })));
const callTotal = computed(() => (live.value ? realPage.value?.key === contextKey() && realPage.value.sysId === selected.value.id ? realPage.value.total : 0 : filtered.value.length));
/** 真接口：当前系统 × 结果 × 页 的一页调用（counts 也取后台）；seq 防止切换快时旧响应覆盖新的 */
const realPage = ref<(ExtCallPage & { sysId: string; key: string }) | null>(null);
const callsLoading = ref(false);
const callsError = ref('');
const callsTick = ref(0);
let callsSeq = 0;
async function loadCalls() {
  const seq = ++callsSeq, sysId = selectedId.value, key = contextKey();
  callsLoading.value = false; callsError.value = '';
  if (realPage.value?.sysId !== sysId || realPage.value?.key !== key) realPage.value = null;
  if (!real || !sysId || activeTab.value !== 'calls') return;
  callsLoading.value = true;
  try { const r = await listExtCalls(sysId, { result: result.value, page: page.value, size: callsSize.value });
    if (seq !== callsSeq || key !== contextKey() || selectedId.value !== sysId || activeTab.value !== 'calls') return;
    realPage.value = { ...r, sysId, key };
    if (r.page !== page.value) page.value = r.page;
  } catch (e) { if (seq === callsSeq && key === contextKey()) callsError.value = errorText(e); }
  finally { if (seq === callsSeq && key === contextKey()) callsLoading.value = false; }
}
if (real) watch([selectedId, activeTab, contextKey, result, page, callsSize, callsTick], loadCalls, { immediate: true });

const tl = (r: CallResult) => (r === '成功' ? 'tl-normal' : r === '结果未知' ? 'tl-attention' : 'tl-failed');
const cols = fitColumns([
  { title: '时间', key: 'time', width: 160 },
  { title: '动作', dataIndex: 'action', key: 'action', width: 130, ellipsis: true },
  { title: '对象', key: 'target', width: 200, ellipsis: true },
  { title: '发起人', key: 'actor', width: 170, ellipsis: true },
  { title: '幂等键', key: 'idemKey', width: 130, ellipsis: true },
  { title: '耗时', key: 'ms', width: 80, align: 'right' as const },
  { title: '尝试', key: 'attempt', width: 50, align: 'right' as const },
  { title: '响应', key: 'http', width: 60, align: 'right' as const },
  { title: '结果', key: 'result', width: 150 },
  { title: '操作', key: 'op', width: 100 },
]);
const systemColumns = fitColumns([
  { title: '系统编号', dataIndex: 'id', key: 'id', width: 105, ellipsis: true },
  { title: '系统名称', key: 'name', width: 152, ellipsis: true },
  { title: '接入方式', key: 'mode', width: 132 },
  { title: '类别', key: 'category', dataIndex: 'category', width: 74, ellipsis: true },
  { title: '系统地址', key: 'endpoint', width: 185, ellipsis: true },
  { title: '环境', key: 'env', width: 68 },
  { title: '状态', key: 'status', width: 94 },
  { title: '关联动作', key: 'actionCount', width: 80 },
  { title: '负责人', key: 'owner', dataIndex: 'owner', width: 84, ellipsis: true },
  { title: '操作', key: 'op', width: 64 },
]);
const endpointColumns = fitColumns([
  { title: '接口名称', key: 'name', width: 190, ellipsis: true },
  { title: '用途', key: 'purpose', width: 108 },
  { title: '请求地址', key: 'request', width: 250, ellipsis: true },
  { title: '说明', key: 'description', dataIndex: 'description', width: 190, ellipsis: true },
  { title: '关联动作', key: 'linked', width: 180, ellipsis: true },
  { title: '操作', key: 'op', width: 68 },
]);
const endpointActions = (item: HttpEndpoint) => realLinked.value?.items.filter(a => a.httpEndpointId ? a.httpEndpointId === item.id : a.endpoint === `${item.method} ${item.path}`).map(a => a.name).join('、') || '暂无关联动作';

// 调用详情抽屉
/** 真接口：抽屉按 ?call= 取详情（只认当前系统的调用，同 mock） */
const realCall = ref<ExtCall | null>(null);
const callLoading = ref(false), callError = ref('');
let callSeq = 0; const callContext = ref('');
async function loadCall(id: string) {
  const seq = ++callSeq, key = contextKey(); realCall.value = null; callContext.value = key;
  const sysId = selectedId.value; callLoading.value = false; callError.value = '';
  if (!real || !id || !sysId || activeTab.value !== 'calls') return;
  callLoading.value = true;
  try { const c = await getWritebackCall(id); if (seq === callSeq && key === contextKey() && q('call') === id && sysId === selectedId.value) { if (c.sysId !== sysId) callError.value = '该调用不属于当前系统'; else realCall.value = c; } }
  catch (e) { if (seq === callSeq && key === contextKey()) callError.value = errorText(e); }
  finally { if (seq === callSeq && key === contextKey()) callLoading.value = false; }
}
if (real) watch([() => q('call'), selectedId, activeTab, contextKey], ([id]) => loadCall(id), { immediate: true });

const call = computed(() => (live.value
  ? (callContext.value === contextKey() && realCall.value && realCall.value.id === q('call') && realCall.value.sysId === selected.value.id ? realCall.value : null)
  : calls.value.find((c) => c.id === q('call')) ?? null));
const openCall = (id: string) => setQuery({ tab: 'calls', call: id });
const closeCall = () => setQuery({ call: undefined });
const reqBody = (_c: ExtCall) => '未保存原始请求体';
const respBody = (_c: ExtCall) => '未保存原始响应体；请查看返回信息和已记录的 HTTP 状态';

const confirm = useConfirmStore();
/** 写回调用结果未知：不在本页重试，到动作中心按执行记录对账 */
const reconcileLink = (c: ExtCall) => ({ path: '/use/ops/actions', query: { tab: 'unknown', act: c.runId } });
async function markChecked(c: ExtCall) {
  if (readonly.value) return;
  const key = contextKey(), sysId = selected.value.id;
  const current = () => !readonly.value && key === contextKey() && sysId === selected.value.id;
  const ok = await confirm.ask({
    title: '人工核对结果', target: `${c.action} · ${c.target}`, okText: '确认对方已处理', tag: '结果未知 · 待对账',
    fields: [{ label: '系统', value: `${selected.value.name}（${selected.value.vendor}）` }, { label: '原调用', value: `${c.id} · ${c.time}` }],
    impact: `${selected.value.name} 不支持幂等，从不重试。请先在对方系统确认这条请求已处理，再标记为成功；没处理的话请重新发起动作。`,
  });
  if (!ok || !current()) return;
  if (real) {
    try { const saved = await markWritebackChecked(c.id); if (!current()) return; realCall.value = saved; } catch (e) { if (current()) apiFail(e); return; }
    callsTick.value += 1;
    message.success('已标记为成功');
    return;
  }
  overrides.value[c.id] = { result: '成功', msg: '人工核对：对方已处理（王敏 16:30 标记）' };
  message.success('已标记为成功');
}

const testUnavailable = '真实连接测试未启用';
const testing = ref(false);
const probe = ref<{ version: number; endpoint: string; probePath: string | null } | null>(null);
const probeSystem = ref(''), probeBusy = ref(false);
watch([contextKey, () => selected.value.id], () => { probe.value = null; probeSystem.value = ''; });
async function openProbe() {
  if (!real || readonly.value || probeBusy.value || !selected.value.id) return;
  const key = contextKey(), id = selected.value.id;
  probeBusy.value = true;
  try {
    const result = await integrationApi.get<{ version: number; endpoint: string; probePath: string | null }>(`/ext-systems/${encodeURIComponent(id)}/probe-config`);
    if (key === contextKey() && id === selected.value.id) { probeSystem.value = id; probe.value = result; }
  } catch (e) { if (key === contextKey()) apiFail(e); }
  finally { probeBusy.value = false; }
}
async function saveProbe() {
  if (!probe.value || probeBusy.value || readonly.value) return;
  const key = contextKey(), id = probeSystem.value, path = probe.value.probePath?.trim() || null;
  if (path && (!/^\/(?!\/)[^?#\\\s]*$/.test(path) || path.split('/').some(part => part === '.' || part === '..'))) { message.error('探测路径须为不含查询参数、片段或点段的同源绝对路径'); return; }
  probeBusy.value = true;
  try {
    await integrationApi.put(`/ext-systems/${encodeURIComponent(id)}/probe-config`, { version: probe.value.version, probePath: path });
    if (key === contextKey() && id === selected.value.id) { probe.value = null; message.success('探测路径已保存'); }
  } catch (e) { if (key === contextKey()) apiFail(e); }
  finally { probeBusy.value = false; }
}
async function testCall() {
  if (!real || readonly.value || testing.value || !selected.value.id) return;
  const key = contextKey(), id = selected.value.id;
  const ok = await confirm.ask({ title: '测试调用', target: selected.value.name, okText: '开始探测', impact: '仅请求已配置的只读探测接口；结果和耗时会保存到最近调用。需先配置探测路径并获得网络授权。' });
  if (!ok || key !== contextKey() || id !== selected.value.id || readonly.value) return;
  testing.value = true;
  try {
    const result = await testExtSystem(id);
    if (key !== contextKey() || id !== selected.value.id) return;
    callsTick.value += 1;
    if (result.result === '成功') message.success(result.msg);
    else message.error(result.msg);
  } catch (e) { apiFail(e); }
  finally { testing.value = false; }
}

const endpointSet = ref<HttpEndpointSet | null>(null);
const endpointRows = ref<HttpEndpoint[]>([]), endpointTotal = ref(0), endpointPage = ref(1);
const endpointSearch = ref(''), endpointKeyword = ref('');
const endpointPurpose = ref<'' | HttpEndpoint['purpose']>('');
const endpointLoading = ref(false), endpointError = ref(''), endpointConflict = ref(false);
const endpointScope = ref('');
const endpointViewport = ref<HTMLElement | null>(null);
const { size: endpointSize, mode: endpointSizeMode } = useAdaptivePageSize({ container: endpointViewport, rowHeight: 56, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40 });
function searchEndpoints() { endpointKeyword.value = endpointSearch.value.trim(); endpointPage.value = 1; }
watch([selectedId, endpointKeyword, endpointPurpose, endpointSize], () => { endpointPage.value = 1; });
const endpointEdit = ref<HttpEndpoint | null>(null);
const endpointOldId = ref('');
const endpointBusy = ref(false);
const endpointEditSystem = ref(''), endpointEditContext = ref('');
const endpointParamCatalog = ref<{ api: string; name: string }[]>([]);
const endpointObjectFieldCatalog = ref<{ api: string; name: string }[]>([]);
const endpointMappingEditor = ref<{ validate: () => boolean } | null>(null);
const staticMetaApi = apiClient('static');
interface CapabilitySnapshot {
  objects?: { name: string; properties?: { api: string; name: string }[] }[];
  actions?: { name: string; params?: { api: string; name: string }[] }[];
}
let endpointSeq = 0;
async function loadEndpoints() {
  const id = selectedId.value, key = contextKey(), seq = ++endpointSeq;
  endpointLoading.value = false; endpointError.value = '';
  const scope = `${key}:${id}`;
  if (endpointScope.value !== scope) { endpointRows.value = []; endpointTotal.value = 0; endpointScope.value = scope; }
  if (!real || !id || activeTab.value !== 'endpoints' || !selected.value.id || selected.value.endpoint.startsWith('database://')) return;
  endpointLoading.value = true;
  try {
    const data = await queryHttpEndpoints(id, { page: endpointPage.value, size: endpointSize.value, kw: endpointKeyword.value, purpose: endpointPurpose.value || undefined });
    if (seq !== endpointSeq || id !== selectedId.value || key !== contextKey() || activeTab.value !== 'endpoints') return;
    endpointRows.value = data.items; endpointTotal.value = data.total;
    if (data.page !== endpointPage.value) endpointPage.value = data.page;
  } catch (e) { if (seq === endpointSeq && key === contextKey()) endpointError.value = errorText(e); }
  finally { if (seq === endpointSeq && key === contextKey()) endpointLoading.value = false; }
}
watch([selectedId, () => selected.value.id, activeTab, contextKey, endpointPage, endpointSize, endpointKeyword, endpointPurpose], loadEndpoints, { immediate: true });
let endpointEditSeq = 0;
watch([selectedId, contextKey], () => {
  ++endpointEditSeq; endpointSet.value = null; endpointEdit.value = null; endpointBusy.value = false;
  endpointEditSystem.value = ''; endpointEditContext.value = ''; endpointConflict.value = false;
  endpointSearch.value = ''; endpointKeyword.value = ''; endpointPurpose.value = ''; endpointPage.value = 1;
  authorization.value = null; databaseBindingOpen.value = false;
});
async function editEndpoint(row?: HttpEndpoint) {
  const id = selectedId.value, key = contextKey();
  if (!real || readonly.value || !id || endpointBusy.value) return;
  const seq = ++endpointEditSeq;
  endpointBusy.value = true;
  try {
    const [full, caps] = await Promise.all([
      getHttpEndpoints(id),
      staticMetaApi.get<CapabilitySnapshot>('/meta/capabilities').catch(() => null),
    ]);
    if (seq !== endpointEditSeq || id !== selectedId.value || key !== contextKey() || readonly.value) return;
    const current = row ? full.endpoints.find(item => item.id === row.id) : undefined;
    if (row && !current) { message.warning('该接口已被删除，请刷新接口列表'); await loadEndpoints(); return; }
    if (!row && full.endpoints.length >= 32) { message.warning('每个系统最多配置 32 个接口'); return; }
    endpointSet.value = JSON.parse(JSON.stringify(full));
    endpointEditSystem.value = id; endpointEditContext.value = key; endpointConflict.value = false;
    endpointOldId.value = row?.id ?? '';
    let nextId = createDefinitionCode('endpoint');
    while (full.endpoints.some(x => x.id === nextId)) nextId = createDefinitionCode('endpoint');
    endpointEdit.value = current ? JSON.parse(JSON.stringify(current)) : { id: nextId, name: '', description: '', purpose: 'action', method: 'POST', path: '', httpMapping: null };

    const paramMap = new Map<string, string>();
    for (const act of caps?.actions ?? []) {
      for (const p of act.params ?? []) {
        if (!p.api) continue;
        const label = `${act.name} · ${p.name}`;
        paramMap.set(p.api, paramMap.has(p.api) && paramMap.get(p.api) !== label ? p.name : label);
      }
    }
    for (const raw of (endpointEdit.value?.httpMapping?.request ?? []).map((r: any) => r.source)) {
      if (typeof raw === 'string' && raw.startsWith('params.')) {
        const k = raw.slice(7);
        if (k && !paramMap.has(k)) paramMap.set(k, k);
      }
    }
    endpointParamCatalog.value = [...paramMap.entries()].map(([api, name]) => ({ api, name }));

    const fieldMap = new Map<string, string>();
    for (const obj of caps?.objects ?? []) {
      for (const prop of obj.properties ?? []) {
        if (!prop.api) continue;
        const label = `${obj.name} · ${prop.name}`;
        fieldMap.set(prop.api, fieldMap.has(prop.api) && fieldMap.get(prop.api) !== label ? prop.name : label);
      }
    }
    for (const raw of (endpointEdit.value?.httpMapping?.request ?? []).map((r: any) => r.source)) {
      if (typeof raw === 'string' && raw.startsWith('object.')) {
        const k = raw.slice(7);
        if (k && !fieldMap.has(k)) fieldMap.set(k, k);
      }
    }
    endpointObjectFieldCatalog.value = [...fieldMap.entries()].map(([api, name]) => ({ api, name }));
  } catch (e) { if (seq === endpointEditSeq && key === contextKey()) apiFail(e); }
  finally { if (seq === endpointEditSeq && key === contextKey()) endpointBusy.value = false; }
}
async function persistEndpoint(remove = false) {
  const row = endpointEdit.value, set = endpointSet.value, id = endpointEditSystem.value, key = endpointEditContext.value, seq = endpointEditSeq;
  const current = () => seq === endpointEditSeq && key === contextKey() && id === selectedId.value && !readonly.value;
  if (!row || !set || endpointBusy.value || endpointConflict.value || !current()) return;
  if (!remove && !endpointOldId.value && (!/^[a-z][a-z0-9_]{0,63}$/.test(row.id) || set.endpoints.some(x => x.id === row.id))) {
    let nextId = createDefinitionCode('endpoint');
    while (set.endpoints.some(x => x.id === nextId)) nextId = createDefinitionCode('endpoint');
    row.id = nextId;
  }
  if (!remove && (!row.name.trim() || !/^\/(?!\/)[^?#\s]*$/.test(row.path))) { message.warning('请填写接口名称和以 / 开头的相对路径'); return; }
  if (!remove && row.purpose === 'action' && endpointMappingEditor.value && !endpointMappingEditor.value.validate()) { message.warning('请完善请求和响应字段映射'); return; }
  const endpoints = set.endpoints.filter(x => x.id !== endpointOldId.value);
  if (!remove) endpoints.push({ ...row, name: row.name.trim(), httpMapping: row.purpose === 'probe' ? null : row.httpMapping });
  endpointBusy.value = true;
  try { await saveHttpEndpoints(id, { version: set.version, endpoints }); if (current()) { endpointSet.value = null; endpointEdit.value = null; message.success('接口配置已保存'); await loadEndpoints(); await loadLinked(id); } }
  catch (e) { if (current()) { if (isApiError(e) && e.status === 409) endpointConflict.value = true; apiFail(e); } }
  finally { if (seq === endpointEditSeq && key === contextKey()) endpointBusy.value = false; }
}

// 新建 / 编辑外部系统（?edit=EXT-WMS / ?edit=new）
const databaseBindingOpen = ref(false);
const CATEGORIES = ['CRM', 'ERP', 'OMS', 'WMS', 'SMS', '物流', '通知', '渠道', '审批', 'Webhook', '数据库写回'];
const AUTHS = ['OAuth 2.0（客户端凭证）', 'AppID + AppSecret（OpenAPI）', 'mTLS + 服务令牌', 'API Key + HMAC 签名', 'AccessKey（RAM 子账号）', 'Token（服务账号）', 'CorpID + Secret', 'AppID + 签名', '无需授权'];
const OWNERS = ['王敏', '陈立军', '何静', '刘婷', '孙浩然', '吴佳'];
const blank = (): ExtSystem => ({
  id: '', name: '', vendor: '', category: 'ERP', endpoint: 'https://', auth: AUTHS[0], authDetail: '', idempotent: true, idemKey: 'X-Idempotency-Key',
  timeoutMs: 5000, maxRetry: 3, retry: '', rateLimit: '10 次/秒', owner: real ? auth.user?.name || auth.user?.account || '' : OWNERS[0], status: '正常', env: '生产',
});
const editKey = computed(() => q('edit'));
const editingRecord = ref<{ key: string; item: ExtSystem }>();
const editing = computed(() => editKey.value === 'new' ? null : real ? editingRecord.value?.key === contextKey() && editingRecord.value.item.id === editKey.value ? editingRecord.value.item : null : systems.find((s) => s.id === editKey.value) ?? null);
const form = reactive<ExtSystem>(blank());
watch(() => form.endpoint, value => { if (value.startsWith('database://')) { form.category = '数据库写回'; form.auth = '无需授权'; } }, { immediate: true });
const ownerOptions = computed(() => [...new Set([auth.user?.name || auth.user?.account || '', form.owner, ...(real ? systems.map(s => s.owner) : OWNERS)].filter(Boolean))].map(value => ({ value, label: value })));
interface ServerProtocolState {
  protocol: ConnectorProtocol;
  dataBoundary: ConnectorDataBoundary;
  protocolConfig: Record<string, unknown>;
  networkAllowlist: string[];
  hasSecret: boolean;
}

type ServerExtSystemWithProtocol = ExtSystem & {
  protocol?: ConnectorProtocol;
  dataBoundary?: ConnectorDataBoundary;
  protocolConfig?: Record<string, unknown>;
  networkAllowlist?: string[];
  hasSecret?: boolean;
};

const DEFAULT_PROTO_STATE = (): ServerProtocolState => ({
  protocol: 'http_rest',
  dataBoundary: 'internal_only',
  protocolConfig: {},
  networkAllowlist: [],
  hasSecret: false,
});

// Mock-only in-memory protocol state (real mode ALWAYS hydrates from backend ExtSystemOut / ExtSystemDetailOut).
const mockProtocolMap = reactive<Record<string, ServerProtocolState>>({});

function extractServerProtocolState(sys?: ExtSystem | null): ServerProtocolState {
  if (!sys?.id) return DEFAULT_PROTO_STATE();
  if (!real && mockProtocolMap[sys.id]) return mockProtocolMap[sys.id];
  const raw = sys as ServerExtSystemWithProtocol;
  const proto = raw.protocol && ['http_rest', 'mcp_client', 'message_queue', 'knowledge_graph'].includes(raw.protocol)
    ? raw.protocol
    : 'http_rest';
  const boundary: ConnectorDataBoundary = raw.dataBoundary === 'external_cloud' ? 'external_cloud' : 'internal_only';
  const cfg = raw.protocolConfig && typeof raw.protocolConfig === 'object' && !Array.isArray(raw.protocolConfig)
    ? raw.protocolConfig
    : {};
  const allowlist = Array.isArray(raw.networkAllowlist)
    ? raw.networkAllowlist.filter((x): x is string => typeof x === 'string')
    : [];
  return {
    protocol: proto,
    dataBoundary: boundary,
    protocolConfig: cfg,
    networkAllowlist: allowlist,
    hasSecret: !!raw.hasSecret,
  };
}

const formProtocol = ref<ConnectorProtocol>('http_rest');
const formDataBoundary = ref<ConnectorDataBoundary>('internal_only');
interface EditProtocolDraft {
  defaultTimeoutMs: number | null;
  authHeader: string;
  oauthTokenUrl: string;
  oauthClientId: string;
  oauthScope: string;
  mcpTransport: 'streamable_http' | 'sse';
  mcpProtocolVersion: string;
  mqBrokerKind: string;
  mqBrokerUrl: string;
  mqDefaultTopic: string;
  mqRoutingKey: string;
  mqConsumerGroup: string;
  kgEngine: 'neo4j' | 'nebulagraph' | 'sparql' | 'graphrag_http';
  kgDialect: 'cypher' | 'ngql' | 'sparql' | 'graphrag_http';
  kgDatabase: string;
  kgSpace: string;
  kgMaxHops: number;
  kgLimit: number;
  headers: { key: string; value: string }[];
  allowlist: string[];
}
const blankProtocolDraft = (): EditProtocolDraft => ({
  defaultTimeoutMs: null,
  authHeader: 'Authorization',
  oauthTokenUrl: '',
  oauthClientId: '',
  oauthScope: '',
  mcpTransport: 'streamable_http',
  mcpProtocolVersion: '2025-03-26',
  mqBrokerKind: 'kafka',
  mqBrokerUrl: '',
  mqDefaultTopic: '',
  mqRoutingKey: '',
  mqConsumerGroup: '',
  kgEngine: 'neo4j',
  kgDialect: 'cypher',
  kgDatabase: 'neo4j',
  kgSpace: '',
  kgMaxHops: 3,
  kgLimit: 50,
  headers: [],
  allowlist: [],
});
const protocolDraft = reactive<EditProtocolDraft>(blankProtocolDraft());
const editDraftHeaderKey = ref('');
const editDraftHeaderVal = ref('');
const editDraftCidr = ref('');

const KG_ENGINE_OPTIONS = [
  { value: 'neo4j', label: 'Neo4j' },
  { value: 'nebulagraph', label: 'NebulaGraph' },
  { value: 'sparql', label: 'SPARQL Endpoint' },
  { value: 'graphrag_http', label: 'GraphRAG HTTP' },
];
const KG_DIALECT_SHORT_OPTIONS = [
  { value: 'cypher', label: 'Cypher' },
  { value: 'ngql', label: 'nGQL' },
  { value: 'sparql', label: 'SPARQL' },
  { value: 'graphrag_http', label: 'GraphRAG HTTP' },
];
const ENGINE_TO_DIALECT: Record<EditProtocolDraft['kgEngine'], EditProtocolDraft['kgDialect']> = {
  neo4j: 'cypher',
  nebulagraph: 'ngql',
  sparql: 'sparql',
  graphrag_http: 'graphrag_http',
};
const DIALECT_TO_ENGINE: Record<EditProtocolDraft['kgDialect'], EditProtocolDraft['kgEngine']> = {
  cypher: 'neo4j',
  ngql: 'nebulagraph',
  sparql: 'sparql',
  graphrag_http: 'graphrag_http',
};

function onEditKgEngineChange(val: unknown) {
  const engine = String(val || 'neo4j') as EditProtocolDraft['kgEngine'];
  protocolDraft.kgEngine = engine;
  protocolDraft.kgDialect = ENGINE_TO_DIALECT[engine] ?? 'cypher';
}

function onEditKgDialectChange(val: unknown) {
  const dialect = String(val || 'cypher') as EditProtocolDraft['kgDialect'];
  protocolDraft.kgDialect = dialect;
  protocolDraft.kgEngine = DIALECT_TO_ENGINE[dialect] ?? 'neo4j';
}

function hydrateProtocolDraft(state: ServerProtocolState) {
  const cfg = state.protocolConfig || {};
  const o2 = (cfg.oauth2 && typeof cfg.oauth2 === 'object' ? cfg.oauth2 : {}) as Record<string, unknown>;
  const hdrs = (cfg.headers && typeof cfg.headers === 'object' ? cfg.headers : {}) as Record<string, unknown>;
  const rawDialect = String(cfg.kgDialect || 'cypher') as EditProtocolDraft['kgDialect'];
  const dialect: EditProtocolDraft['kgDialect'] = ['cypher', 'ngql', 'sparql', 'graphrag_http'].includes(rawDialect) ? rawDialect : 'cypher';
  const rawEngine = String(cfg.kgEngine || DIALECT_TO_ENGINE[dialect]) as EditProtocolDraft['kgEngine'];
  const engine: EditProtocolDraft['kgEngine'] = ['neo4j', 'nebulagraph', 'sparql', 'graphrag_http'].includes(rawEngine)
    ? rawEngine
    : DIALECT_TO_ENGINE[dialect];
  Object.assign(protocolDraft, {
    defaultTimeoutMs: typeof cfg.defaultTimeoutMs === 'number' && cfg.defaultTimeoutMs > 0 ? cfg.defaultTimeoutMs : null,
    authHeader: String(cfg.authHeader || 'Authorization'),
    oauthTokenUrl: String(o2.tokenUrl || ''),
    oauthClientId: String(o2.clientId || ''),
    oauthScope: String(o2.scope || ''),
    mcpTransport: cfg.transport === 'sse' ? 'sse' : 'streamable_http',
    mcpProtocolVersion: String(cfg.protocolVersion || '2025-03-26'),
    mqBrokerKind: String(cfg.brokerKind || 'kafka'),
    mqBrokerUrl: String(cfg.brokerUrl || ''),
    mqDefaultTopic: String(cfg.defaultTopic || ''),
    mqRoutingKey: String(cfg.routingKey || ''),
    mqConsumerGroup: String(cfg.consumerGroup || ''),
    kgEngine: engine,
    kgDialect: dialect,
    kgDatabase: String(cfg.database || 'neo4j'),
    kgSpace: String(cfg.space || ''),
    kgMaxHops: Number(cfg.maxHops) || 3,
    kgLimit: Number(cfg.limit) || 50,
    headers: Object.entries(hdrs).map(([key, value]) => ({ key, value: String(value ?? '') })),
    allowlist: [...state.networkAllowlist],
  });
  editDraftHeaderKey.value = '';
  editDraftHeaderVal.value = '';
  editDraftCidr.value = '';
}

function addEditProtoHeader() {
  const k = editDraftHeaderKey.value.trim();
  const v = editDraftHeaderVal.value.trim();
  if (!k) return;
  const idx = protocolDraft.headers.findIndex(h => h.key.toLowerCase() === k.toLowerCase());
  if (idx >= 0) protocolDraft.headers[idx] = { key: k, value: v };
  else protocolDraft.headers.push({ key: k, value: v });
  editDraftHeaderKey.value = '';
  editDraftHeaderVal.value = '';
}

function addEditProtoCidr() {
  const c = editDraftCidr.value.trim();
  if (!c) return;
  if (!protocolDraft.allowlist.includes(c)) protocolDraft.allowlist.push(c);
  editDraftCidr.value = '';
}

function buildEditProtocolConfig(protocol: ConnectorProtocol): { protocolConfig: Record<string, unknown>; networkAllowlist: string[] } {
  const headersMap: Record<string, string> = {};
  for (const h of protocolDraft.headers) {
    if (h.key.trim()) headersMap[h.key.trim()] = h.value;
  }
  const cfg: Record<string, unknown> = {};
  if (Object.keys(headersMap).length) cfg.headers = headersMap;
  if (protocol === 'http_rest') {
    if (protocolDraft.authHeader.trim()) cfg.authHeader = protocolDraft.authHeader.trim();
    if (protocolDraft.defaultTimeoutMs && protocolDraft.defaultTimeoutMs >= 1000) {
      cfg.defaultTimeoutMs = protocolDraft.defaultTimeoutMs;
    }
    if (protocolDraft.oauthTokenUrl.trim() || protocolDraft.oauthClientId.trim()) {
      cfg.oauth2 = {
        tokenUrl: protocolDraft.oauthTokenUrl.trim(),
        clientId: protocolDraft.oauthClientId.trim(),
        ...(protocolDraft.oauthScope.trim() ? { scope: protocolDraft.oauthScope.trim() } : {}),
      };
    }
  } else if (protocol === 'mcp_client') {
    cfg.transport = protocolDraft.mcpTransport;
    cfg.protocolVersion = protocolDraft.mcpProtocolVersion.trim() || '2025-03-26';
    if (protocolDraft.authHeader.trim()) cfg.authHeader = protocolDraft.authHeader.trim();
  } else if (protocol === 'message_queue') {
    cfg.brokerKind = protocolDraft.mqBrokerKind;
    if (protocolDraft.mqBrokerUrl.trim()) cfg.brokerUrl = protocolDraft.mqBrokerUrl.trim();
    if (protocolDraft.mqDefaultTopic.trim()) cfg.defaultTopic = protocolDraft.mqDefaultTopic.trim();
    if (protocolDraft.mqRoutingKey.trim()) cfg.routingKey = protocolDraft.mqRoutingKey.trim();
    if (protocolDraft.mqConsumerGroup.trim()) cfg.consumerGroup = protocolDraft.mqConsumerGroup.trim();
  } else if (protocol === 'knowledge_graph') {
    cfg.kgEngine = protocolDraft.kgEngine;
    cfg.kgDialect = protocolDraft.kgDialect;
    cfg.readOnly = true;
    if (protocolDraft.kgDialect === 'ngql') {
      if (protocolDraft.kgSpace.trim()) cfg.space = protocolDraft.kgSpace.trim();
    } else if (protocolDraft.kgDatabase.trim()) {
      cfg.database = protocolDraft.kgDatabase.trim();
    } else if (protocolDraft.kgDialect === 'cypher') {
      cfg.database = 'neo4j';
    }
    cfg.maxHops = protocolDraft.kgMaxHops;
    cfg.limit = protocolDraft.kgLimit;
  }
  return {
    protocolConfig: cfg,
    networkAllowlist: [...protocolDraft.allowlist],
  };
}

const isOauthSelected = computed(() => form.auth.startsWith('OAuth 2.0') || !!protocolDraft.oauthTokenUrl.trim() || !!protocolDraft.oauthClientId.trim());
const endpointPlaceholder = computed(() => {
  if (formProtocol.value === 'mcp_client') return 'https://mcp.example.com/mcp';
  if (formProtocol.value === 'message_queue') {
    if (protocolDraft.mqBrokerKind === 'rabbitmq') return 'amqp://broker.internal:5672';
    if (protocolDraft.mqBrokerKind === 'redis_streams') return 'redis://redis.internal:6379/0';
    if (protocolDraft.mqBrokerKind === 'http_bridge') return 'https://mq-proxy.internal/api';
    return 'kafka://broker1.internal:9092,broker2.internal:9092';
  }
  if (formProtocol.value === 'knowledge_graph') {
    if (protocolDraft.kgDialect === 'sparql') return 'https://kg.internal/sparql';
    return 'http://neo4j.internal:7474';
  }
  return 'https://api.example.com';
});

function resolveEffectiveEndpoint(): string {
  const raw = form.endpoint.trim();
  if (formProtocol.value === 'message_queue' && (raw === 'https://' || !raw) && protocolDraft.mqBrokerUrl.trim()) {
    const broker = protocolDraft.mqBrokerUrl.trim();
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(broker)) return broker;
    if (protocolDraft.mqBrokerKind === 'rabbitmq') return `amqp://${broker}`;
    if (protocolDraft.mqBrokerKind === 'redis_streams') return `redis://${broker}`;
    if (protocolDraft.mqBrokerKind === 'http_bridge') return `https://${broker}`;
    return `kafka://${broker}`;
  }
  return raw;
}

const editSnapshot = () => JSON.stringify({
  form,
  protocol: formProtocol.value,
  dataBoundary: formDataBoundary.value,
  protocolDraft,
  editDraftHeaderKey: editDraftHeaderKey.value,
  editDraftHeaderVal: editDraftHeaderVal.value,
  editDraftCidr: editDraftCidr.value,
});
const formSnap = ref('');
let editSeq = 0;
watch([editKey, contextKey], async ([k, key]) => {
  const seq = ++editSeq; editingRecord.value = undefined;
  if (!k) return;
  Object.assign(form, blank());
  formProtocol.value = 'http_rest';
  formDataBoundary.value = 'internal_only';
  hydrateProtocolDraft(DEFAULT_PROTO_STATE());
  formSnap.value = editSnapshot();
  if (real && k !== 'new') {
    try { const item = await getExtSystem(k); if (seq !== editSeq || key !== contextKey() || k !== editKey.value) return;
      editingRecord.value = { key, item };
      Object.assign(form, item);
      const serverState = extractServerProtocolState(item);
      formProtocol.value = serverState.protocol;
      formDataBoundary.value = serverState.dataBoundary;
      hydrateProtocolDraft(serverState);
      formSnap.value = editSnapshot();
    } catch (e) { if (seq === editSeq && key === contextKey()) apiFail(e); }
    return;
  }
  const rec = k === 'new' ? null : editing.value;
  Object.assign(form, rec ? JSON.parse(JSON.stringify(rec)) : blank());
  const serverState = rec ? extractServerProtocolState(rec) : DEFAULT_PROTO_STATE();
  formProtocol.value = serverState.protocol;
  formDataBoundary.value = serverState.dataBoundary;
  hydrateProtocolDraft(serverState);
  formSnap.value = editSnapshot();
}, { immediate: true });

const formDirty = computed(() => !!editKey.value && editSnapshot() !== formSnap.value);
useUnsavedGuard(formDirty);
const retryText = (f: ExtSystem) => (f.idempotent && f.maxRetry
  ? `外部明确失败时最多 ${f.maxRetry} 次；超时不重试，标记结果未知`
  : '不重试：外部明确失败转人工；超时标记结果未知，人工对账');
watch(() => form.idempotent, (v) => { if (!v) form.maxRetry = 0; });
const ALLOWED_NON_HTTP_PROTOCOLS = new Set(['redis:', 'rediss:', 'amqp:', 'amqps:', 'kafka:', 'bolt:', 'bolt+s:']);

function validateSystemEndpoint(endpoint: string): string | null {
  if (/^database:\/\/[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(endpoint)) return null;
  if (/^kafka:\/\//i.test(endpoint)) {
    if (!/^kafka:\/\/[A-Za-z0-9._-]+(?::\d{1,5})?(?:,[A-Za-z0-9._-]+(?::\d{1,5})?)*(\/[^\s?#\\]*)?$/i.test(endpoint)) {
      return 'Kafka 地址格式无效，示例：kafka://broker1:9092,broker2:9092';
    }
    return null;
  }
  try {
    const url = new URL(endpoint);
    if (/[\s\\]/.test(endpoint) || !url.hostname || url.port === '0') {
      return '系统地址格式无效，请检查协议、主机与端口';
    }
    if (url.protocol === 'http:' || url.protocol === 'https:') {
      if (url.username || url.password || /^https?:\/\/[^/]*@/i.test(endpoint)) {
        return '系统地址不能包含用户名或密码，请使用认证配置';
      }
      if (endpoint.includes('?') || endpoint.includes('#')) {
        return '系统地址暂不支持查询参数或片段，请在接口中配置请求参数';
      }
      const rawPath = endpoint.match(/^https?:\/\/[^/]+(\/.*)?$/i)?.[1] ?? '';
      if (rawPath && (!/^\/(?:[A-Za-z0-9_~.!$&'()*+,;=:@-]+(?:\/[A-Za-z0-9_~.!$&'()*+,;=:@-]+)*\/?)?$/.test(rawPath) || rawPath.split('/').some(part => part === '.' || part === '..'))) {
        return '基础路径格式无效，请使用如 /api 的规范路径';
      }
      return null;
    }
    if (ALLOWED_NON_HTTP_PROTOCOLS.has(url.protocol)) {
      if (url.username || url.password) {
        return '连接地址请勿明文携带用户名或密码，请在协议配置中托管密钥';
      }
      return null;
    }
    return '系统地址仅支持 http/https/database/redis/rediss/amqp/amqps/kafka/bolt/bolt+s 协议';
  } catch {
    return '系统地址格式无效，支持 http/https/database/redis/amqp/kafka/bolt 等协议';
  }
}

const formErrors = computed(() => {
  const e: string[] = [];
  if (!form.name.trim()) e.push('请填写系统名称');
  else if (systems.some((s) => s.name === form.name.trim() && s.id !== editing.value?.id)) e.push('系统名称已存在');
  if (!form.vendor.trim()) e.push('请填写供应商');
  const endpointErr = validateSystemEndpoint(resolveEffectiveEndpoint());
  if (endpointErr) e.push(endpointErr);
  if (form.idempotent && !form.idemKey.trim()) e.push('支持幂等时需填写幂等键');
  if (!(form.timeoutMs >= 1000 && form.timeoutMs <= 60000)) e.push('超时需在 1～60 秒之间');
  return e;
});
const usedBy = computed<{ name: string }[]>(() => {
  if (!editing.value) return [];
  if (live.value) return realLinked.value?.sysId === editing.value.id ? realLinked.value.items : [];
  return ACTION_TYPES.filter((a) => a.sysId === editing.value!.id);
});
const openEdit = (id: string) => setQuery({ edit: id, ...(id !== 'new' ? { sys: id } : {}), call: undefined });
async function closeEdit() {
  if (savingEdit.value) return;
  if (formDirty.value && !(await confirmDiscard())) return;
  formSnap.value = editSnapshot();
  setQuery({ edit: undefined });
}
const savingEdit = ref(false);
async function saveEdit() {
  if (savingEdit.value) return;
  // Zero-drop: commit any pending inline header / CIDR drafts before validating & saving
  addEditProtoHeader();
  addEditProtoCidr();
  const effectiveEndpoint = resolveEffectiveEndpoint();
  if (effectiveEndpoint && effectiveEndpoint !== form.endpoint.trim()) {
    form.endpoint = effectiveEndpoint;
  }
  savingEdit.value = true;
  try {
  if (readonly.value || real && editKey.value !== 'new' && !editing.value) return;
  const key = contextKey(), seq = editSeq;
  const current = () => !readonly.value && key === contextKey() && seq === editSeq;
  const isNew = real ? editKey.value === 'new' : !editing.value;
  const before = editing.value;
  const beforeProto = before ? extractServerProtocolState(before) : DEFAULT_PROTO_STATE();
  const builtProto = buildEditProtocolConfig(formProtocol.value);
  const diff = before ? (['name', 'endpoint', 'auth', 'timeoutMs', 'maxRetry', 'rateLimit', 'owner', 'status', 'idempotent'] as const)
    .filter((k) => before[k] !== form[k]).map((k) => ({ label: ({ name: '名称', endpoint: '接口地址', auth: '认证方式', timeoutMs: '超时', maxRetry: '最多重试', rateLimit: '限流', owner: '负责人', status: '状态', idempotent: '幂等' } as Record<string, string>)[k], value: `${String(before[k])} → ${String(form[k])}` })) : [];
  if (before && !isDbEndpoint(form.endpoint)) {
    if (beforeProto.protocol !== formProtocol.value) {
      diff.push({ label: '连接器协议', value: `${protocolLabel(beforeProto.protocol)} → ${protocolLabel(formProtocol.value)}` });
    }
    if (beforeProto.dataBoundary !== formDataBoundary.value) {
      const boundaryLabel = (b: ConnectorDataBoundary) => (b === 'external_cloud' ? '外网云端（自动脱敏）' : '本地 / 内网');
      diff.push({ label: '数据边界', value: `${boundaryLabel(beforeProto.dataBoundary)} → ${boundaryLabel(formDataBoundary.value)}` });
    }
    if (
      JSON.stringify(beforeProto.protocolConfig ?? {}) !== JSON.stringify(builtProto.protocolConfig)
      || JSON.stringify(beforeProto.networkAllowlist ?? []) !== JSON.stringify(builtProto.networkAllowlist)
    ) {
      diff.push({ label: '协议参数', value: '已更新连接器协议参数' });
    }
  }
  const ok = await confirm.ask({
    title: isNew ? '新建外部系统' : '保存外部系统配置', target: `${form.name || '未命名'}（${form.vendor || '—'}）`, okText: '保存',
    fields: isNew
      ? [
          { label: '接口地址', value: form.endpoint },
          ...(!isDbEndpoint(form.endpoint) ? [{ label: '连接器协议', value: protocolLabel(formProtocol.value) }] : []),
          { label: '环境', value: form.env },
          { label: '负责人', value: form.owner },
        ]
      : diff.length ? diff : [{ label: '修改', value: '无变化' }],
    impact: (isNew ? (form.auth === '无需授权' ? '保存后可在动作类型的“写回目标”里选择该系统。' : '保存后可在动作类型的“写回目标”里选择该系统；凭证由负责人在密钥库录入，界面不回显。')
      : usedBy.value.length ? `影响 ${usedBy.value.length} 个动作类型（${usedBy.value.map((a) => a.name).join('、')}）的后续写回。` : '没有动作类型写回该系统，保存后立即生效。')
      + (before?.auth === '无需授权' && form.auth !== '无需授权' ? ' 如适配器已配置令牌，后续调用将重新发送该令牌。' : ''),
    blocked: formErrors.value[0],
  });
  if (!ok || !current()) return;
  if (real) {
    const { id: _id, ...body } = { ...JSON.parse(JSON.stringify(form)) as ExtSystem, name: form.name.trim(), vendor: form.vendor.trim(), endpoint: form.endpoint.trim(), retry: retryText(form) };
    let saved: ExtSystem;
    try { saved = isNew ? await createExtSystem(body) : await updateExtSystem(before!.id, body); } catch (e) { if (current()) apiFail(e); return; }
    if (!current()) return;
    let protoSaveFailed = false;
    if (!isDbEndpoint(saved.endpoint)) {
      const existing = extractServerProtocolState(before ?? saved);
      const nextProto = formProtocol.value;
      const nextBoundary = formDataBoundary.value;
      const protoChanged = isNew
        || nextProto !== existing.protocol
        || nextBoundary !== existing.dataBoundary
        || JSON.stringify(existing.protocolConfig ?? {}) !== JSON.stringify(builtProto.protocolConfig)
        || JSON.stringify(existing.networkAllowlist ?? []) !== JSON.stringify(builtProto.networkAllowlist);
      if (protoChanged) {
        try {
          await saveConnectorProtocolConfig(saved.id, {
            protocol: nextProto,
            protocolConfig: builtProto.protocolConfig,
            networkAllowlist: builtProto.networkAllowlist,
            dataBoundary: nextBoundary,
          });
        } catch (e) {
          protoSaveFailed = true;
          if (current()) message.error(`外部系统已保存，但连接器协议配置保存失败：${errorText(e)}`);
        }
      }
    }
    formSnap.value = editSnapshot();
    await setQuery({ edit: undefined, sys: saved.id, tab: 'overview', call: undefined });
    await Promise.all([loadLinked(saved.id), loadSystems()]);
    if (!protoSaveFailed) {
      message.success(isNew ? `已新建外部系统：${saved.name}` : `已保存：${saved.name}`);
    }
    return;
  }
  const next: ExtSystem = { ...JSON.parse(JSON.stringify(form)), name: form.name.trim(), vendor: form.vendor.trim(), endpoint: form.endpoint.trim(), retry: retryText(form), idemKey: form.idempotent ? form.idemKey : '-' };
  if (isNew) {
    next.id = `EXT-N${String(systems.filter((s) => s.id.startsWith('EXT-N')).length + 1).padStart(2, '0')}`;
    systems.push(next);
  } else Object.assign(before!, next);
  if (!isDbEndpoint(next.endpoint)) {
    const existing = extractServerProtocolState(next);
    mockProtocolMap[next.id] = {
      ...existing,
      protocol: formProtocol.value,
      dataBoundary: formDataBoundary.value,
      protocolConfig: builtProto.protocolConfig,
      networkAllowlist: builtProto.networkAllowlist,
    };
  }
  formSnap.value = editSnapshot();
  setQuery({ edit: undefined, sys: next.id, tab: 'overview', call: undefined });
  message.success(isNew ? `已新建外部系统：${next.name}` : `已保存：${next.name}`);
  } finally { savingEdit.value = false; }
}

// ---------- Wave 4: 4-Protocol Connectors & ExtOperation Catalog ----------
const PROTOCOL_OPTIONS: { value: ConnectorProtocol; label: string; short: string }[] = [
  { value: 'http_rest', label: 'HTTP REST', short: 'HTTP REST' },
  { value: 'mcp_client', label: 'MCP Client', short: 'MCP' },
  { value: 'message_queue', label: '消息队列', short: '消息队列' },
  { value: 'knowledge_graph', label: '知识图谱', short: '知识图谱' },
];
const PURPOSE_OPTIONS: { value: '' | OperationPurpose; label: string }[] = [
  { value: '', label: '全部用途' },
  { value: 'fetch', label: 'fetch · 实时读取' },
  { value: 'action', label: 'action · 写回动作' },
  { value: 'probe', label: 'probe · 只读探测' },
  { value: 'emit', label: 'emit · 事件投递' },
];
const MQ_BROKER_OPTIONS = [
  { value: 'kafka', label: 'Apache Kafka' },
  { value: 'rabbitmq', label: 'RabbitMQ' },
  { value: 'redis_streams', label: 'Redis Streams' },
  { value: 'http_bridge', label: 'HTTP Bridge 代理（兼容 RocketMQ / REST Proxy）' },
];
const KG_DIALECT_OPTIONS = [
  { value: 'cypher', label: 'Neo4j Cypher' },
  { value: 'ngql', label: 'NebulaGraph nGQL' },
  { value: 'sparql', label: 'SPARQL' },
  { value: 'graphrag_http', label: 'GraphRAG HTTP' },
];
const FALLBACK_OPTIONS: { value: OperationFallbackPolicy; label: string }[] = [
  { value: 'return_degraded_null', label: '降级返回空值' },
  { value: 'fail_step', label: '中断当前步骤' },
];

function protocolLabel(p: ConnectorProtocol): string {
  return PROTOCOL_OPTIONS.find(x => x.value === p)?.label ?? 'HTTP REST';
}

function systemProtocolBadge(sys: ExtSystem): string {
  if (isDbEndpoint(sys.endpoint)) return '数据库直写';
  return protocolLabel(extractServerProtocolState(sys).protocol);
}

const currentProtocolState = computed<ServerProtocolState>(() => {
  if (!selected.value.id) return DEFAULT_PROTO_STATE();
  const state = extractServerProtocolState(selected.value);
  const fromOp = connOps.value[0]?.protocol;
  if (fromOp && state.protocol === 'http_rest' && fromOp !== 'http_rest') {
    return { ...state, protocol: fromOp };
  }
  return state;
});

const protocolConfigSummary = computed<{ label: string; value: string }[]>(() => {
  const st = currentProtocolState.value;
  const cfg = st.protocolConfig || {};
  const rows: { label: string; value: string }[] = [
    { label: '连接器协议', value: protocolLabel(st.protocol) },
    { label: '数据边界', value: st.dataBoundary === 'external_cloud' ? '外网云端（自动脱敏）' : '本地 / 内网' },
  ];
  if (st.protocol === 'http_rest') {
    rows.push({ label: '认证请求头', value: String(cfg.authHeader || 'Authorization') });
    if (cfg.defaultTimeoutMs) rows.push({ label: '默认超时', value: `${cfg.defaultTimeoutMs} ms` });
    const o2 = cfg.oauth2 as Record<string, unknown> | undefined;
    if (o2?.tokenUrl) rows.push({ label: 'OAuth2 Token', value: String(o2.tokenUrl) });
  } else if (st.protocol === 'mcp_client') {
    rows.push({ label: '传输方式', value: cfg.transport === 'sse' ? 'SSE' : 'Streamable HTTP' });
    if (cfg.protocolVersion) rows.push({ label: '协议版本', value: String(cfg.protocolVersion) });
  } else if (st.protocol === 'message_queue') {
    const bk = String(cfg.brokerKind || 'kafka');
    rows.push({ label: '消息中间件', value: MQ_BROKER_OPTIONS.find(x => x.value === bk)?.label ?? bk });
    if (cfg.brokerUrl) rows.push({ label: 'Broker 地址', value: String(cfg.brokerUrl) });
    if (cfg.defaultTopic) rows.push({ label: '默认主题 / 队列', value: String(cfg.defaultTopic) });
    if (cfg.routingKey) rows.push({ label: 'Routing Key', value: String(cfg.routingKey) });
    if (cfg.consumerGroup) rows.push({ label: 'Consumer Group', value: String(cfg.consumerGroup) });
  } else if (st.protocol === 'knowledge_graph') {
    const dl = String(cfg.kgDialect || 'cypher');
    rows.push({ label: '图谱引擎', value: KG_DIALECT_OPTIONS.find(x => x.value === dl)?.label ?? dl });
    if (cfg.database || cfg.space) rows.push({ label: '库 / 图空间', value: String(cfg.database || cfg.space) });
    rows.push({ label: '查询模式', value: '只读查询' });
  }
  rows.push({ label: '网络白名单', value: st.networkAllowlist.length ? st.networkAllowlist.join('、') : '默认策略' });
  rows.push({ label: '托管密钥', value: st.hasSecret ? '已配置（加密托管）' : '未单独配置' });
  return rows;
});

// Protocol Config Modal
const protoModalOpen = ref(false);
const protoSaving = ref(false);
const protoForm = reactive({
  protocol: 'http_rest' as ConnectorProtocol,
  dataBoundary: 'internal_only' as ConnectorDataBoundary,
  authSecret: '',
  defaultTimeoutMs: null as number | null,
  authHeader: 'Authorization',
  oauthTokenUrl: '',
  oauthClientId: '',
  oauthScope: '',
  mcpTransport: 'streamable_http' as 'streamable_http' | 'sse',
  mcpProtocolVersion: '2025-03-26',
  mqBrokerKind: 'kafka',
  mqBrokerUrl: '',
  mqDefaultTopic: '',
  mqRoutingKey: '',
  mqConsumerGroup: '',
  kgEngine: 'neo4j',
  kgDialect: 'cypher',
  kgDatabase: 'neo4j',
  kgSpace: '',
  kgMaxHops: 3,
  kgLimit: 50,
  headers: [] as { key: string; value: string }[],
  allowlist: [] as string[],
});
const protoDraftHeaderKey = ref('');
const protoDraftHeaderVal = ref('');
const protoDraftCidr = ref('');

function openProtoModal() {
  if (!selected.value.id || readonly.value) return;
  const st = currentProtocolState.value;
  const cfg = st.protocolConfig || {};
  const o2 = (cfg.oauth2 && typeof cfg.oauth2 === 'object' ? cfg.oauth2 : {}) as Record<string, unknown>;
  const hdrs = (cfg.headers && typeof cfg.headers === 'object' ? cfg.headers : {}) as Record<string, unknown>;
  protoForm.protocol = st.protocol;
  protoForm.dataBoundary = st.dataBoundary;
  protoForm.authSecret = '';
  protoForm.defaultTimeoutMs = typeof cfg.defaultTimeoutMs === 'number' && cfg.defaultTimeoutMs > 0 ? cfg.defaultTimeoutMs : null;
  protoForm.authHeader = String(cfg.authHeader || 'Authorization');
  protoForm.oauthTokenUrl = String(o2.tokenUrl || '');
  protoForm.oauthClientId = String(o2.clientId || '');
  protoForm.oauthScope = String(o2.scope || '');
  protoForm.mcpTransport = cfg.transport === 'sse' ? 'sse' : 'streamable_http';
  protoForm.mcpProtocolVersion = String(cfg.protocolVersion || '2025-03-26');
  protoForm.mqBrokerKind = String(cfg.brokerKind || 'kafka');
  protoForm.mqBrokerUrl = String(cfg.brokerUrl || '');
  protoForm.mqDefaultTopic = String(cfg.defaultTopic || '');
  protoForm.mqRoutingKey = String(cfg.routingKey || '');
  protoForm.mqConsumerGroup = String(cfg.consumerGroup || '');
  protoForm.kgDialect = String(cfg.kgDialect || 'cypher');
  protoForm.kgEngine = String(cfg.kgEngine || DIALECT_TO_ENGINE[protoForm.kgDialect as EditProtocolDraft['kgDialect']] || 'neo4j');
  protoForm.kgDatabase = String(cfg.database || 'neo4j');
  protoForm.kgSpace = String(cfg.space || '');
  protoForm.kgMaxHops = Number(cfg.maxHops) || 3;
  protoForm.kgLimit = Number(cfg.limit) || 50;
  protoForm.headers = Object.entries(hdrs).map(([key, value]) => ({ key, value: String(value ?? '') }));
  protoForm.allowlist = [...st.networkAllowlist];
  protoDraftHeaderKey.value = '';
  protoDraftHeaderVal.value = '';
  protoDraftCidr.value = '';
  protoModalOpen.value = true;
}

function addProtoHeader() {
  const k = protoDraftHeaderKey.value.trim();
  const v = protoDraftHeaderVal.value.trim();
  if (!k) return;
  const idx = protoForm.headers.findIndex(h => h.key.toLowerCase() === k.toLowerCase());
  if (idx >= 0) protoForm.headers[idx] = { key: k, value: v };
  else protoForm.headers.push({ key: k, value: v });
  protoDraftHeaderKey.value = '';
  protoDraftHeaderVal.value = '';
}

function addProtoCidr() {
  const c = protoDraftCidr.value.trim();
  if (!c) return;
  if (!protoForm.allowlist.includes(c)) protoForm.allowlist.push(c);
  protoDraftCidr.value = '';
}

async function saveProtoConfig() {
  if (!selected.value.id || protoSaving.value || readonly.value) return;
  // Zero-drop: commit any pending inline header or CIDR draft
  addProtoHeader();
  addProtoCidr();
  const headersMap: Record<string, string> = {};
  for (const h of protoForm.headers) {
    if (h.key.trim()) headersMap[h.key.trim()] = h.value;
  }
  const protocolConfig: Record<string, unknown> = {};
  if (Object.keys(headersMap).length) protocolConfig.headers = headersMap;
  if (protoForm.authHeader.trim()) protocolConfig.authHeader = protoForm.authHeader.trim();
  if (protoForm.protocol === 'http_rest') {
    if (protoForm.defaultTimeoutMs && protoForm.defaultTimeoutMs >= 1000) {
      protocolConfig.defaultTimeoutMs = protoForm.defaultTimeoutMs;
    }
    if (protoForm.oauthTokenUrl.trim()) {
      protocolConfig.oauth2 = {
        tokenUrl: protoForm.oauthTokenUrl.trim(),
        clientId: protoForm.oauthClientId.trim(),
        scope: protoForm.oauthScope.trim(),
      };
    }
  } else if (protoForm.protocol === 'mcp_client') {
    protocolConfig.transport = protoForm.mcpTransport;
    protocolConfig.protocolVersion = protoForm.mcpProtocolVersion.trim() || '2025-03-26';
  } else if (protoForm.protocol === 'message_queue') {
    protocolConfig.brokerKind = protoForm.mqBrokerKind;
    if (protoForm.mqBrokerUrl.trim()) protocolConfig.brokerUrl = protoForm.mqBrokerUrl.trim();
    if (protoForm.mqDefaultTopic.trim()) protocolConfig.defaultTopic = protoForm.mqDefaultTopic.trim();
    if (protoForm.mqRoutingKey.trim()) protocolConfig.routingKey = protoForm.mqRoutingKey.trim();
    if (protoForm.mqConsumerGroup.trim()) protocolConfig.consumerGroup = protoForm.mqConsumerGroup.trim();
  } else if (protoForm.protocol === 'knowledge_graph') {
    protocolConfig.kgEngine = DIALECT_TO_ENGINE[protoForm.kgDialect as EditProtocolDraft['kgDialect']] || protoForm.kgEngine || 'neo4j';
    protocolConfig.kgDialect = protoForm.kgDialect;
    protocolConfig.readOnly = true;
    if (protoForm.kgDialect === 'cypher') protocolConfig.database = protoForm.kgDatabase.trim() || 'neo4j';
    if (protoForm.kgDialect === 'ngql') protocolConfig.space = protoForm.kgSpace.trim();
    protocolConfig.maxHops = protoForm.kgMaxHops;
    protocolConfig.limit = protoForm.kgLimit;
  }

  const sysId = selected.value.id;
  const key = contextKey();
  protoSaving.value = true;
  try {
    if (real) {
      const out = await saveConnectorProtocolConfig(sysId, {
        protocol: protoForm.protocol,
        protocolConfig,
        authSecret: protoForm.authSecret.trim() ? protoForm.authSecret.trim() : undefined,
        networkAllowlist: protoForm.allowlist,
        dataBoundary: protoForm.dataBoundary,
      });
      if (key !== contextKey() || sysId !== selected.value.id) return;
      if (realDetail.value && realDetail.value.system.id === sysId) {
        const patched = realDetail.value.system as ServerExtSystemWithProtocol;
        patched.protocol = out.protocol;
        patched.dataBoundary = out.dataBoundary;
        patched.protocolConfig = out.protocolConfig ?? protocolConfig;
        patched.networkAllowlist = out.networkAllowlist ?? [...protoForm.allowlist];
        patched.hasSecret = out.hasSecret;
      }
      await Promise.all([loadLinked(sysId), loadSystems()]);
    } else {
      mockProtocolMap[sysId] = {
        protocol: protoForm.protocol,
        dataBoundary: protoForm.dataBoundary,
        protocolConfig,
        networkAllowlist: [...protoForm.allowlist],
        hasSecret: currentProtocolState.value.hasSecret || !!protoForm.authSecret.trim(),
      };
    }
    protoForm.authSecret = '';
    protoModalOpen.value = false;
    message.success(`连接器协议已保存（${protocolLabel(protoForm.protocol)}）`);
    if (activeTab.value === 'operations') await loadConnOps();
  } catch (e) {
    if (key === contextKey()) apiFail(e);
  } finally {
    protoSaving.value = false;
  }
}

// Connector Operations (`ExtOperation`) Catalog
const connOps = ref<ExtOperation[]>([]);
const connOpsLoading = ref(false);
const connOpsError = ref('');
const connOpPurpose = ref<'' | OperationPurpose>('');
const connOpSearch = ref('');
const ontologyObjects = ref<{ code: string; name: string }[]>([]);
let connOpsSeq = 0;

async function ensureOntologyObjects() {
  if (ontologyObjects.value.length || !real) return;
  ontologyObjects.value = await listOntologyObjectTypesBrief()
    .then((res) => (res.items || []).map((o) => ({ code: o.id, name: o.name })))
    .catch(() => []);
}

const filteredConnOps = computed(() => {
  const kw = connOpSearch.value.trim().toLowerCase();
  return connOps.value.filter(op => {
    if (connOpPurpose.value && op.purpose !== connOpPurpose.value) return false;
    if (!kw) return true;
    return [op.code, op.name, op.description, op.aiUsageHint].some(s => (s || '').toLowerCase().includes(kw));
  });
});

const connOpColumns = fitColumns([
  { title: '操作编码', key: 'code', width: 150, ellipsis: true },
  { title: '名称', key: 'name', width: 165, ellipsis: true },
  { title: '用途', key: 'purpose', width: 108 },
  { title: '协议规格', key: 'spec', width: 210, ellipsis: true },
  { title: '超时 / 缓存', key: 'policy', width: 112 },
  { title: '绑定对象', key: 'objects', width: 145, ellipsis: true },
  { title: '操作', key: 'op', width: 168 },
]);

function formatBoundObjects(ids?: string[]): string {
  if (!ids?.length) return '—';
  const map = new Map(ontologyObjects.value.map((o) => [o.code, `${o.name} (${o.code})`]));
  return ids.map((id) => map.get(id) ?? id).join('、');
}

function purposeLabel(p: OperationPurpose): string {
  return ({ probe: '探测 probe', fetch: '读取 fetch', action: '写回 action', emit: '投递 emit' } as Record<string, string>)[p] ?? p;
}

function purposeColor(p: OperationPurpose): string {
  return ({ probe: 'default', fetch: 'blue', action: 'purple', emit: 'orange' } as Record<string, string>)[p] ?? 'default';
}

function opSpecSummary(op: ExtOperation): string {
  const po = op.protocolOp || {};
  if (op.protocol === 'mcp_client') return `tool: ${String(po.mcpTool || op.code)}`;
  if (op.protocol === 'message_queue') return `topic: ${String(po.topic || po.queue || op.code)}`;
  if (op.protocol === 'knowledge_graph') {
    const dl = String(po.kgDialect || 'cypher');
    const tpl = String(po.queryTemplate || po.path || '').replace(/\s+/g, ' ').trim();
    return tpl ? `${dl} · ${tpl}` : dl;
  }
  return `${String(po.method || 'GET')} ${String(po.path || '/')}`;
}

async function loadConnOps() {
  const id = selectedId.value;
  const key = contextKey();
  const seq = ++connOpsSeq;
  connOpsError.value = '';
  if (!real || !id || !selected.value.id || isDbEndpoint(selected.value.endpoint)) {
    connOps.value = [];
    return;
  }
  connOpsLoading.value = true;
  void ensureOntologyObjects();
  try {
    const res = await listConnectorOperations(id);
    if (seq !== connOpsSeq || id !== selectedId.value || key !== contextKey()) return;
    connOps.value = res.items || [];
  } catch (e) {
    if (seq === connOpsSeq && key === contextKey()) {
      connOpsError.value = errorText(e);
      connOps.value = [];
    }
  } finally {
    if (seq === connOpsSeq && key === contextKey()) connOpsLoading.value = false;
  }
}

watch([selectedId, () => selected.value.id, activeTab, contextKey], ([id, loadedId, tab]) => {
  if (real && id && loadedId && (tab === 'operations' || tab === 'overview')) {
    loadConnOps();
  }
}, { immediate: true });

// Create / Edit Connector Operation Modal
const connOpModalOpen = ref(false);
const editingConnOpCode = ref<string | null>(null);
const connOpSaving = ref(false);
const connOpForm = reactive({
  code: '',
  name: '',
  description: '',
  purpose: 'fetch' as OperationPurpose,
  method: 'GET',
  path: '/',
  queryRows: [] as { key: string; value: string }[],
  requestMappingJson: '',
  responseExtractText: '',
  mcpTool: '',
  mqTopic: '',
  mqRoutingKey: '',
  kgDialect: 'cypher',
  kgQueryTemplate: '',
  kgMaxHops: 3,
  kgLimit: 50,
  cacheTtlS: 30,
  timeoutMs: 8000,
  fallbackPolicy: 'return_degraded_null' as OperationFallbackPolicy,
  boundObjectTypes: [] as string[],
  aiUsageHint: '',
});
const connOpDraftQKey = ref('');
const connOpDraftQVal = ref('');

async function openCreateConnOp() {
  if (!selected.value.id || readonly.value) return;
  const st = currentProtocolState.value;
  editingConnOpCode.value = null;
  connOpForm.code = '';
  connOpForm.name = '';
  connOpForm.description = '';
  connOpForm.purpose = st.protocol === 'message_queue' ? 'emit' : 'fetch';
  connOpForm.method = 'GET';
  connOpForm.path = '/';
  connOpForm.queryRows = [];
  connOpForm.requestMappingJson = '';
  connOpForm.responseExtractText = '';
  connOpForm.mcpTool = '';
  connOpForm.mqTopic = String(st.protocolConfig?.defaultTopic || '');
  connOpForm.mqRoutingKey = String(st.protocolConfig?.routingKey || '');
  connOpForm.kgDialect = String(st.protocolConfig?.kgDialect || 'cypher');
  connOpForm.kgQueryTemplate = '';
  connOpForm.kgMaxHops = Number(st.protocolConfig?.maxHops) || 3;
  connOpForm.kgLimit = Number(st.protocolConfig?.limit) || 50;
  connOpForm.cacheTtlS = st.protocol === 'message_queue' ? 0 : 30;
  connOpForm.timeoutMs = 8000;
  connOpForm.fallbackPolicy = 'return_degraded_null';
  connOpForm.boundObjectTypes = [];
  connOpForm.aiUsageHint = '';
  connOpDraftQKey.value = '';
  connOpDraftQVal.value = '';
  connOpModalOpen.value = true;
  await ensureOntologyObjects();
}

async function openEditConnOp(op: ExtOperation) {
  if (!selected.value.id || readonly.value) return;
  const po = op.protocolOp || {};
  const qp = po.queryParams && typeof po.queryParams === 'object' ? (po.queryParams as Record<string, unknown>) : {};
  editingConnOpCode.value = op.code;
  connOpForm.code = op.code;
  connOpForm.name = op.name;
  connOpForm.description = op.description || '';
  connOpForm.purpose = op.purpose;
  connOpForm.method = String(po.method || (op.purpose === 'fetch' || op.purpose === 'probe' ? 'GET' : 'POST'));
  connOpForm.path = String(po.path || '/');
  connOpForm.queryRows = Object.entries(qp).map(([key, value]) => ({ key, value: String(value ?? '') }));
  connOpForm.requestMappingJson = op.requestMapping ? JSON.stringify(op.requestMapping, null, 2) : '';
  connOpForm.responseExtractText =
    op.responseExtract == null
      ? ''
      : typeof op.responseExtract === 'string'
        ? op.responseExtract
        : JSON.stringify(op.responseExtract, null, 2);
  connOpForm.mcpTool = String(po.mcpTool || op.code);
  connOpForm.mqTopic = String(po.topic || po.queue || '');
  connOpForm.mqRoutingKey = String(po.routingKey || '');
  connOpForm.kgDialect = String(po.kgDialect || currentProtocolState.value.protocolConfig?.kgDialect || 'cypher');
  connOpForm.kgQueryTemplate = String(po.queryTemplate || '');
  connOpForm.kgMaxHops = Number(po.maxHops) || 3;
  connOpForm.kgLimit = Number(po.limit) || 50;
  connOpForm.cacheTtlS = op.cacheTtlS ?? 0;
  connOpForm.timeoutMs = op.timeoutMs ?? 8000;
  connOpForm.fallbackPolicy = op.fallbackPolicy || 'return_degraded_null';
  connOpForm.boundObjectTypes = Array.isArray(op.boundObjectTypes) ? [...op.boundObjectTypes] : [];
  connOpForm.aiUsageHint = op.aiUsageHint || '';
  connOpDraftQKey.value = '';
  connOpDraftQVal.value = '';
  connOpModalOpen.value = true;
  await ensureOntologyObjects();
}

async function removeConnOp(op: ExtOperation) {
  if (!selected.value.id || readonly.value) return;
  const sysId = selected.value.id;
  const key = contextKey();
  try {
    await deleteExtOperation(sysId, op.code);
    if (key !== contextKey() || sysId !== selected.value.id) return;
    if (testOpTarget.value?.code === op.code) testOpTarget.value = null;
    message.success(`已删除操作：${op.name}`);
    await loadConnOps();
  } catch (e) {
    if (key === contextKey()) apiFail(e);
  }
}

function addConnOpQueryRow() {
  const k = connOpDraftQKey.value.trim();
  if (!k) return;
  connOpForm.queryRows.push({ key: k, value: connOpDraftQVal.value.trim() });
  connOpDraftQKey.value = '';
  connOpDraftQVal.value = '';
}

async function saveConnOp() {
  if (!selected.value.id || connOpSaving.value || readonly.value) return;
  // Zero-drop: commit pending inline query param row
  addConnOpQueryRow();

  const isEditOp = !!editingConnOpCode.value;
  const code = (editingConnOpCode.value ?? connOpForm.code).trim();
  const name = connOpForm.name.trim();
  if (!isEditOp && !/^[a-zA-Z][a-zA-Z0-9_.-]{1,62}$/.test(code)) {
    message.warning('操作编码须以字母开头，2-63 位字母、数字或 _ . -');
    return;
  }
  if (!name) {
    message.warning('请填写操作名称');
    return;
  }

  const proto = currentProtocolState.value.protocol;
  const protocolOp: Record<string, unknown> = {};
  if (proto === 'http_rest') {
    protocolOp.method = connOpForm.method;
    protocolOp.path = connOpForm.path.trim() || '/';
    const qp: Record<string, string> = {};
    for (const r of connOpForm.queryRows) {
      if (r.key.trim()) qp[r.key.trim()] = r.value;
    }
    if (Object.keys(qp).length) protocolOp.queryParams = qp;
  } else if (proto === 'mcp_client') {
    protocolOp.mcpTool = connOpForm.mcpTool.trim() || code;
  } else if (proto === 'message_queue') {
    protocolOp.topic = connOpForm.mqTopic.trim() || code;
    if (connOpForm.mqRoutingKey.trim()) protocolOp.routingKey = connOpForm.mqRoutingKey.trim();
    if (currentProtocolState.value.protocolConfig?.brokerKind === 'http_bridge') {
      protocolOp.method = connOpForm.method || 'POST';
      protocolOp.path = connOpForm.path.trim() || '/';
    }
  } else if (proto === 'knowledge_graph') {
    protocolOp.kgDialect = connOpForm.kgDialect;
    protocolOp.maxHops = connOpForm.kgMaxHops;
    protocolOp.limit = connOpForm.kgLimit;
    if (connOpForm.kgDialect === 'graphrag_http') {
      protocolOp.method = connOpForm.method || 'POST';
      protocolOp.path = connOpForm.path.trim() || '/';
    } else {
      if (!connOpForm.kgQueryTemplate.trim()) {
        message.warning('请填写只读知识图谱查询模板');
        return;
      }
      protocolOp.queryTemplate = connOpForm.kgQueryTemplate.trim();
    }
  }

  let requestMapping: unknown = null;
  if (connOpForm.requestMappingJson.trim()) {
    try {
      requestMapping = JSON.parse(connOpForm.requestMappingJson);
    } catch {
      message.warning('请求体映射 JSON 格式无效');
      return;
    }
  }
  let responseExtract: unknown = null;
  if (connOpForm.responseExtractText.trim()) {
    const raw = connOpForm.responseExtractText.trim();
    if (raw.startsWith('{')) {
      try {
        responseExtract = JSON.parse(raw);
      } catch {
        message.warning('响应提取 JSON 格式无效');
        return;
      }
    } else {
      responseExtract = raw;
    }
  }

  const sysId = selected.value.id;
  const key = contextKey();
  connOpSaving.value = true;
  try {
    const commonBody = {
      name,
      description: connOpForm.description.trim(),
      purpose: connOpForm.purpose,
      protocolOp,
      requestMapping,
      responseExtract,
      cacheTtlS: connOpForm.cacheTtlS,
      timeoutMs: connOpForm.timeoutMs,
      fallbackPolicy: connOpForm.fallbackPolicy,
      boundObjectTypes: connOpForm.boundObjectTypes,
      aiUsageHint: connOpForm.aiUsageHint.trim(),
    };
    if (isEditOp) {
      await updateExtOperation(sysId, code, commonBody);
    } else {
      await createConnectorOperation(sysId, { code, ...commonBody });
    }
    if (key !== contextKey() || sysId !== selected.value.id) return;
    connOpModalOpen.value = false;
    editingConnOpCode.value = null;
    message.success(isEditOp ? `已更新操作：${name}` : `已创建操作：${name}`);
    await loadConnOps();
  } catch (e) {
    if (key === contextKey()) apiFail(e);
  } finally {
    connOpSaving.value = false;
  }
}

// Online Test Execute Drawer
const testOpTarget = ref<ExtOperation | null>(null);
const testOpInputsJson = ref('{}');
const testOpBypassCache = ref(true);
const testOpRunning = ref(false);
const testOpResult = ref<ExtOperationExecResult | null>(null);
const testOpViewTab = ref<'graph' | 'json'>('graph');

interface KgNodeView {
  id: string;
  label: string;
  name: string;
  props: Record<string, unknown>;
}

interface KgEdgeView {
  source: string;
  target: string;
  type: string;
  props: Record<string, unknown>;
}

const kgPreview = computed<{ nodes: KgNodeView[]; edges: KgEdgeView[]; summary: string } | null>(() => {
  if (testOpTarget.value?.protocol !== 'knowledge_graph' || !testOpResult.value?.data) return null;
  const data = testOpResult.value.data;
  if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
  const rec = data as Record<string, unknown>;
  const rawNodes = Array.isArray(rec.nodes) ? rec.nodes : null;
  const rawEdges = Array.isArray(rec.edges) ? rec.edges : null;
  if (!rawNodes && !rawEdges) return null;
  const nodes: KgNodeView[] = (rawNodes ?? [])
    .filter((n): n is Record<string, unknown> => !!n && typeof n === 'object')
    .map((n, idx) => ({
      id: String(n.id ?? `node_${idx + 1}`),
      label: String(n.label ?? (Array.isArray(n.labels) ? n.labels[0] : '') ?? ''),
      name: String(n.name ?? (n.props as Record<string, unknown> | undefined)?.name ?? n.id ?? `节点 ${idx + 1}`),
      props: (n.props && typeof n.props === 'object' ? n.props : {}) as Record<string, unknown>,
    }));
  const edges: KgEdgeView[] = (rawEdges ?? [])
    .filter((e): e is Record<string, unknown> => !!e && typeof e === 'object')
    .map((e) => ({
      source: String(e.source ?? e.from ?? ''),
      target: String(e.target ?? e.to ?? ''),
      type: String(e.type ?? e.label ?? 'REL'),
      props: (e.props && typeof e.props === 'object' ? e.props : {}) as Record<string, unknown>,
    }));
  return {
    nodes,
    edges,
    summary: typeof rec.summary === 'string' ? rec.summary : '',
  };
});

const kgSvgLayout = computed(() => {
  const g = kgPreview.value;
  if (!g || !g.nodes.length) return { nodes: [] as (KgNodeView & { x: number; y: number })[], edges: [] as (KgEdgeView & { x1: number; y1: number; x2: number; y2: number; mx: number; my: number })[] };
  const shown = g.nodes.slice(0, 18);
  const cx = 260, cy = 130, rx = 185, ry = 92;
  const positioned = shown.map((n, idx) => {
    const angle = shown.length === 1 ? 0 : (2 * Math.PI * idx) / shown.length - Math.PI / 2;
    return {
      ...n,
      x: shown.length === 1 ? cx : Math.round(cx + rx * Math.cos(angle)),
      y: shown.length === 1 ? cy : Math.round(cy + ry * Math.sin(angle)),
    };
  });
  const posMap = new Map(positioned.map((p) => [p.id, p]));
  const positionedEdges = g.edges
    .map((e) => {
      const s = posMap.get(e.source);
      const t = posMap.get(e.target);
      if (!s || !t) return null;
      return { ...e, x1: s.x, y1: s.y, x2: t.x, y2: t.y, mx: Math.round((s.x + t.x) / 2), my: Math.round((s.y + t.y) / 2) };
    })
    .filter((e): e is NonNullable<typeof e> => e !== null);
  return { nodes: positioned, edges: positionedEdges };
});

const receiptNote = ref('');
let testOpEpoch = 0;
const isWriteTest = computed(() => ['action', 'emit'].includes(testOpTarget.value?.purpose ?? ''));
function receiptKey(op: ExtOperation) {
  return 'rg.connector.request.' + JSON.stringify([currentApiContext(), auth.user?.code, selected.value.id, op.code]);
}
async function refreshTestReceipt() {
  const op = testOpTarget.value;
  if (!op || !isWriteTest.value || testOpRunning.value) return;
  const slot = receiptKey(op);
  const key = sessionStorage.getItem(slot);
  if (!key) return;
  const epoch = testOpEpoch;
  testOpRunning.value = true;
  try {
    const result = await getConnectorReceipt(selected.value.id, op.code, key);
    if (epoch === testOpEpoch && testOpTarget.value === op && receiptKey(op) === slot) testOpResult.value = result;
  } catch (e) {
    if (epoch === testOpEpoch && (!isApiError(e) || e.status !== 404)) apiFail(e);
  } finally { if (epoch === testOpEpoch) testOpRunning.value = false; }
}
async function reconcileTest(outcome: 'succeeded' | 'failed') {
  const run = testOpResult.value?.runId;
  if (!run || !receiptNote.value.trim() || testOpRunning.value) return;
  const epoch = testOpEpoch;
  testOpRunning.value = true;
  try {
    const result = await reconcileConnectorRun(run, outcome, receiptNote.value.trim());
    if (epoch === testOpEpoch && testOpResult.value?.runId === run) testOpResult.value = result;
  } catch (e) { if (epoch === testOpEpoch) apiFail(e); }
  finally { if (epoch === testOpEpoch) testOpRunning.value = false; }
}
function newTestRequest() {
  if (testOpRunning.value || !testOpTarget.value || !['succeeded', 'failed'].includes(testOpResult.value?.status ?? '')) return;
  sessionStorage.removeItem(receiptKey(testOpTarget.value));
  receiptNote.value = '';
  testOpResult.value = null;
}
function openTestOp(op: ExtOperation) {
  testOpEpoch++;
  testOpRunning.value = false;
  testOpTarget.value = op;
  testOpViewTab.value = op.protocol === 'knowledge_graph' ? 'graph' : 'json';
  const props = (op.inputSchema as { properties?: Record<string, unknown> } | undefined)?.properties;
  if (props && typeof props === 'object' && Object.keys(props).length) {
    const sample: Record<string, unknown> = {};
    for (const k of Object.keys(props)) sample[k] = '';
    testOpInputsJson.value = JSON.stringify(sample, null, 2);
  } else {
    testOpInputsJson.value = '{}';
  }
  testOpBypassCache.value = true;
  testOpResult.value = null;
  receiptNote.value = '';
  void refreshTestReceipt();
}

async function runTestOp() {
  const op = testOpTarget.value;
  if (!op || !selected.value.id || testOpRunning.value) return;
  const epoch = testOpEpoch;
  let parsedInputs: Record<string, unknown> = {};
  try {
    const v = JSON.parse(testOpInputsJson.value || '{}');
    if (v && typeof v === 'object' && !Array.isArray(v)) parsedInputs = v;
    else {
      message.warning('输入参数须为 JSON 对象');
      return;
    }
  } catch {
    message.warning('输入参数 JSON 格式无效');
    return;
  }
  testOpRunning.value = true;
  testOpResult.value = null;
  const slot = receiptKey(op);
  try {
    let key: string | undefined;
    if (isWriteTest.value) {
      key = sessionStorage.getItem(slot) || Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
      sessionStorage.setItem(slot, key);
    }
    const res = await executeConnectorOperation(selected.value.id, op.code, {
      inputs: parsedInputs,
      bypassCache: testOpBypassCache.value,
    }, key ? { headers: { 'Idempotency-Key': key } } : {});
    if (epoch !== testOpEpoch || testOpTarget.value !== op || slot !== receiptKey(op)) return;
    testOpResult.value = res;
  } catch (e) {
    if (epoch !== testOpEpoch || testOpTarget.value !== op || slot !== receiptKey(op)) return;
    testOpResult.value = {
      ok: false,
      data: null,
      errorCode: isApiError(e) ? e.code : 'EXEC_ERROR',
      errorMessage: errorText(e),
    };
  } finally {
    if (epoch === testOpEpoch) testOpRunning.value = false;
  }
}

// MCP Tool Discovery & 1-Click Import Modal
const mcpModalOpen = ref(false);
const mcpDiscovering = ref(false);
const mcpImporting = ref(false);
const mcpError = ref('');
const mcpTools = ref<McpDiscoveredTool[]>([]);
const mcpSelectedNames = ref<string[]>([]);
const mcpPurposeMap = reactive<Record<string, 'fetch' | 'action'>>({});

async function openMcpDiscover() {
  if (!selected.value.id || !real) return;
  mcpModalOpen.value = true;
  mcpError.value = '';
  mcpTools.value = [];
  mcpSelectedNames.value = [];
  mcpDiscovering.value = true;
  try {
    const res = await discoverMcpTools(selected.value.id);
    mcpTools.value = res.tools || [];
    for (const t of mcpTools.value) {
      const lower = `${t.name} ${t.description || ''}`.toLowerCase();
      mcpPurposeMap[t.name] = /(create|update|delete|write|submit|trigger|send|approve|cancel)/.test(lower) ? 'action' : 'fetch';
    }
    mcpSelectedNames.value = mcpTools.value.map(t => t.name);
  } catch (e) {
    mcpError.value = errorText(e);
  } finally {
    mcpDiscovering.value = false;
  }
}

function toggleMcpTool(name: string, checked: boolean) {
  if (checked) {
    if (!mcpSelectedNames.value.includes(name)) mcpSelectedNames.value = [...mcpSelectedNames.value, name];
  } else {
    mcpSelectedNames.value = mcpSelectedNames.value.filter(x => x !== name);
  }
}

async function importSelectedMcpTools() {
  if (!selected.value.id || !mcpSelectedNames.value.length || mcpImporting.value || readonly.value) return;
  const chosen = mcpTools.value
    .filter(t => mcpSelectedNames.value.includes(t.name))
    .map(t => ({
      name: t.name,
      title: t.title || t.name,
      description: t.description || '',
      purpose: mcpPurposeMap[t.name] || 'fetch',
      inputSchema: t.inputSchema || {},
    }));
  mcpImporting.value = true;
  try {
    const res = await importMcpTools(selected.value.id, chosen);
    mcpModalOpen.value = false;
    message.success(`已导入 ${res.count} 个 MCP 工具到操作目录`);
    if (activeTab.value !== 'operations') await setQuery({ tab: 'operations' });
    await loadConnOps();
  } catch (e) {
    apiFail(e);
  } finally {
    mcpImporting.value = false;
  }
}

watch([selectedId, contextKey], () => {
  protoModalOpen.value = false;
  connOpModalOpen.value = false;
  testOpTarget.value = null;
  testOpResult.value = null;
  receiptNote.value = '';
  mcpModalOpen.value = false;
});

const deletion = useDefinitionDelete('external', {
  target: () => selected.value.id ? { id: selected.value.id, name: selected.value.name || selected.value.id } : undefined,
  enabled: () => real && !readonly.value && !editKey.value && !savingEdit.value && !endpointEdit.value && !endpointBusy.value && !probe.value && !authorization.value && !authorizationBusy.value && !databaseBindingOpen.value && !protoModalOpen.value && !connOpModalOpen.value && !testOpTarget.value && !mcpModalOpen.value,
  context: contextKey,
  afterDelete: async (id, current) => {
    ++linkedSeq; ++callsSeq; ++callSeq;
    systems.splice(0, systems.length, ...systems.filter(item => item.id !== id));
    realDetail.value = undefined; realLinked.value = null; realPage.value = null; realCall.value = null;
    await setQuery({ sys: undefined, tab: undefined, call: undefined, edit: undefined, result: undefined });
    if (current()) await loadSystems();
  },
});
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-space>
      <a-button v-if="selectedId" @click="backToList">全部系统</a-button>
      <a-tooltip :title="reason"><a-button type="primary" :disabled="readonly" @click="openEdit('new')">新建外部系统</a-button></a-tooltip>
    </a-space>
  </Teleport>

  <CatalogPage v-if="!selectedId" title="外部系统">
    <template #filters>
      <a-input-search v-model:value="systemSearch" class="ex-search" placeholder="搜索系统名称、编号或供应商" allow-clear @search="searchSystems" @change="!systemSearch && searchSystems()" />
    </template>
    <div class="ex-cat-inner">
      <a-alert v-if="systemsError" type="error" :message="systemsError" show-icon class="ex-alert"><template #action><a-button size="small" @click="loadSystems">重试</a-button></template></a-alert>
      <div ref="systemViewport" class="ex-table">
        <a-table size="small" table-layout="fixed" row-key="id" :columns="systemColumns" :data-source="systemRows" :loading="systemsLoading" :pagination="false" class="ex-systems-table" :locale="{ emptyText: systemsError ? '加载失败，请重试' : systemKeyword ? '没有符合搜索条件的系统' : '暂无外部系统' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'id'" class="num c-3 ex-ell" :title="record.id">{{ record.id }}</span>
            <a-button v-else-if="column.key === 'name'" type="link" class="ex-name" @click="openSystem(record.id)">{{ record.name }}</a-button>
            <TypeBadge v-else-if="column.key === 'mode'" :text="systemProtocolBadge(record)" />
            <span v-else-if="column.key === 'endpoint'" class="num ex-ell" :title="record.endpoint">{{ record.endpoint }}</span>
            <TypeBadge v-else-if="column.key === 'env'" :text="record.env" />
            <StatusDot v-else-if="column.key === 'status'" :tone="sysTone(record.status)" :text="record.status" />
            <span v-else-if="column.key === 'actionCount'" class="num">{{ actionCount(record) }}</span>
            <a-button v-else-if="column.key === 'op'" type="link" class="ex-row-link" @click="openSystem(record.id)">详情</a-button>
          </template>
        </a-table>
      </div>
    </div>
    <template #footer>
      <AppPagination v-model:page="systemPage" v-model:size="systemSize" v-model:mode="systemSizeMode" :total="systemCount" :empty="false" unit="个系统" />
    </template>
  </CatalogPage>

  <DetailPage v-else :tab="activeTab" :title="selected.name || selectedId" :tabs="detailTabs" :seed="selected.id || selectedId" @update:tab="changeTab">
    <template #switcher>
      <EntitySwitcher
        :active-id="selected.id || selectedId"
        :current-name="selected.name || selectedId"
        :current-group="selected.category"
        :items="switcherItems"
        search-placeholder="搜索系统名称、类别..."
        @pick="openSystem"
        @back-to-list="backToList"
      >
        <template #footer>
          <a-button type="primary" size="small" :disabled="readonly" @click="openEdit('new')">新建外部系统</a-button>
        </template>
      </EntitySwitcher>
    </template>
    <template #status>
      <StatusDot v-if="selected.id" :tone="sysTone(selected.status)" :text="selected.status" />
    </template>
    <template #actions>
      <template v-if="selected.id">
        <a-button v-if="!selected.endpoint.startsWith('database://')" :disabled="readonly" @click="openProtoModal">
          <template #icon><ApiOutlined /></template>
          协议配置
        </a-button>
        <a-button
          v-if="real && !selected.endpoint.startsWith('database://') && currentProtocolState.protocol === 'mcp_client'"
          :disabled="readonly"
          @click="openMcpDiscover"
        >
          <template #icon><CloudDownloadOutlined /></template>
          发现 MCP 工具
        </a-button>
        <a-button v-if="real && !selected.endpoint.startsWith('database://')" :disabled="readonly" @click="openAuthorization">动作授权</a-button>
        <a-button v-else-if="real && selected.endpoint.startsWith('database://')" :disabled="readonly" @click="databaseBindingOpen = true">数据库写回授权</a-button>
        <a-button v-if="real && !selected.endpoint.startsWith('database://')" :disabled="readonly" :loading="probeBusy" @click="openProbe">探测配置</a-button>
        <a-tooltip v-if="!selected.endpoint.startsWith('database://')" :title="readonly ? reason : !real ? testUnavailable : undefined">
          <a-button :disabled="!real || readonly || selected.status === '停用'" :loading="testing" @click="testCall">测试调用</a-button>
        </a-tooltip>
        <a-button :disabled="readonly" @click="openEdit(selected.id)">编辑信息</a-button>
      </template>
    </template>
    <template #description>
      <span class="num">{{ selected.endpoint || selectedId }}</span>
    </template>
    <template #meta>
      <span>编号 <strong class="num">{{ selectedId }}</strong></span>
      <template v-if="selected.id">
        <span>协议 <strong>{{ systemProtocolBadge(selected) }}</strong></span>
        <span>环境 <strong>{{ selected.env }}</strong></span>
        <span>类别 <strong>{{ selected.category }}</strong></span>
        <span>供应商 <strong>{{ selected.vendor }}</strong></span>
        <span>负责人 <strong>{{ selected.owner || '—' }}</strong></span>
      </template>
    </template>

    <div v-if="detailLoading" class="ex-detail-loading"><a-skeleton active :paragraph="{ rows: 7 }" /></div>
    <div v-else-if="detailError" class="ex-detail-loading"><a-alert type="error" :message="detailError" show-icon><template #action><a-button size="small" @click="loadLinked(selectedId)">重试</a-button></template></a-alert></div>
    <template v-else-if="selected.id">
      <div v-if="activeTab === 'overview'" class="ex-overview">
        <div class="ex-overview-sections">
          <section class="ex-section-block">
            <div class="ex-card-head"><h3>基本资料与连接认证</h3></div>
            <dl class="ex-facts">
              <div><dt>系统名称</dt><dd :title="String(selected.name)">{{ selected.name }}</dd></div>
              <div><dt>系统编号</dt><dd class="num" :title="String(selected.id)">{{ selected.id }}</dd></div>
              <div><dt>类别</dt><dd :title="String(selected.category)">{{ selected.category }}</dd></div>
              <div><dt>供应商 / 产品</dt><dd :title="String(selected.vendor)">{{ selected.vendor }}</dd></div>
              <div><dt>运行环境</dt><dd :title="String(selected.env)">{{ selected.env }}</dd></div>
              <div><dt>负责人</dt><dd :title="String(selected.owner || '—')">{{ selected.owner || '—' }}</dd></div>
              <div class="ex-fact-full"><dt>系统基础地址</dt><dd class="num" :title="String(selected.endpoint)">{{ selected.endpoint }}</dd></div>
              <div><dt>认证方式</dt><dd :title="String(selected.auth)">{{ selected.auth }}</dd></div>
              <div v-if="selected.auth !== '无需授权'"><dt>凭证说明</dt><dd :title="String(selected.authDetail || '—')">{{ selected.authDetail || '—' }}</dd></div>
            </dl>
            <p v-if="selected.endpoint.startsWith('database://')" class="ex-note">数据库写回使用独立授权的写账号、固定动作版本和字段映射。</p>
          </section>

          <section v-if="!selected.endpoint.startsWith('database://')" class="ex-section-block">
            <div class="ex-card-head">
              <h3>连接器协议</h3>
              <a-space size="small">
                <a-button v-if="real && currentProtocolState.protocol === 'mcp_client'" size="small" :disabled="readonly" @click="openMcpDiscover">发现 MCP 工具</a-button>
                <a-button size="small" :disabled="readonly" @click="openProtoModal">配置协议</a-button>
              </a-space>
            </div>
            <dl class="ex-facts">
              <div v-for="row in protocolConfigSummary" :key="row.label">
                <dt>{{ row.label }}</dt>
                <dd :title="row.value">{{ row.value }}</dd>
              </div>
            </dl>
          </section>

          <section class="ex-section-block">
            <div class="ex-card-head"><h3>调用策略</h3></div>
            <dl class="ex-facts">
              <div><dt>幂等支持</dt><dd>{{ selected.idempotent ? '支持' : '不支持' }}</dd></div>
              <div><dt>幂等键</dt><dd class="num">{{ selected.idempotent ? selected.idemKey : '—' }}</dd></div>
              <div><dt>请求超时</dt><dd class="num">{{ selected.timeoutMs / 1000 }} 秒</dd></div>
              <div><dt>限流</dt><dd>{{ selected.rateLimit || '—' }}</dd></div>
              <div class="ex-fact-full"><dt>重试策略</dt><dd :title="String(selected.retry || retryText(selected))">{{ selected.retry || retryText(selected) }}</dd></div>
            </dl>
          </section>

          <section class="ex-section-block">
            <div class="ex-card-head"><h3>关联动作</h3><span class="c-3 t-12">{{ linked.length }} 个动作</span></div>
            <div ref="linkedViewport" class="ex-linked">
              <router-link v-for="a in linked.slice((linkedPage - 1) * linkedSize, linkedPage * linkedSize)" :key="a.id" :title="a.name" :to="{ path: '/build/ontology/action-types', query: { action: a.id } }" class="ex-action-link"><span>{{ a.name }}</span><span class="c-3">查看动作 ↗</span></router-link>
            </div>
            <p v-if="!linked.length" class="ex-note ex-no-actions">{{ selected.usage?.text || '暂无关联动作类型' }}</p>
            <AppPagination v-model:page="linkedPage" :size="linkedSize" :total="linked.length" variant="simple" unit="个动作" :empty="false" />
          </section>
        </div>
        <div v-if="real" class="ex-danger-zone"><strong>删除系统</strong><a-tooltip :title="readonly ? reason : deletion.error.value"><a-button danger :disabled="!deletion.allowed.value" :loading="deletion.busy.value" @click="deletion.run">删除系统</a-button></a-tooltip></div>
        <a-alert v-if="deletion.error.value" type="error" :message="deletion.error.value" show-icon />
      </div>

      <template v-else-if="activeTab === 'operations'">
        <div v-if="selected.endpoint.startsWith('database://')" class="ex-tab-empty">
          <h3>数据库直写系统</h3>
          <p class="c-3">数据库系统通过“数据库写回授权”配置写回映射，无需连接器操作目录。</p>
          <a-button :disabled="readonly || !real" @click="databaseBindingOpen = true">管理数据库写回授权</a-button>
        </div>
        <div v-else-if="!real" class="ex-tab-empty"><a-empty description="演示模式暂不支持操作目录调用" /></div>
        <div v-else class="ex-tab-body">
          <div class="ex-toolbar">
            <a-input-search v-model:value="connOpSearch" class="ex-search" placeholder="搜索操作编码或名称" allow-clear />
            <a-select v-model:value="connOpPurpose" aria-label="操作用途" class="ex-purpose" :options="PURPOSE_OPTIONS" />
            <TypeBadge :text="protocolLabel(currentProtocolState.protocol)" />
            <span class="ex-spacer" />
            <a-button :loading="connOpsLoading" @click="loadConnOps">刷新</a-button>
            <a-button v-if="currentProtocolState.protocol === 'mcp_client'" :disabled="readonly" @click="openMcpDiscover">
              <template #icon><CloudDownloadOutlined /></template>
              发现并导入 MCP 工具
            </a-button>
            <a-button type="primary" :disabled="readonly" @click="openCreateConnOp">
              <template #icon><PlusOutlined /></template>
              新建操作
            </a-button>
          </div>
          <a-alert v-if="connOpsError" type="error" :message="connOpsError" show-icon class="ex-alert">
            <template #action><a-button size="small" @click="loadConnOps">重试</a-button></template>
          </a-alert>
          <div class="ex-table paged-scroll">
            <a-table
              size="small"
              table-layout="fixed"
              row-key="code"
              :columns="connOpColumns"
              :data-source="filteredConnOps"
              :loading="connOpsLoading"
              :pagination="false"
              :locale="{ emptyText: connOpsError ? '加载失败，请重试' : '暂无操作，可新建或通过 MCP 发现导入' }"
            >
              <template #bodyCell="{ column, record }">
                <span v-if="column.key === 'code'" class="num ex-ell" :title="record.code">{{ record.code }}</span>
                <div v-else-if="column.key === 'name'" class="ex-op-name">
                  <strong class="ex-ell" :title="record.name">{{ record.name }}</strong>
                  <span v-if="record.aiUsageHint || record.description" class="t-12 c-3 ex-ell" :title="record.aiUsageHint || record.description">{{ record.aiUsageHint || record.description }}</span>
                </div>
                <a-tag v-else-if="column.key === 'purpose'" :color="purposeColor(record.purpose)">{{ purposeLabel(record.purpose) }}</a-tag>
                <span v-else-if="column.key === 'spec'" class="num ex-ell" :title="opSpecSummary(record)">{{ opSpecSummary(record) }}</span>
                <span v-else-if="column.key === 'policy'" class="num t-12">{{ record.timeoutMs }}ms / {{ record.cacheTtlS }}s</span>
                <span v-else-if="column.key === 'objects'" class="ex-ell" :title="formatBoundObjects(record.boundObjectTypes)">{{ formatBoundObjects(record.boundObjectTypes) }}</span>
                <div v-else-if="column.key === 'op'" class="ex-op-actions">
                  <a-button type="link" class="ex-row-link" @click="openTestOp(record)">
                    <template #icon><PlayCircleOutlined /></template>
                    调试
                  </a-button>
                  <a-button type="link" class="ex-row-link" :disabled="readonly" @click="openEditConnOp(record)">
                    <template #icon><EditOutlined /></template>
                    编辑
                  </a-button>
                  <a-popconfirm title="确认删除该操作？" @confirm="removeConnOp(record)">
                    <a-button type="link" danger class="ex-row-link" :disabled="readonly">
                      <template #icon><DeleteOutlined /></template>
                      删除
                    </a-button>
                  </a-popconfirm>
                </div>
              </template>
            </a-table>
          </div>
        </div>
      </template>

      <template v-else-if="activeTab === 'endpoints'">
        <div v-if="selected.endpoint.startsWith('database://')" class="ex-tab-empty"><h3>数据库写回授权</h3><p class="c-3">数据库系统通过授权管理目标对象、动作版本与字段映射；业务更新和幂等回执在同一源事务提交。</p><a-button :disabled="readonly || !real" @click="databaseBindingOpen = true">管理数据库写回授权</a-button></div>
        <div v-else-if="!real" class="ex-tab-empty"><a-empty description="演示系统暂无可配置的接口目录" /></div>
        <div v-else class="ex-tab-body">
          <div class="ex-toolbar"><a-input-search v-model:value="endpointSearch" class="ex-search" placeholder="搜索接口名称或路径" allow-clear @search="searchEndpoints" @change="!endpointSearch && searchEndpoints()" /><a-select v-model:value="endpointPurpose" aria-label="接口用途" class="ex-purpose" :options="[{value:'',label:'全部用途'},{value:'probe',label:'只读探测'},{value:'action',label:'业务执行'}]" /><span class="ex-spacer" /><a-button type="primary" :disabled="readonly || endpointBusy" :loading="endpointBusy && !endpointEdit" @click="editEndpoint()">新建接口</a-button></div>
          <a-alert v-if="endpointError" type="error" :message="endpointError" show-icon class="ex-alert"><template #action><a-button size="small" @click="loadEndpoints">重试</a-button></template></a-alert>
          <div ref="endpointViewport" class="ex-table paged-scroll"><a-table size="small" table-layout="fixed" row-key="id" :columns="endpointColumns" :data-source="endpointRows" :loading="endpointLoading" :pagination="false" class="ex-endpoints-table" :locale="{ emptyText: endpointError ? '加载失败，请重试' : endpointKeyword || endpointPurpose ? '没有符合筛选条件的接口' : '暂无接口，可新建只读探测或业务执行接口' }">
            <template #bodyCell="{ column, record }"><strong v-if="column.key === 'name'" class="ex-ell" :title="record.name">{{ record.name }}</strong><a-tag v-else-if="column.key === 'purpose'">{{ record.purpose === 'probe' ? '只读探测' : '业务执行' }}</a-tag><span v-else-if="column.key === 'request'" class="num ex-ell" :title="`${record.method} ${record.path}`">{{ record.method }} {{ record.path }}</span><span v-else-if="column.key === 'linked'" class="ex-ell" :title="endpointActions(record)">{{ endpointActions(record) }}</span><a-button v-else-if="column.key === 'op'" type="link" class="ex-row-link" :disabled="readonly || endpointBusy" @click="editEndpoint(record)">配置</a-button></template>
          </a-table></div>
          <AppPagination v-model:page="endpointPage" v-model:size="endpointSize" v-model:mode="endpointSizeMode" :total="endpointTotal" :empty="false" unit="个接口" class="ex-pager" />
        </div>
      </template>

      <template v-else-if="activeTab === 'calls'">
        <div class="ex-tab-body">
          <div class="ex-toolbar"><span class="c-2">调用结果</span><a-radio-group v-model:value="result" button-style="solid"><a-radio-button v-for="k in ['全部', '成功', '失败', '结果未知']" :key="k" :value="k">{{ k }}</a-radio-button></a-radio-group><span class="ex-spacer" /><a-button :loading="callsLoading" @click="loadCalls">刷新</a-button></div>
          <a-alert v-if="callsError" type="error" :message="callsError" show-icon class="ex-alert"><template #action><a-button size="small" @click="loadCalls">重试</a-button></template></a-alert>
          <div ref="callsViewport" class="ex-table paged-scroll"><a-table size="small" table-layout="fixed" row-key="id" :columns="cols" :loading="callsLoading" :data-source="paged.items" :pagination="false" class="ex-calls-table" :locale="{ emptyText: callsError ? '加载失败，请重试' : result === '全部' ? '暂无调用记录' : '暂无该结果的调用记录' }">
            <template #bodyCell="{ column, record }"><span v-if="column.key === 'time'" class="num ex-ell" :title="record.time">{{ record.time }}</span><span v-else-if="column.key === 'target'" class="num ex-ell" :title="record.target">{{ record.target }}</span><span v-else-if="column.key === 'idemKey'" class="num c-3 ex-ell" :title="record.idemKey">{{ record.idemKey ?? EMPTY }}</span><span v-else-if="column.key === 'ms'" class="num">{{ record.ms }} ms</span><span v-else-if="column.key === 'attempt'" class="num c-2">{{ record.attempt }}</span><span v-else-if="column.key === 'http'" class="num" :class="record.http && record.http !== 200 ? 'tl-failed' : ''">{{ record.http ?? EMPTY }}</span><a-tooltip v-else-if="column.key === 'actor'" :title="record.actor" placement="topLeft"><span class="ex-ell">{{ record.actor }}</span></a-tooltip><span v-else-if="column.key === 'result'" class="ex-res" :class="tl(record.result)"><QuestionCircleOutlined v-if="record.result === '结果未知'" /><span v-else class="ex-dot" aria-hidden="true" />{{ resultText(record.result) }}</span><a-button v-else-if="column.key === 'op'" type="link" class="ex-row-link" @click="openCall(record.id)">详情</a-button></template>
          </a-table></div>
          <AppPagination v-model:page="page" v-model:size="callsSize" v-model:mode="callsSizeMode" :total="callTotal" :empty="false" unit="次调用" class="ex-pager" />
        </div>
      </template>
    </template>
    <a-empty v-else description="未找到该外部系统" class="ex-tab-empty" />
  </DetailPage>

  <a-drawer :open="!!selectedId && !!q('call')" :width="'min(560px, 100vw)'" :title="`调用详情 · ${q('call')}`" @close="closeCall">
    <a-skeleton v-if="callLoading" active />
    <a-alert v-else-if="callError" type="error" :message="callError" show-icon><template #action><a-button size="small" @click="loadCall(q('call'))">重试</a-button></template></a-alert>
    <template v-if="call">
      <div class="ex-dr-status" :class="tl(call.result)"><QuestionCircleOutlined v-if="call.result === '结果未知'" /><span v-else class="ex-dot" aria-hidden="true" /><span class="t-16 fw-600">{{ resultText(call.result) }}</span></div>
      <div v-if="call.result === '结果未知'" class="t-12 c-2 ex-dr-note">
        处理方式：结果未知时不自动重试；请先在对方系统核实，再到动作中心人工对账，或按下方入口人工确认。
      </div>
      <a-descriptions :column="1" bordered size="small" class="ex-desc">
        <a-descriptions-item label="返回信息">{{ call.msg }}</a-descriptions-item>
        <a-descriptions-item label="系统">{{ selected.name }}（{{ selected.vendor }}）</a-descriptions-item>
        <a-descriptions-item label="动作">{{ call.action }}</a-descriptions-item>
        <a-descriptions-item label="对象"><span class="num">{{ call.target }}</span></a-descriptions-item>
        <a-descriptions-item label="发起人">{{ call.actor }}</a-descriptions-item>
        <a-descriptions-item v-if="call.runId" label="执行记录"><span class="num">{{ call.runId }}</span></a-descriptions-item>
        <a-descriptions-item label="时间"><span class="num">{{ call.time }}</span></a-descriptions-item>
        <a-descriptions-item label="请求"><span class="num">{{ call.method }} {{ call.path }}</span></a-descriptions-item>
        <a-descriptions-item label="幂等键"><span class="num">{{ call.idemKey ?? '不支持' }}</span></a-descriptions-item>
        <a-descriptions-item label="耗时 / 尝试"><span class="num">{{ call.ms }} ms · 第 {{ call.attempt }} 次</span></a-descriptions-item>
      </a-descriptions>
      <div class="t-14 fw-600 c-1 ex-dr-sub">请求体</div>
      <pre class="ex-pre num">{{ reqBody(call) }}</pre>
      <div class="t-14 fw-600 c-1 ex-dr-sub">响应</div>
      <pre class="ex-pre num">{{ respBody(call) }}</pre>
    </template>
    <template v-if="call && call.result === '结果未知'" #footer>
      <div class="ex-foot">
        <router-link v-if="call.runId" :to="reconcileLink(call)"><a-button type="link">去动作中心对账</a-button></router-link>
        <a-tooltip v-else :title="reason">
          <a-button type="primary" :disabled="readonly" @click="markChecked(call)">人工核对</a-button>
        </a-tooltip>
      </div>
    </template>
  </a-drawer>

  <!-- 独立源数据库写回授权：居中弹窗 -->
  <SourceDatabaseBindingModal v-if="selected.id && selected.endpoint.startsWith('database://')" v-model:open="databaseBindingOpen" :system-id="selected.id" />

  <!-- 新建 / 编辑外部系统：居中标准弹窗 -->
  <FormModal :open="!!editKey" size="standard" :title="editing ? `编辑外部系统 · ${editing.name}` : '新建外部系统'"
    :dirty="formDirty" :saving="savingEdit" :readonly="readonly"
    @cancel="closeEdit" @save="saveEdit">
    <template v-if="formErrors.length" #actions>
      <span class="t-12 tl-failed ex-err">{{ formErrors[0] }}</span>
    </template>
    <a-form layout="vertical" class="ex-form" :disabled="readonly || savingEdit">
      <h3 class="ui-form-section">基本信息</h3>
      <div class="ex-row">
        <a-form-item label="系统名称" required class="ex-f2"><a-input v-model:value="form.name" placeholder="例如：仓储 WMS" :maxlength="20" /></a-form-item>
        <a-form-item label="类别" class="ex-f1"><a-select v-model:value="form.category" :options="CATEGORIES.map((v) => ({ value: v, label: v }))" /></a-form-item>
      </div>
      <div class="ex-row">
        <a-form-item label="供应商 / 产品" required class="ex-f2"><a-input v-model:value="form.vendor" placeholder="例如：富勒 FLUX" /></a-form-item>
        <a-form-item label="环境" class="ex-f1"><a-select v-model:value="form.env" :options="['生产', '测试'].map((v) => ({ value: v, label: v }))" /></a-form-item>
      </div>
      <h3 class="ui-form-section ex-section">连接与认证</h3>
      <a-form-item label="系统基础地址" required><a-input v-model:value="form.endpoint" class="num" :placeholder="endpointPlaceholder" /></a-form-item>
      <div v-if="!isDbEndpoint(form.endpoint)" class="ex-row">
        <a-form-item label="连接器协议" class="ex-f1">
          <a-select v-model:value="formProtocol" :options="PROTOCOL_OPTIONS.map(p => ({ value: p.value, label: p.label }))" />
        </a-form-item>
        <a-form-item label="数据边界" class="ex-f1">
          <a-select
            v-model:value="formDataBoundary"
            :options="[{ value: 'internal_only', label: '本地 / 内网' }, { value: 'external_cloud', label: '外网云端（自动脱敏）' }]"
          />
        </a-form-item>
      </div>
      <div class="ex-row">
        <a-form-item label="认证方式" class="ex-f2"><a-select v-model:value="form.auth" :options="AUTHS.map((v) => ({ value: v, label: v }))" /></a-form-item>
        <a-form-item label="负责人" class="ex-f1"><a-select v-model:value="form.owner" :options="ownerOptions" /></a-form-item>
      </div>
      <a-form-item v-if="form.auth !== '无需授权'" label="凭证说明"><a-input v-model:value="form.authDetail" /></a-form-item>

      <!-- 按连接器协议动态渲染专用参数区 -->
      <section v-if="!isDbEndpoint(form.endpoint)" class="ex-proto-panel">
        <div class="ex-proto-panel-head">
          <span class="ex-proto-panel-title">{{ protocolLabel(formProtocol) }} 协议配置</span>
          <a-tag v-if="formProtocol === 'knowledge_graph'" color="blue">只读查询模式</a-tag>
          <a-tag v-else-if="formProtocol === 'mcp_client'" color="blue">MCP {{ protocolDraft.mcpProtocolVersion || '2025-03-26' }}</a-tag>
        </div>

        <!-- 1. HTTP REST -->
        <template v-if="formProtocol === 'http_rest'">
          <div class="ex-row">
            <a-form-item label="默认超时（ms，可选）" class="ex-f1">
              <a-input-number v-model:value="protocolDraft.defaultTimeoutMs" :min="1000" :max="60000" :step="1000" class="ex-w" placeholder="沿用调用策略超时" />
            </a-form-item>
            <a-form-item label="认证请求头" class="ex-f1">
              <a-input v-model:value="protocolDraft.authHeader" class="num" placeholder="Authorization" />
            </a-form-item>
          </div>
          <div v-if="isOauthSelected" class="ex-row">
            <a-form-item label="OAuth2 Token URL" class="ex-f2">
              <a-input v-model:value="protocolDraft.oauthTokenUrl" class="num" placeholder="https://auth.example.com/oauth/token" />
            </a-form-item>
            <a-form-item label="OAuth2 Client ID" class="ex-f1">
              <a-input v-model:value="protocolDraft.oauthClientId" class="num" placeholder="client_id" />
            </a-form-item>
          </div>
          <a-form-item label="基础请求头">
            <div v-if="protocolDraft.headers.length" class="ex-kv-list">
              <div v-for="(h, idx) in protocolDraft.headers" :key="idx" class="ex-kv-row">
                <a-input v-model:value="h.key" size="small" placeholder="Header 名称" class="ex-f1 num" />
                <a-input v-model:value="h.value" size="small" placeholder="值" class="ex-f2" />
                <a-button size="small" type="text" danger @click="protocolDraft.headers.splice(idx, 1)">
                  <template #icon><DeleteOutlined /></template>
                </a-button>
              </div>
            </div>
            <div class="ex-kv-row">
              <a-input v-model:value="editDraftHeaderKey" size="small" placeholder="如 X-Tenant-Id" class="ex-f1 num" />
              <a-input v-model:value="editDraftHeaderVal" size="small" placeholder="值" class="ex-f2" @press-enter.prevent="addEditProtoHeader" />
              <a-button size="small" @click="addEditProtoHeader">添加</a-button>
            </div>
          </a-form-item>
          <a-form-item label="网络白名单（CIDR）">
            <div v-if="protocolDraft.allowlist.length" class="ex-chip-list">
              <a-tag v-for="(cidr, idx) in protocolDraft.allowlist" :key="cidr" closable @close="protocolDraft.allowlist.splice(idx, 1)">{{ cidr }}</a-tag>
            </div>
            <div class="ex-kv-row">
              <a-input v-model:value="editDraftCidr" size="small" class="num ex-f2" placeholder="如 10.20.0.0/16" @press-enter.prevent="addEditProtoCidr" />
              <a-button size="small" @click="addEditProtoCidr">添加</a-button>
            </div>
          </a-form-item>
        </template>

        <!-- 2. MCP Client -->
        <template v-else-if="formProtocol === 'mcp_client'">
          <div class="ex-row">
            <a-form-item label="传输模式" class="ex-f1">
              <a-radio-group
                v-model:value="protocolDraft.mcpTransport"
                button-style="solid"
                size="small"
                :options="[{ value: 'streamable_http', label: 'Streamable HTTP' }, { value: 'sse', label: 'SSE' }]"
              />
            </a-form-item>
            <a-form-item label="MCP 协议版本" class="ex-f1">
              <a-input v-model:value="protocolDraft.mcpProtocolVersion" class="num" placeholder="2025-03-26" />
            </a-form-item>
          </div>
          <a-form-item label="自定义请求头">
            <div v-if="protocolDraft.headers.length" class="ex-kv-list">
              <div v-for="(h, idx) in protocolDraft.headers" :key="idx" class="ex-kv-row">
                <a-input v-model:value="h.key" size="small" placeholder="Header 名称" class="ex-f1 num" />
                <a-input v-model:value="h.value" size="small" placeholder="值" class="ex-f2" />
                <a-button size="small" type="text" danger @click="protocolDraft.headers.splice(idx, 1)">
                  <template #icon><DeleteOutlined /></template>
                </a-button>
              </div>
            </div>
            <div class="ex-kv-row">
              <a-input v-model:value="editDraftHeaderKey" size="small" placeholder="如 X-MCP-Scope" class="ex-f1 num" />
              <a-input v-model:value="editDraftHeaderVal" size="small" placeholder="值" class="ex-f2" @press-enter.prevent="addEditProtoHeader" />
              <a-button size="small" @click="addEditProtoHeader">添加</a-button>
            </div>
          </a-form-item>
          <div class="ex-proto-hint t-12 c-2">保存后可在详情页点击「发现 MCP 工具」一键导入操作目录。</div>
        </template>

        <!-- 3. Message Queue -->
        <template v-else-if="formProtocol === 'message_queue'">
          <div class="ex-row">
            <a-form-item label="MQ 方言 / 引擎" class="ex-f1">
              <a-select v-model:value="protocolDraft.mqBrokerKind" :options="MQ_BROKER_OPTIONS" />
            </a-form-item>
            <a-form-item label="Broker 地址 / AMQP URL" class="ex-f2">
              <a-input
                v-model:value="protocolDraft.mqBrokerUrl"
                class="num"
                :placeholder="protocolDraft.mqBrokerKind === 'rabbitmq' ? 'amqp://host:5672/vhost' : 'kafka://broker1:9092,broker2:9092'"
              />
            </a-form-item>
          </div>
          <div class="ex-row">
            <a-form-item label="默认 Topic / Exchange" class="ex-f1">
              <a-input v-model:value="protocolDraft.mqDefaultTopic" class="num" placeholder="如 orders.events" />
            </a-form-item>
            <a-form-item label="Consumer Group" class="ex-f1">
              <a-input v-model:value="protocolDraft.mqConsumerGroup" class="num" placeholder="如 rengu-ontology-cg" />
            </a-form-item>
          </div>
          <a-form-item v-if="protocolDraft.mqBrokerKind === 'rabbitmq' || protocolDraft.mqRoutingKey" label="Routing Key（RabbitMQ）">
            <a-input v-model:value="protocolDraft.mqRoutingKey" class="num" placeholder="如 order.created.#" />
          </a-form-item>
        </template>

        <!-- 4. Knowledge Graph -->
        <template v-else-if="formProtocol === 'knowledge_graph'">
          <div class="ex-row">
            <a-form-item label="图谱引擎" class="ex-f1">
              <a-select :value="protocolDraft.kgEngine" :options="KG_ENGINE_OPTIONS" @change="onEditKgEngineChange" />
            </a-form-item>
            <a-form-item label="查询方言" class="ex-f1">
              <a-select :value="protocolDraft.kgDialect" :options="KG_DIALECT_SHORT_OPTIONS" @change="onEditKgDialectChange" />
            </a-form-item>
          </div>
          <div class="ex-row">
            <a-form-item v-if="protocolDraft.kgDialect === 'ngql'" label="图空间名称 (Space)" class="ex-f2">
              <a-input v-model:value="protocolDraft.kgSpace" class="num" placeholder="如 supply_chain_graph" />
            </a-form-item>
            <a-form-item v-else label="数据库 / 图空间名称" class="ex-f2">
              <a-input v-model:value="protocolDraft.kgDatabase" class="num" :placeholder="protocolDraft.kgDialect === 'sparql' ? 'default_graph（可选）' : 'neo4j'" />
            </a-form-item>
            <a-form-item label="最大跳数" class="ex-f1">
              <a-input-number v-model:value="protocolDraft.kgMaxHops" :min="1" :max="4" class="ex-w" />
            </a-form-item>
          </div>
        </template>
      </section>
      <a-collapse :key="editKey" class="ui-form-options" :bordered="false">
        <a-collapse-panel key="execution" header="调用策略与状态">
          <div class="ex-row">
            <a-form-item label="幂等" class="ex-f1"><span class="switch-field"><a-switch v-model:checked="form.idempotent" /><span class="t-14">{{ form.idempotent ? '支持' : '不支持' }}</span></span></a-form-item>
            <a-form-item label="幂等键" class="ex-f2"><a-input v-model:value="form.idemKey" :disabled="!form.idempotent" /></a-form-item>
          </div>
          <div class="ex-row">
            <a-form-item label="超时（毫秒）" class="ex-f1"><a-input-number v-model:value="form.timeoutMs" :min="1000" :max="60000" :step="1000" class="ex-w" /></a-form-item>
            <a-form-item label="明确失败时最多重试" class="ex-f1"><a-input-number v-model:value="form.maxRetry" :min="0" :max="5" :disabled="!form.idempotent" class="ex-w" /></a-form-item>
            <a-form-item label="限流" class="ex-f1"><a-input v-model:value="form.rateLimit" /></a-form-item>
          </div>
          <a-form-item label="状态"><a-radio-group v-model:value="form.status" :options="['正常', '降级', '停用'].map((v) => ({ value: v, label: v }))" /></a-form-item>
        </a-collapse-panel>
      </a-collapse>
      <div v-if="usedBy.length" class="t-12 c-2 ex-used">写回到该系统的动作类型：{{ usedBy.map((a) => a.name).join('、') }}</div>
    </a-form>
  </FormModal>

  <a-modal :open="!!endpointEdit" centered title="配置系统接口" :width="'min(820px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="保存" :confirm-loading="endpointBusy" :ok-button-props="{ disabled: readonly || endpointConflict }" :cancel-button-props="{ disabled: endpointBusy }" :closable="!endpointBusy" :mask-closable="!endpointBusy" :keyboard="!endpointBusy" @cancel="!endpointBusy && (endpointEdit = null)" @ok="persistEndpoint()">
    <a-form v-if="endpointEdit" layout="vertical" :disabled="readonly || endpointBusy || endpointConflict">
      <a-alert v-if="endpointConflict" type="warning" message="接口目录已被其他人修改。当前输入已保留，请复制需要保留的内容，关闭后重新打开以读取最新版本。" show-icon class="ui-mb-16" />
      <a-form-item label="接口名称" required><a-input v-model:value="endpointEdit.name" placeholder="例如：创建催办工单" :maxlength="64" /></a-form-item>
      <div class="ex-row"><a-form-item class="ex-f1" label="用途"><a-select v-model:value="endpointEdit.purpose" :options="[{value:'probe',label:'只读探测'}, {value:'action',label:'业务执行'}]" @change="endpointEdit.method = endpointEdit.purpose === 'probe' ? 'GET' : 'POST'" /></a-form-item><a-form-item class="ex-f1" label="方法"><a-select v-model:value="endpointEdit.method" :options="(endpointEdit.purpose === 'probe' ? ['GET'] : ['POST','PUT','PATCH']).map(v => ({value:v,label:v}))" /></a-form-item><a-form-item class="ex-f2" label="相对路径" required><a-input v-model:value="endpointEdit.path" placeholder="附加在基础地址后，如 /health" /></a-form-item></div>
      <a-form-item label="用途说明"><a-textarea v-model:value="endpointEdit.description" :rows="2" :maxlength="500" /></a-form-item>
      <template v-if="endpointEdit.purpose === 'action'">
        <ActionHttpMappingEditor ref="endpointMappingEditor" v-model="endpointEdit.httpMapping" :params="endpointParamCatalog" :object-fields="endpointObjectFieldCatalog" />
      </template>
      <a-popconfirm v-if="endpointOldId" title="删除后关联该接口的动作将无法继续执行，确定删除？" @confirm="persistEndpoint(true)"><a-button danger :disabled="readonly || endpointBusy || endpointConflict">删除接口</a-button></a-popconfirm>
    </a-form>
  </a-modal>
  <a-modal :open="!!probe" centered title="只读探测配置" :width="'min(520px, 94vw)'" ok-text="保存" :ok-button-props="{ disabled: readonly }" :cancel-button-props="{ disabled: probeBusy }" :confirm-loading="probeBusy" :closable="!probeBusy" :mask-closable="!probeBusy" :keyboard="!probeBusy" @cancel="!probeBusy && (probe = null)" @ok="saveProbe">
    <template v-if="probe"><p class="t-12 c-3">系统基础地址：{{ probe.endpoint }}</p><a-form-item label="探测路径" extra="可留空以关闭探测；路径附加在系统基础地址之后。探测需部署网络授权，业务动作授权另行配置。"><a-input v-model:value="probe.probePath" :disabled="readonly || probeBusy" placeholder="例如 /health" /></a-form-item></template>
  </a-modal>
  <a-modal :open="!!authorization" centered title="动作授权" :width="'min(640px, 94vw)'" :body-style="{ maxHeight: '70vh', overflowY: 'auto' }" ok-text="保存授权" :confirm-loading="authorizationBusy" :ok-button-props="{ disabled: readonly }" :cancel-button-props="{ disabled: authorizationBusy }" :closable="!authorizationBusy" :mask-closable="!authorizationBusy" :keyboard="!authorizationBusy" @cancel="!authorizationBusy && (authorization = null)" @ok="saveAuthorization">
    <a-form v-if="authorization" layout="vertical" :disabled="readonly || authorizationBusy">
      <p class="c-2">动作发布新版本后需重新确认授权。</p>
      <a-alert v-if="!authorization.paths.length" type="warning" show-icon message="当前系统尚未在部署环境配置允许执行的路径白名单，请联系管理员配置集成适配器。" class="ui-mb-12" />
      <a-empty v-if="!authorization.actions.length" description="暂无已发布的关联动作" />
      <div v-for="a in authorization.actions" :key="a.id" class="ex-auth-row">
        <a-checkbox :checked="authorization.selected.some(s => s.id === a.id)" @change="toggleAuthorization(a, $event.target.checked)">{{ a.name }}（{{ a.version }}）</a-checkbox>
        <template v-if="authorization.selected.some(s => s.id === a.id && s.version !== a.version)"><span class="c-warning">已授权 {{ authorization.selected.find(s => s.id === a.id)?.version }}，版本已过期</span><a-button size="small" @click="renewAuthorization(a)">更新授权至 {{ a.version }}</a-button></template>
        <a-select v-if="authorization.selected.find(s => s.id === a.id)" :value="authorization.selected.find(s => s.id === a.id)?.path" :options="authorization.paths.map(path => ({ label: path, value: path }))" class="ex-auth-select" placeholder="选择授权路径" @change="setAuthPath(a.id, $event)" />
      </div>
      <p v-if="authorization.selected.some(s => !authorization!.actions.some(a => a.id === s.id))" class="t-12 c-3">部分原授权的动作已不再发布，保存时将移除。</p>
    </a-form>
  </a-modal>

  <!-- 4-Protocol 连接器协议配置弹窗 -->
  <a-modal
    :open="protoModalOpen"
    centered
    :title="`连接器协议配置 · ${selected.name}`"
    :width="'min(680px, 94vw)'"
    :body-style="{ maxHeight: '74vh', overflowY: 'auto' }"
    ok-text="保存配置"
    :confirm-loading="protoSaving"
    :ok-button-props="{ disabled: readonly }"
    :cancel-button-props="{ disabled: protoSaving }"
    :closable="!protoSaving"
    :mask-closable="!protoSaving"
    @cancel="!protoSaving && (protoModalOpen = false)"
    @ok="saveProtoConfig"
  >
    <a-form layout="vertical" class="ex-form" :disabled="readonly || protoSaving">
      <a-form-item label="协议类型" required>
        <a-radio-group v-model:value="protoForm.protocol" button-style="solid" class="ex-proto-radios">
          <a-radio-button v-for="p in PROTOCOL_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</a-radio-button>
        </a-radio-group>
      </a-form-item>

      <div class="ex-row">
        <a-form-item label="数据边界" class="ex-f1">
          <a-radio-group
            v-model:value="protoForm.dataBoundary"
            :options="[{ value: 'internal_only', label: '本地 / 内网' }, { value: 'external_cloud', label: '外网云端（出站脱敏）' }]"
          />
        </a-form-item>
        <a-form-item label="托管密钥（不回显）" class="ex-f1">
          <a-input-password
            v-model:value="protoForm.authSecret"
            autocomplete="new-password"
            :placeholder="currentProtocolState.hasSecret ? '已托管，留空保持不变' : '输入 Token / API Key / Client Secret'"
          />
        </a-form-item>
      </div>

      <!-- HTTP REST 动态配置 -->
      <template v-if="protoForm.protocol === 'http_rest'">
        <div class="ex-row">
          <a-form-item label="认证请求头" class="ex-f1">
            <a-input v-model:value="protoForm.authHeader" placeholder="Authorization / X-API-Key" />
          </a-form-item>
          <a-form-item label="OAuth2 Token URL（可选）" class="ex-f2">
            <a-input v-model:value="protoForm.oauthTokenUrl" class="num" placeholder="https://auth.example.com/oauth/token" />
          </a-form-item>
        </div>
        <div v-if="protoForm.oauthTokenUrl.trim()" class="ex-row">
          <a-form-item label="OAuth2 Client ID" class="ex-f1">
            <a-input v-model:value="protoForm.oauthClientId" />
          </a-form-item>
          <a-form-item label="OAuth2 Scope" class="ex-f1">
            <a-input v-model:value="protoForm.oauthScope" placeholder="read write" />
          </a-form-item>
        </div>
      </template>

      <!-- MCP Client 动态配置 -->
      <template v-else-if="protoForm.protocol === 'mcp_client'">
        <div class="ex-row">
          <a-form-item label="传输模式" class="ex-f1">
            <a-radio-group
              v-model:value="protoForm.mcpTransport"
              button-style="solid"
              :options="[{ value: 'streamable_http', label: 'Streamable HTTP' }, { value: 'sse', label: 'SSE' }]"
            />
          </a-form-item>
          <a-form-item label="认证请求头" class="ex-f1">
            <a-input v-model:value="protoForm.authHeader" placeholder="Authorization" />
          </a-form-item>
        </div>
      </template>

      <!-- 消息队列动态配置 -->
      <template v-else-if="protoForm.protocol === 'message_queue'">
        <div class="ex-row">
          <a-form-item label="消息队列引擎" class="ex-f1">
            <a-select v-model:value="protoForm.mqBrokerKind" :options="MQ_BROKER_OPTIONS" />
          </a-form-item>
          <a-form-item label="默认主题 / 队列" class="ex-f1">
            <a-input v-model:value="protoForm.mqDefaultTopic" class="num" placeholder="如 orders.events" />
          </a-form-item>
        </div>
        <a-form-item label="默认 Routing Key（可选）">
          <a-input v-model:value="protoForm.mqRoutingKey" class="num" placeholder="RabbitMQ Routing Key / 队列标签" />
        </a-form-item>
      </template>

      <!-- 知识图谱动态配置 -->
      <template v-else-if="protoForm.protocol === 'knowledge_graph'">
        <div class="ex-row">
          <a-form-item label="图谱查询引擎" class="ex-f1">
            <a-select v-model:value="protoForm.kgDialect" :options="KG_DIALECT_OPTIONS" />
          </a-form-item>
          <a-form-item v-if="protoForm.kgDialect === 'cypher'" label="Neo4j Database" class="ex-f1">
            <a-input v-model:value="protoForm.kgDatabase" class="num" placeholder="neo4j" />
          </a-form-item>
          <a-form-item v-else-if="protoForm.kgDialect === 'ngql'" label="Nebula Space" class="ex-f1">
            <a-input v-model:value="protoForm.kgSpace" class="num" placeholder="graph_space" />
          </a-form-item>
        </div>
        <div class="ex-row">
          <a-form-item label="最大跳数 (maxHops)" class="ex-f1">
            <a-input-number v-model:value="protoForm.kgMaxHops" :min="1" :max="4" class="ex-w" />
          </a-form-item>
          <a-form-item label="默认返回上限 (limit)" class="ex-f1">
            <a-input-number v-model:value="protoForm.kgLimit" :min="1" :max="200" class="ex-w" />
          </a-form-item>
        </div>
      </template>

      <!-- 自定义请求头（Zero-drop） -->
      <a-form-item label="附加请求头">
        <div v-if="protoForm.headers.length" class="ex-kv-list">
          <div v-for="(h, idx) in protoForm.headers" :key="idx" class="ex-kv-row">
            <a-input v-model:value="h.key" size="small" placeholder="Header 名称" class="ex-f1 num" />
            <a-input v-model:value="h.value" size="small" placeholder="值" class="ex-f2" />
            <a-button size="small" type="text" danger @click="protoForm.headers.splice(idx, 1)">
              <template #icon><DeleteOutlined /></template>
            </a-button>
          </div>
        </div>
        <div class="ex-kv-row">
          <a-input v-model:value="protoDraftHeaderKey" size="small" placeholder="Header 名称，如 X-Tenant-Id" class="ex-f1 num" />
          <a-input v-model:value="protoDraftHeaderVal" size="small" placeholder="值" class="ex-f2" @press-enter="addProtoHeader" />
          <a-button size="small" @click="addProtoHeader">添加</a-button>
        </div>
      </a-form-item>

      <!-- 出站 CIDR 白名单（Zero-drop） -->
      <a-form-item label="网络白名单（CIDR）">
        <div v-if="protoForm.allowlist.length" class="ex-chip-list">
          <a-tag v-for="(cidr, idx) in protoForm.allowlist" :key="cidr" closable @close="protoForm.allowlist.splice(idx, 1)">{{ cidr }}</a-tag>
        </div>
        <div class="ex-kv-row">
          <a-input v-model:value="protoDraftCidr" size="small" class="num ex-f2" placeholder="如 10.20.0.0/16 或 192.168.1.10/32" @press-enter="addProtoCidr" />
          <a-button size="small" @click="addProtoCidr">添加</a-button>
        </div>
      </a-form-item>
    </a-form>
  </a-modal>

  <!-- 新建 / 编辑连接器操作弹窗 -->
  <a-modal
    :open="connOpModalOpen"
    centered
    :title="`${editingConnOpCode ? '编辑连接器操作' : '新建连接器操作'} · ${protocolLabel(currentProtocolState.protocol)}`"
    :width="'min(700px, 94vw)'"
    :body-style="{ maxHeight: '74vh', overflowY: 'auto' }"
    :ok-text="editingConnOpCode ? '保存修改' : '创建操作'"
    :confirm-loading="connOpSaving"
    :ok-button-props="{ disabled: readonly }"
    :cancel-button-props="{ disabled: connOpSaving }"
    :closable="!connOpSaving"
    :mask-closable="!connOpSaving"
    @cancel="!connOpSaving && ((connOpModalOpen = false), (editingConnOpCode = null))"
    @ok="saveConnOp"
  >
    <a-form layout="vertical" class="ex-form" :disabled="readonly || connOpSaving">
      <div class="ex-row">
        <a-form-item label="操作编码" required class="ex-f1">
          <a-input v-model:value="connOpForm.code" :disabled="!!editingConnOpCode" class="num" placeholder="如 query_inventory" />
        </a-form-item>
        <a-form-item label="操作名称" required class="ex-f1">
          <a-input v-model:value="connOpForm.name" placeholder="如 实时查询库存" />
        </a-form-item>
        <a-form-item label="用途" required class="ex-f1">
          <a-select
            v-model:value="connOpForm.purpose"
            :options="PURPOSE_OPTIONS.filter(p => p.value !== '')"
          />
        </a-form-item>
      </div>

      <!-- HTTP REST 操作字段 -->
      <template v-if="currentProtocolState.protocol === 'http_rest'">
        <div class="ex-row">
          <a-form-item label="HTTP 方法" class="ex-f1">
            <a-select
              v-model:value="connOpForm.method"
              :options="(connOpForm.purpose === 'fetch' || connOpForm.purpose === 'probe' ? ['GET', 'POST'] : ['POST', 'PUT', 'PATCH', 'DELETE']).map(m => ({ value: m, label: m }))"
            />
          </a-form-item>
          <a-form-item label="相对路径" required class="ex-f2">
            <a-input v-model:value="connOpForm.path" class="num" placeholder="/api/v1/items/{{input.sku}}" />
          </a-form-item>
        </div>
        <a-form-item label="Query 参数模板">
          <div v-if="connOpForm.queryRows.length" class="ex-kv-list">
            <div v-for="(r, idx) in connOpForm.queryRows" :key="idx" class="ex-kv-row">
              <a-input v-model:value="r.key" size="small" class="ex-f1 num" placeholder="参数名" />
              <a-input v-model:value="r.value" size="small" class="ex-f2 num" placeholder="{{input.id}}" />
              <a-button size="small" type="text" danger @click="connOpForm.queryRows.splice(idx, 1)">
                <template #icon><DeleteOutlined /></template>
              </a-button>
            </div>
          </div>
          <div class="ex-kv-row">
            <a-input v-model:value="connOpDraftQKey" size="small" class="ex-f1 num" placeholder="参数名" />
            <a-input v-model:value="connOpDraftQVal" size="small" class="ex-f2 num" placeholder="值或 {{input.xxx}}" @press-enter="addConnOpQueryRow" />
            <a-button size="small" @click="addConnOpQueryRow">添加</a-button>
          </div>
        </a-form-item>
        <div class="ex-row">
          <a-form-item label="请求体映射 JSON（可选）" class="ex-f1">
            <a-textarea v-model:value="connOpForm.requestMappingJson" :rows="3" class="num" placeholder='{"sku": "{{input.sku}}"}' />
          </a-form-item>
          <a-form-item label="响应提取 JSONPath / 映射（可选）" class="ex-f1">
            <a-textarea v-model:value="connOpForm.responseExtractText" :rows="3" class="num" placeholder='$.data 或 {"qty": "$.data.qty"}' />
          </a-form-item>
        </div>
      </template>

      <!-- MCP Client 操作字段 -->
      <template v-else-if="currentProtocolState.protocol === 'mcp_client'">
        <a-form-item label="MCP 工具名 (mcpTool)" required>
          <a-input v-model:value="connOpForm.mcpTool" class="num" placeholder="如 search_knowledge" />
        </a-form-item>
      </template>

      <!-- 消息队列操作字段 -->
      <template v-else-if="currentProtocolState.protocol === 'message_queue'">
        <div class="ex-row">
          <a-form-item label="Topic / Queue" required class="ex-f1">
            <a-input v-model:value="connOpForm.mqTopic" class="num" placeholder="如 orders.dispatch" />
          </a-form-item>
          <a-form-item label="Routing Key（可选）" class="ex-f1">
            <a-input v-model:value="connOpForm.mqRoutingKey" class="num" />
          </a-form-item>
        </div>
        <div v-if="currentProtocolState.protocolConfig?.brokerKind === 'http_bridge'" class="ex-row">
          <a-form-item label="Bridge 方法" class="ex-f1">
            <a-select v-model:value="connOpForm.method" :options="['POST', 'GET'].map(m => ({ value: m, label: m }))" />
          </a-form-item>
          <a-form-item label="Bridge 路径" class="ex-f2">
            <a-input v-model:value="connOpForm.path" class="num" placeholder="/topics/orders" />
          </a-form-item>
        </div>
        <a-form-item label="消息载荷映射 JSON（可选）">
          <a-textarea v-model:value="connOpForm.requestMappingJson" :rows="2" class="num" placeholder='{"orderId": "{{input.orderId}}"}' />
        </a-form-item>
      </template>

      <!-- 知识图谱操作字段 -->
      <template v-else-if="currentProtocolState.protocol === 'knowledge_graph'">
        <div class="ex-row">
          <a-form-item label="查询方言" class="ex-f1">
            <a-select v-model:value="connOpForm.kgDialect" :options="KG_DIALECT_OPTIONS" />
          </a-form-item>
          <a-form-item label="最大跳数" class="ex-f1">
            <a-input-number v-model:value="connOpForm.kgMaxHops" :min="1" :max="4" class="ex-w" />
          </a-form-item>
          <a-form-item label="返回条数上限" class="ex-f1">
            <a-input-number v-model:value="connOpForm.kgLimit" :min="1" :max="200" class="ex-w" />
          </a-form-item>
        </div>
        <div v-if="connOpForm.kgDialect === 'graphrag_http'" class="ex-row">
          <a-form-item label="HTTP 方法" class="ex-f1">
            <a-select v-model:value="connOpForm.method" :options="['POST', 'GET'].map(m => ({ value: m, label: m }))" />
          </a-form-item>
          <a-form-item label="接口路径" class="ex-f2">
            <a-input v-model:value="connOpForm.path" class="num" placeholder="/query/subgraph" />
          </a-form-item>
        </div>
        <a-form-item v-else label="只读图谱查询模板（参数化，禁止写入子句）" required>
          <a-textarea v-model:value="connOpForm.kgQueryTemplate" :rows="4" class="num" placeholder="MATCH (n:Entity {code: $code})-[r*1..2]-(m) RETURN n, r, m LIMIT $limit" />
        </a-form-item>
      </template>

      <!-- 执行策略 & 语义绑定 -->
      <div class="ex-row">
        <a-form-item label="超时 (ms)" class="ex-f1">
          <a-input-number v-model:value="connOpForm.timeoutMs" :min="500" :max="60000" :step="500" class="ex-w" />
        </a-form-item>
        <a-form-item label="读取缓存 TTL (秒)" class="ex-f1">
          <a-input-number v-model:value="connOpForm.cacheTtlS" :min="0" :max="3600" :disabled="connOpForm.purpose !== 'fetch'" class="ex-w" />
        </a-form-item>
        <a-form-item label="失败降级策略" class="ex-f1">
          <a-select v-model:value="connOpForm.fallbackPolicy" :options="FALLBACK_OPTIONS" />
        </a-form-item>
      </div>

      <div class="ex-row">
        <a-form-item label="关联本体对象" class="ex-f1">
          <a-select
            v-model:value="connOpForm.boundObjectTypes"
            mode="multiple"
            allow-clear
            placeholder="选择适用对象类型"
            :options="ontologyObjects.map(o => ({ value: o.code, label: `${o.name} (${o.code})` }))"
          />
        </a-form-item>
        <a-form-item label="AI 调用提示（可选）" class="ex-f1">
          <a-input v-model:value="connOpForm.aiUsageHint" placeholder="简述何时调用此操作" :maxlength="300" />
        </a-form-item>
      </div>
    </a-form>
  </a-modal>

  <!-- 在线调试连接器操作 Drawer -->
  <a-drawer
    :open="!!testOpTarget"
    :width="'min(620px, 96vw)'"
    :title="testOpTarget ? `在线调试 · ${testOpTarget.name}` : '在线调试'"
    @close="testOpTarget = null"
  >
    <template v-if="testOpTarget">
      <div class="ex-test-meta">
        <span class="num fw-600">{{ selected.id }}.{{ testOpTarget.code }}</span>
        <a-tag :color="purposeColor(testOpTarget.purpose)">{{ purposeLabel(testOpTarget.purpose) }}</a-tag>
        <TypeBadge :text="protocolLabel(testOpTarget.protocol)" />
      </div>
      <div class="ex-test-spec num">{{ opSpecSummary(testOpTarget) }}</div>

      <a-form layout="vertical" class="ex-form">
        <a-form-item label="输入参数 JSON">
          <a-textarea v-model:value="testOpInputsJson" :rows="5" class="num" placeholder="{}" />
        </a-form-item>
        <div class="ex-test-bar">
          <label v-if="!isWriteTest" class="switch-field">
            <a-switch v-model:checked="testOpBypassCache" size="small" />
            <span class="t-12">绕过读取缓存</span>
          </label>
          <a-button v-if="isWriteTest && testOpResult?.runId" :loading="testOpRunning" @click="refreshTestReceipt">刷新回执</a-button>
          <a-button v-if="isWriteTest && ['succeeded', 'failed'].includes(testOpResult?.status ?? '')" :disabled="testOpRunning" @click="newTestRequest">开始新调用</a-button>
          <a-button v-if="!isWriteTest || !testOpResult?.runId" type="primary" :loading="testOpRunning" @click="runTestOp">
            <template #icon><PlayCircleOutlined /></template>
            执行调试
          </a-button>
        </div>
      </a-form>

      <div v-if="testOpResult" class="ex-test-result">
        <div class="ex-test-result-head">
          <StatusDot :tone="testOpResult.status === 'running' ? 'running' : testOpResult.status === 'unknown' ? 'warning' : testOpResult.ok ? 'normal' : 'error'" :text="testOpResult.status === 'running' ? '执行中' : testOpResult.status === 'unknown' ? '结果未知' : testOpResult.ok ? '调用成功' : '调用失败'" />
          <span v-if="testOpResult.latencyMs !== undefined" class="num t-12 c-2">{{ testOpResult.latencyMs }} ms</span>
          <a-tag v-if="testOpResult.fromCache">缓存命中</a-tag>
          <a-tag v-if="testOpResult.degraded" color="warning">降级返回</a-tag>
          <a-tag v-if="testOpResult.evidenceTier">{{ testOpResult.evidenceTier }}</a-tag>
          <a-tag v-if="testOpResult.redactedFields?.length" color="orange">已脱敏 {{ testOpResult.redactedFields.length }} 项</a-tag>
        </div>
        <a-alert
          v-if="!testOpResult.ok && testOpResult.status !== 'running' && testOpResult.status !== 'unknown'"
          type="error"
          show-icon
          :message="testOpResult.errorMessage || '执行失败'"
          :description="testOpResult.errorCode ? `错误码：${testOpResult.errorCode}` : undefined"
          class="ui-mb-12"
        />
        <p v-if="testOpResult.runId" class="num">{{ testOpResult.runId }}</p>
        <div v-if="testOpResult.status === 'unknown'" class="ex-test-bar">
          <a-input v-model:value="receiptNote" placeholder="外部核验依据" :maxlength="500" />
          <a-button :disabled="!receiptNote.trim() || testOpRunning" @click="reconcileTest('succeeded')">核实成功</a-button>
          <a-button :disabled="!receiptNote.trim() || testOpRunning" @click="reconcileTest('failed')">核实失败</a-button>
        </div>
        <div v-if="kgPreview" class="ex-kg-bar">
          <a-segmented
            v-model:value="testOpViewTab"
            size="small"
            :options="[{ value: 'graph', label: `图谱预览 (${kgPreview.nodes.length} 节点 / ${kgPreview.edges.length} 边)` }, { value: 'json', label: '原始 JSON' }]"
          />
        </div>
        <div v-if="kgPreview && testOpViewTab === 'graph'" class="ex-kg-preview">
          <div v-if="kgPreview.summary" class="t-12 c-2">{{ kgPreview.summary }}</div>
          <div v-if="kgSvgLayout.nodes.length" class="ex-kg-canvas">
            <svg viewBox="0 0 520 260" class="ex-kg-svg" role="img" aria-label="知识图谱子图预览">
              <g v-for="(edge, idx) in kgSvgLayout.edges" :key="`e-${idx}`">
                <line :x1="edge.x1" :y1="edge.y1" :x2="edge.x2" :y2="edge.y2" class="ex-kg-edge-line" />
                <text :x="edge.mx" :y="edge.my - 4" text-anchor="middle" class="ex-kg-edge-label">{{ edge.type }}</text>
              </g>
              <g v-for="node in kgSvgLayout.nodes" :key="node.id">
                <circle :cx="node.x" :cy="node.y" r="16" class="ex-kg-node-circle" />
                <text :x="node.x" :y="node.y + 30" text-anchor="middle" class="ex-kg-node-label">{{ node.name.slice(0, 12) }}</text>
              </g>
            </svg>
          </div>
          <div class="ex-kg-lists">
            <div class="ex-kg-section">
              <div class="t-12 fw-600 c-2">节点 ({{ kgPreview.nodes.length }})</div>
              <div v-if="!kgPreview.nodes.length" class="t-12 c-3">无节点</div>
              <div v-else class="ex-kg-chips">
                <div v-for="node in kgPreview.nodes" :key="node.id" class="ex-kg-item">
                  <div class="ex-kg-item-head">
                    <span class="fw-600 c-1">{{ node.name }}</span>
                    <a-tag v-if="node.label">{{ node.label }}</a-tag>
                    <span class="num t-12 c-3">{{ node.id }}</span>
                  </div>
                  <div v-if="Object.keys(node.props).length" class="num t-12 c-3">{{ JSON.stringify(node.props) }}</div>
                </div>
              </div>
            </div>
            <div class="ex-kg-section">
              <div class="t-12 fw-600 c-2">关系边 ({{ kgPreview.edges.length }})</div>
              <div v-if="!kgPreview.edges.length" class="t-12 c-3">无关系边</div>
              <div v-else class="ex-kg-chips">
                <div v-for="(edge, idx) in kgPreview.edges" :key="idx" class="ex-kg-item num t-12">
                  <span class="c-1">{{ edge.source }}</span>
                  <span class="ex-kg-rel-badge">{{ edge.type }}</span>
                  <span class="c-1">{{ edge.target }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>
        <pre v-else class="ex-pre ex-pre-tall num">{{ JSON.stringify(testOpResult.data, null, 2) }}</pre>
      </div>
    </template>
  </a-drawer>

  <!-- 发现并导入 MCP 工具 Modal -->
  <a-modal
    :open="mcpModalOpen"
    centered
    :title="`发现 MCP 工具 · ${selected.name}`"
    :width="'min(740px, 94vw)'"
    :body-style="{ maxHeight: '70vh', overflowY: 'auto' }"
    :ok-text="`导入选中工具 (${mcpSelectedNames.length})`"
    :confirm-loading="mcpImporting"
    :ok-button-props="{ disabled: readonly || mcpDiscovering || !mcpSelectedNames.length }"
    :cancel-button-props="{ disabled: mcpImporting }"
    @cancel="!mcpImporting && (mcpModalOpen = false)"
    @ok="importSelectedMcpTools"
  >
    <div v-if="mcpDiscovering" class="ex-mcp-state"><a-skeleton active :paragraph="{ rows: 5 }" /></div>
    <a-alert v-else-if="mcpError" type="error" :message="mcpError" show-icon>
      <template #action><a-button size="small" @click="openMcpDiscover">重试</a-button></template>
    </a-alert>
    <a-empty v-else-if="!mcpTools.length" description="未从远端 MCP 服务发现可用工具" />
    <div v-else class="ex-mcp-list">
      <div class="ex-mcp-head">
        <span class="t-12 c-2">发现 {{ mcpTools.length }} 个工具，勾选并指定用途后一键导入</span>
        <a-button size="small" @click="openMcpDiscover">重新探测</a-button>
      </div>
      <div v-for="t in mcpTools" :key="t.name" class="ex-mcp-item">
        <div class="ex-mcp-main">
          <a-checkbox
            :checked="mcpSelectedNames.includes(t.name)"
            @change="toggleMcpTool(t.name, $event.target.checked)"
          >
            <strong class="num">{{ t.name }}</strong>
            <span v-if="t.title && t.title !== t.name" class="c-2"> · {{ t.title }}</span>
          </a-checkbox>
          <div v-if="t.description" class="t-12 c-3 ex-mcp-desc">{{ t.description }}</div>
        </div>
        <a-select
          v-model:value="mcpPurposeMap[t.name]"
          size="small"
          class="ex-mcp-purpose"
          :options="[{ value: 'fetch', label: 'fetch · 实时读取' }, { value: 'action', label: 'action · 写回动作' }]"
        />
      </div>
    </div>
  </a-modal>
</template>

<style scoped>
.ex-search { width: 320px; max-width: 100%; }
.ex-cat-inner { height: 100%; flex: 1; min-height: 0; display: flex; flex-direction: column; }
.ex-sub-wrap { padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.ex-name { height: auto; padding: 0; text-align: left; max-width: 100%; display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: var(--fw-strong); }
.ex-row-link { height: auto; padding: 0; }
.ex-cell-sub { display: flex; align-items: center; gap: 6px; min-width: 0; font-size: var(--fs-12); line-height: 18px; margin-top: 4px; }
.ex-cell-id { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ex-auth-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.ex-auth-select { min-width: 200px; flex: 1; }
.ex-table { flex: 1; min-height: 0; min-width: 0; }
.ex-systems-table :deep(.ant-table-placeholder .ant-table-cell) { color: var(--g9); }
.ex-pager { flex: none; padding: var(--space-2) var(--space-5); border-top: 1px solid var(--divider-subtle); }
.ex-alert { margin: 12px 24px 0; flex: none; }
.ex-detail-loading { padding: var(--detail-body-padding); overflow: auto; }
.ex-overview { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; padding: 18px 24px 28px; overflow-y: auto; gap: 20px; }
.ex-overview-sections { display: flex; flex-direction: column; gap: 20px; }
.ex-section-block { padding-bottom: 18px; border-bottom: 1px solid var(--divider-subtle); }
.ex-section-block:last-child { border-bottom: 0; padding-bottom: 0; }
.ex-card-head { display: flex; gap: var(--space-3); align-items: center; justify-content: space-between; margin-bottom: 10px; }
.ex-card-head > h3 { margin: 0; font-size: var(--font-section); font-weight: 600; color: var(--text-1); }
.ex-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 24px; margin: 0; }
.ex-facts > div { display: grid; grid-template-columns: 96px minmax(0, 1fr); gap: 8px; align-items: baseline; min-width: 0; }
.ex-facts dt { color: var(--text-3); font-size: var(--font-caption); line-height: 20px; }
.ex-facts dd { margin: 0; color: var(--text-1); font-size: var(--font-body); line-height: 20px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ex-facts .ex-fact-full { grid-column: 1 / -1; }
p.ex-note { color: var(--text-3); font-size: var(--font-caption); line-height: 20px; margin: 10px 0 0; }
p.ex-no-actions { padding: 12px 0; margin: 0; }
.ex-linked { display: flex; flex-direction: column; min-height: 0; }
.ex-action-link { display: flex; flex: none; justify-content: space-between; align-items: center; gap: 16px; min-height: 36px; padding: 6px 0; border-bottom: 1px solid var(--divider-subtle); font-size: var(--fs-14); }
.ex-action-link:last-child { border-bottom: 0; }
.ex-action-link > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ex-action-link > span + span { flex: none; font-size: var(--fs-12); }
.ex-danger-zone { display: flex; flex: none; justify-content: space-between; align-items: center; gap: var(--space-4); padding-top: 12px; border-top: 1px solid var(--divider-subtle); font-size: var(--font-body); }
.ex-tab-body { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.ex-tab-body > .ex-table { padding: 0 24px; }
.ex-toolbar { flex: none; display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); padding: 14px 24px; }
.ex-purpose { width: 140px; }
.ex-spacer { flex: 1; }
.ex-tab-empty { flex: 1; overflow: auto; padding: var(--detail-body-padding); }
.ex-tab-empty p { margin: 12px 0 20px; max-width: 720px; line-height: 24px; }
.ex-ell { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.ex-res { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.ex-dot { display: inline-block; width: 6px; height: 6px; flex: none; border-radius: 50%; background: currentColor; }
.ex-dr-status { display: flex; align-items: center; gap: 8px; margin-bottom: 16px; }
.ex-dr-note { margin-bottom: 16px; padding: 10px 12px; background: var(--g2); border-radius: var(--radius); }
.ex-desc :deep(.ant-descriptions-item-label) { width: 120px; }
.ex-desc :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.ex-desc :deep(.ant-descriptions-item-content) { overflow-wrap: anywhere; }
.ex-dr-sub { margin: 16px 0 6px; }
.ex-pre { background: var(--g2); border: var(--border); border-radius: var(--radius); padding: 8px 12px; margin: 0; color: var(--g9); white-space: pre-wrap; overflow-wrap: anywhere; }
.ex-foot { display: flex; justify-content: flex-end; }
.ex-foot-gap { gap: 8px; align-items: center; }
.ex-err { margin-right: auto; }
.ex-row { display: flex; gap: 12px; }
.ex-f1 { flex: 1; min-width: 0; }
.ex-f2 { flex: 2; min-width: 0; }
.ex-w { width: 100%; }
.ex-used { margin-top: 6px; }
.ex-form :deep(.ant-form-item) { margin-bottom: var(--space-4); }
.ex-section { padding-top: 20px; border-top: var(--border); }
.ex-proto-panel { margin-bottom: var(--space-4); padding: 12px 14px 4px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); }
.ex-proto-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
.ex-proto-panel-title { font-size: var(--font-body); font-weight: 600; color: var(--text-1); }
.ex-proto-hint { margin: -4px 0 10px; line-height: 18px; }
.ex-proto-radios { display: flex; flex-wrap: wrap; }
.ex-kv-list { display: flex; flex-direction: column; gap: 6px; margin-bottom: 6px; }
.ex-kv-row { display: flex; align-items: center; gap: 8px; }
.ex-chip-list { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.ex-op-name { display: flex; flex-direction: column; min-width: 0; }
.ex-op-actions { display: inline-flex; align-items: center; gap: 10px; }
.ex-kg-bar { margin-bottom: 10px; }
.ex-kg-preview { display: flex; flex-direction: column; gap: 12px; }
.ex-kg-canvas { border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); overflow: hidden; }
.ex-kg-svg { width: 100%; height: 240px; display: block; }
.ex-kg-edge-line { stroke: var(--text-3); stroke-width: 1.4; stroke-opacity: 0.7; }
.ex-kg-edge-label { fill: var(--text-3); font-size: 10px; }
.ex-kg-node-circle { fill: var(--brand); fill-opacity: 0.16; stroke: var(--brand); stroke-width: 2; }
.ex-kg-node-label { fill: var(--text-1); font-size: 11px; font-weight: 500; }
.ex-kg-lists { display: flex; flex-direction: column; gap: 10px; max-height: 280px; overflow-y: auto; }
.ex-kg-section { display: flex; flex-direction: column; gap: 6px; }
.ex-kg-chips { display: flex; flex-direction: column; gap: 6px; }
.ex-kg-item { padding: 6px 10px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.ex-kg-item-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; width: 100%; }
.ex-kg-rel-badge { padding: 1px 6px; border-radius: 4px; background: var(--brand-bg); color: var(--brand-text); font-size: 11px; }
.ex-test-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }
.ex-test-spec { padding: 8px 10px; background: var(--surface-subtle); border: var(--border); border-radius: var(--radius); font-size: var(--fs-12); color: var(--text-2); margin-bottom: 14px; overflow-wrap: anywhere; }
.ex-test-bar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }
.ex-test-result { border-top: 1px solid var(--divider-subtle); padding-top: 14px; }
.ex-test-result-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px; }
.ex-pre-tall { max-height: 360px; overflow: auto; font-size: var(--fs-12); }
.ex-mcp-state { padding: 12px 0; }
.ex-mcp-list { display: flex; flex-direction: column; gap: 8px; }
.ex-mcp-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }
.ex-mcp-item { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 10px 12px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); }
.ex-mcp-main { flex: 1; min-width: 0; }
.ex-mcp-desc { margin-top: 4px; padding-left: 24px; line-height: 18px; }
.ex-mcp-purpose { width: 148px; flex: none; }
@media (max-width: 1050px) {
  .ex-facts { grid-template-columns: 1fr; }
}
</style>
