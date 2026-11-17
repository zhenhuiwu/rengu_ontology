<script setup lang="ts">
/**
 * 角色与权限（PDE工程师）。
 * 左侧角色列表，右侧维护页面访问、数据与操作、数据范围及角色成员（?mpage=&msize=）。
 * 功能 / 对象权限就地编辑，有修改时底部出现保存条（useUnsavedGuard：切换角色、离开页面要确认）；内置角色和历史版本只读。
 * 行级范围只能基于对象类型里标为“权限依据”的属性（如 订单.大区 = 华东）。
 * 指标按基础对象的范围过滤，再叠加维度对象的范围；业务查看类角色（defaultDeny）没配范围的对象默认不可见。
 * URL：?role=R-04&tab=func|obj|row|members&form=edit|scope|members
 * 数据：真模式只读取 /api/admin/v1/roles（src/api/roles.ts），每次写成功后重新拉取；失败显示错误和空态。
 * 本地 mock 仅供显式开发模式使用。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import { useConfirmStore } from '@/stores/confirm';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { currentApiContext, isApiError } from '@/api/http';
import { relationPaths, relationValues } from '@/api/governance';
import { addRoleMembers, addRoleScope, createRole, deleteRole as apiDeleteRole, loadRolesMeta, loadRolesState, queryRoleMembers, rolesApiOn, removeRoleMember, removeRoleScope, saveRolePermissions, updateRole, type PermObject, type ScopeProp, type RemoteRole } from '@/api/roles';
import { ADMIN_USERS, paginate, EMPTY, type AdminUser } from '@/mock';
import { ROLES, FUNC_PAGES, PERM_OBJECTS, SCOPE_PROPS, roleMembers, scopeText, type Role, type FuncLevel, type ObjPerm, type RowScope } from '@/mock/roles';

const route = useRoute();
const router = useRouter();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const { readonly: viewReadonly, reason: viewReason } = useReadonly();
const confirm = useConfirmStore();
const nowStr = '2026-10-25 17:10';

// 本页内修改叠加在示例数据上
const realRoles = rolesApiOn();
const roles = ref<Role[]>(realRoles ? [] : JSON.parse(JSON.stringify(ROLES)));
const roleKw = ref('');
const visibleRoles = computed(() => roles.value.filter((r) => `${r.name} ${r.id} ${r.desc}`.toLowerCase().includes(roleKw.value.trim().toLowerCase())));
const members = ref<Record<string, AdminUser[]>>(realRoles ? {} : Object.fromEntries(ROLES.map((r) => [r.id, roleMembers(r)])));
const allUsers = ref<AdminUser[]>(realRoles ? [] : ADMIN_USERS);
const loadError = ref('');
const loading = ref(false);
/** true = 写操作走接口（按开关，不看加载成败） */
const remote = ref(rolesApiOn());
/** true = 角色和权限元数据都已从后台成功加载。 */
const loaded = ref(false);
const readonly = computed(() => viewReadonly.value || (remote.value && !loaded.value));
const reason = computed(() => viewReason.value || (remote.value && !loaded.value ? '请先成功加载角色和权限元数据，再执行修改' : ''));
/** 权限对象清单：真模式只读 /roles/meta。 */
const permObjects = ref<PermObject[]>(realRoles ? [] : PERM_OBJECTS);
const scopeProps = ref<ScopeProp[]>(realRoles ? [] : SCOPE_PROPS);
const scopeMetaLoading = ref(false), scopeMetaError = ref(''), scopeMetaContext = ref('');
const scopeMetaReady = computed(() => !realRoles || (loaded.value && scopeMetaContext.value === JSON.stringify(currentApiContext()) && !scopeMetaLoading.value && !scopeMetaError.value));
let scopeMetaSeq = 0, disposed = false;
function resetScopeMeta() {
  ++scopeMetaSeq; ++scopeValueSeq;
  scopeProps.value = []; scopeMetaContext.value = ''; scopeMetaError.value = ''; scopeMetaLoading.value = false;
  scopeValues.value = []; scopeValuesError.value = ''; scopeValuesLoading.value = false; scopeValuesMore.value = false;
}
async function loadScopeMeta() {
  if (disposed || !remote.value || !loaded.value || !scopeMetaNeeded.value || scopeMetaReady.value || scopeMetaLoading.value) return;
  const seq = ++scopeMetaSeq, context = JSON.stringify(currentApiContext());
  const current = () => !disposed && seq === scopeMetaSeq && context === JSON.stringify(currentApiContext());
  scopeMetaLoading.value = true; scopeMetaError.value = ''; scopeMetaContext.value = ''; scopeProps.value = [];
  try {
    const [meta, paths] = await Promise.all([loadRolesMeta(), relationPaths()]);
    if (!current()) return;
    if (!meta) throw new Error('行级范围元数据未加载');
    scopeProps.value = [...meta.scopeProps, ...paths.items]; scopeMetaContext.value = context;
  } catch (e) { if (current()) scopeMetaError.value = isApiError(e) ? e.message : String(e); }
  finally { if (current()) scopeMetaLoading.value = false; }
}
/** 失败清空数据并阻止修改，显式 mock 模式保留本地数据。 */
let reloadSeq = 0;
async function reload(afterWrite = false) {
  const my = ++reloadSeq;
  if (!remote.value) return;
  const context = JSON.stringify(currentApiContext()), withScopeValues = scopeMetaNeeded.value;
  resetScopeMeta();
  scopeMetaLoading.value = withScopeValues;
  loading.value = true; loaded.value = false; loadError.value = '';
  roles.value = []; members.value = {}; allUsers.value = []; permObjects.value = []; scopeProps.value = [];
  try {
    const [st, meta, paths] = await Promise.all([
      loadRolesState(), loadRolesMeta(withScopeValues), withScopeValues ? relationPaths() : Promise.resolve(null),
    ]);
    if (disposed || my !== reloadSeq || context !== JSON.stringify(currentApiContext())) return;
    if (!st || !meta) throw new Error('角色数据或权限元数据未加载');
    permObjects.value = meta.permObjects;
    if (withScopeValues) {
      if (!paths) throw new Error('关系范围元数据未加载');
      scopeProps.value = [...meta.scopeProps, ...paths.items]; scopeMetaContext.value = context;
      scopeMetaLoading.value = false;
    }
    roles.value = st.roles; members.value = st.members; allUsers.value = st.users; loaded.value = true;
    if (scopeMetaNeeded.value) await loadScopeMeta();
  } catch (e) {
    if (!disposed && my === reloadSeq && context === JSON.stringify(currentApiContext())) loadError.value = isApiError(e) ? e.message : String(e);
    throw e;
  } finally { if (!disposed && my === reloadSeq) { loading.value = false; if (withScopeValues) scopeMetaLoading.value = false; } }
}
/** 后台写操作：成功后重新拉取；失败提示后台的报错（不改本地数据） */
async function call<T>(fn: () => Promise<T>): Promise<T | undefined> {
  if (remote.value && !loaded.value) { message.error(reason.value); return undefined; }
  let r: T;
  try {
    r = await fn();
  } catch (e) {
    message.error(isApiError(e) ? e.message : '操作失败，请稍后重试');
    return undefined;
  }
  try {
    await reload(true);
  } catch (e) {
    message.warning(`已保存，刷新失败：${e instanceof Error ? e.message : '请稍后刷新页面'}`);
  }
  return r;
}
const lockOf = (r: Role) => (r as Partial<RemoteRole>).lockVersion;
async function loadInitial() {
  const context = JSON.stringify(currentApiContext());
  try { await reload(); if (loaded.value && !dirty.value) resetDraft(); }
  catch (e) { if (!disposed && context === JSON.stringify(currentApiContext())) message.error(isApiError(e) ? e.message : e instanceof Error ? e.message : '加载失败，请稍后重试'); }
}
onMounted(loadInitial);
onBeforeUnmount(() => { disposed = true; ++reloadSeq; resetScopeMeta(); });
watch(() => JSON.stringify(currentApiContext()), () => { loaded.value = false; void loadInitial(); }, { flush: 'sync' });
const role = computed(() => roles.value.find((r) => r.id === q('role')) ?? roles.value[0]);
const locked = computed(() => readonly.value || !role.value || role.value.builtIn);
const lockReason = computed(() => reason.value || (role.value?.builtIn ? '内置角色不能修改，可复制后再改' : ''));
const tab = computed({ get: () => q('tab') || 'func', set: (v: string) => setQuery({ tab: v === 'func' ? undefined : v }) });
const scopeMetaNeeded = computed(() => tab.value === 'row' || q('form') === 'scope');
watch([loaded, scopeMetaNeeded], () => { if (loaded.value && scopeMetaNeeded.value) void loadScopeMeta(); });

