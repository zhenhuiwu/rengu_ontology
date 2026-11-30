<script setup lang="ts">
/**
 * 开发者集成（API 密钥 / 服务账号 / TypeScript SDK）。
 * API 密钥列表（full 分页）：名称、掩码密钥（前缀 + 后 4 位）、权限范围、创建人、最近使用、到期、状态；筛选写在 URL。
 * 新建在抽屉里（?form=create，可 &from=AK-xxxx 复制已有密钥的配置）；生成后仅显示掩码，当前窗口可复制密钥，带保存确认。
 * 详情抽屉（?key=AK-xxxx）：配置和最近调用（simple 分页）。吊销走统一确认卡，不可恢复。
 */
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue';
import Disclosure from '@/components/Disclosure.vue';
import { useRoute, useRouter } from 'vue-router';
import { Grid, message } from 'ant-design-vue';
import { CheckOutlined, CopyOutlined, StopOutlined, ExclamationCircleOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import { useConfirmStore } from '@/stores/confirm';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { paginate, fmtInt, EMPTY } from '@/mock';
import { API_KEYS, KEY_SCOPES, SERVICE_ACCOUNTS, SA_SCOPES, bindingText, keyActor, keyCalls, newSecret, type ApiKey, type KeyBinding, type KeyScope, type KeyStatus } from '@/mock/apikeys';
import { ROLES } from '@/mock/roles';
import { adminApiOn } from '@/api/admin';
import { apiKeyCalls, apiKeyDetail, apiKeysMeta, createApiKey, createServiceAccount, listServiceAccounts, queryApiKeys, revokeApiKey, revokeServiceAccount, rotateApiKey, updateApiKey, type KeyPatch, type KeysMeta, type KeysPage, type RemoteKey, type ScopeCode, type ServiceAccount } from '@/api/apikeys';
import { loadRolesState } from '@/api/roles';
import { currentApiContext, workspaceFetch } from '@/api/http';
import { fitColumns } from '@/tableColumns';
import type { PageResult } from '@/api/http';
import type { KeyCall } from '@/mock/apikeys';
import { canCopyKeyWorkspace } from './apiKeyCopy';

const route = useRoute();
const router = useRouter();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const real = adminApiOn();
const { readonly: viewReadonly, reason: viewReason } = useReadonly();
const activeTab = computed<'keys' | 'sa' | 'sdk'>({
  get: () => {
    if (q('tab') === 'sdk') return 'sdk';
    if (q('sa') === '1' || q('tab') === 'sa') return 'sa';
    return 'keys';
  },
  set: (value) => {
    void setQuery({ tab: value === 'keys' ? undefined : value, sa: undefined });
  },
});
const meta = ref<KeysMeta | null>(null);
const loading = ref(false);
const busy = ref(false);
const sdkBusy = ref(false);
const sdkError = ref('');
const loadError = ref('');
const metaError = ref('');
const remote = ref<KeysPage | null>(null);
const readonly = computed(() => viewReadonly.value || (real && !meta.value?.canManage));
const reason = computed(() => viewReason.value || (real && !meta.value?.canManage ? metaError.value || '当前身份没有密钥管理权限' : ''));
/** 可勾选的权限范围：真模式取后台编码 + 中文名（只列当前身份可授予的），mock 用中文名 */
const scopeOptions = computed<{ value: string; label: string }[]>(() => real
  ? (meta.value?.scopeOptions ?? []).filter((o) => meta.value?.scopes.includes(o.value)).map((o) => ({ value: o.value, label: o.label }))
  : KEY_SCOPES.map((v) => ({ value: v, label: v })));
const scopeLabel = (s: string) => meta.value?.scopeOptions.find((o) => o.value === s)?.label ?? s;
const scopesText = (list: readonly string[]) => list.map(scopeLabel).join('、');
const hasScope = (s: string) => form.scopes.includes(s as KeyScope);
const rk = (k: ApiKey) => k as unknown as RemoteKey;
/** 服务账号密钥（后台）显示服务账号名 + 服务角色；其余沿用 mock 的文案 */
const bindText = (b: KeyBinding) => {
  const x = b as RemoteKey['binding'];
  return x.kind === '服务账号' && x.serviceAccountName ? `以 服务账号 ${x.serviceAccountName}（${x.roleName}）查询 · ${x.scope}` : bindingText(b);
};
const listText = (v?: string[] | null) => (v == null ? '不限制' : v.length ? v.join('、') : '全部拒绝');
const limitText = (v?: number | null, unit = '') => (v == null ? '不限制' : `${fmtInt(v)} ${unit}`);
const ontologiesText = (k: RemoteKey) => (
  k.ontologies?.length
    ? k.ontologies.map((o) => `${o.name}（#${o.id}${o.deleted ? ' · 已删除' : ''}）`).join('、')
    : k.ontologyIds?.join('、') || '—'
);
const confirm = useConfirmStore();
const TODAY = real ? new Date().toISOString().slice(0, 10) : '2026-10-25';
const nowStr = '2026-10-25 17:20';

/** 角色绑定的数据范围取角色的行级范围（mock/roles.ts），只列有行级范围的角色；不限范围的角色不能绑定密钥 */
const roleScope = (name?: string) => {
  const role = ROLES.find((r) => r.name === name);
  if (!role || !role.scopes.length) return '';
  const seen = new Set<string>();
  return role.scopes.filter((x) => { const v = x.values.join('、'); if (seen.has(v)) return false; seen.add(v); return true; }).map((x) => `${x.prop} ${x.op} ${x.values.join('、')}`).join('；');
};
const BIND_ROLES = ROLES.filter((r) => r.scopes.length).map((r) => r.name);
const withScope = (b: KeyBinding): KeyBinding => (b.kind === '角色' ? { ...b, scope: roleScope(b.role) || b.scope } : b);
const keys = ref<ApiKey[]>(real ? [] : API_KEYS.map((k) => ({ ...k, binding: withScope(k.binding) })));
const mask = (k: ApiKey) => `${k.prefix}****${k.last4}`;
const daysLeft = (d: string) => real ? Math.max(0, Math.ceil((new Date(d.replace(' ', 'T')).getTime() - Date.now()) / 86400000)) : Math.round((new Date(d).getTime() - new Date(TODAY).getTime()) / 86400000);

// 筛选（写在 URL，便于分享）
const qref = (k: string, d = '全部') => computed({ get: () => q(k) || d, set: (v: string) => setQuery({ [k]: v === d ? undefined : v || undefined, page: undefined }) });
const statusF = qref('status');
const scopeF = qref('scope');
const kw = qref('kw', '');
const searchText = ref(kw.value);
watch(kw, value => { searchText.value = value; });
const tableEl = ref<HTMLElement | null>(null);
const pq = usePagedQuery({ defaultSize: 18, filters: [statusF, scopeF, kw], adaptive: { container: tableEl, rowHeight: 60, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 5, max: 50 } });
const rows = computed(() => keys.value.filter((k) =>
  (statusF.value === '全部' || k.status === statusF.value)
  && (scopeF.value === '全部' || k.scopes.includes(scopeF.value as KeyScope))
  && (!kw.value || `${k.name} ${k.prefix} ${k.creator} ${k.id}`.toLowerCase().includes(kw.value.trim().toLowerCase()))));
const paged = computed(() => real ? remote.value ?? { items: [], total: 0 } : paginate(rows.value, { page: pq.page.value, size: pq.size.value }));
const count = (s: KeyStatus) => real ? remote.value?.counts[s] ?? '—' : keys.value.filter((k) => k.status === s).length;
const statusFilters: KeyStatus[] = ['有效', '即将过期', '已过期', '已吊销'];
const errorText = (e: unknown) => e instanceof Error ? e.message : '请求失败';
let listSeq = 0;
async function reload() {
  if (!real) return;
  const seq = ++listSeq;
  const context = JSON.stringify(currentApiContext());
  loading.value = true; loadError.value = ''; remote.value = null; keys.value = [];
  try {
    const result = await queryApiKeys(pq.page.value, pq.size.value, statusF.value, scopeF.value, kw.value);
    if (seq !== listSeq || context !== JSON.stringify(currentApiContext())) return;
    remote.value = result; keys.value = result.items as unknown as ApiKey[];
    if (result.page !== pq.page.value) pq.page.value = result.page;
  } catch (e) {
    if (seq === listSeq && context === JSON.stringify(currentApiContext())) loadError.value = `密钥加载失败：${errorText(e)}`;
  } finally { if (seq === listSeq) loading.value = false; }
}
watch([statusF, scopeF, kw, pq.page, pq.size, () => JSON.stringify(currentApiContext())], reload, { immediate: true });
const badge = (_s: KeyStatus) => 'default';
const screens = Grid.useBreakpoint();
const columns = computed(() => fitColumns([
  { title: '密钥名称', key: 'name', width: 196, ellipsis: true },
  { title: '密钥掩码', key: 'mask', width: 140, ellipsis: true },
  { title: '权限范围', key: 'scopes', width: 184, ellipsis: true },
  { title: '绑定身份', key: 'binding', width: 160, ellipsis: true },
  { title: '最近使用', key: 'lastUsed', width: 128 },
  { title: '到期', key: 'expires', width: 136 },
  { title: '状态', key: 'status', width: 96 },
  { title: '近 7 天调用', key: 'calls', width: 88, align: 'right' as const },
  { title: '操作', key: 'op', width: 128 },
].filter(column => screens.value.xl || !('key' in column) || !['lastUsed', 'expires', 'calls'].includes(column.key))));

// 吊销
async function revoke(k: ApiKey) {
  if (readonly.value || busy.value) return;
  const context = JSON.stringify(currentApiContext());
  const ok = await confirm.ask({
    title: '吊销 API 密钥', target: `${k.name}（${mask(k)}）`, okText: '吊销', danger: true, irreversible: true, dangerLabel: '密钥将立即吊销且不能恢复',
    fields: [
      { label: '权限范围', value: scopesText(k.scopes) },
      { label: '绑定身份', value: bindText(k.binding) },
      { label: '最近使用', value: k.lastUsed ? `${k.lastUsed}（${k.lastIp}）` : '从未使用' },
      { label: '近 7 天调用', value: `${fmtInt(k.calls7d)} 次` },
    ],
    impact: `吊销立即生效，使用这个密钥的请求会返回 401。${k.calls7d ? '这个密钥近 7 天仍有调用，请先确认调用方已切换到新密钥。' : ''}吊销后不能恢复，只能新建。`,
  });
  if (!ok || readonly.value || context !== JSON.stringify(currentApiContext())) return;
  if (real) {
    busy.value = true;
    try {
      const result = await revokeApiKey(k.id);
      if (context !== JSON.stringify(currentApiContext())) return;
      Object.assign(k, result);
      if (q('key') === k.id) { remoteDetail.value = result as unknown as ApiKey; detailError.value = ''; }
      await reload(); message.success(`已吊销：${k.name}`);
    } catch (e) { message.error(`吊销失败：${errorText(e)}`); }
    finally { busy.value = false; }
    return;
  }
  Object.assign(k, { status: '已吊销' as KeyStatus, revokedAt: nowStr, revokedBy: '王敏' });
  message.success(`已吊销：${k.name}`);
}

// 详情抽屉
const remoteDetail = ref<ApiKey | null>(null);
const detailError = ref('');
const detail = computed(() => real ? remoteDetail.value : keys.value.find((k) => k.id === q('key')));
const calls = computed(() => (detail.value ? keyCalls(detail.value) : []));
const CSIZE = real ? 10 : 12;
const cpage = ref(1);
watch(() => q('key'), () => { cpage.value = 1; });
const remoteCalls = ref<PageResult<KeyCall> | null>(null);
const cpaged = computed(() => real ? remoteCalls.value ?? { items: [], total: 0 } : paginate(calls.value, { page: cpage.value, size: CSIZE }));
let detailSeq = 0;
async function loadDetail() {
  if (!real) return;
  const seq = ++detailSeq; const id = q('key');
  const context = JSON.stringify(currentApiContext());
  remoteDetail.value = null; remoteCalls.value = null; detailError.value = '';
  if (!id) return;
  try {
    const [key, result] = await Promise.all([apiKeyDetail(id), apiKeyCalls(id, cpage.value, CSIZE)]);
    if (seq !== detailSeq || context !== JSON.stringify(currentApiContext())) return;
    const selected = remoteDetail.value as ApiKey | null;
    if (selected?.id !== key.id || rk(selected).version <= key.version) remoteDetail.value = key as unknown as ApiKey;
    remoteCalls.value = result;
    if (result.page !== cpage.value) cpage.value = result.page;
  } catch (e) { if (seq === detailSeq && context === JSON.stringify(currentApiContext())) detailError.value = `详情加载失败：${errorText(e)}`; }
}
watch([() => q('key'), cpage, () => JSON.stringify(currentApiContext())], loadDetail, { immediate: true });

// 新建抽屉
interface Form {
  name: string; env: '生产' | '测试'; scopes: KeyScope[]; bindKind: '角色' | '服务账号'; role?: string; account?: string; saScope?: string; life: string; ip: string; note: string;
  principal: '用户' | '服务账号'; saId?: string; limitActions: boolean; actionTypes: string[]; limitEvents: boolean; eventTypes: string[]; limitFunctions: boolean; functionTypes: string[];
  rate: number | null; quota: number | null;
}
const blank = (): Form => ({ name: '', env: '生产', scopes: [], bindKind: '角色', role: undefined, account: undefined, saScope: undefined, life: '90', ip: '', note: '',
  principal: '用户', saId: undefined, limitActions: false, actionTypes: [], limitEvents: false, eventTypes: [], limitFunctions: false, functionTypes: [], rate: null, quota: null });
const form = reactive<Form>(blank());
const formSnap = ref('');
const createOpen = computed(() => q('form') === 'create');
const secret = ref<{ key: ApiKey; text: string } | null>(null);
const saved = ref(false);
const tried = ref(false);
const cloneBlocked = ref('');
const cloneSourceScope = ref('');
const presetApplied = ref(false);
function applyMcpBuildPreset() {
  if (!real || !meta.value || presetApplied.value) return;
  const preferred: ScopeCode[] = ['meta:read', 'ontology:build', 'objects:read'];
  const picked = preferred.filter((s) => meta.value!.scopes.includes(s));
  if (picked.length) {
    form.scopes = picked as unknown as KeyScope[];
    form.principal = '用户';
    presetApplied.value = true;
    formSnap.value = JSON.stringify(form);
  }
}
watch([createOpen, () => q('from'), () => q('preset'), () => JSON.stringify(currentApiContext())], ([open]) => {
  if (!open) { secret.value = null; presetApplied.value = false; return; }
  secret.value = null; saved.value = false; tried.value = false; presetApplied.value = false;
  Object.assign(form, blank());
  const src = keys.value.find((k) => k.id === q('from')) ?? (remoteDetail.value?.id === q('from') ? remoteDetail.value : null);
  cloneSourceScope.value = real && q('from') ? (src ? rk(src).ontologyIds?.join('、') || '未知' : '未知') : '';
  cloneBlocked.value = real && q('from') && !canCopyKeyWorkspace(src ? rk(src).ontologyIds : undefined, currentApiContext().ontologyId)
    ? `复制未应用：来源本体 ${cloneSourceScope.value}，当前目标本体 ${currentApiContext().ontologyId || '尚未选择'}。请切换到来源唯一绑定的本体后重试；多本体或未知绑定请改为手动新建并重新授权。`
    : '';
  if (src && !cloneBlocked.value) Object.assign(form, { name: `${src.name}-new`, env: src.env, scopes: [...src.scopes], bindKind: src.binding.kind === '服务账号' ? '服务账号' : '角色', principal: src.binding.kind === '服务账号' ? '服务账号' : '用户', saId: rk(src).binding.serviceAccountId, limitActions: rk(src).actionTypes != null, actionTypes: [...(rk(src).actionTypes ?? [])], limitEvents: rk(src).eventTypes != null, eventTypes: [...(rk(src).eventTypes ?? [])], limitFunctions: rk(src).functionTypes != null, functionTypes: [...(rk(src).functionTypes ?? [])], rate: rk(src).ratePerMinute ?? null, quota: rk(src).quotaPerDay ?? null, role: src.binding.role, account: src.binding.account, saScope: src.binding.kind === '服务账号' ? src.binding.scope : undefined, ip: src.ipAllow.join('\n'), note: `替换 ${src.name}（${src.id}）` });
  else if (q('preset') === 'mcp-build') applyMcpBuildPreset();
  if (!presetApplied.value) formSnap.value = JSON.stringify(blank());
}, { immediate: true });
watch(() => meta.value, () => {
  if (createOpen.value && !q('from') && q('preset') === 'mcp-build' && !secret.value && !form.scopes.length) applyMcpBuildPreset();
});
watch(() => form.scopes, (scopes) => {
  if (real && (scopes as string[]).includes('ontology:build') && form.principal === '服务账号') {
    form.principal = '用户';
  }
}, { deep: true });
const formDirty = computed(() => createOpen.value && !secret.value && JSON.stringify(form) !== formSnap.value);
const nameOk = computed(() => /^[a-z0-9][a-z0-9-]{2,39}$/.test(form.name));
const nameTaken = computed(() => !real && keys.value.some((k) => k.name === form.name && k.status !== '已吊销'));
const saOptions = computed(() => (meta.value?.serviceAccounts ?? []).map((a) => ({ value: a.id, label: `${a.name}（${a.id} · ${a.roleName}）` })));
const realBinding = (): KeyBinding | null => {
  if (form.principal === '用户') return meta.value?.binding ? { ...meta.value.binding, scope: `${scopesText(form.scopes) || '未选择权限范围'}；创建时授权与当前真实角色权限的交集` } : null;
  const a = meta.value?.serviceAccounts?.find((x) => x.id === form.saId);
  return a ? { kind: '服务账号', account: a.name, scope: `服务角色 ${a.roleName} 的当前权限`, ...{ serviceAccountName: a.name, roleName: a.roleName } } as KeyBinding : null;
};
const formBinding = computed<KeyBinding | null>(() => real ? realBinding() : (form.bindKind === '角色'
  ? (form.role ? { kind: '角色', role: form.role, scope: roleScope(form.role) } : null)
  : (form.account && form.saScope ? { kind: '服务账号', account: form.account, scope: form.saScope } : null)));
const formErrors = computed(() => {
  const e: string[] = [];
  if (cloneBlocked.value) e.push(cloneBlocked.value);
  if (!nameOk.value) e.push('请填写名称（小写字母、数字和短横线，3–40 个字符）');
  else if (nameTaken.value) e.push('已有同名的有效密钥');
  if (!form.scopes.length) e.push('请至少勾选一项权限范围');
  if (real && !meta.value) e.push(metaError.value || '身份与授权加载中');
  if (real && form.principal === '服务账号' && !form.saId) e.push('请选择服务账号');
  if (real && form.principal === '服务账号' && hasScope('ontology:build')) e.push('本体构建权限仅支持绑定当前账号');
  if (real && form.limitActions && !(form.scopes as string[]).some((x) => x.startsWith('actions:'))) e.push('动作白名单需要勾选动作试运行或动作执行');
  if (real && form.limitEvents && !(form.scopes as string[]).includes('events:ingest')) e.push('事件类型白名单需要勾选事件写入');
  if (!real && form.bindKind === '角色' && !form.role) e.push('请绑定角色：密钥按角色的数据范围查询');
  if (!real && form.bindKind === '服务账号' && !form.account) e.push('请选择服务账号');
  if (!real && form.bindKind === '服务账号' && !form.saScope) e.push('请为服务账号选择数据范围');
  return e;
});
const canCreate = computed(() => !formErrors.value.length && !readonly.value);
const LIFE = [{ value: '30', label: '30 天' }, { value: '90', label: '90 天（推荐）' }, { value: '180', label: '180 天' }, { value: '365', label: '1 年' }, { value: '0', label: '永不过期（不推荐）' }];
const addDays = (n: number) => { const d = new Date(TODAY); d.setDate(d.getDate() + n); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
async function create() {
  if (readonly.value || busy.value) return;
  tried.value = true;
  if (!canCreate.value || !formBinding.value) return;
  if (real) {
    const context = JSON.stringify(currentApiContext());
    const confirmedForm = JSON.stringify(form);
    const ok = await confirm.ask({ title: '生成 API 密钥', target: form.name, okText: '生成密钥',
      fields: [{ label: '权限范围', value: scopesText(form.scopes) }, { label: '绑定身份', value: bindText(formBinding.value) }, { label: '有效期', value: LIFE.find((x) => x.value === form.life)?.label ?? '' }],
      impact: '密钥按所选权限范围立即生效，仅能在生成窗口复制；重新取得当前授权快照并绑定当前本体。复制配置不会吊销原密钥，切换验证后请单独吊销旧密钥。' });
    if (!ok || readonly.value || busy.value || !canCreate.value || confirmedForm !== JSON.stringify(form) || !createOpen.value || context !== JSON.stringify(currentApiContext()) || !meta.value?.binding.userId) return;
    const binding = form.principal === '服务账号' && form.saId
      ? { kind: '服务账号' as const, serviceAccountId: form.saId }
      : { kind: '用户' as const, userId: meta.value.binding.userId as string };
    busy.value = true;
    try {
      const result = await createApiKey({
        name: form.name, env: form.env, scopes: [...form.scopes], binding, lifeDays: Number(form.life), note: form.note, ipAllow: form.ip.split(/\s+/).filter(Boolean),
        actionTypes: form.limitActions ? [...form.actionTypes] : null, eventTypes: form.limitEvents ? [...form.eventTypes] : null, functionTypes: form.scopes.includes('functions:invoke' as KeyScope) && form.limitFunctions ? [...form.functionTypes] : null,
        ratePerMinute: form.rate || null, quotaPerDay: form.quota || null,
      });
      if (context !== JSON.stringify(currentApiContext())) return;
      const { secret: text, ...key } = result;
      secret.value = { key: key as unknown as ApiKey, text }; saved.value = false;
      await reload();
    } catch (e) { message.error(`生成失败：${errorText(e)}`); }
    finally { busy.value = false; }
    return;
  }
  const text = newSecret(form.env, keys.value.length * 97 + form.name.length);
  const k: ApiKey = {
    id: `AK-${1001 + keys.value.length}`, name: form.name, env: form.env, binding: formBinding.value, prefix: text.slice(0, 12), last4: text.slice(-4),
    scopes: [...form.scopes], creator: '王敏', createdAt: nowStr, lastUsed: null, lastIp: null,
    expiresAt: form.life === '0' ? null : addDays(Number(form.life)), status: '有效', calls7d: 0,
    ipAllow: form.ip.split(/\s+/).filter(Boolean),
  };
  keys.value.unshift(k);
  secret.value = { key: k, text };
  saved.value = false;
}
type CopySlot = 'mcp' | 'secret' | 'secret-mcp';
const copyState = reactive<Record<CopySlot, { status: 'idle' | 'copied' | 'failed'; text: string }>>({
  mcp: { status: 'idle', text: '' },
  secret: { status: 'idle', text: '' },
  'secret-mcp': { status: 'idle', text: '' },
});
const copyTimers: Partial<Record<CopySlot, ReturnType<typeof setTimeout>>> = {};
let lastCopyAnnouncement = '';

function reportCopy(slot: CopySlot, ok: boolean, label?: string) {
  if (copyTimers[slot]) clearTimeout(copyTimers[slot]);
  let text = ok ? (label || '已复制') : '复制失败';
  if (text === lastCopyAnnouncement) text += '\u00A0';
  lastCopyAnnouncement = text;
  copyState[slot] = { status: ok ? 'copied' : 'failed', text };
  copyTimers[slot] = setTimeout(() => {
    copyState[slot] = { status: 'idle', text: '' };
  }, 2200);
}

function legacyCopy(text: string): boolean {
  const field = Object.assign(document.createElement('textarea'), { value: text });
  field.setAttribute('readonly', '');
  field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';
  document.body.append(field);
  field.select();
  try { return document.execCommand('copy'); } finally { field.remove(); }
}

async function copyText(slot: CopySlot, text: string, okMsg: string, failMsg: string, shortLabel?: string) {
  if (!text) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else if (!legacyCopy(text)) {
      throw new Error('copy-failed');
    }
    reportCopy(slot, true, shortLabel);
    message.success(okMsg);
  } catch {
    if (legacyCopy(text)) {
      reportCopy(slot, true, shortLabel);
      message.success(okMsg);
      return;
    }
    reportCopy(slot, false);
    message.warning(failMsg);
  }
}

onBeforeUnmount(() => {
  (Object.keys(copyTimers) as CopySlot[]).forEach((slot) => {
    if (copyTimers[slot]) clearTimeout(copyTimers[slot]);
  });
});

const mcpMode = ref<'http' | 'stdio'>('http');
const mcpOrigin = computed(() => (typeof window !== 'undefined' && window.location?.origin ? window.location.origin : 'http://127.0.0.1:8000'));
const mcpEndpoint = computed(() => `${mcpOrigin.value}/api/qa/v1/mcp`);
const mcpOntologyId = computed(() => String(currentApiContext().ontologyId || 1));

function buildMcpHttpConfig(apiKey: string, oid: string): string {
  return JSON.stringify({
    mcpServers: {
      'rengu-ontology': {
        type: 'http',
        url: mcpEndpoint.value,
        headers: {
          Authorization: `Bearer ${apiKey}`,
          'X-Ontology-Id': oid,
        },
      },
    },
  }, null, 2);
}

function buildMcpStdioConfig(oid: string): string {
  return JSON.stringify({
    mcpServers: {
      'rengu-ontology': {
        command: 'python',
        args: ['docs/ai/mcp_stdio_bridge.py'],
        env: {
          RENGU_MCP_URL: mcpEndpoint.value,
          RENGU_API_KEY: '<YOUR_API_KEY>',
          RENGU_ONTOLOGY_ID: oid,
        },
      },
    },
  }, null, 2);
}

const mcpConfigText = computed(() => (
  mcpMode.value === 'http'
    ? buildMcpHttpConfig('<YOUR_API_KEY>', mcpOntologyId.value)
    : buildMcpStdioConfig(mcpOntologyId.value)
));
const canCreateMcpBuildKey = computed(() => !readonly.value && (!real || !!meta.value?.scopes.includes('ontology:build')));
const secretHasMcp = computed(() => real && !!secret.value && secret.value.key.scopes.some((s) => {
  const code = s as string;
  return code === 'meta:read' || code === 'ontology:build';
}));

async function copyMcpConfig() {
  await copyText('mcp', mcpConfigText.value, '已复制 MCP 客户端配置', '复制失败，请检查浏览器剪贴板权限');
}
async function copySecret() {
  if (!secret.value) return;
  await copyText('secret', secret.value.text, '已复制到剪贴板', '复制失败，请检查浏览器剪贴板权限后重试，当前显示的是掩码');
}
async function copySecretMcpConfig() {
  if (!secret.value) return;
  const oid = String(rk(secret.value.key).ontologyIds?.[0] ?? currentApiContext().ontologyId ?? 1);
  // 仅在内存生成并写入剪贴板，绝不在 DOM、日志或 URL 中渲染明文密钥。
  const json = buildMcpHttpConfig(secret.value.text, oid);
  await copyText('secret-mcp', json, '已复制含密钥的 MCP 配置', '复制失败，请检查浏览器剪贴板权限后重试', '已复制配置');
}
async function closeCreate() {
  if (busy.value) return;
  if (secret.value && !saved.value) {
    const ok = await confirm.ask({
      title: '关闭后不能再复制密钥', target: `${secret.value.key.name}（${mask(secret.value.key)}）`, okText: '仍然关闭', danger: true,
      impact: '密钥仅能在本窗口复制，平台不保存明文。请妥善保存；未保存就关闭后，需轮换或重新签发。',
    });
    if (!ok) return;
  } else if (formDirty.value && !(await confirmDiscard())) return;
  setQuery({ form: undefined, from: undefined, preset: undefined });
}

// 调整授权与配额
const policyKey = ref<RemoteKey | null>(null);
const policy = reactive({ name: '', note: '', ip: '', changeExpiry: false, expiry: '', scopes: [] as string[], ontologyIds: [] as number[], limitActions: false, actionTypes: [] as string[], limitEvents: false, eventTypes: [] as string[], limitFunctions: false, functionTypes: [] as string[], rate: null as number | null, quota: null as number | null });
const policyOntologyOptions = computed(() => {
  const k = policyKey.value;
  if (!k) return [];
  if (k.ontologies?.length) {
    return k.ontologies.map((o) => ({ value: o.id, label: `${o.name}（#${o.id}${o.deleted ? ' · 已删除' : ''}）` }));
  }
  return (k.ontologyIds ?? []).map((id) => ({ value: id, label: `工作空间 #${id}` }));
});
function openPolicy(k: RemoteKey) {
  policyKey.value = k;
  Object.assign(policy, { name: k.name, note: k.note ?? '', ip: k.ipAllow.join('\n'), changeExpiry: false, expiry: '', scopes: [...k.scopes], ontologyIds: [...(k.ontologyIds ?? [])], limitActions: k.actionTypes != null, actionTypes: [...(k.actionTypes ?? [])], limitEvents: k.eventTypes != null,
    eventTypes: [...(k.eventTypes ?? [])], limitFunctions: k.functionTypes != null, functionTypes: [...(k.functionTypes ?? [])], rate: k.ratePerMinute ?? null, quota: k.quotaPerDay ?? null });
}
async function savePolicy() {
  const k = policyKey.value;
  if (!k || readonly.value || busy.value) return;
  if (!policy.scopes.length) { message.error('至少保留一项权限范围'); return; }
  if ((k.ontologyIds?.length ?? 0) > 1 && !policy.ontologyIds.length) { message.error('至少保留一个绑定的本体工作空间'); return; }
  if (!/^[a-z0-9][a-z0-9-]{2,39}$/.test(policy.name)) { message.error('名称须为小写字母、数字和短横线，3–40 个字符'); return; }
  const expiry = policy.changeExpiry ? new Date(policy.expiry) : null;
  if (expiry && (!Number.isFinite(expiry.getTime()) || expiry.getTime() <= Date.now())) { message.error('请填写晚于当前时间的到期时间'); return; }
  const body: KeyPatch = {
    version: k.version, name: policy.name, note: policy.note, ipAllow: policy.ip.split(/\s+/).filter(Boolean),
    ...(expiry ? { expiresAt: expiry.toISOString() } : {}),
    ...((k.ontologyIds?.length ?? 0) > 1 ? { ontologyIds: [...policy.ontologyIds] } : {}),
    scopes: [...policy.scopes], actionTypes: policy.scopes.some(s => s.startsWith('actions:')) && policy.limitActions ? [...policy.actionTypes] : null, eventTypes: policy.scopes.includes('events:ingest') && policy.limitEvents ? [...policy.eventTypes] : null, functionTypes: policy.scopes.includes('functions:invoke') && policy.limitFunctions ? [...policy.functionTypes] : null,
    ratePerMinute: policy.rate || null, quotaPerDay: policy.quota || null,
  };
  const context = JSON.stringify(currentApiContext());
  busy.value = true;
  try {
    const result = await updateApiKey(k.id, body);
    if (context !== JSON.stringify(currentApiContext())) return;
    if (q('key') === k.id) { remoteDetail.value = result as unknown as ApiKey; detailError.value = ''; }
    policyKey.value = null; await reload(); message.success(`已更新：${k.name}`);
  } catch (e) { message.error(`更新失败：${errorText(e)}`); }
  finally { busy.value = false; }
}

async function rotate(k: RemoteKey) {
  if (readonly.value || busy.value) return;
  const context = JSON.stringify(currentApiContext());
  const ok = await confirm.ask({ title: '轮换 API 密钥', target: `${k.name}（${mask(k as unknown as ApiKey)}）`, okText: '轮换并停用旧密钥', danger: true, irreversible: true, dangerLabel: '旧密钥将立即失效，轮换提交后不能撤销',
    impact: '轮换提交后旧密钥立即失效，新密钥仅能在生成窗口复制。权限、绑定本体和到期时间保持原值。需要平滑切换时请先复制配置新建，验证调用方切换成功后再吊销旧密钥。' });
  if (!ok || readonly.value || context !== JSON.stringify(currentApiContext())) return;
  busy.value = true;
  try {
    const result = await rotateApiKey(k.id, k.version);
    if (context !== JSON.stringify(currentApiContext())) return;
    await setQuery({ key: undefined, form: 'create', from: undefined });
    await nextTick();
    if (context !== JSON.stringify(currentApiContext())) return;
    const { secret: text, ...key } = result;
    secret.value = { key: key as unknown as ApiKey, text }; saved.value = false;
    await reload();
  } catch (e) { message.error(`轮换失败：${errorText(e)}；若连接中断，请先核对调用状态，勿自动重复轮换`); }
  finally { busy.value = false; }
}

// 服务账号（顶部“服务账号”页签，兼容旧 ?sa=1 参数）
const saOpen = computed(() => real && activeTab.value === 'sa');
const saCreateOpen = ref(false);
const accounts = ref<ServiceAccount[]>([]);
const serviceAccountColumns = fitColumns([
  { title: '编号', dataIndex: 'id', key: 'id', width: 96, ellipsis: true },
  { title: '名称', dataIndex: 'name', key: 'name', ellipsis: true },
  { title: '服务角色', dataIndex: 'roleName', key: 'roleName', width: 140, ellipsis: true },
  { title: '有效密钥', dataIndex: 'activeKeys', key: 'activeKeys', width: 88, align: 'right' as const },
  { title: '状态', dataIndex: 'status', key: 'status', width: 88 },
  { title: '操作', key: 'op', width: 80 },
]);
const accountsViewport = ref<HTMLElement | null>(null), accountsPage = ref(1);
const { size: accountsSize } = useAdaptivePageSize({ container: accountsViewport, rowHeight: 40, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
watch([accountsSize, () => JSON.stringify(currentApiContext())], () => { accountsPage.value = 1; });
const saError = ref('');
const roleOptions = ref<{ value: string; label: string }[]>([]);
const saForm = reactive({ name: '', description: '', roleId: undefined as string | undefined });
const saNameOk = computed(() => /^[a-z0-9][a-z0-9-]{2,63}$/.test(saForm.name));
const canManageSa = computed(() => real && !!meta.value?.canManageServiceAccounts && !viewReadonly.value);
async function loadAccounts() {
  if (!real || !saOpen.value) return;
  saError.value = '';
  try {
    accounts.value = (await listServiceAccounts()).items;
    if (!roleOptions.value.length) {
      const state = await loadRolesState();
      roleOptions.value = (state?.roles ?? []).map((r) => ({ value: r.id, label: `${r.name}（${r.id}）` }));
    }
  } catch (e) { saError.value = `服务账号加载失败：${errorText(e)}`; }
}
watch([saOpen, () => JSON.stringify(currentApiContext())], loadAccounts, { immediate: true });
async function refreshMeta() { try { meta.value = await apiKeysMeta(); } catch { /* 列表已显示错误 */ } }
async function addAccount() {
  if (!canManageSa.value || busy.value || !saNameOk.value || !saForm.roleId) return;
  busy.value = true;
  try {
    const a = await createServiceAccount({ name: saForm.name, description: saForm.description, roleId: saForm.roleId });
    Object.assign(saForm, { name: '', description: '', roleId: undefined });
    saCreateOpen.value = false;
    message.success(`已新建服务账号：${a.name}（${a.id}）`);
    await Promise.all([loadAccounts(), refreshMeta()]);
  } catch (e) { message.error(`新建失败：${errorText(e)}`); }
  finally { busy.value = false; }
}
async function revokeAccount(a: ServiceAccount) {
  if (!canManageSa.value || busy.value) return;
  const context = JSON.stringify(currentApiContext());
  const ok = await confirm.ask({
    title: '吊销服务账号', target: `${a.name}（${a.id}）`, okText: '吊销', danger: true, irreversible: true,
    fields: [{ label: '服务角色', value: a.roleName }, { label: '有效密钥', value: `${a.activeKeys} 个` }],
    impact: '吊销立即生效：这个服务账号的全部有效密钥一起吊销，调用返回 401。不能恢复。',
  });
  if (!ok || !canManageSa.value || context !== JSON.stringify(currentApiContext())) return;
  busy.value = true;
  try {
    await revokeServiceAccount(a.id);
    if (context !== JSON.stringify(currentApiContext())) return;
    message.success(`已吊销：${a.name}`);
    await Promise.all([loadAccounts(), refreshMeta(), reload(), loadDetail()]);
  } catch (e) { message.error(`吊销失败：${errorText(e)}`); }
  finally { busy.value = false; }
}

type SdkKind = 'py' | 'ts' | 'openapi';
const sdkBusyKind = ref<'' | SdkKind>('');
const SDK_SPECS: Record<SdkKind, { path: string; filename: string; mime: string; label: string }> = {
  py: { path: '/api/ontology/v1/delivery/sdk/python', filename: 'rengu_ontology_sdk.py', mime: 'text/x-python', label: 'Python SDK' },
  ts: { path: '/api/ontology/v1/delivery/sdk/typescript', filename: 'rengu-ontology-sdk.ts', mime: 'text/typescript', label: 'TypeScript SDK' },
  openapi: { path: '/api/ontology/v1/delivery/openapi.json', filename: 'rengu-ontology-openapi.json', mime: 'application/json', label: 'OpenAPI 3.1 规范' },
};

async function downloadIntegration(kind: SdkKind) {
  if (sdkBusy.value) return;
  const spec = SDK_SPECS[kind];
  sdkBusy.value = true;
  sdkBusyKind.value = kind;
  sdkError.value = '';
  try {
    const response = await workspaceFetch(spec.path);
    if (!response.ok) {
      let msg = `下载失败（${response.status}）`;
      try {
        const body = await response.json();
        if (body?.message) msg = body.message;
      } catch { /* ignore non-json */ }
      throw new Error(msg);
    }
    const raw = await response.text();
    const text = kind === 'openapi' ? JSON.stringify(JSON.parse(raw), null, 2) : raw;
    const url = URL.createObjectURL(new Blob([text], { type: spec.mime }));
    const a = document.createElement('a');
    a.href = url;
    a.download = spec.filename;
    a.click();
    URL.revokeObjectURL(url);
    message.success(`${spec.label}已生成并开始下载`);
  } catch (e) {
    sdkError.value = errorText(e);
    message.error(sdkError.value);
  } finally {
    sdkBusy.value = false;
    sdkBusyKind.value = '';
  }
}

async function downloadSdk() {
  return downloadIntegration('ts');
}

useUnsavedGuard(() => formDirty.value || !!(secret.value && !saved.value));
let metaSeq = 0;
watch(() => JSON.stringify(currentApiContext()), async () => {
  if (!real) return;
  const seq = ++metaSeq;
  meta.value = null; metaError.value = ''; secret.value = null; policyKey.value = null; saCreateOpen.value = false;
  try { const result = await apiKeysMeta(); if (seq === metaSeq) meta.value = result; }
  catch (e) { if (seq === metaSeq) metaError.value = `身份与授权加载失败：${errorText(e)}`; }
}, { immediate: true });
</script>

<template>
  <div class="panel admin-workspace ak">
    <div class="ak-tab-head">
      <a-tabs v-model:active-key="activeTab" class="ak-tabs">
        <a-tab-pane key="keys" tab="API 密钥" />
        <a-tab-pane key="sa" tab="服务账号" />
        <a-tab-pane key="sdk" tab="MCP 与 SDK" />
      </a-tabs>
      <a-tooltip v-if="activeTab === 'keys'" :title="reason"><a-button type="primary" :disabled="readonly || busy" @click="setQuery({ form: 'create', from: undefined, preset: undefined })">新建密钥</a-button></a-tooltip>
      <a-space v-else-if="activeTab === 'sa' && real"><a-button :disabled="busy" @click="loadAccounts">刷新</a-button><a-button v-if="canManageSa" type="primary" @click="saCreateOpen = true">新建服务账号</a-button></a-space>
    </div>

    <template v-if="activeTab === 'keys'">
      <a-alert v-if="loadError || metaError" type="error" show-icon :message="loadError || metaError" class="ak-alert" />
      <div class="ak-toolbar">
        <div class="ak-filters">
          <a-input-search v-model:value="searchText" placeholder="名称 / 前缀 / 创建人" class="ak-search" allow-clear aria-label="搜索密钥" @search="(v: string) => (kw = v)" />
          <a-select v-model:value="scopeF" class="ak-w140" aria-label="权限范围" :options="[{ value: '全部', label: '全部权限范围' }, ...scopeOptions]" />
        </div>
        <div class="ak-actions">
          <a-button :loading="loading" :disabled="busy" @click="reload">刷新</a-button>
        </div>
      </div>
      <div class="ak-summary" aria-label="按密钥状态筛选">
        <button type="button" :class="{ active: statusF === '全部' }" :aria-pressed="statusF === '全部'" :disabled="busy" @click="statusF = '全部'">全部</button>
        <button v-for="status in statusFilters" :key="status" type="button" :class="{ active: statusF === status }" :aria-pressed="statusF === status" :disabled="busy" @click="statusF = status">{{ status }} <span class="num">{{ count(status) }}</span></button>
      </div>
      <div ref="tableEl" class="ak-table paged-scroll">
        <a-table size="small" row-key="id" :columns="columns" :data-source="paged.items" :pagination="false" :loading="loading" :locale="{ emptyText: loadError || '没有符合条件的密钥' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'name'" class="ak-name"><button type="button" class="ui-text-btn ak-name-btn" :title="record.name" @click="setQuery({ key: record.id })">{{ record.name }}</button><a-tag v-if="record.env === '测试'" class="ak-env">测试</a-tag></span>
            <span v-else-if="column.key === 'mask'" class="t-12 num c-3">{{ mask(record) }}</span>
            <a-tooltip v-else-if="column.key === 'scopes'" :title="scopesText(record.scopes)"><span class="ak-scopes"><a-tag v-for="s in record.scopes" :key="s">{{ scopeLabel(s) }}</a-tag></span></a-tooltip>
            <a-tooltip v-else-if="column.key === 'binding'" :title="bindText(record.binding)"><span class="c-2 ak-binding">{{ record.binding.kind === '用户' ? `${record.binding.userName}（${record.binding.userId}）` : record.binding.kind === '角色' ? record.binding.role : record.binding.serviceAccountName ?? record.binding.account }}</span></a-tooltip>
            <span v-else-if="column.key === 'lastUsed'" class="num ak-date" :title="record.lastUsed ?? '从未使用'" :class="record.lastUsed ? 'c-2' : 'c-3'">{{ record.lastUsed ?? '从未使用' }}</span>
            <span v-else-if="column.key === 'expires'" class="num ak-date" :title="record.expiresAt ?? '永不过期'">
              <template v-if="!record.expiresAt"><span class="c-3">永不过期</span></template>
              <template v-else>{{ record.expiresAt }}<span v-if="record.status === '即将过期'" class="t-12 c-2"> 剩 {{ daysLeft(record.expiresAt) }} 天</span></template>
            </span>
            <a-badge v-else-if="column.key === 'status'" :status="badge(record.status)" :text="record.status" :class="{ 'ak-off': record.status === '已吊销' }" />
            <span v-else-if="column.key === 'calls'" class="num" :class="record.calls7d ? 'c-1' : 'c-3'">{{ record.calls7d ? fmtInt(record.calls7d) : EMPTY }}</span>
            <a-space v-else-if="column.key === 'op'" :size="4">
              <button type="button" class="ui-text-btn" @click="setQuery({ key: record.id })">详情</button>
              <a-tooltip :trigger="['hover', 'focus']" title="复制配置新建"><a-button type="text" size="small" :disabled="readonly" :aria-label="`复制${record.name}的配置新建`" @click="!readonly && setQuery({ form: 'create', from: record.id })"><CopyOutlined /></a-button></a-tooltip>
              <a-tooltip v-if="record.status !== '已吊销'" :trigger="['hover', 'focus']" title="吊销密钥"><a-button type="text" danger size="small" :disabled="readonly || busy" :aria-label="`吊销${record.name}`" @click="!readonly && !busy && revoke(record)"><StopOutlined /></a-button></a-tooltip>
            </a-space>
          </template>
        </a-table>
      </div>
      <AppPagination v-if="!real || remote"
        v-model:page="pq.page.value" v-model:size="pq.size.value" v-model:mode="pq.mode.value" class="ak-pager"
        variant="full" :total="paged.total" unit="个密钥" :default-size="pq.defaultSize" :empty="false"
      />
    </template>

    <div v-else-if="activeTab === 'sa'" class="ak-subpage scroll-area">
      <a-alert v-if="!real" type="info" show-icon message="当前为前端演示模式，服务账号管理需连接真实后台管理接口。" />
      <template v-else>
        <a-alert v-if="saError" type="error" show-icon :message="saError" />
        <a-alert v-else-if="!meta?.canManageServiceAccounts" type="info" show-icon message="管理服务账号需要“API 密钥”和“角色与权限”的管理权限" />
        <div class="ak-sa-grid">
          <div ref="accountsViewport" class="ak-sa-list">
            <a-table size="small" table-layout="fixed" row-key="id" :pagination="false" :data-source="accounts.slice((accountsPage - 1) * accountsSize, accountsPage * accountsSize)" :locale="{ emptyText: '还没有服务账号' }"
              :columns="serviceAccountColumns">
              <template #bodyCell="{ column, record }">
                <span v-if="column.key === 'op' && record.status !== '已吊销'" class="ak-tip-wrap"><button type="button" class="ui-text-btn" :disabled="!canManageSa || busy" @click="canManageSa && !busy && revokeAccount(record)">吊销</button></span>
              </template>
            </a-table>
          </div>
          <AppPagination v-model:page="accountsPage" v-model:size="accountsSize" :total="accounts.length" variant="full" unit="个账号" :empty="false" />
          <a-modal v-if="canManageSa" :open="saCreateOpen" title="新建服务账号" :width="'min(600px, 94vw)'" centered :mask-closable="!busy" :closable="!busy" :keyboard="!busy" @cancel="saCreateOpen = false">
            <a-form layout="vertical" :disabled="busy">
              <a-form-item label="名称" required :validate-status="saForm.name && !saNameOk ? 'error' : undefined" help="小写字母、数字和短横线，3–64 个字符">
                <a-input v-model:value="saForm.name" placeholder="例如 svc-bi-sync" />
              </a-form-item>
              <a-form-item label="服务角色" required help="角色需已绑定到当前本体；密钥按这个角色的功能与行级权限执行">
                <a-select v-model:value="saForm.roleId" :options="roleOptions" placeholder="选择角色" />
              </a-form-item>
              <a-form-item label="说明"><a-input v-model:value="saForm.description" :maxlength="512" /></a-form-item>
            </a-form>
            <template #footer><div class="ak-foot"><a-button :disabled="busy" @click="saCreateOpen = false">取消</a-button><a-button type="primary" :loading="busy" :disabled="!saNameOk || !saForm.roleId" @click="addAccount">创建账号</a-button></div></template>
          </a-modal>
        </div>
      </template>
    </div>

    <div v-else class="ak-subpage scroll-area">
      <a-alert v-if="sdkError" type="error" show-icon :message="sdkError" class="ak-sdk-alert" />
      <div class="ak-mcp-card">
        <div class="ak-mcp-head">
          <div class="ak-mcp-title">
            <span class="t-16 fw-600 c-1">MCP Server</span>
            <a-tag color="blue">Streamable HTTP</a-tag>
            <a-tag>ontology:build</a-tag>
          </div>
          <div class="ak-mcp-actions">
            <a-radio-group v-model:value="mcpMode" size="small" option-type="button" :options="[{ value: 'http', label: 'Streamable HTTP' }, { value: 'stdio', label: 'Stdio 桥接' }]" />
            <span class="ak-copy-wrap">
              <a-button @click="copyMcpConfig">
                <CheckOutlined v-if="copyState.mcp.status === 'copied'" />
                <CopyOutlined v-else />
                复制配置
              </a-button>
              <span class="ak-copy-status t-12" :class="{ visible: copyState.mcp.status !== 'idle', failed: copyState.mcp.status === 'failed' }" role="status">{{ copyState.mcp.text }}</span>
            </span>
            <a-tooltip :title="canCreateMcpBuildKey ? '' : (reason || '需要工作空间所有者或编辑者权限')">
              <a-button type="primary" :disabled="!canCreateMcpBuildKey || busy" @click="setQuery({ tab: undefined, form: 'create', from: undefined, preset: 'mcp-build' })">新建本体构建密钥</a-button>
            </a-tooltip>
          </div>
        </div>
        <div class="ak-mcp-meta t-12 c-2">
          <span>端点：<code class="num c-1">POST {{ mcpEndpoint }}</code></span>
          <span>当前工作空间：<code class="num c-1">X-Ontology-Id: {{ mcpOntologyId }}</code></span>
          <span>工具流：<code class="num c-1">ontology_workspace_create → ontology_build_schema → ontology_build_plan_create / ontology_build_plan_apply</code></span>
        </div>
        <pre class="ak-mcp-code"><code class="num">{{ mcpConfigText }}</code></pre>
      </div>
      <div class="ak-sdk-grid">
        <div class="ak-sdk-card">
          <div class="t-16 fw-600 c-1">Python SDK</div>
          <div class="ak-sdk-example t-14">
            <code class="num">client = OntologyClient(api_base, ontology_id, api_key)</code>
            <code class="num">rows = client.query(object_type, page=1, size=20)</code>
            <code class="num">run = client.execute(action_id, params=payload, idempotency_key=idem_key)</code>
          </div>
          <a-space wrap>
            <a-button type="primary" :loading="sdkBusyKind === 'py'" :disabled="sdkBusy && sdkBusyKind !== 'py'" @click="downloadIntegration('py')">下载 Python SDK</a-button>
            <a-button @click="activeTab = 'keys'">前往管理 API 密钥</a-button>
          </a-space>
        </div>

        <div class="ak-sdk-card">
          <div class="t-16 fw-600 c-1">TypeScript SDK</div>
          <div class="ak-sdk-example t-14">
            <code class="num">const client = new OntologyClient(apiBase, ontologyId, apiKey);</code>
            <code class="num">const result = await client.query(objectType, { page: 1, size: 20 });</code>
          </div>
          <a-space wrap>
            <a-button type="primary" :loading="sdkBusyKind === 'ts'" :disabled="sdkBusy && sdkBusyKind !== 'ts'" @click="downloadSdk">下载 TypeScript SDK</a-button>
            <a-button @click="activeTab = 'keys'">前往管理 API 密钥</a-button>
          </a-space>
        </div>

        <div class="ak-sdk-card">
          <div class="t-16 fw-600 c-1">OpenAPI 3.1</div>
          <div class="ak-sdk-example t-14">
            <code class="num">GET /api/ontology/v1/delivery/openapi.json</code>
            <code class="num">Headers: X-Ontology-Id: &lt;本体ID&gt;, Authorization: Bearer &lt;API密钥&gt;</code>
          </div>
          <a-space wrap>
            <a-button :loading="sdkBusyKind === 'openapi'" :disabled="sdkBusy && sdkBusyKind !== 'openapi'" @click="downloadIntegration('openapi')">导出 OpenAPI 3.1 JSON</a-button>
          </a-space>
        </div>
      </div>
    </div>
  </div>

  <!-- 详情 -->
  <a-drawer :open="real ? !!q('key') : !!detail" :width="'min(720px, 100vw)'" :title="detail ? `API 密钥 · ${detail.name}` : 'API 密钥详情'" :keyboard="!busy" @close="setQuery({ key: undefined })">
    <a-alert v-if="detailError" type="error" show-icon :message="detailError" />
    <a-spin v-else-if="real && !detail" />
    <template v-if="detail">
      <a-descriptions :column="2" bordered size="small" class="ak-desc">
        <a-descriptions-item label="密钥"><span class="num">{{ mask(detail) }}</span></a-descriptions-item>
        <a-descriptions-item label="状态"><a-badge :status="badge(detail.status)" :text="detail.status" /></a-descriptions-item>
        <a-descriptions-item label="环境">{{ detail.env }}</a-descriptions-item>
        <a-descriptions-item label="到期"><span class="num">{{ detail.expiresAt ?? '永不过期' }}</span></a-descriptions-item>
        <a-descriptions-item label="权限范围" :span="2">{{ scopesText(detail.scopes) }}</a-descriptions-item>
        <template v-if="real">
          <a-descriptions-item label="动作白名单" :span="2"><span class="num">{{ listText(rk(detail).actionTypes) }}</span></a-descriptions-item>
          <a-descriptions-item label="事件类型白名单" :span="2"><span class="num">{{ listText(rk(detail).eventTypes) }}</span></a-descriptions-item>
          <a-descriptions-item label="绑定本体" :span="2"><span>{{ ontologiesText(rk(detail)) }}</span></a-descriptions-item>
          <a-descriptions-item label="函数白名单" :span="2"><span class="num">{{ listText(rk(detail).functionTypes) }}</span></a-descriptions-item>
          <a-descriptions-item label="每分钟限流"><span class="num">{{ limitText(rk(detail).ratePerMinute, '次') }}</span><span class="t-12 c-3"> · 本分钟 {{ rk(detail).usage?.minute ?? 0 }}</span></a-descriptions-item>
          <a-descriptions-item label="每日配额"><span class="num">{{ limitText(rk(detail).quotaPerDay, '次') }}</span><span class="t-12 c-3"> · 今日 {{ rk(detail).usage?.day ?? 0 }}</span></a-descriptions-item>
        </template>
        <a-descriptions-item label="身份与数据范围" :span="2"><a-tooltip :title="bindText(detail.binding)"><span class="ak-ell">{{ bindText(detail.binding) }}</span></a-tooltip></a-descriptions-item>
        <a-descriptions-item v-if="detail.scopes.includes('动作执行')" label="动作发起人" :span="2">{{ keyActor(detail) }}<span class="t-12 c-3"> · 动作中心执行记录的发起人这样显示</span></a-descriptions-item>
        <a-descriptions-item label="IP 白名单" :span="2"><span class="num">{{ detail.ipAllow.join('、') || '不限制' }}</span></a-descriptions-item>
        <a-descriptions-item v-if="real" label="备注" :span="2">{{ rk(detail).note || '—' }}</a-descriptions-item>
        <a-descriptions-item label="创建"><span class="num">{{ detail.createdAt }}</span> · {{ detail.creator }}</a-descriptions-item>
        <a-descriptions-item label="最近使用"><span class="num">{{ detail.lastUsed ? `${detail.lastUsed} · ${detail.lastIp}` : '从未使用' }}</span></a-descriptions-item>
        <a-descriptions-item label="近 7 天调用"><span class="num">{{ typeof detail.calls7d === 'number' ? fmtInt(detail.calls7d) : '未观测' }}</span></a-descriptions-item>
        <a-descriptions-item v-if="detail.revokedAt" label="吊销" :span="2"><span class="num">{{ detail.revokedAt }}</span> · {{ detail.revokedBy }}</a-descriptions-item>
      </a-descriptions>
      <div class="t-14 fw-600 c-1 ak-h">最近调用</div>
      <a-table size="small" row-key="time" :pagination="false" :data-source="cpaged.items" :locale="{ emptyText: '没有调用记录' }"
        :columns="[{ title: '时间', key: 'time', width: 170 }, { title: '接口', dataIndex: 'api', key: 'api', ellipsis: true }, { title: '来源 IP', dataIndex: 'ip', key: 'ip', width: 120 }, { title: '状态码', key: 'code', width: 80 }, { title: '耗时', key: 'ms', width: 80, align: 'right' }]">
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'time'" class="num c-2">{{ record.time }}</span>
          <span v-else-if="column.key === 'code'" class="num" :class="record.code >= 200 && record.code < 300 ? 'tl-normal' : 'tl-failed'">{{ record.code }}</span>
          <span v-else-if="column.key === 'ms'" class="num">{{ record.ms }} ms</span>
        </template>
      </a-table>
      <AppPagination v-model:page="cpage" variant="simple" :total="cpaged.total" :size="CSIZE" unit="次调用" :empty="false" class="ak-cpager" />
    </template>
    <template #footer>
      <div class="ak-foot">
        <a-button @click="setQuery({ key: undefined })">关闭</a-button>
        <a-tooltip v-if="real && detail && detail.status !== '已吊销'" :title="reason"><a-button :disabled="readonly || busy" @click="openPolicy(rk(detail))">维护配置</a-button></a-tooltip>
        <a-button v-if="real && detail && ['有效', '即将过期'].includes(detail.status)" :disabled="readonly || busy" @click="rotate(rk(detail))">轮换密钥</a-button>
        <a-tooltip v-if="detail && detail.status !== '已吊销'" :title="reason"><a-button danger :disabled="readonly" @click="revoke(detail)">吊销</a-button></a-tooltip>
      </div>
    </template>
  </a-drawer>

  <!-- 新建（居中弹窗） -->
  <a-modal :open="createOpen" centered :width="'min(720px, 94vw)'" :body-style="{ maxHeight: '74vh', overflowY: 'auto' }" :title="secret ? '密钥已生成' : '新建 API 密钥'" :mask-closable="!secret && !busy" :closable="!busy" :keyboard="!busy" @cancel="closeCreate">
    <template v-if="!secret">
      <a-alert v-if="real && metaError" type="error" show-icon :message="metaError" />
      <a-alert v-if="cloneBlocked" type="warning" show-icon :message="cloneBlocked" class="ak-mb8" />
      <a-form layout="vertical" class="ak-create-form" :model="form" :disabled="busy || !!cloneBlocked">
        <h3 class="ak-form-section">基本信息</h3>
        <a-form-item v-if="cloneSourceScope" label="复制来源本体"><span class="num">{{ cloneSourceScope }}</span></a-form-item>
        <a-form-item label="名称" required :validate-status="form.name && (!nameOk || nameTaken) ? 'error' : undefined"
          :help="form.name && !nameOk ? '小写字母、数字和短横线，3–40 个字符' : nameTaken ? '已有同名的有效密钥' : '建议写调用方系统名，例如 bi-sync-prod'">
          <a-input v-model:value="form.name" placeholder="例如 bi-sync-prod" />
        </a-form-item>
        <a-form-item label="环境"><a-radio-group v-model:value="form.env" :options="['生产', '测试']" option-type="button" /></a-form-item>
        <h3 class="ak-form-section">访问权限</h3>
        <a-form-item label="权限范围" required :help="real ? '按最小权限勾选；只能勾选当前身份已获授权的范围' : '按最小权限勾选；“动作执行”还要满足动作类型的提交条件'">
          <a-checkbox-group v-model:value="form.scopes" :options="scopeOptions" />
          <span v-if="real && meta && !scopeOptions.length" class="tl-failed">当前身份没有可授予的权限范围</span>
        </a-form-item>
        <template v-if="real">
          <a-form-item label="绑定身份" required :help="hasScope('ontology:build') ? '本体构建权限仅支持绑定当前真实账号' : form.principal === '用户' ? '访问权限受当前账号权限限制' : '按服务账号绑定的服务角色在当前本体的权限查询'" class="ak-mb8">
            <a-radio-group v-model:value="form.principal" option-type="button"
              :options="[{ value: '用户', label: '当前账号' }, { value: '服务账号', label: '服务账号', disabled: !meta?.canManageServiceAccounts || hasScope('ontology:build') }]" />
          </a-form-item>
          <a-form-item v-if="form.principal === '用户'"><a-input :value="meta ? `${meta.binding.userName}（${meta.binding.userId}）` : '身份加载中'" disabled /></a-form-item>
          <a-form-item v-else :validate-status="tried && !form.saId ? 'error' : undefined" :help="saOptions.length ? undefined : '还没有启用的服务账号，请先在“服务账号”页签新建'">
            <a-select v-model:value="form.saId" placeholder="选择服务账号" :options="saOptions" />
          </a-form-item>
          <Disclosure class="ak-advanced" :default-open="form.limitActions || form.limitEvents || form.limitFunctions || !!form.rate || !!form.quota"><template #title><span>指定资源与调用额度</span></template><template v-if="form.limitActions || form.limitEvents || form.limitFunctions || form.rate || form.quota" #extra><span>已配置</span></template><div>
          <a-form-item v-if="form.limitActions || form.scopes.some(scope => scope.startsWith('actions:'))" label="动作类型白名单" help="开启后只允许调用列出的动作类型编号；空列表 = 全部拒绝">
            <a-switch v-model:checked="form.limitActions" size="small" />
            <a-select v-if="form.limitActions" v-model:value="form.actionTypes" mode="tags" class="num ak-mt8" placeholder="输入动作类型编号后回车" :token-separators="[',', ' ']" />
          </a-form-item>
          <a-form-item v-if="form.limitEvents || hasScope('events:ingest')" label="事件类型白名单" help="开启后只允许写入列出的事件类型编号；空列表全部拒绝。外部事件接入请选择事件写入权限。">
            <a-switch v-model:checked="form.limitEvents" size="small" />
            <a-select v-if="form.limitEvents" v-model:value="form.eventTypes" mode="tags" class="num ak-mt8" placeholder="输入事件类型编号后回车" :token-separators="[',', ' ']" />
          </a-form-item>
          <a-form-item v-if="form.limitFunctions || hasScope('functions:invoke')" label="函数白名单" help="在密钥绑定本体范围内按函数编号授权；空列表全部拒绝">
            <a-switch v-model:checked="form.limitFunctions" size="small" />
            <a-select v-if="form.limitFunctions" v-model:value="form.functionTypes" mode="tags" class="num ak-mt8" placeholder="输入函数编号后回车" :token-separators="[',', ' ']" />
          </a-form-item>
          <a-form-item label="限流与配额" help="留空表示不限制；超出返回 429">
            <a-space class="ak-quota-fields"><a-space direction="vertical"><label for="ak-create-rate">每分钟请求数</label><a-input-number id="ak-create-rate" v-model:value="form.rate" :min="1" :max="100000" aria-label="每分钟请求数" class="num" /></a-space><a-space direction="vertical"><label for="ak-create-quota">每日请求数</label><a-input-number id="ak-create-quota" v-model:value="form.quota" :min="1" :max="100000000" aria-label="每日请求数" class="num" /></a-space></a-space>
          </a-form-item>
          </div></Disclosure>
        </template>
        <template v-else>
          <a-form-item label="绑定身份" required class="ak-mb8">
            <a-radio-group v-model:value="form.bindKind" :options="[{ value: '角色', label: '绑定角色' }, { value: '服务账号', label: '服务账号 + 数据范围' }]" option-type="button" />
          </a-form-item>
          <a-form-item v-if="form.bindKind === '角色'" :validate-status="tried && !form.role ? 'error' : undefined"
            :help="form.role ? `数据范围：${roleScope(form.role)}（取角色的行级范围）` : tried ? '请绑定角色' : '密钥按角色的功能权限和行级数据范围查询；不限范围的角色不能绑定'">
            <a-select v-model:value="form.role" placeholder="选择角色" :options="BIND_ROLES.map((v) => ({ value: v, label: v }))" />
          </a-form-item>
          <template v-else>
            <a-form-item :validate-status="tried && !form.account ? 'error' : undefined" :help="tried && !form.account ? '请选择服务账号' : undefined" class="ak-mb8">
              <a-select v-model:value="form.account" placeholder="选择服务账号" class="num" :options="SERVICE_ACCOUNTS.map((v) => ({ value: v, label: v }))" />
            </a-form-item>
            <a-form-item :validate-status="tried && !form.saScope ? 'error' : undefined" :help="tried && !form.saScope ? '请选择数据范围' : '服务账号没有角色范围，必须显式指定可查询的数据'">
              <a-select v-model:value="form.saScope" placeholder="选择数据范围" :options="SA_SCOPES.map((v) => ({ value: v, label: v }))" />
            </a-form-item>
          </template>
        </template>
        <h3 class="ak-form-section">有效期与访问限制</h3>
        <a-form-item label="有效期"><a-select v-model:value="form.life" :options="LIFE" /></a-form-item>
        <Disclosure class="ak-advanced" :default-open="!!form.ip || !!form.note"><template #title><span>IP 限制与备注</span></template><template v-if="form.ip" #extra><span>已设置 IP 白名单</span></template><div>
          <a-form-item label="IP 白名单" help="每行一个 IP 或网段；留空表示不限制"><a-textarea v-model:value="form.ip" :rows="3" class="num" placeholder="10.12.0.0/16" /></a-form-item>
          <a-form-item label="备注"><a-input v-model:value="form.note" :maxlength="real ? 512 : undefined" /></a-form-item>
        </div></Disclosure>
      </a-form>
    </template>
    <template v-else>
      <div class="ak-once">
        <ExclamationCircleOutlined class="c-2" />
        <span class="t-14 c-1">密钥仅能在本窗口复制，请妥善保存到调用方的密钥管理里。平台不保存明文。</span>
      </div>
      <div class="t-12 c-2 ak-lbl">{{ secret.key.name }} · {{ secret.key.env }} · {{ scopesText(secret.key.scopes) }} · {{ bindText(secret.key.binding) }}</div>
      <div class="ak-secret">
        <a-input :value="mask(secret.key)" readonly aria-label="密钥掩码" class="num" />
        <a-button type="primary" @click="copySecret">
          <CheckOutlined v-if="copyState.secret.status === 'copied'" />
          <CopyOutlined v-else />
          复制
        </a-button>
        <a-button v-if="secretHasMcp" @click="copySecretMcpConfig">
          <CheckOutlined v-if="copyState['secret-mcp'].status === 'copied'" />
          <CopyOutlined v-else />
          复制 MCP 配置
        </a-button>
      </div>
      <div class="ak-copy-live t-12" :class="{ visible: copyState.secret.status !== 'idle' || copyState['secret-mcp'].status !== 'idle', failed: copyState.secret.status === 'failed' || copyState['secret-mcp'].status === 'failed' }" role="status">
        {{ copyState['secret-mcp'].text || copyState.secret.text }}
      </div>
      <a-descriptions :column="1" bordered size="small" class="ak-desc ak-mt">
        <a-descriptions-item label="列表中显示为"><span class="num">{{ mask(secret.key) }}</span></a-descriptions-item>
        <a-descriptions-item label="到期"><span class="num">{{ secret.key.expiresAt ?? '永不过期' }}</span></a-descriptions-item>
        <a-descriptions-item label="请求头"><span class="num">Authorization: Bearer &lt;密钥&gt;</span></a-descriptions-item>
      </a-descriptions>
      <a-checkbox v-model:checked="saved" class="ak-mt">我已复制并妥善保存</a-checkbox>
    </template>
    <template #footer>
      <div class="ak-foot">
        <template v-if="!secret">
          <span v-if="tried && formErrors.length" class="t-12 tl-failed ak-err">{{ formErrors[0] }}{{ formErrors.length > 1 ? ` 等 ${formErrors.length} 项` : '' }}</span>
          <a-button :disabled="busy" @click="closeCreate">取消</a-button>
          <a-button type="primary" :loading="busy" :disabled="readonly || busy || !!cloneBlocked || (tried && !canCreate)" @click="create">生成密钥</a-button>
        </template>
        <a-button v-else type="primary" :disabled="busy" @click="closeCreate">完成</a-button>
      </div>
    </template>
  </a-modal>

  <!-- 调整授权与配额 -->
  <a-modal :open="!!policyKey" centered :z-index="1050" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :title="policyKey ? `维护密钥 · ${policyKey.name}` : ''" :confirm-loading="busy" :closable="!busy" :mask-closable="!busy" :keyboard="!busy" :cancel-button-props="{ disabled: busy }" ok-text="保存" @ok="savePolicy" @cancel="!busy && (policyKey = null)">
    <a-form v-if="policyKey" layout="vertical" :disabled="busy">
      <a-form-item label="名称" required help="小写字母、数字和短横线，3–40 个字符"><a-input v-model:value="policy.name" :maxlength="40" /></a-form-item>
      <a-form-item label="备注"><a-input v-model:value="policy.note" :maxlength="512" /></a-form-item>
      <a-form-item label="绑定本体" :help="(policyKey.ontologyIds?.length ?? 0) > 1 ? '可取消勾选不再需要的工作空间（至少保留 1 个）；新增工作空间请新建密钥或由 MCP 创建。' : '更换本体或扩大授权请复制配置重新签发。'">
        <a-checkbox-group v-if="(policyKey.ontologyIds?.length ?? 0) > 1" v-model:value="policy.ontologyIds" :options="policyOntologyOptions" />
        <span v-else>{{ ontologiesText(policyKey) }}</span>
      </a-form-item>
      <a-form-item label="提前到期" help="按本机时区；仅可提前。延期或恢复已过期密钥请重新签发。">
        <a-checkbox v-model:checked="policy.changeExpiry">设置新的到期时间</a-checkbox>
        <a-date-picker v-if="policy.changeExpiry" v-model:value="policy.expiry" show-time value-format="YYYY-MM-DDTHH:mm:ss" placeholder="选择到期时间" :popup-style="{ zIndex: 1060 }" class="ak-mt8" />
      </a-form-item>
      <a-form-item label="IP 白名单" help="每行一个 IP 或网段；已有范围只可收窄，移除限制请重新签发。"><a-textarea v-model:value="policy.ip" :rows="2" class="num" /></a-form-item>
      <a-form-item label="权限范围" help="只能收窄；要增加范围请新建密钥">
        <a-checkbox-group v-model:value="policy.scopes" :options="policyKey.scopes.map((v) => ({ value: v, label: scopeLabel(v) }))" />
      </a-form-item>
      <a-form-item v-if="policy.scopes.some(s => s.startsWith('actions:'))" label="动作类型白名单" help="已有白名单只可收窄；空列表全部拒绝。扩大授权请重新签发。">
        <a-switch v-model:checked="policy.limitActions" size="small" :disabled="policyKey.actionTypes != null" />
        <a-select v-if="policy.limitActions" v-model:value="policy.actionTypes" mode="tags" :dropdown-style="{ zIndex: 1060 }" class="num ak-mt8" :token-separators="[',', ' ']" />
      </a-form-item>
      <a-form-item v-if="policy.scopes.includes('events:ingest')" label="事件类型白名单" help="已有白名单只可收窄；空列表全部拒绝。扩大授权请重新签发。">
        <a-switch v-model:checked="policy.limitEvents" size="small" :disabled="policyKey.eventTypes != null" />
        <a-select v-if="policy.limitEvents" v-model:value="policy.eventTypes" mode="tags" :dropdown-style="{ zIndex: 1060 }" class="num ak-mt8" :token-separators="[',', ' ']" />
      </a-form-item>
      <a-form-item v-if="policy.scopes.includes('functions:invoke')" label="函数白名单" help="函数编号适用于密钥绑定本体；已有白名单只可收窄，增加函数请新建密钥">
        <a-switch v-model:checked="policy.limitFunctions" size="small" :disabled="policyKey.functionTypes != null" />
        <a-select v-if="policy.limitFunctions" v-model:value="policy.functionTypes" mode="tags" :dropdown-style="{ zIndex: 1060 }" class="num ak-mt8" :token-separators="[',', ' ']" />
      </a-form-item>
      <a-form-item label="限流与配额" help="留空表示不限制">
        <a-space class="ak-quota-fields"><a-space direction="vertical"><label for="ak-policy-rate">每分钟请求数</label><a-input-number id="ak-policy-rate" v-model:value="policy.rate" :min="1" :max="100000" aria-label="每分钟请求数" /></a-space><a-space direction="vertical"><label for="ak-policy-quota">每日请求数</label><a-input-number id="ak-policy-quota" v-model:value="policy.quota" :min="1" :max="100000000" aria-label="每日请求数" /></a-space></a-space>
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<style scoped>
.ak-mt8 { margin-top: 8px; }
.ak-mb12 { margin-bottom: 12px; }
.ak { flex: 1; min-width: 0; min-height: 0; }
.ak-tab-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--space-3); flex: none; padding: 0 var(--detail-inline-padding); border-bottom: var(--border); min-height: 58px; }
.ak-tabs { min-width: 0; }
.ak-tabs :deep(.ant-tabs-nav) { margin: 0; }
.ak-tabs :deep(.ant-tabs-nav::before) { border-bottom: 0; }
.ak-alert { flex: none; margin: var(--space-3) var(--space-5) 0; }
.ak-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; flex: none; gap: var(--space-4); padding: var(--detail-header-padding); }
.ak-filters { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; min-width: 0; }
.ak-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; flex: none; }
.ak-search { width: 260px; }
.ak-summary { display: flex; flex-wrap: wrap; gap: var(--space-2); flex: none; padding: 0 var(--detail-inline-padding) var(--space-3); border-bottom: var(--border); }
.ak-summary button { display: inline-flex; align-items: center; gap: var(--space-2); padding: 4px 10px; border: 1px solid transparent; border-radius: var(--radius); background: transparent; color: var(--text-2); cursor: pointer; }
.ak-summary button.active { background: var(--brand-bg); color: var(--brand-text); border-color: var(--brand); }.ak-summary button:hover:not(:disabled) { background: var(--surface-subtle); }.ak-summary button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.ak-summary .num { font-size: var(--font-caption); }
.ak-table { flex: 1; min-width: 0; min-height: 0; overflow: auto; }
.ak-pager { min-height: 44px; padding: var(--space-2) var(--space-5); border-top: var(--border); }
.ak-subpage { flex: 1; min-height: 0; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-4); }
.ak-sa-grid { display:flex; flex-direction:column; flex:1; min-height:0; min-width: 0; }
.ak-sa-list { flex:1; min-height:0; min-width: 0; overflow: auto; }
.ak-sa-head { display: flex; flex-wrap: wrap; gap: var(--space-4); align-items: center; justify-content: space-between; margin-bottom: var(--space-4); }
.ak-sdk-alert { width: 100%; }
.ak-mcp-card { width: 100%; border: var(--border); border-radius: var(--radius); padding: var(--space-4); background: var(--g1); display: flex; flex-direction: column; gap: var(--space-3); }
.ak-mcp-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-3); }
.ak-mcp-title { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ak-mcp-actions { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ak-mcp-meta { display: flex; flex-wrap: wrap; gap: 6px 18px; }
.ak-mcp-code { margin: 0; padding: 12px 14px; border: var(--border); border-radius: var(--radius); background: var(--g2); overflow-x: auto; font-size: 12px; line-height: 1.55; }
.ak-copy-wrap { display: inline-flex; align-items: center; gap: 6px; }
.ak-copy-status, .ak-copy-live { color: var(--brand-text); opacity: 0; transition: opacity 0.15s ease; min-height: 18px; }
.ak-copy-status.visible, .ak-copy-live.visible { opacity: 1; }
.ak-copy-status.failed, .ak-copy-live.failed { color: var(--error); }
.ak-copy-live { margin-top: 4px; }
@media (prefers-reduced-motion: reduce) {
  .ak-copy-status, .ak-copy-live { transition: none; }
}
.ak-sdk-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: var(--space-4); width: 100%; align-items: stretch; }
.ak-sdk-card { display: flex; flex-direction: column; border: var(--border); border-radius: var(--radius); padding: var(--space-4); background: var(--g1); min-width: 0; }
.ak-sdk-desc { margin: 8px 0 0; line-height: 1.6; }
.ak-sdk-example { display: grid; gap: 8px; margin: 16px 0 20px; padding: 12px 14px; border: var(--border); border-radius: var(--radius); background: var(--g2); flex: 1; align-content: start; }
.ak-sdk-example code { display: block; overflow-wrap: anywhere; }
.ak-w120 { width: 120px; }
.ak-table :deep(td) { white-space: nowrap; }
.ak-date { display: block; max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.ak-scopes { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ak-w140 { width: 168px; }
.ak-name { display: flex; align-items: center; gap: 8px; min-width: 0; max-width: 100%; }
.ak-name-btn, .ak-binding { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ak-name-btn { min-width: 0; max-width: 100%; }
.ak-tip-wrap { display: inline-flex; }
.ak-env { flex: none; margin: 0; }
.ak-scopes :deep(.ant-tag) { margin-inline-end: 4px; }
.ak-off :deep(.ant-badge-status-text) { color: var(--g8); }
.ak-desc :deep(.ant-descriptions-item-label) { width: 110px; }
.ak-h { margin: 16px 0 8px; }
.ak-cpager { margin-top: 8px; }
.ak-foot { display: flex; justify-content: flex-end; gap: 8px; }
.ak-once { display: flex; gap: 8px; align-items: flex-start; padding: 10px 12px; border: var(--border); background: var(--g2); border-radius: var(--radius); }
.ak-mb8 { margin-bottom: 8px; }
.ak-err { margin-right: auto; align-self: center; }
.ak-lbl { margin: 16px 0 6px; }
.ak-secret { display: flex; gap: 8px; }
.ak-mt { margin-top: 16px; }
.ak-ell { display: block; max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ak-create-form :deep(.ant-form-item) { margin-bottom: var(--space-4); }
.ak-form-section { font-size:var(--font-section); line-height:22px; font-weight:var(--fw-strong); padding-top:var(--space-4); margin:0 0 var(--space-4); border-top:var(--border); }
.ak-form-section:first-child { padding-top:0; border-top:0; }
.ak-create-form :deep(.ant-checkbox-group) { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 16px; }
.ak-create-form :deep(.ant-checkbox-wrapper) { margin: 0; align-items: flex-start; }
.ak-quota-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px !important; width: 100%; align-items: start; }
.ak-quota-fields :deep(.ant-space-vertical), .ak-quota-fields :deep(.ant-input-number) { width: 100%; }
.ak-advanced { margin-top: var(--space-2); padding: 0 var(--space-3); border: var(--border); border-radius: var(--radius); }
.ak-advanced > :deep(.dc-head) { color: var(--text-2); }
.ak-advanced > :deep(.dc-body) { padding: 4px 0 0; }
@media (max-width: 1000px) {
  .ak-sa-grid { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 900px) {
  .ak-tab-head { padding: 0 16px; }
  .ak-toolbar { padding: 14px 16px; }
  .ak-filters { flex: 1; }
  .ak-search { width: 100%; }
  .ak-summary { padding: 0 16px 12px; }
  .ak-subpage { padding: 16px; }
  .ak-pager { padding: 8px 16px; }
}
</style>
