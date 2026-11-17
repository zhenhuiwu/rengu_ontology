<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

/** 系统列表 → 基本信息 / 接口 / 调用；接口编辑使用独立全量版本快照，未知结果只对账。 */
import { computed, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { fitColumns } from '@/tableColumns';
import { QuestionCircleOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import ActionHttpMappingEditor from '@/pages/ontology/ActionHttpMappingEditor.vue';
import SourceDatabaseBindingModal from './SourceDatabaseBindingModal.vue';
import { getHttpEndpoints, queryHttpEndpoints, saveHttpEndpoints, type HttpEndpoint, type HttpEndpointSet } from '@/api/integration';
import { useConfirmStore } from '@/stores/confirm';
import { useAuthStore } from '@/stores/auth';
import { useReadonly } from '@/composables/useReadonly';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { paginate, EMPTY } from '@/mock';
import { EXT_SYSTEMS, extCalls, type CallResult, type ExtCall, type ExtOp, type ExtSample, type ExtSystem } from '@/mock/extsys';
import { ACTION_TYPES, runsOf, type ActionType, type ActionRun } from '@/mock/actionEvent';
import { ACTIONS, RULE_CONFIRMER, OBJ_KIND_LABEL, type ActionRecord } from '@/mock/actions';
import { currentApiContext, isApiError } from '@/api/http';
import { integrationApi, queryExtSystems, getExtSystem, createExtSystem, updateExtSystem, testExtSystem, listExtCalls, getWritebackCall, markWritebackChecked, type ExtCallPage, type ExtSystemDto, type LinkedActionTypeDto } from '@/api/integration';
import { getActionAuthorizations, saveActionAuthorizations } from '@/api/integration';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const { readonly, reason } = useReadonly();
const selectedId = computed(() => q('sys'));
type DetailTab = 'overview' | 'endpoints' | 'calls';
const activeTab = computed<DetailTab>(() => q('call') ? 'calls' : ['endpoints', 'calls'].includes(q('tab')) ? q('tab') as DetailTab : 'overview');
const openSystem = (id: string) => setQuery({ sys: id, tab: 'overview', call: undefined, edit: undefined, result: undefined });
const backToList = () => setQuery({ sys: undefined, tab: undefined, call: undefined, edit: undefined, result: undefined });
const changeTab = (tab: string) => setQuery({ tab, call: undefined });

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
function searchSystems() { systemKeyword.value = systemSearch.value.trim(); systemPage.value = 1; }
const filteredSystems = computed(() => systems.filter(s => !systemKeyword.value || [s.name, s.id, s.vendor].some(v => v.toLowerCase().includes(systemKeyword.value.toLowerCase()))));
const systemRows = computed(() => real ? systems : paginate(filteredSystems.value, { page: systemPage.value, size: systemSize.value }).items);
const systemCount = computed(() => real ? systemTotal.value : filteredSystems.value.length);
watch(systemSize, () => { systemPage.value = 1; });
let systemSeq = 0;
async function loadSystems() {
  const seq = ++systemSeq, key = contextKey();
  if (!real) return;
  if (systemsContext.value !== key) { systems.splice(0); systemTotal.value = 0; systemsContext.value = key; }
  systemsLoading.value = false;
  if (selectedId.value) return;
  systemsLoading.value = true; systemsError.value = '';
  try { const result = await queryExtSystems(systemPage.value, systemSize.value, { kw: systemKeyword.value });
    if (seq !== systemSeq || key !== contextKey() || selectedId.value) return;
    systems.splice(0, systems.length, ...result.items); systemTotal.value = result.total;
    if (result.page !== systemPage.value) systemPage.value = result.page;
  } catch (e) { if (seq === systemSeq && key === contextKey() && !selectedId.value) { systemsError.value = errorText(e); systems.splice(0); } }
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
  { title: '系统名称 / 编号', key: 'name', width: 196, ellipsis: true },
  { title: '类别', key: 'category', dataIndex: 'category', width: 80, ellipsis: true },
  { title: '系统地址', key: 'endpoint', width: 200, ellipsis: true },
  { title: '环境', key: 'env', width: 68 },
  { title: '状态', key: 'status', width: 76 },
  { title: '关联动作', key: 'actionCount', width: 84 },
  { title: '负责人', key: 'owner', dataIndex: 'owner', width: 96, ellipsis: true },
  { title: '操作', key: 'op', width: 68 },
]);
const endpointColumns = fitColumns([
  { title: '接口名称 / 标识', key: 'name', width: 190, ellipsis: true },
  { title: '用途', key: 'purpose', width: 110 },
  { title: '请求地址', key: 'request', width: 250, ellipsis: true },
  { title: '说明', key: 'description', dataIndex: 'description', width: 180, ellipsis: true },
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
const endpointParams = ref<string[]>([]);
const endpointObjectFields = ref<string[]>([]);
const endpointMappingEditor = ref<{ validate: () => boolean } | null>(null);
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
    const full = await getHttpEndpoints(id);
    if (seq !== endpointEditSeq || id !== selectedId.value || key !== contextKey() || readonly.value) return;
    const current = row ? full.endpoints.find(item => item.id === row.id) : undefined;
    if (row && !current) { message.warning('该接口已被删除，请刷新接口列表'); await loadEndpoints(); return; }
    if (!row && full.endpoints.length >= 32) { message.warning('每个系统最多配置 32 个接口'); return; }
    endpointSet.value = JSON.parse(JSON.stringify(full));
    endpointEditSystem.value = id; endpointEditContext.value = key; endpointConflict.value = false;
  endpointOldId.value = row?.id ?? '';
  endpointEdit.value = current ? JSON.parse(JSON.stringify(current)) : { id: createDefinitionCode('endpoint'), name: '', description: '', purpose: 'action', method: 'POST', path: '', httpMapping: null };
  endpointParams.value = (endpointEdit.value?.httpMapping?.request ?? []).map((r: any) => r.source).filter((v: unknown): v is string => typeof v === 'string' && v.startsWith('params.')).map((v: string) => v.slice(7));
  endpointObjectFields.value = (endpointEdit.value?.httpMapping?.request ?? []).map((r: any) => r.source).filter((v: unknown): v is string => typeof v === 'string' && v.startsWith('object.')).map((v: string) => v.slice(7));
  } catch (e) { if (seq === endpointEditSeq && key === contextKey()) apiFail(e); }
  finally { if (seq === endpointEditSeq && key === contextKey()) endpointBusy.value = false; }
}
async function persistEndpoint(remove = false) {
  const row = endpointEdit.value, set = endpointSet.value, id = endpointEditSystem.value, key = endpointEditContext.value, seq = endpointEditSeq;
  const current = () => seq === endpointEditSeq && key === contextKey() && id === selectedId.value && !readonly.value;
  if (!row || !set || endpointBusy.value || endpointConflict.value || !current()) return;
  if (!remove && (!/^[a-z][a-z0-9_]{0,63}$/.test(row.id) || !row.name.trim() || !/^\/(?!\/)[^?#\s]*$/.test(row.path))) { message.warning('请填写有效的接口标识、名称和同源路径'); return; }
  if (!remove && row.purpose === 'action' && endpointMappingEditor.value && !endpointMappingEditor.value.validate()) { message.warning('请完善请求和响应字段映射'); return; }
  if (!remove && set.endpoints.some(x => x.id === row.id && x.id !== endpointOldId.value)) { message.warning('接口标识已存在'); return; }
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
const formSnap = ref('');
let editSeq = 0;
watch([editKey, contextKey], async ([k, key]) => {
  const seq = ++editSeq; editingRecord.value = undefined;
  if (!k) return;
  Object.assign(form, blank()); formSnap.value = JSON.stringify(form);
  if (real && k !== 'new') {
    try { const item = await getExtSystem(k); if (seq !== editSeq || key !== contextKey() || k !== editKey.value) return;
      editingRecord.value = { key, item }; Object.assign(form, item); formSnap.value = JSON.stringify(form);
    } catch (e) { if (seq === editSeq && key === contextKey()) apiFail(e); }
    return;
  }
  Object.assign(form, k === 'new' ? blank() : JSON.parse(JSON.stringify(editing.value ?? blank())));
  formSnap.value = JSON.stringify(form);
}, { immediate: true });

const formDirty = computed(() => !!editKey.value && JSON.stringify(form) !== formSnap.value);
useUnsavedGuard(formDirty);
const retryText = (f: ExtSystem) => (f.idempotent && f.maxRetry
  ? `外部明确失败时最多 ${f.maxRetry} 次；超时不重试，标记结果未知`
  : '不重试：外部明确失败转人工；超时标记结果未知，人工对账');
watch(() => form.idempotent, (v) => { if (!v) form.maxRetry = 0; });
const formErrors = computed(() => {
  const e: string[] = [];
  if (!form.name.trim()) e.push('请填写系统名称');
  else if (systems.some((s) => s.name === form.name.trim() && s.id !== editing.value?.id)) e.push('系统名称已存在');
  if (!form.vendor.trim()) e.push('请填写供应商');
  const endpoint = form.endpoint.trim();
  if (!/^database:\/\/[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(endpoint)) try {
    const url = new URL(endpoint);
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.port === '0' || /[\s\\]/.test(endpoint)) e.push('系统地址须为有效的 HTTP 或 HTTPS 地址');
    else if (url.username || url.password || /^https?:\/\/[^/]*@/i.test(endpoint)) e.push('系统地址不能包含用户名或密码，请使用认证配置');
    else if (endpoint.includes('?') || endpoint.includes('#')) e.push('系统地址暂不支持查询参数或片段，请在接口中配置请求参数');
    else {
      const rawPath = endpoint.match(/^https?:\/\/[^/]+(\/.*)?$/i)?.[1] ?? '';
      if (rawPath && (!/^\/(?:[A-Za-z0-9_~.!$&'()*+,;=:@-]+(?:\/[A-Za-z0-9_~.!$&'()*+,;=:@-]+)*\/?)?$/.test(rawPath) || rawPath.split('/').some(part => part === '.' || part === '..'))) e.push('基础路径格式无效，请使用如 /api 的规范路径');
    }
  } catch { e.push('系统地址须为有效的 HTTP 或 HTTPS 地址'); }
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
  formSnap.value = JSON.stringify(form);
  setQuery({ edit: undefined });
}
const savingEdit = ref(false);
async function saveEdit() {
  if (savingEdit.value) return;
  savingEdit.value = true;
  try {
  if (readonly.value || real && editKey.value !== 'new' && !editing.value) return;
  const key = contextKey(), seq = editSeq;
  const current = () => !readonly.value && key === contextKey() && seq === editSeq;
  const isNew = real ? editKey.value === 'new' : !editing.value;
  const before = editing.value;
  const diff = before ? (['name', 'endpoint', 'auth', 'timeoutMs', 'maxRetry', 'rateLimit', 'owner', 'status', 'idempotent'] as const)
    .filter((k) => before[k] !== form[k]).map((k) => ({ label: ({ name: '名称', endpoint: '接口地址', auth: '认证方式', timeoutMs: '超时', maxRetry: '最多重试', rateLimit: '限流', owner: '负责人', status: '状态', idempotent: '幂等' } as Record<string, string>)[k], value: `${String(before[k])} → ${String(form[k])}` })) : [];
  const ok = await confirm.ask({
    title: isNew ? '新建外部系统' : '保存外部系统配置', target: `${form.name || '未命名'}（${form.vendor || '—'}）`, okText: '保存',
    fields: isNew ? [{ label: '接口地址', value: form.endpoint }, { label: '环境', value: form.env }, { label: '负责人', value: form.owner }] : diff.length ? diff : [{ label: '修改', value: '无变化' }],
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
    formSnap.value = JSON.stringify(form);
    await setQuery({ edit: undefined, sys: saved.id, tab: 'overview', call: undefined });
    if (!isNew) await loadLinked(saved.id);
    message.success(isNew ? `已新建外部系统：${saved.name}` : `已保存：${saved.name}`);
    return;
  }
  const next: ExtSystem = { ...JSON.parse(JSON.stringify(form)), name: form.name.trim(), vendor: form.vendor.trim(), endpoint: form.endpoint.trim(), retry: retryText(form), idemKey: form.idempotent ? form.idemKey : '-' };
  if (isNew) {
    next.id = `EXT-N${String(systems.filter((s) => s.id.startsWith('EXT-N')).length + 1).padStart(2, '0')}`;
    systems.push(next);
  } else Object.assign(before!, next);
  formSnap.value = JSON.stringify(form);
  setQuery({ edit: undefined, sys: next.id, tab: 'overview', call: undefined });
  message.success(isNew ? `已新建外部系统：${next.name}` : `已保存：${next.name}`);
  } finally { savingEdit.value = false; }
}
const deletion = useDefinitionDelete('external', {
  target: () => selected.value.id ? { id: selected.value.id, name: `${selected.value.name}（${selected.value.id}）` } : undefined,
  enabled: () => real && !readonly.value && !editKey.value && !savingEdit.value && !endpointEdit.value && !endpointBusy.value && !probe.value && !authorization.value && !authorizationBusy.value && !databaseBindingOpen.value,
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
    <a-tooltip v-if="!selectedId" :title="reason"><a-button type="primary" :disabled="readonly" @click="openEdit('new')">新建外部系统</a-button></a-tooltip>
  </Teleport>
  <div class="ex">
    <section v-if="!selectedId" class="panel ex-list" aria-label="外部系统列表">
      <div class="ex-section-head">
        <a-input-search v-model:value="systemSearch" class="ex-search" placeholder="搜索系统名称、编号或供应商" allow-clear @search="searchSystems" @change="!systemSearch && searchSystems()" />
      </div>
      <a-alert v-if="systemsError" type="error" :message="systemsError" show-icon class="ex-alert"><template #action><a-button size="small" @click="loadSystems">重试</a-button></template></a-alert>
      <div ref="systemViewport" class="ex-table paged-scroll">
        <a-table size="small" table-layout="fixed" row-key="id" :columns="systemColumns" :data-source="systemRows" :loading="systemsLoading" :pagination="false" class="ex-systems-table" :locale="{ emptyText: systemsError ? '加载失败，请重试' : systemKeyword ? '没有符合搜索条件的系统' : '暂无外部系统' }">
          <template #bodyCell="{ column, record }">
            <div v-if="column.key === 'name'"><a-button type="link" class="ex-name" @click="openSystem(record.id)">{{ record.name }}</a-button><div class="ex-cell-sub"><span class="num c-3 ex-cell-id">{{ record.id }}</span><a-tag class="ex-proto-tag" :color="isDbEndpoint(record.endpoint) ? 'blue' : undefined">{{ isDbEndpoint(record.endpoint) ? '数据库直写' : 'HTTP(S) 接口' }}</a-tag></div></div>
            <span v-else-if="column.key === 'endpoint'" class="num ex-ell" :title="record.endpoint">{{ record.endpoint }}</span>
            <a-tag v-else-if="column.key === 'env'">{{ record.env }}</a-tag>
            <span v-else-if="column.key === 'status'" class="ex-status" :class="{ 'tl-failed': record.status === '降级' }"><span class="ex-dot" aria-hidden="true" />{{ record.status }}</span>
            <span v-else-if="column.key === 'actionCount'" class="num">{{ actionCount(record) }}</span>
            <a-button v-else-if="column.key === 'op'" type="link" class="ex-row-link" @click="openSystem(record.id)">详情</a-button>
          </template>
        </a-table>
      </div>
      <AppPagination v-model:page="systemPage" v-model:size="systemSize" v-model:mode="systemSizeMode" :total="systemCount" :empty="false" unit="个系统" class="ex-pager" />
    </section>

    <section v-else class="panel ex-detail" aria-label="外部系统详情">
      <div class="ex-detail-head">
        <a-button type="text" class="ex-back" @click="backToList">← 返回系统列表</a-button>
        <div class="ex-title"><h2>{{ selected.name || selectedId }}</h2><span v-if="selected.id" class="ex-status" :class="{ 'tl-failed': selected.status === '降级' }"><span class="ex-dot" aria-hidden="true" />{{ selected.status }}</span><a-tag v-if="selected.id">{{ selected.env }}</a-tag><a-tag v-if="selected.id" :color="selected.endpoint.startsWith('database://') ? 'blue' : undefined">{{ selected.endpoint.startsWith('database://') ? '数据库直写' : 'HTTP(S) 接口' }}</a-tag></div>
        <div class="c-3 ex-detail-meta"><span class="num">{{ selectedId }}</span><template v-if="selected.id"> · {{ selected.category }} · {{ selected.vendor }}</template></div>
      </div>
      <a-tabs :active-key="activeTab" class="ex-tabs" @change="changeTab"><a-tab-pane key="overview" tab="基本信息" /><a-tab-pane key="endpoints" tab="系统接口" /><a-tab-pane key="calls" tab="调用记录" /></a-tabs>
      <div v-if="detailLoading" class="ex-detail-loading"><a-skeleton active :paragraph="{ rows: 7 }" /></div>
      <div v-else-if="detailError" class="ex-detail-loading"><a-alert type="error" :message="detailError" show-icon><template #action><a-button size="small" @click="loadLinked(selectedId)">重试</a-button></template></a-alert></div>
      <template v-else-if="selected.id">
        <div v-if="activeTab === 'overview'" class="ex-overview">
          <div class="ex-overview-grid">
            <section class="ex-info-card">
              <div class="ex-card-head"><h3>基本资料</h3><a-button :disabled="readonly" @click="openEdit(selected.id)">编辑信息</a-button></div>
              <dl class="ex-facts"><div><dt>系统名称</dt><dd :title="String(selected.name)">{{ selected.name }}</dd></div><div><dt>系统编号</dt><dd class="num" :title="String(selected.id)">{{ selected.id }}</dd></div><div><dt>类别</dt><dd :title="String(selected.category)">{{ selected.category }}</dd></div><div><dt>供应商 / 产品</dt><dd :title="String(selected.vendor)">{{ selected.vendor }}</dd></div><div><dt>运行环境</dt><dd :title="String(selected.env)">{{ selected.env }}</dd></div><div><dt>负责人</dt><dd :title="String(selected.owner || '—')">{{ selected.owner || '—' }}</dd></div></dl>
            </section>
            <section class="ex-info-card">
              <div class="ex-card-head"><h3>连接与认证</h3><a-button v-if="real && !selected.endpoint.startsWith('database://')" :disabled="readonly" @click="openAuthorization">动作授权</a-button><a-button v-if="real && selected.endpoint.startsWith('database://')" :disabled="readonly" @click="databaseBindingOpen = true">数据库写回授权</a-button></div>
              <dl class="ex-facts ex-facts-wide"><div><dt>系统基础地址</dt><dd class="num" :title="String(selected.endpoint)">{{ selected.endpoint }}</dd></div><div><dt>认证方式</dt><dd :title="String(selected.auth)">{{ selected.auth }}</dd></div><div v-if="selected.auth !== '无需授权'"><dt>凭证说明</dt><dd :title="String(selected.authDetail || '—')">{{ selected.authDetail || '—' }}</dd></div></dl>
              <p v-if="selected.endpoint.startsWith('database://')" class="ex-note">数据库写回使用独立授权的写账号、固定动作版本和字段映射。</p>
              <div v-else class="ex-probe-tools"><a-button v-if="real" :disabled="readonly" :loading="probeBusy" @click="openProbe">探测配置</a-button><a-tooltip :title="readonly ? reason : !real ? testUnavailable : undefined"><a-button :disabled="!real || readonly || selected.status === '停用'" :loading="testing" @click="testCall">测试调用</a-button></a-tooltip></div>
            </section>
            <section class="ex-info-card">
              <div class="ex-card-head"><h3>调用策略</h3></div>
              <dl class="ex-facts"><div><dt>幂等支持</dt><dd :title="String(selected.idempotent ? '支持' : '不支持')">{{ selected.idempotent ? '支持' : '不支持' }}</dd></div><div><dt>幂等键</dt><dd class="num" :title="String(selected.idempotent ? selected.idemKey : '—')">{{ selected.idempotent ? selected.idemKey : '—' }}</dd></div><div><dt>请求超时</dt><dd class="num">{{ selected.timeoutMs / 1000 }} 秒</dd></div><div><dt>限流</dt><dd :title="String(selected.rateLimit || '—')">{{ selected.rateLimit || '—' }}</dd></div><div class="ex-fact-full"><dt>重试策略</dt><dd :title="String(selected.retry || retryText(selected))">{{ selected.retry || retryText(selected) }}</dd></div></dl>
              <p class="ex-note">结果未知不重试，先核实再对账。</p>
            </section>
            <section class="ex-info-card">
              <div class="ex-card-head"><h3>关联动作</h3><span class="c-3">{{ linked.length }} 个动作</span></div>
              <div ref="linkedViewport" class="ex-linked"><router-link v-for="a in linked.slice((linkedPage - 1) * linkedSize, linkedPage * linkedSize)" :key="a.id" :title="`${a.name} · ${a.id}`" :to="{ path: '/build/ontology/action-types', query: { action: a.id } }" class="ex-action-link"><span>{{ a.name }}</span><span class="num c-3">{{ a.id }} ↗</span></router-link></div>
              <p v-if="!linked.length" class="ex-note ex-no-actions">{{ selected.usage?.text || '暂无关联动作类型' }}</p>
              <AppPagination v-model:page="linkedPage" :size="linkedSize" :total="linked.length" variant="simple" unit="个动作" :empty="false" />
            </section>
          </div>
          <div v-if="real" class="ex-danger-zone"><strong>删除系统</strong><a-tooltip :title="readonly ? reason : deletion.error.value"><a-button danger :disabled="!deletion.allowed.value" :loading="deletion.busy.value" @click="deletion.run">删除系统</a-button></a-tooltip></div>
          <a-alert v-if="deletion.error.value" type="error" :message="deletion.error.value" show-icon />
        </div>

        <template v-else-if="activeTab === 'endpoints'">
          <div v-if="selected.endpoint.startsWith('database://')" class="ex-tab-empty"><h3>数据库写回授权</h3><p class="c-3">数据库系统通过授权管理目标对象、动作版本与字段映射；业务更新和幂等回执在同一源事务提交。</p><a-button :disabled="readonly || !real" @click="databaseBindingOpen = true">管理数据库写回授权</a-button></div>
          <div v-else-if="!real" class="ex-tab-empty"><a-empty description="演示系统暂无可配置的接口目录" /></div>
          <template v-else>
            <div class="ex-toolbar"><a-input-search v-model:value="endpointSearch" class="ex-search" placeholder="搜索接口名称、标识或路径" allow-clear @search="searchEndpoints" @change="!endpointSearch && searchEndpoints()" /><a-select v-model:value="endpointPurpose" aria-label="接口用途" class="ex-purpose" :options="[{value:'',label:'全部用途'},{value:'probe',label:'只读探测'},{value:'action',label:'业务执行'}]" /><span class="ex-spacer" /><a-button type="primary" :disabled="readonly || endpointBusy" :loading="endpointBusy && !endpointEdit" @click="editEndpoint()">新建接口</a-button></div>
            <a-alert v-if="endpointError" type="error" :message="endpointError" show-icon class="ex-alert"><template #action><a-button size="small" @click="loadEndpoints">重试</a-button></template></a-alert>
            <div ref="endpointViewport" class="ex-table paged-scroll"><a-table size="small" table-layout="fixed" row-key="id" :columns="endpointColumns" :data-source="endpointRows" :loading="endpointLoading" :pagination="false" class="ex-endpoints-table" :locale="{ emptyText: endpointError ? '加载失败，请重试' : endpointKeyword || endpointPurpose ? '没有符合筛选条件的接口' : '暂无接口，可新建只读探测或业务执行接口' }">
              <template #bodyCell="{ column, record }"><template v-if="column.key === 'name'"><strong class="ex-ell" :title="record.name">{{ record.name }}</strong><div class="num c-3 ex-cell-sub">{{ record.id }}</div></template><a-tag v-else-if="column.key === 'purpose'">{{ record.purpose === 'probe' ? '只读探测' : '业务执行' }}</a-tag><span v-else-if="column.key === 'request'" class="num ex-ell" :title="`${record.method} ${record.path}`">{{ record.method }} {{ record.path }}</span><span v-else-if="column.key === 'linked'" class="ex-ell" :title="endpointActions(record)">{{ endpointActions(record) }}</span><a-button v-else-if="column.key === 'op'" type="link" class="ex-row-link" :disabled="readonly || endpointBusy" @click="editEndpoint(record)">配置</a-button></template>
            </a-table></div>
            <AppPagination v-model:page="endpointPage" v-model:size="endpointSize" v-model:mode="endpointSizeMode" :total="endpointTotal" :empty="false" unit="个接口" class="ex-pager" />
          </template>
        </template>

        <template v-else-if="activeTab === 'calls'">
          <div class="ex-toolbar"><span class="c-2">调用结果</span><a-radio-group v-model:value="result" button-style="solid"><a-radio-button v-for="k in ['全部', '成功', '失败', '结果未知']" :key="k" :value="k">{{ k }}</a-radio-button></a-radio-group><span class="ex-spacer" /><a-button :loading="callsLoading" @click="loadCalls">刷新</a-button></div>
          <a-alert v-if="callsError" type="error" :message="callsError" show-icon class="ex-alert"><template #action><a-button size="small" @click="loadCalls">重试</a-button></template></a-alert>
          <div ref="callsViewport" class="ex-table paged-scroll"><a-table size="small" table-layout="fixed" row-key="id" :columns="cols" :loading="callsLoading" :data-source="paged.items" :pagination="false" class="ex-calls-table" :locale="{ emptyText: callsError ? '加载失败，请重试' : result === '全部' ? '暂无调用记录' : '暂无该结果的调用记录' }">
            <template #bodyCell="{ column, record }"><span v-if="column.key === 'time'" class="num ex-ell" :title="record.time">{{ record.time }}</span><span v-else-if="column.key === 'target'" class="num ex-ell" :title="record.target">{{ record.target }}</span><span v-else-if="column.key === 'idemKey'" class="num c-3 ex-ell" :title="record.idemKey">{{ record.idemKey ?? EMPTY }}</span><span v-else-if="column.key === 'ms'" class="num">{{ record.ms }} ms</span><span v-else-if="column.key === 'attempt'" class="num c-2">{{ record.attempt }}</span><span v-else-if="column.key === 'http'" class="num" :class="record.http && record.http !== 200 ? 'tl-failed' : ''">{{ record.http ?? EMPTY }}</span><a-tooltip v-else-if="column.key === 'actor'" :title="record.actor" placement="topLeft"><span class="ex-ell">{{ record.actor }}</span></a-tooltip><span v-else-if="column.key === 'result'" class="ex-res" :class="tl(record.result)"><QuestionCircleOutlined v-if="record.result === '结果未知'" /><span v-else class="ex-dot" aria-hidden="true" />{{ resultText(record.result) }}</span><a-button v-else-if="column.key === 'op'" type="link" class="ex-row-link" @click="openCall(record.id)">详情</a-button></template>
          </a-table></div>
          <AppPagination v-model:page="page" v-model:size="callsSize" v-model:mode="callsSizeMode" :total="callTotal" :empty="false" unit="次调用" class="ex-pager" />
        </template>
      </template>
      <a-empty v-else description="未找到该外部系统" class="ex-tab-empty" />
    </section>
  </div>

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

  <a-drawer :open="!!editKey" :width="'min(640px, 100vw)'" :title="editing ? `编辑外部系统 · ${editing.name}` : '新建外部系统'" :closable="!savingEdit" :mask-closable="!savingEdit" :keyboard="!savingEdit" @close="closeEdit">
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
      <a-form-item label="系统基础地址" required><a-input v-model:value="form.endpoint" class="num" /></a-form-item>
      <div class="ex-row">
        <a-form-item label="认证方式" class="ex-f2"><a-select v-model:value="form.auth" :options="AUTHS.map((v) => ({ value: v, label: v }))" /></a-form-item>
        <a-form-item label="负责人" class="ex-f1"><a-select v-model:value="form.owner" :options="ownerOptions" /></a-form-item>
      </div>
      <a-form-item v-if="form.auth !== '无需授权'" label="凭证说明"><a-input v-model:value="form.authDetail" /></a-form-item>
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
    <template #footer>
      <div class="ex-foot ex-foot-gap">
        <span v-if="formErrors.length" class="t-12 tl-failed ex-err">{{ formErrors[0] }}</span>
        <a-button :disabled="savingEdit" @click="closeEdit">取消</a-button>
        <a-button type="primary" :loading="savingEdit" @click="saveEdit">保存</a-button>
      </div>
    </template>
  </a-drawer>
  <a-modal :open="!!endpointEdit" title="配置系统接口" :width="'min(720px, 94vw)'" :body-style="{ maxHeight: '65vh', overflowY: 'auto' }" ok-text="保存" :confirm-loading="endpointBusy" :ok-button-props="{ disabled: readonly || endpointConflict }" :cancel-button-props="{ disabled: endpointBusy }" :closable="!endpointBusy" :mask-closable="!endpointBusy" :keyboard="!endpointBusy" @cancel="!endpointBusy && (endpointEdit = null)" @ok="persistEndpoint()">
    <a-form v-if="endpointEdit" layout="vertical" :disabled="readonly || endpointBusy || endpointConflict">
      <a-alert v-if="endpointConflict" type="warning" message="接口目录已被其他人修改。当前输入已保留，请复制需要保留的内容，关闭后重新打开以读取最新版本。" show-icon class="ui-mb-16" />
      <div class="ex-row"><a-form-item class="ex-f1" label="接口名称" required><a-input v-model:value="endpointEdit.name" :maxlength="64" /></a-form-item><a-form-item class="ex-f1" label="系统编码"><DefinitionCodeInput v-model:value="endpointEdit.id" :disabled="!!endpointOldId || endpointBusy || readonly" /></a-form-item></div>
      <div class="ex-row"><a-form-item class="ex-f1" label="用途"><a-select v-model:value="endpointEdit.purpose" :options="[{value:'probe',label:'只读探测'}, {value:'action',label:'业务执行'}]" @change="endpointEdit.method = endpointEdit.purpose === 'probe' ? 'GET' : 'POST'" /></a-form-item><a-form-item class="ex-f1" label="方法"><a-select v-model:value="endpointEdit.method" :options="(endpointEdit.purpose === 'probe' ? ['GET'] : ['POST','PUT','PATCH']).map(v => ({value:v,label:v}))" /></a-form-item><a-form-item class="ex-f2" label="相对路径" required extra="附加到系统基础路径，例如基础地址 /api 加上 /health 得到 /api/health"><a-input v-model:value="endpointEdit.path" placeholder="例如 /health" /></a-form-item></div>
      <a-form-item label="用途说明"><a-textarea v-model:value="endpointEdit.description" :rows="2" :maxlength="500" /></a-form-item>
      <template v-if="endpointEdit.purpose === 'action'"><a-form-item label="动作参数 API 名" extra="需要引用动作参数时填写；参数必须在动作中存在"><a-select v-model:value="endpointParams" mode="tags" placeholder="输入后按回车添加" /></a-form-item><a-form-item label="对象属性 API 名" extra="须为动作目标对象中有读取权限的属性"><a-select v-model:value="endpointObjectFields" mode="tags" placeholder="输入后按回车添加" /></a-form-item><ActionHttpMappingEditor ref="endpointMappingEditor" v-model="endpointEdit.httpMapping" :params="endpointParams.map(v => ({api:v,name:v}))" :object-fields="endpointObjectFields" /></template>
      <p class="t-12 c-3">业务接口还需为已发布动作配置授权，部署网络白名单仍生效。</p>
      <a-popconfirm v-if="endpointOldId" title="删除后关联该接口的动作将无法继续执行，确定删除？" @confirm="persistEndpoint(true)"><a-button danger :disabled="readonly || endpointBusy || endpointConflict">删除接口</a-button></a-popconfirm>
    </a-form>
  </a-modal>
  <a-modal :open="!!probe" title="只读探测配置" :width="'min(520px, 94vw)'" ok-text="保存" :ok-button-props="{ disabled: readonly }" :cancel-button-props="{ disabled: probeBusy }" :confirm-loading="probeBusy" :closable="!probeBusy" :mask-closable="!probeBusy" :keyboard="!probeBusy" @cancel="!probeBusy && (probe = null)" @ok="saveProbe">
    <template v-if="probe"><p class="t-12 c-3">系统基础地址：{{ probe.endpoint }}</p><a-form-item label="探测路径" extra="可留空以关闭探测；路径附加在系统基础地址之后。探测需部署网络授权，业务动作授权另行配置。"><a-input v-model:value="probe.probePath" :disabled="readonly || probeBusy" placeholder="例如 /health" /></a-form-item></template>
  </a-modal>
  <a-modal :open="!!authorization" title="动作授权" :width="'min(640px, 94vw)'" :body-style="{ maxHeight: '70vh', overflowY: 'auto' }" ok-text="保存授权" :confirm-loading="authorizationBusy" :ok-button-props="{ disabled: readonly }" :cancel-button-props="{ disabled: authorizationBusy }" :closable="!authorizationBusy" :mask-closable="!authorizationBusy" :keyboard="!authorizationBusy" @cancel="!authorizationBusy && (authorization = null)" @ok="saveAuthorization">
    <a-form v-if="authorization" layout="vertical" :disabled="readonly || authorizationBusy">
      <p>请选择已发布动作及部署允许的目标路径。动作发布新版本后需重新确认授权。</p>
      <div v-for="a in authorization.actions" :key="a.id" class="ex-auth-row">
        <a-checkbox :checked="authorization.selected.some(s => s.id === a.id)" @change="toggleAuthorization(a, $event.target.checked)">{{ a.name }} · {{ a.id }} · {{ a.version }}</a-checkbox>
        <template v-if="authorization.selected.some(s => s.id === a.id && s.version !== a.version)"><span>已授权 {{ authorization.selected.find(s => s.id === a.id)?.version }}，版本已过期</span><a-button size="small" @click="renewAuthorization(a)">更新授权至 {{ a.version }}</a-button></template>
        <a-select v-if="authorization.selected.find(s => s.id === a.id)" :value="authorization.selected.find(s => s.id === a.id)?.path" :options="authorization.paths.map(path => ({ label: path, value: path }))" class="ex-auth-select" @change="(path: string) => { const row = authorization!.selected.find(s => s.id === a.id); if (row) row.path = path; }" />
      </div>
      <p v-if="authorization.selected.some(s => !authorization!.actions.some(a => a.id === s.id))">部分原授权的动作已不再发布，保存时将移除。</p>
    </a-form>
  </a-modal>
  <SourceDatabaseBindingModal v-if="selected.id && selected.endpoint.startsWith('database://')" v-model:open="databaseBindingOpen" :system-id="selected.id" />
</template>

<style scoped>
.ex { flex: 1; min-height: 0; min-width: 0; display: flex; }
.ex-list, .ex-detail { flex: 1; min-width: 0; overflow: hidden; }
.ex h2, .ex h3, .ex p { margin: 0; }
.ex h2 { font-size: var(--font-page); font-weight: var(--fw-strong); line-height: 26px; color: var(--g10); }
.ex h3 { font-size: var(--font-section); font-weight: var(--fw-strong); line-height: 22px; }
.ex-section-head { display: flex; align-items: center; justify-content: space-between; gap: var(--space-4); padding: var(--detail-header-padding); flex: none; }
.ex-search { width: 340px; max-width: 100%; flex: 0 1 340px; }
.ex-name { height: auto; padding: 0; text-align: left; max-width: 100%; display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: var(--fw-strong); }
.ex-row-link { height: auto; padding: 0; }
.ex-cell-sub { display: flex; align-items: center; gap: 6px; min-width: 0; font-size: var(--fs-12); line-height: 18px; margin-top: 4px; }
.ex-cell-id { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ex-proto-tag { flex: none; margin: 0; font-size: var(--fs-12); line-height: 18px; padding-inline: 5px; }
.ex-auth-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.ex-auth-select { min-width: 200px; flex: 1; }
.ex-status { display: inline-flex; gap: 7px; align-items: center; white-space: nowrap; font-size: var(--fs-14); color: var(--g8); }
.ex-status.tl-failed { color: var(--error); }
.ex-table { flex: 1; min-height: 0; min-width: 0; padding: 0 var(--space-5); }
.ex-table :deep(.ant-table-thead > tr > th) { font-size: var(--fs-12); font-weight: var(--fw-strong); color: var(--g8); background: var(--g2); }
.ex-table :deep(.ant-table-tbody > tr > td) { font-size: var(--fs-14); }
.ex-systems-table :deep(.ant-table-placeholder .ant-table-cell) { color: var(--g9); }
/* Keep pagination clear of the fixed build-assistant launcher. */
.ex-pager { flex: none; padding: var(--space-2) var(--space-5); border-top: var(--border); }
.ex-alert { margin: 0 var(--space-5) var(--space-4); flex: none; }
.ex-detail-head { flex: none; padding: var(--space-4) var(--space-5) 0; }
.ex-back { padding: 0; margin-bottom: var(--space-2); height: 24px; color: var(--g8); }
.ex-title { display: flex; align-items: center; gap: 14px; min-width: 0; flex-wrap: wrap; }
.ex-title h2 { overflow-wrap: anywhere; }
.ex-title :deep(.ant-tag) { margin: 0; }
.ex-detail-meta { margin-top: 7px; font-size: var(--fs-12); line-height: 20px; overflow-wrap: anywhere; }
.ex-tabs { flex: none; padding: 0 var(--detail-inline-padding); margin-top: var(--space-3); }
.ex-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.ex-tabs :deep(.ant-tabs-content-holder) { display: none; }
.ex-detail-loading { padding: var(--detail-body-padding); overflow: auto; }
.ex-overview { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; padding: var(--detail-body-padding); background: var(--g2); }
.ex-overview-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); grid-template-rows: repeat(2, minmax(0, 1fr)); gap: var(--space-3); flex: 1; min-height: 0; }
.ex-info-card { display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--g1); border: var(--border); border-radius: var(--radius); padding: var(--space-3); }
.ex-card-head { display: flex; gap: var(--space-3); align-items: center; justify-content: space-between; min-height: 32px; margin-bottom: var(--space-3); }
.ex-card-head > h3 { flex: 1; min-width: 0; }
.ex-card-head > :deep(.ant-btn) { flex: none; }
.ex-facts { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--space-2) var(--space-4); margin: 0; }
.ex-facts > div { display: grid; grid-template-columns: 88px minmax(0, 1fr); gap: var(--space-2); align-items: baseline; min-width: 0; }
.ex-facts dt { color: var(--g8); font-size: var(--font-caption); line-height: 20px; }
.ex-facts dd { margin: 0; color: var(--g10); font-size: var(--font-body); line-height: 20px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ex-facts-wide, .ex-facts .ex-fact-full { grid-column: 1 / -1; }
.ex-facts-wide { grid-template-columns: minmax(0, 1fr); }
.ex-probe-tools { display: flex; gap: 8px; flex-wrap: wrap; margin-top: var(--space-3); padding-top: var(--space-2); border-top: var(--border); }
.ex p.ex-note { color: var(--g8); font-size: var(--font-caption); line-height: 20px; margin-top: var(--space-3); }
.ex p.ex-no-actions { padding: 16px 0 24px; margin-top: 0; }
.ex-linked { display: flex; flex: 1; min-height: 0; flex-direction: column; gap: 0; }
.ex-action-link { display: flex; flex: none; justify-content: space-between; align-items: center; gap: 16px; min-height: 38px; padding: 8px 0; border-bottom: var(--border); font-size: var(--fs-14); }
.ex-action-link:last-child { border-bottom: 0; }
.ex-action-link > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ex-action-link > span + span { flex: none; font-size: var(--fs-12); }
.ex-danger-zone { display: flex; flex: none; justify-content: space-between; align-items: center; gap: var(--space-4); margin-top: var(--space-3); padding: var(--space-3); border: var(--border); border-radius: var(--radius); background: var(--g1); font-size: var(--font-body); }
.ex-overview > :deep(.ant-alert) { margin-top: 16px; }
.ex-toolbar { flex: none; display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); padding: var(--space-3) var(--space-5); }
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
@media (max-width: 1050px) {
  .ex-section-head { flex-wrap: wrap; gap: 16px; }
  .ex-section-head .ex-search { flex: 1 1 300px; }
}
</style>