// 功能 / 对象权限草稿
const draft = reactive<{ func: Record<string, FuncLevel>; objs: ObjPerm[] }>({ func: {}, objs: [] });
const snap = ref('');
/** 角色已有配置 + 本体里新增、角色还没配过的对象类型（默认不可查看），按权限对象清单排序 */
const blankObj = (o: PermObject): ObjPerm => ({ objType: o.name, api: o.api, view: false, export: false, actions: [] });
const fullObjs = (objs: ObjPerm[]): ObjPerm[] => [
  ...permObjects.value.map((o) => objs.find((x) => x.objType === o.name) ?? blankObj(o)),
  ...objs.filter((x) => !permObjects.value.some((o) => o.name === x.objType)),
];
const resetDraft = () => {
  draft.func = { ...role.value?.func };
  draft.objs = JSON.parse(JSON.stringify(role.value ? fullObjs(role.value.objs) : []));
  snap.value = JSON.stringify(draft);
};
watch(() => role.value?.id, resetDraft, { immediate: true });
const dirty = computed(() => JSON.stringify(draft) !== snap.value);
const guard = useUnsavedGuard(dirty);
const changedCount = computed(() => {
  if (!role.value) return { f: 0, o: 0 };
  const f = FUNC_PAGES.filter((p) => draft.func[p.key] !== role.value.func[p.key]).length;
  const base = fullObjs(role.value.objs);
  const o = draft.objs.filter((x) => JSON.stringify(x) !== JSON.stringify(base.find((b) => b.objType === x.objType))).length;
  return { f, o };
});
async function saveDraft() {
  if (locked.value) { message.error(lockReason.value || '当前角色不可修改'); return; }
  const savedName = role.value.name;
  const n = members.value[role.value.id].length;
  const ok = await confirm.ask({
    title: '保存权限', target: `角色「${role.value.name}」`, okText: '保存',
    fields: [{ label: '功能权限', value: `${changedCount.value.f} 个页面有变化` }, { label: '对象与动作', value: `${changedCount.value.o} 个对象类型有变化` }, { label: '影响成员', value: `${n} 人` }],
    impact: `保存后立即对 ${n} 名成员生效；已登录的成员在下次操作时按新权限校验。修改会记入审计日志。`,
  });
  if (!ok) return;
  if (remote.value) {
    const id = role.value.id;
    if (!(await call(() => saveRolePermissions(id, { func: { ...draft.func }, objs: JSON.parse(JSON.stringify(draft.objs)), lockVersion: lockOf(role.value) })))) return;
    resetDraft();
    message.success(`已保存：${savedName}`);
    return;
  }
  Object.assign(role.value, { func: { ...draft.func }, objs: JSON.parse(JSON.stringify(draft.objs)), updatedAt: nowStr, updatedBy: '王敏' });
  snap.value = JSON.stringify(draft);
  message.success(`已保存：${role.value.name}`);
}
const select = (id: string) => guard(() => setQuery({ role: id, form: undefined, preview: undefined, mpage: undefined, msize: undefined }));

// 页面访问可按名称搜索和区域筛选，保存仍提交完整权限草稿。
const permissionArea = ref('全部'), permissionKeyword = ref('');
const permissionPages = computed(() => FUNC_PAGES.filter(page =>
  (permissionArea.value === '全部' || page.area === permissionArea.value)
  && `${page.title} ${page.module}`.toLowerCase().includes(permissionKeyword.value.trim().toLowerCase()),
));
const permissionColumns = [{ title: '功能页面', key: 'page' }, { title: '所属区域', dataIndex: 'area', width: 110 }, { title: '访问权限', key: 'permission', width: 230 }];
const permissionViewport = ref<HTMLElement | null>(null), objectViewport = ref<HTMLElement | null>(null), scopeViewport = ref<HTMLElement | null>(null);
const permissionPage = ref(1), objectPage = ref(1), scopePage = ref(1);
const { size: permissionSize } = useAdaptivePageSize({ container: permissionViewport, rowHeight: 58, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
const { size: objectSize } = useAdaptivePageSize({ container: objectViewport, rowHeight: 64, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
const { size: scopeSize } = useAdaptivePageSize({ container: scopeViewport, rowHeight: 40, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
watch([permissionArea, permissionKeyword, permissionSize], () => { permissionPage.value = 1; });
watch([objectSize, scopeSize, () => role.value?.id], () => { objectPage.value = 1; scopePage.value = 1; permissionPage.value = 1; });
const LEVELS = [{ value: 'none', label: '无权限' }, { value: 'view', label: '查看' }, { value: 'manage', label: '管理' }];
const objActions = (name: string) => permObjects.value.find((o) => o.name === name)?.actions ?? [];
const actionRefs = (name: string) => realRoles ? permObjects.value.find((o) => o.name === name)?.actionRefs ?? [] : objActions(name).map((value) => ({ id: value, api: value, name: value }));
function actionKey(name: string, value: string) {
  const matches = actionRefs(name).filter((action) => [action.id, action.api, action.name].includes(value));
  return matches.length === 1 ? matches[0]!.id : `legacy:${value}`;
}
const selectedActions = (record: ObjPerm) => [...new Set(record.actions.map((value) => actionKey(record.objType, value)))];
function actionOptions(record: ObjPerm) {
  const refs = actionRefs(record.objType);
  const options = refs.map((action) => ({ value: action.id, label: action.name, disabled: false }));
  for (const value of record.actions) {
    const key = actionKey(record.objType, value);
    if (!options.some((option) => option.value === key)) options.push({ value: key, label: `${value}（原授权，定义不可用）`, disabled: false });
  }
  return options;
}
function updateActions(record: ObjPerm, selected: unknown) {
  if (!Array.isArray(selected) || !selected.every(value => ['string', 'number', 'boolean'].includes(typeof value))) return;
  const keys = selected.map(String);
  const kept = record.actions.filter((value) => keys.includes(actionKey(record.objType, value)));
  const existing = new Set(kept.map((value) => actionKey(record.objType, value)));
  record.actions = [...kept, ...keys.filter((value) => !existing.has(value))];
}
const ocols = fitColumns([
  { title: '对象类型', key: 'obj', width: 200 },
  { title: '查看', key: 'view', width: 70, align: 'center' as const },
  { title: '导出', key: 'export', width: 70, align: 'center' as const },
  { title: '可执行的动作', key: 'actions' },
  { title: '行级范围', key: 'scope', width: 260 },
]).map(column => ({ ...column, ellipsis: true }));
const scopesOf = (obj: string) => (role.value?.scopes ?? []).filter((s) => s.objType === obj);
/** 没有配置范围时的默认：业务查看类角色不可见，其余全部行 */
const noScopeText = computed(() => (role.value?.defaultDeny ? '不可见（未配置范围，默认）' : '全部行'));

// 行级范围
const scols = fitColumns([
  { title: '对象类型', dataIndex: 'objType', key: 'objType', width: 140 },
  { title: '权限依据属性', dataIndex: 'prop', key: 'prop', width: 180 },
  { title: '条件', key: 'cond' },
  { title: '操作', key: 'op', width: 90 },
]).map(column => ({ ...column, ellipsis: true }));
async function removeScope(s: RowScope) {
  if (locked.value || !scopeMetaReady.value) return;
  const ok = await confirm.ask({
    title: '删除行级范围', target: `${s.objType}：${scopeText(s)}`, okText: '删除', danger: true,
    fields: [{ label: '角色', value: role.value.name }, { label: '影响成员', value: `${members.value[role.value.id].length} 人` }],
    impact: `删除后，该角色看${s.objType}${scopesOf(s.objType).length > 1 ? '时仍受其余范围限制' : role.value.defaultDeny ? '将不可见（业务查看类角色未配置范围默认不可见）' : '将不再按范围限制，可见全部行'}。`,
  });
  if (!ok) return;
  if (remote.value) {
    const id = role.value.id;
    if ((await call(() => removeRoleScope(id, s.id))) === undefined) return;
    message.success('已删除行级范围');
    return;
  }
  role.value.scopes = role.value.scopes.filter((x) => x.id !== s.id);
  message.success('已删除行级范围');
}
const scopeForm = reactive<{ key?: string; values: string[] }>({ key: undefined, values: [] });
const scopeOpts = computed(() => scopeProps.value.map((p) => ({ value: `${p.objType}.${p.prop}`, label: `${p.objType} · ${p.displayName ?? p.prop}`, disabled: !p.path && !p.values.length })));
const scopeProp = computed(() => scopeProps.value.find((p) => `${p.objType}.${p.prop}` === scopeForm.key));
const scopeDirty = computed(() => q('form') === 'scope' && (!!scopeForm.key || scopeForm.values.length > 0));
const scopeValues = ref<string[]>([]), scopeValuesLoading = ref(false), scopeValuesError = ref(''), scopeValuesMore = ref(false);
let scopeValueSeq = 0;
async function loadScopeValues(kw = '') {
  const p = scopeProp.value, seq = ++scopeValueSeq, context = JSON.stringify(currentApiContext());
  scopeValues.value = []; scopeValuesError.value = ''; scopeValuesMore.value = false;
  if (!p?.path || !scopeMetaReady.value || q('form') !== 'scope') { scopeValuesLoading.value = false; return; }
  scopeValuesLoading.value = true;
  try {
    if (!p.objectTypeCode) throw new Error('对象编码缺失');
    const result = await relationValues(p.objectTypeCode, p.prop, kw);
    if (seq !== scopeValueSeq || context !== JSON.stringify(currentApiContext())) return;
    scopeValues.value = result.items; scopeValuesMore.value = result.hasMore;
  } catch (e) { if (seq === scopeValueSeq) scopeValuesError.value = isApiError(e) ? e.message : String(e); }
  finally { if (seq === scopeValueSeq) scopeValuesLoading.value = false; }
}
watch(() => JSON.stringify([scopeForm.key, currentApiContext(), q('form') === 'scope']), () => { scopeForm.values = []; void loadScopeValues(); });
const openScope = () => { scopeForm.key = undefined; scopeForm.values = []; setQuery({ form: 'scope' }); };
const closeScope = async () => { if (scopeDirty.value && !(await confirmDiscard())) return; setQuery({ form: undefined }); };
async function addScope() {
  if (locked.value || !scopeMetaReady.value) { message.warning(scopeMetaError.value || lockReason.value || '请先成功加载行级范围元数据'); return; }
  const p = scopeProp.value;
  if (!p || !scopeForm.values.length || scopeValuesLoading.value || scopeValuesError.value) { message.warning(scopeValuesError.value || '请选择属性和有效取值'); return; }
  if (remote.value) {
    const id = role.value.id;
    const body = { objType: p.objType, ...(p.objectTypeCode ? { objectTypeCode: p.objectTypeCode } : {}), prop: p.prop, op: (scopeForm.values.length > 1 ? '∈' : '=') as RowScope['op'], values: [...scopeForm.values] };
    if (!(await call(() => addRoleScope(id, body)))) return;
  } else role.value.scopes.push({ id: `S-${Date.now() % 100000}`, objType: p.objType, prop: p.prop, op: scopeForm.values.length > 1 ? '∈' : '=', values: [...scopeForm.values] });
  scopeForm.key = undefined; scopeForm.values = [];
  setQuery({ form: undefined });
  message.success('已添加行级范围');
}

// 成员
const mkw = ref('');
const memberTableEl = ref<HTMLElement | null>(null);
const mpq = usePagedQuery({ defaultSize: realRoles ? 10 : 15, filters: [mkw], prefix: 'm', adaptive: { container: memberTableEl, rowHeight: 48, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 56, min: 5, max: 50 } });
watch(() => role.value?.id, (next, previous) => { if (next && previous) mpq.reset(); });
const mrows = computed(() => (members.value[role.value?.id ?? ''] ?? []).filter((u) => !mkw.value || u.name.includes(mkw.value) || (u.account ?? '').includes(mkw.value) || u.id.includes(mkw.value)));
const memberPage = ref<{ key: string; items: AdminUser[]; total: number }>({ key: '', items: [], total: 0 });
const memberLoading = ref(false), memberError = ref('');
const memberKey = () => JSON.stringify([currentApiContext(), role.value?.id]);
let memberSeq = 0;
async function loadMemberPage() {
  const seq = ++memberSeq, key = memberKey(), id = role.value?.id;
  if (!realRoles) return;
  if (memberPage.value.key !== key) memberPage.value = { key, items: [], total: 0 };
  if (!loaded.value || !id || tab.value !== 'members') return;
  memberLoading.value = true; memberError.value = '';
  try { const page = await queryRoleMembers(id, mpq.page.value, mpq.size.value, mkw.value);
    if (seq !== memberSeq || key !== memberKey()) return;
    memberPage.value = { key, items: page.items, total: page.total };
    if (page.page !== mpq.page.value) mpq.page.value = page.page;
  } catch (e) { if (seq === memberSeq && key === memberKey()) memberError.value = e instanceof Error ? e.message : String(e); }
  finally { if (seq === memberSeq && key === memberKey()) memberLoading.value = false; }
}
watch([memberKey, loaded, tab, mpq.page, mpq.size, mkw], loadMemberPage, { immediate: true });
const mpaged = computed(() => realRoles ? memberPage.value.key === memberKey() ? memberPage.value : { items: [], total: 0 } : paginate(mrows.value, { page: mpq.page.value, size: mpq.size.value }));
const mcols = fitColumns([
  { title: '用户 ID', key: 'id', width: 100 },
  { title: '姓名', dataIndex: 'name', key: 'name', width: 90 },
  { title: '账号', dataIndex: 'account', key: 'account', width: 180, ellipsis: true },
  { title: '部门', dataIndex: 'dept', key: 'dept', ellipsis: true },
  { title: '状态', key: 'status', width: 80 },
  { title: '最近登录', key: 'lastLogin', width: 150 },
  { title: '操作', key: 'op', width: 80 },
]).map(column => ({ ...column, ellipsis: true }));
const badge = (_s: AdminUser['status']) => 'default'; // 状态灰点 + 文字；橙色只用于 待确认 / 结果未知
async function removeMember(u: AdminUser) {
  const others = rolesOf(u).filter((r) => r.id !== role.value.id);
  const ok = await confirm.ask({
    title: '移出角色', target: `${u.name}（${u.account}）`, okText: '移出', danger: true,
    fields: [{ label: '角色', value: role.value.name }, { label: '保留的其他角色', value: others.length ? others.map((r) => r.name).join('、') : '无' }],
    impact: others.length ? `移出后按其余角色（${others.map((r) => r.name).join('、')}）合并计算权限。` : '移出后该用户没有任何角色，只能登录，看不到任何页面。',
  });
  if (!ok) return;
  if (remote.value) {
    const id = role.value.id;
    if ((await call(() => removeRoleMember(id, u.id))) === undefined) return;
  } else members.value[role.value.id] = members.value[role.value.id].filter((x) => x.id !== u.id);
  message.success(`已将 ${u.name} 移出「${role.value.name}」`);
}
const addIds = ref<string[]>([]);
const addOpts = computed(() => allUsers.value.filter((u) => u.status === '启用' && !(members.value[role.value?.id ?? ''] ?? []).some((m) => m.id === u.id)).map((u) => ({ value: u.id, label: `${u.name} · ${u.dept} · ${u.id}` })));
const openAdd = () => { addIds.value = []; setQuery({ form: 'members' }); };
const closeAdd = async () => { if (q('form') === 'members' && addIds.value.length && !(await confirmDiscard())) return; setQuery({ form: undefined }); };
async function addMembers() {
  const add = allUsers.value.filter((u) => addIds.value.includes(u.id));
  if (remote.value) {
    const id = role.value.id;
    if ((await call(() => addRoleMembers(id, add.map((u) => u.id)))) === undefined) return;
  } else members.value[role.value.id] = [...add, ...members.value[role.value.id]];
  addIds.value = [];
  setQuery({ form: undefined });
  message.success(`已添加 ${add.length} 名成员`);
}

const rolesOf = (u: AdminUser) => roles.value.filter((r) => (members.value[r.id] ?? []).some((m) => m.id === u.id));

// 角色本身：编辑 / 复制 / 删除
const form = reactive({ name: '', desc: '' });
const formSnap = ref('');
const formOpen = computed(() => q('form') === 'edit');
watch([formOpen, () => role.value?.id], () => { if (!formOpen.value || !role.value) return; Object.assign(form, { name: role.value.name, desc: role.value.desc }); formSnap.value = JSON.stringify(form); }, { immediate: true });
const formDirty = computed(() => formOpen.value && JSON.stringify(form) !== formSnap.value);
const closeForm = async () => { if (formDirty.value && !(await confirmDiscard())) return; setQuery({ form: undefined }); };
async function saveForm() {
  if (!form.name.trim()) { message.warning('请填写角色名'); return; }
  if (roles.value.some((r) => r.id !== role.value.id && r.name === form.name.trim())) { message.warning('角色名已存在'); return; }
  if (remote.value) {
    const id = role.value.id;
    if (!(await call(() => updateRole(id, { name: form.name.trim(), desc: form.desc, lockVersion: lockOf(role.value) })))) return;
  } else Object.assign(role.value, { name: form.name.trim(), desc: form.desc, updatedAt: nowStr, updatedBy: '王敏' });
  formSnap.value = JSON.stringify(form);
  setQuery({ form: undefined });
  message.success('已保存');
}
function copyRole() {
  guard(async () => {
    if (remote.value) {
      const src = role.value;
      const r = await call(() => createRole({ name: `${src.name}（副本）`, desc: src.desc, copyFrom: src.id }));
      if (!r) return;
      setQuery({ role: r.id, form: 'edit', tab: undefined });
      message.success(`已复制为「${r.name}」，没有成员`);
      return;
    }
    const id = `R-${String(roles.value.length + 1).padStart(2, '0')}`;
    const r: Role = { ...JSON.parse(JSON.stringify(role.value)), id, name: `${role.value.name}（副本）`, builtIn: false, updatedAt: nowStr, updatedBy: '王敏' };
    roles.value.push(r);
    members.value[id] = [];
    setQuery({ role: id, form: 'edit', tab: undefined });
    message.success(`已复制为「${r.name}」，没有成员`);
  });
}
/** 删掉这个角色后就没有任何角色的人（成员 + 主角色是它的用户）；后台同一规则，有就 409 ROLE_IN_USE */
const orphansOf = (r: Role): AdminUser[] => {
  const ids = new Set([...members.value[r.id].map((u) => u.id), ...allUsers.value.filter((u) => u.role === r.name).map((u) => u.id)]);
  const inOther = (id: string) => roles.value.some((x) => x.id !== r.id && (members.value[x.id] ?? []).some((m) => m.id === id));
  return allUsers.value.filter((u) => ids.has(u.id) && !inOther(u.id));
};
/** 主角色（用户页显示）是被删角色的用户，改成剩下角色里编号最小的一个（与后台一致） */
const nextPrimary = (u: AdminUser, r: Role) =>
  [...roles.value].sort((a, b) => a.id.localeCompare(b.id)).find((x) => x.id !== r.id && (members.value[x.id] ?? []).some((m) => m.id === u.id))?.name ?? u.role;
async function deleteRole() {
  const orphans = orphansOf(role.value);
  if (orphans.length) {
    message.error(`有 ${orphans.length} 名成员只有这个角色（${orphans.slice(0, 3).map((u) => u.name).join('、')}${orphans.length > 3 ? ' 等' : ''}），请先给他们分配其他角色或移出成员后再删除`);
    return;
  }
  const n = members.value[role.value.id].length;
  const ok = await confirm.ask({
    title: '删除角色', target: `角色「${role.value.name}」`, okText: '删除', danger: true, irreversible: true,
    fields: [{ label: '成员', value: `${n} 人` }, { label: '行级范围', value: `${role.value.scopes.length} 条` }],
    impact: n ? `${n} 名成员会失去这个角色的权限（其他角色不受影响）。删除后不能恢复，可从审计日志查到原配置。` : '该角色没有成员。删除后不能恢复。',
  });
  if (!ok) return;
  const name = role.value.name;
  if (remote.value) {
    const id = role.value.id;
    if ((await call(() => apiDeleteRole(id))) === undefined) return;
  } else {
    const r = role.value;
    allUsers.value = allUsers.value.map((u) => (u.role === r.name ? { ...u, role: nextPrimary(u, r) } : u));
    roles.value = roles.value.filter((x) => x.id !== r.id);
  }
  setQuery({ role: undefined, tab: undefined });
  message.success(`已删除角色：${name}`);
}

// 新建角色
const nrOpen = ref(false);
const nrSaving = ref(false);
const nrBlank = () => ({ name: '', desc: '', perms: [] as string[] });
const nr = reactive(nrBlank());
const nrBase = ref('');
const nrDirty = computed(() => nrOpen.value && JSON.stringify(nr) !== nrBase.value);
useUnsavedGuard(nrDirty);
const NR_PERMS = ['查看对象', '导出数据', '执行动作', '发起变更', '管理用户'];
function openNewRole() { if (nrSaving.value || readonly.value) return; Object.assign(nr, nrBlank()); nrBase.value = JSON.stringify(nr); nrOpen.value = true; }
async function closeNewRole() { if (nrSaving.value || (nrDirty.value && !(await confirmDiscard()))) return; nrOpen.value = false; }
async function saveNewRole() {
  if (!nrOpen.value || nrSaving.value || readonly.value || !nr.name.trim()) return;
  const context = JSON.stringify(currentApiContext());
  nrSaving.value = true;
  try {
    if (remote.value) {
      const r = await call(() => createRole({ name: nr.name.trim(), desc: nr.desc, perms: [...nr.perms] }));
      if (!r || disposed || context !== JSON.stringify(currentApiContext())) return;
      nrBase.value = JSON.stringify(nr); nrOpen.value = false;
      setQuery({ role: r.id, tab: undefined, form: undefined });
      message.success(`已新建角色：${r.name}`);
      return;
    }
    nrBase.value = JSON.stringify(nr); nrOpen.value = false;
    message.success(`已新建角色：${nr.name.trim()}`);
  } finally { nrSaving.value = false; }
}
</script>

<template>
  <a-modal :open="nrOpen" :width="'min(600px, 94vw)'" centered title="新建角色" :closable="!nrSaving" :keyboard="!nrSaving" :mask-closable="false" @cancel="closeNewRole">
    <a-form layout="vertical" :model="nr" class="rl-create-form" :disabled="readonly || nrSaving">
      <a-form-item label="名称" required><a-input v-model:value="nr.name" :maxlength="20" placeholder="输入角色名称" /></a-form-item>
      <a-form-item label="说明"><a-textarea v-model:value="nr.desc" :rows="3" placeholder="填写该角色的职责" /></a-form-item>
      <a-form-item label="权限"><a-checkbox-group v-model:value="nr.perms" :options="NR_PERMS" /></a-form-item>
    </a-form>
    <template #footer>
      <div class="ui-drawer-foot">
        <a-button :disabled="nrSaving" @click="closeNewRole">取消</a-button>
        <a-button type="primary" :loading="nrSaving" :disabled="readonly || !nr.name.trim()" @click="saveNewRole">新建</a-button>
      </div>
    </template>
  </a-modal>
  <div class="rl admin-workspace">
    <div class="rl-list side-list">
      <div class="panel-head rl-list-head">
        <div class="rl-list-title"><span class="t-16 fw-600">角色</span><span class="t-12 c-3">{{ roles.length }} 个</span></div>
        <a-tooltip :title="reason"><a-button type="primary" :disabled="readonly" @click="openNewRole">新建角色</a-button></a-tooltip>
      </div>
      <div class="rl-search"><a-input-search v-model:value="roleKw" placeholder="搜索角色名称 / 编号" allow-clear aria-label="搜索角色" /></div>
      <a-alert v-if="loadError" type="error" show-icon :message="loadError"><template #action><a-button size="small" @click="loadInitial">重试</a-button></template></a-alert>
      <div class="rl-items side-list-items">
        <button v-for="r in visibleRoles" :key="r.id" type="button" class="rl-item side-list-item" :class="{ on: r.id === role.id, active: r.id === role.id }" :aria-pressed="r.id === role.id" @click="select(r.id)">
          <div class="rl-l1" :title="`${r.name}：${r.desc}`">
            <span class="t-14 fw-600 c-1 rl-ellip">{{ r.name }}</span>
            <a-tag v-if="r.builtIn" class="rl-tag">内置</a-tag>
            <span class="t-12 c-2 rl-n num">{{ members[r.id].length }} 人</span>
          </div>
        </button>
        <div v-if="roles.length && !visibleRoles.length" class="rl-search-empty t-14 c-3">没有符合条件的角色</div>
      </div>
    </div>

    <div v-if="role" class="rl-detail">
      <div class="rl-head">
        <div class="rl-title">
          <span class="t-20 fw-600 c-1">{{ role.name }}</span>
          <a-tag v-if="role.builtIn">内置</a-tag>
          <span class="t-12 c-3 num">{{ role.id }}</span>
        </div>
        <a-space>
          <a-tooltip v-if="role.builtIn" :title="reason"><a-button type="primary" :disabled="readonly" @click="copyRole">复制并自定义</a-button></a-tooltip>
          <a-tooltip v-else :title="lockReason"><a-button :disabled="locked" @click="setQuery({ form: 'edit' })">编辑角色</a-button></a-tooltip>
          <a-button v-if="!role.builtIn" :disabled="readonly" @click="copyRole">复制角色</a-button><a-button danger :disabled="locked" @click="deleteRole">删除角色</a-button>
        </a-space>
      </div>
      <div class="rl-sub"><p v-if="role.desc" class="rl-description">{{ role.desc }}</p><span class="t-12 c-3"><span class="num">{{ members[role.id].length }}</span> 名成员 · 更新于 <span class="num">{{ role.updatedAt }}</span> · {{ role.updatedBy }}</span></div>
      <a-tabs v-model:active-key="tab" class="rl-tabs">
        <a-tab-pane key="func" tab="页面访问" />
        <a-tab-pane key="obj" tab="数据与操作" />
        <a-tab-pane key="row" tab="数据范围" />
        <a-tab-pane key="members" tab="角色成员" />
      </a-tabs>

      <div v-if="tab === 'func'" class="rl-body">
        <div class="rl-permission-toolbar"><a-input-search v-model:value="permissionKeyword" placeholder="搜索页面或模块" allow-clear class="rl-permission-search" /><a-select v-model:value="permissionArea" aria-label="筛选功能区域" class="rl-permission-area" :options="['全部', '使用', '构建', '管理'].map(value => ({ value, label: value === '全部' ? '全部区域' : value }))" /><span v-if="lockReason" class="t-12 c-3">{{ lockReason }}</span></div>
        <div ref="permissionViewport" class="rl-table-viewport"><a-table size="small" row-key="key" table-layout="fixed" :pagination="false" :columns="permissionColumns" :data-source="permissionPages.slice((permissionPage - 1) * permissionSize, permissionPage * permissionSize)">
          <template #bodyCell="{ column, record }"><div v-if="column.key === 'page'" class="rl-page-name" :title="record.title"><span>{{ record.title }}</span></div><a-radio-group v-else-if="column.key === 'permission'" v-model:value="draft.func[record.key]" size="small" :disabled="locked" class="rl-lv" :options="LEVELS" option-type="button" /></template>
        </a-table></div><AppPagination v-model:page="permissionPage" :size="permissionSize" :total="permissionPages.length" variant="simple" unit="个页面" :empty="false" />
      </div>

      <div v-else-if="tab === 'obj'" class="rl-body">
        <div class="rl-section-note"><span>为角色授予对象查看、导出及动作权限。</span><a-tooltip title="执行动作需具备对象查看权限，并满足动作自身的提交条件。数据范围在对应页签维护。"><button type="button" class="ui-text-btn">授权说明</button></a-tooltip><span v-if="lockReason" class="c-3">{{ lockReason }}</span></div>
        <div ref="objectViewport" class="rl-table-viewport"><a-table class="rl-object-table" size="small" row-key="objType" table-layout="fixed" :columns="ocols" :data-source="draft.objs.slice((objectPage - 1) * objectSize, objectPage * objectSize)" :pagination="false">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'obj'" :title="`${record.objType} · ${record.api}`"><span class="c-1">{{ record.objType }}</span></span>
            <a-checkbox v-else-if="column.key === 'view'" v-model:checked="record.view" :disabled="locked" @change="!record.view && ((record.actions = []), (record.export = false))" />
            <a-checkbox v-else-if="column.key === 'export'" v-model:checked="record.export" :disabled="locked || !record.view" />
            <template v-else-if="column.key === 'actions'">
              <span v-if="!actionOptions(record).length" class="c-3">没有动作</span>
              <a-select v-else mode="multiple" max-tag-count="responsive" class="rl-action-select" :value="selectedActions(record)" :disabled="locked || !record.view" :options="actionOptions(record)" option-filter-prop="label" aria-label="可执行动作" @update:value="updateActions(record, $event)" />
            </template>
            <span v-else-if="column.key === 'scope'" class="t-12 rl-ellip" :title="scopesOf(record.objType).map(scopeText).join('；') || (record.view ? noScopeText : EMPTY)" :class="scopesOf(record.objType).length ? 'c-1' : 'c-3'">{{ scopesOf(record.objType).map(scopeText).join('；') || (record.view ? noScopeText : EMPTY) }}</span>
          </template>
        </a-table></div><AppPagination v-model:page="objectPage" :size="objectSize" :total="draft.objs.length" variant="simple" unit="个对象类型" :empty="false" />
      </div>

      <div v-else-if="tab === 'row'" class="rl-body">
        <div class="rl-rowhead">
          <span class="t-12 c-2">只能使用已登记为行级依据的可筛选文本或枚举属性。同一对象类型的多条范围取并集；没有范围的对象类型{{ role.defaultDeny ? '默认不可见' : '可见全部行' }}。</span>
          <a-tooltip :title="lockReason"><a-button :disabled="locked || !scopeMetaReady" @click="openScope">添加范围</a-button></a-tooltip>
        </div>
        <a-tooltip :trigger="['hover', 'focus']" :title="`同一对象类型的多条范围取并集。未配置范围时${role.defaultDeny ? '默认不可见' : '可见全部行'}；指标同时应用基础对象与所用维度对象的范围。`"><button type="button" class="ui-text-btn rl-scope-help">范围说明</button></a-tooltip>
        <div ref="scopeViewport" class="rl-table-viewport"><a-table class="rl-scope-table" size="small" row-key="id" table-layout="fixed" :columns="scols" :data-source="role.scopes.slice((scopePage - 1) * scopeSize, scopePage * scopeSize)" :pagination="false" :locale="{ emptyText: role.defaultDeny ? '没有行级范围：所有对象默认不可见' : '没有行级范围：可见对象的全部行' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'cond'" class="c-1">{{ record.prop }} <span class="num">{{ record.op }}</span> {{ record.values.join('、') }}</span>
            <a-tooltip v-else-if="column.key === 'op'" :title="lockReason"><span class="rl-tip-wrap"><button type="button" class="ui-text-btn" :disabled="locked || !scopeMetaReady" @click="!locked && scopeMetaReady && removeScope(record)">删除范围</button></span></a-tooltip>
          </template>
        </a-table></div><AppPagination v-model:page="scopePage" :size="scopeSize" :total="role.scopes.length" variant="simple" unit="项范围" :empty="false" />
        <a-alert v-if="scopeMetaError" type="error" show-icon :message="scopeMetaError"><template #action><a-button size="small" @click="loadScopeMeta">重试</a-button></template></a-alert>
        <a-spin v-else-if="!scopeMetaReady" tip="正在加载权限依据属性与取值" />
      </div>

      <div v-else class="rl-body rl-mem">
        <div class="rl-rowhead">
          <a-input-search v-model:value="mkw" placeholder="姓名 / 账号 / ID" class="rl-w220" allow-clear />
          <a-tooltip :title="reason"><a-button :disabled="readonly" @click="openAdd">添加成员</a-button></a-tooltip>
        </div>
        <a-alert v-if="memberError" type="error" :message="memberError" /><div ref="memberTableEl" class="rl-mtable paged-scroll">
          <a-table size="small" row-key="id" table-layout="fixed" :columns="mcols" :loading="memberLoading" :data-source="mpaged.items" :pagination="false">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'id'" class="num">{{ record.id }}</span>
              <a-badge v-else-if="column.key === 'status'" :status="badge(record.status)" :text="record.status" />
              <span v-else-if="column.key === 'lastLogin'" class="num">{{ record.lastLogin ?? EMPTY }}</span>
              <a-space v-else-if="column.key === 'op'" :size="12">
                <a-tooltip :title="reason"><span class="rl-tip-wrap"><button type="button" class="ui-text-btn" :disabled="readonly" @click="!readonly && removeMember(record)">移出</button></span></a-tooltip>
              </a-space>
            </template>
          </a-table>
        </div>
        <AppPagination
          v-model:page="mpq.page.value" v-model:size="mpq.size.value" v-model:mode="mpq.mode.value" class="rl-pager"
          variant="full" :total="mpaged.total" :default-size="mpq.defaultSize" unit="人" :empty="false"
        />
      </div>

      <div v-if="dirty && (tab === 'func' || tab === 'obj')" class="rl-savebar">
        <span class="t-14 c-1">有未保存的修改：功能权限 <span class="num">{{ changedCount.f }}</span> 处，对象与动作 <span class="num">{{ changedCount.o }}</span> 处</span>
        <a-space>
          <a-button @click="resetDraft">放弃修改</a-button>
          <a-button type="primary" :disabled="locked" @click="saveDraft">保存</a-button>
        </a-space>
      </div>
    </div>
    <div v-else class="rl-detail rl-empty"><a-empty :description="loading ? '正在加载角色…' : loadError ? '角色加载失败，请重试' : '暂无角色，可新建角色'" /></div>
  </div>

  <a-drawer v-if="role" :open="formOpen" :width="'min(520px, 100vw)'" :title="`编辑角色 · ${role.name}`" @close="closeForm">
    <a-form layout="vertical" :model="form">
      <a-form-item label="角色名" required><a-input v-model:value="form.name" :maxlength="20" show-count /></a-form-item>
      <a-form-item label="说明"><a-textarea v-model:value="form.desc" :rows="3" :maxlength="80" show-count /></a-form-item>
    </a-form>
    <div class="t-12 c-3">权限在详情页签里修改；角色名变化会同步到动作类型提交条件里的“执行人角色”。</div>
    <template #footer>
      <div class="rl-foot"><a-button @click="closeForm">取消</a-button><a-button type="primary" :disabled="locked || !formDirty" @click="saveForm">保存</a-button></div>
    </template>
  </a-drawer>

  <a-drawer v-if="role" :open="q('form') === 'scope'" :width="'min(520px, 100vw)'" :title="`添加行级范围 · ${role.name}`" @close="closeScope">
    <a-alert v-if="scopeMetaError" type="error" show-icon :message="scopeMetaError"><template #action><a-button size="small" @click="loadScopeMeta">重试</a-button></template></a-alert>
    <a-spin v-else-if="!scopeMetaReady" tip="正在加载权限依据属性与取值" />
    <a-form v-if="scopeMetaReady" layout="vertical">
      <a-form-item label="权限依据属性" required><a-select v-model:value="scopeForm.key" :options="scopeOpts" placeholder="对象类型 · 属性" /></a-form-item>
      <a-form-item label="取值" required>
        <a-select v-model:value="scopeForm.values" mode="multiple" show-search :disabled="!scopeProp || scopeValuesLoading" :loading="scopeValuesLoading" :filter-option="scopeProp?.path ? false : undefined" :options="(scopeProp?.path ? [...new Set([...scopeValues, ...scopeForm.values])] : scopeProp?.values ?? []).map((v) => ({ value: v, label: v }))" placeholder="可多选" @search="(kw: string) => { if (scopeProp?.path) void loadScopeValues(kw); }" />
        <div v-if="scopeValuesError" class="c-danger">{{ scopeValuesError }}</div><div v-else-if="scopeValuesMore" class="t-12 c-3">仅显示前200个值，请输入关键词缩小范围</div>
      </a-form-item>
    </a-form>
    <div v-if="scopeProp && scopeForm.values.length" class="rl-preview t-14 c-1">{{ scopeProp.objType }}：{{ scopeProp.prop }} {{ scopeForm.values.length > 1 ? '∈' : '=' }} {{ scopeForm.values.join('、') }}</div>
    <div class="t-12 c-3">只列出已发布对象中可执行行级过滤的可筛选文本、枚举属性；空取值属性暂不可选。</div>
    <template #footer>
      <div class="rl-foot"><a-button @click="closeScope">取消</a-button><a-button type="primary" :disabled="locked || !scopeMetaReady || !scopeProp || !scopeForm.values.length || scopeValuesLoading || !!scopeValuesError" @click="addScope">添加</a-button></div>
    </template>
  </a-drawer>

  <a-drawer v-if="role" :open="q('form') === 'members'" :width="'min(520px, 100vw)'" :title="`添加成员 · ${role.name}`" @close="closeAdd">
    <a-form layout="vertical">
      <a-form-item label="用户"><a-select v-model:value="addIds" mode="multiple" show-search option-filter-prop="label" :options="addOpts" placeholder="搜索姓名 / 部门 / ID" /></a-form-item>
    </a-form>
    <div class="t-12 c-3">只能添加“启用”状态的用户。一个用户可以有多个角色，权限取并集。</div>
    <template #footer>
      <div class="rl-foot"><a-button @click="closeAdd">取消</a-button><a-button type="primary" :disabled="readonly || !addIds.length" @click="addMembers">添加 {{ addIds.length || '' }}</a-button></div>
    </template>
  </a-drawer>

</template>

<style scoped>
.rl { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: row; }
.rl-list { width: var(--list-width); display: flex; flex-direction: column; flex: none; border-right: var(--border); border-radius: 0; }
.rl-list-head { height: auto; min-height: 44px; padding: var(--space-2) var(--space-3); gap: var(--space-2); }
.rl-list-title { display: flex; align-items: baseline; gap: 8px; }
.rl-search { padding: 0 12px 12px; border-bottom: var(--border); }
.rl-search-empty { padding: 24px 16px; }
.rl-items { flex: 1; min-height: 0; overflow: auto; }
.rl-l1 { display: flex; align-items: center; gap: 6px; width: 100%; min-width: 0; }
.rl-tag { margin: 0; }
.rl-n { margin-left: auto; flex: none; }
.rl-ellip { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; display: block; }
.rl-detail { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; position: relative; }
.rl-empty { justify-content: center; }
.rl-head { display: flex; flex-wrap: wrap; gap: var(--space-4); justify-content: space-between; align-items: center; padding: var(--detail-header-padding); }
.rl-title { display: flex; align-items: center; flex-wrap: wrap; min-width: 0; gap: 10px; }
.rl-sub { padding: 0 var(--detail-inline-padding) var(--space-4); }
.rl-description { margin: 0 0 8px; color: var(--text-2); font-size: var(--font-body); overflow-wrap: anywhere; }
.rl-tabs { padding: 0 var(--detail-inline-padding); flex: none; }
.rl-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.rl-body { flex: 1; min-width: 0; min-height: 0; overflow: auto; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-4); }
.rl-table-viewport { flex: 1; min-width: 0; min-height: 0; }
.rl-action-select { width:100%; }
.rl-page-name span { min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.rl-section-note { display: flex; flex-wrap: wrap; gap: 8px 16px; color: var(--text-3); font-size: var(--font-caption); }
.rl-rule { padding: 8px 12px; background: var(--g2); border-radius: var(--radius); }
.rl-rule summary { cursor: pointer; }
.rl-rule > div { margin-top: 8px; }
.rl-permission-toolbar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.rl-permission-search { width: 280px; max-width: 100%; }
.rl-permission-area { width: 128px; }
.rl-page-name { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.rl-create-form :deep(.ant-checkbox-group) { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; }
.rl-create-form :deep(.ant-checkbox-wrapper) { margin:0; }
.rl-lv { flex: none; white-space: nowrap; }
.rl-lv :deep(.ant-radio-button-wrapper-disabled) { color: var(--g8); background: var(--g2); }
.rl-lv :deep(.ant-radio-button-wrapper-disabled.ant-radio-button-wrapper-checked) { color: var(--g10); background: var(--brand-bg); border-color: var(--g7); font-weight: var(--fw-strong); }
.rl-rowhead { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex: none; }
.rl-h { margin-top: 8px; }
.rl-mem { padding-bottom: 0; overflow: hidden; }
.rl-mtable { flex: 1; min-height: 0; }
.rl-pager { padding: 4px 0 8px; }
.rl-w220 { width: 220px; }
.rl-tip-wrap { display: inline-flex; }
.rl-savebar { flex: none; display: flex; flex-wrap: wrap; gap: var(--space-3); justify-content: space-between; align-items: center; padding: var(--space-3) var(--space-5); border-top: var(--border); background: var(--g1); }
.rl-foot { display: flex; justify-content: flex-end; align-items: center; gap: 8px; }
.rl-fnote { margin-right: auto; }
.rl-preview { background: var(--g2); border: var(--border); border-radius: var(--radius); padding: 8px 12px; margin-bottom: 8px; }
.rl-desc :deep(.ant-descriptions-item-label) { width: 80px; }
@media (max-width: 1000px) { .rl-list { width: 220px; } }
@media (max-width: 760px) { .rl { flex-direction: column; overflow: auto; } .rl-list { width: 100%; max-height: 220px; border-right: 0; border-bottom: var(--border); } .rl-detail { min-height: 460px; flex: none; } .rl-rowhead { flex-wrap: wrap; } }
</style>
