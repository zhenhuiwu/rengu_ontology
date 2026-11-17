<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

/**
 * 对象类型：左侧对象类型列表（简洁分页），右侧详情按 v5 分三组页签（定义 / 行为 / 使用与治理）。
 * 选中类型写进 ?type=，页签写进 ?tab=。属性、概览、映射都按对象类型各自取数（src/mock/objectProps.ts 的 OBJECT_PROPS / objectMeta，
 * 负责人、数据源、数据质量取 src/mock/quality.ts）。状态从变更单推：审核中 → 橙色；只有草稿 → 灰色“草稿中”；其余灰色。
 */
import InfoTip from '@/components/InfoTip.vue';
import { useAppStore } from '@/stores/app';
import { currentApiContext } from '@/api/http';
import { computed, reactive, ref, shallowRef, watch, onBeforeUnmount, type Component } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import GroupedTabs from '@/components/GroupedTabs.vue';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import DefinitionEditor from './parts/DefinitionEditor.vue';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import ObjectImportDrawer from './parts/ObjectImportDrawer.vue';
import { provisionManagedStorage, recollectObjectMetadata, type MetadataDiff } from '@/api/objectImport';
import { loadDraftState } from './parts/useDraftView';
import { useDraftView, draftOf } from './parts/useDraftView';
import { useStaticCr, useRealCrRecords, draftRows, draftFields } from './parts/useStaticCr';
import { message } from 'ant-design-vue';
import { useConfirmStore } from '@/stores/confirm';
import { LINKS as ALL_LINKS, LINK_OBJECTS, defaultLabel, objName } from '@/mock/links';
import { OBJECT_PROPS, objectMeta, dbOf, ORDER_MAP_ROWS as MAP_ROWS, type ObjProp } from '@/mock/objectProps';
import { qObjType, QUALITY_CHECKS } from '@/mock/quality';
import { legacyRevs } from '@/mock/objectHistory';
import { definitionDetail, type DefinitionValues } from '@/api/definitionForms';
import { applyModelChange, fetchCurrentAfterWrite, staticContextKey, isStaticReal, fetchStaticDetail, deleteObjectType, objectDeleteVersions } from '@/api/static';
import { useStaticPage } from './parts/useStaticPage';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import MetricsTab from './parts/object/MetricsTab.vue';
import ViewsTab from './parts/object/ViewsTab.vue';
import PermissionsTab from './parts/object/PermissionsTab.vue';
import AppPagination from '@/components/AppPagination.vue';
import { crsOf } from './parts/object/objectGov';
import ObjBehaviorLifecycle from './parts/object/ObjBehaviorLifecycle.vue';
import ObjBehaviorActions from './parts/object/ObjBehaviorActions.vue';
import ObjBehaviorAutomation from './parts/object/ObjBehaviorAutomation.vue';

/**
 * 页签配置。新增页签只需在这里加一项，页面其他地方不用动。
 *   { key, label, phase, component? }
 *   - key：写进 ?tab= 的值，全页唯一
 *   - label：页签上显示的文字
 *   - phase：所在分组，'def' 定义 / 'behavior' 行为 / 'governance' 使用与治理（分组顺序固定，组内按数组顺序）
 *   - component：可选。有 component 的页签由组件自己渲染，统一接收两个 props：
 *       objectId: string   当前对象类型 id（如 'order'、'store'，与 src/mock/links.ts 的 LINK_OBJECTS.id 一致）
 *       readonly: boolean  true = 不可编辑（看已发布版、历史版本或以此用户预览时）；只有在草稿视图里才是 false
 *     组件放在 src/pages/ontology/parts/object/ 下；草稿单本身用 useDraftView('object', () => props.objectId) 取。
 *     组件根节点请用 class="ot-body"（或自带 flex: 1; min-height: 0），保证一屏不出滚动条。
 *   - 没有 component 的页签：概览 / 属性 / 关系 / 数据源与映射 在本页模板里内置渲染，其余显示“待设计”。
 */
interface ObjTab { key: string; label: string; phase: 'def' | 'behavior' | 'governance'; component?: Component }
const TABS: ObjTab[] = [
  { key: 'overview', label: '概览', phase: 'def' },
  { key: 'properties', label: '属性', phase: 'def' },
  { key: 'links', label: '关系', phase: 'def' },
  { key: 'mapping', label: '数据源与映射', phase: 'def' },
  { key: 'lifecycle', label: '生命周期', phase: 'behavior', component: ObjBehaviorLifecycle },
  { key: 'actions', label: '动作', phase: 'behavior', component: ObjBehaviorActions },
  { key: 'automation', label: '自动化', phase: 'behavior', component: ObjBehaviorAutomation },
  { key: 'metrics', label: '指标', phase: 'governance', component: MetricsTab },
  { key: 'views', label: '视图', phase: 'governance', component: ViewsTab },
  { key: 'permissions', label: '权限', phase: 'governance', component: PermissionsTab },
];
const PHASES = [{ key: 'def', title: '定义' }, { key: 'behavior', title: '行为' }, { key: 'governance', title: '使用与治理' }] as const;
const TAB_GROUPS = PHASES.map((g) => ({ key: g.key, title: g.title, tabs: TABS.filter((t) => t.phase === g.key).map((t) => ({ key: t.key, title: t.label })) }))
  .filter((g) => g.tabs.length);

const MOCK_TYPES = [
  { id: 'order', name: '订单', api: 'SalesOrder', group: '交易', props: 32, count: '1,286,402', status: '已发布' },
  { id: 'order_line', name: '订单行', api: 'SalesOrderLine', group: '交易', props: 14, count: '4,917,355', status: '已发布' },
  { id: 'refund', name: '退款单', api: 'Refund', group: '交易', props: 16, count: '38,914', status: '已发布' },
  { id: 'refund_line', name: '退款行', api: 'RefundLine', group: '交易', props: 11, count: '52,307', status: '已发布' },
  { id: 'member', name: '会员', api: 'Member', group: '客户', props: 22, count: '863,027', status: '已发布' },
  { id: 'member_level', name: '会员等级', api: 'MemberLevel', group: '客户', props: 6, count: '5', status: '已发布' },
  { id: 'store', name: '门店', api: 'Store', group: '组织', props: 18, count: '486', status: '已发布' },
  { id: 'region', name: '大区', api: 'Region', group: '组织', props: 9, count: '6', status: '已发布' },
  { id: 'province', name: '省份', api: 'Province', group: '组织', props: 5, count: '31', status: '已发布' },
  { id: 'product', name: '商品', api: 'Product', group: '商品', props: 26, count: '48,213', status: '已发布' },
  { id: 'category', name: '品类', api: 'Category', group: '商品', props: 7, count: '1,204', status: '已发布' },
  { id: 'promotion', name: '促销活动', api: 'Promotion', group: '商品', props: 19, count: '2,671', status: '已发布' },
  { id: 'warehouse', name: '仓库', api: 'Warehouse', group: '供应链', props: 12, count: '4', status: '已发布' },
  { id: 'inventory', name: '库存快照', api: 'InventorySnapshot', group: '供应链', props: 10, count: '9,412,880', status: '已发布' },
  { id: 'supplier', name: '供应商', api: 'Supplier', group: '供应链', props: 17, count: '1,148', status: '已发布' },
  { id: 'purchase', name: '采购单', api: 'PurchaseOrder', group: '供应链', props: 21, count: '76,530', status: '草稿' },
  { id: 'shipment', name: '出库单', api: 'Shipment', group: '供应链', props: 15, count: '1,197,226', status: '已发布' },
  { id: 'employee', name: '员工', api: 'Employee', group: '组织', props: 13, count: '7,382', status: '已发布' },
];
/** 真接口：GET /object-types 的已访问页及所选详情缓存（不是完整目录）；mock：页内常量 */
const TYPES: typeof MOCK_TYPES = isStaticReal() ? reactive([]) : MOCK_TYPES;
const firstId = ref('');
const realProps = ref<Record<string, ObjProp[]>>({});

const app = useAppStore();
const route = useRoute();
const router = useRouter();
const selected = computed(() => (route.query.type as string) || (isStaticReal() ? firstId.value : 'order'));
const tab = computed({
  get: () => TABS.some(item => item.key === route.query.tab) ? route.query.tab as string : 'overview',
  set: (v) => router.replace({ query: { ...route.query, tab: v, p: undefined } }),
});
const curTab = computed(() => TABS.find((t) => t.key === tab.value));
const tabTitle = computed(() => curTab.value?.label);
const publishedCurrent = computed(() => TYPES.find((t) => t.id === selected.value) ?? (isStaticReal() ? undefined : TYPES[0]) ?? { id: selected.value, name: '', api: '', group: '', props: 0, count: '—', status: '草稿' });
const definitionOpen = ref(false), newDefinition = ref(false), importOpen = ref(false);
const metadataDiff = ref<MetadataDiff>(), metadataOpen = ref(false), metadataLoading = ref(false), provisioningManaged = ref(false);
const canProvisionManaged = computed(() => {
  if (!isStaticReal() || readonly.value || isDraft.value) return false;
  const tbl = srcTable.value.trim();
  return !tbl || tbl === '--' || tbl === '—' || tbl.startsWith('ont_m_') || tbl.startsWith('public.ont_m_');
});
const isManagedTable = computed(() => {
  const tbl = srcTable.value.trim();
  return tbl.startsWith('ont_m_') || tbl.startsWith('public.ont_m_');
});
async function initManagedStorage() {
  if (!canProvisionManaged.value || provisioningManaged.value || !selected.value) return;
  const id = selected.value, key = staticContextKey();
  provisioningManaged.value = true;
  try {
    const res = await provisionManagedStorage(id);
    if (id !== selected.value || key !== staticContextKey()) return;
    const detail = await definitionDetail('object', id);
    if (id !== selected.value || key !== staticContextKey()) return;
    realDetail.value = detail.fields;
    realProps.value = { ...realProps.value, [id]: detail.properties };
    OBJECT_PROPS[id] = detail.properties;
    await Promise.all([propPage.reload(), mappingPage.reload()]);
    message.success(`已就绪平台托管表 ${res.table} 并开通受控读写绑定`);
  } catch (e) {
    if (id === selected.value && key === staticContextKey()) message.error(e instanceof Error ? e.message : String(e));
  } finally {
    provisioningManaged.value = false;
  }
}
async function recollectMetadata() {
  if (readonly.value || metadataLoading.value) return;
  const id = selected.value, key = staticContextKey();
  metadataLoading.value = true;
  try {
    const result = await recollectObjectMetadata(id);
    if (id !== selected.value || key !== staticContextKey()) return;
    metadataDiff.value = result; metadataOpen.value = true;
  } catch (e) { if (id === selected.value && key === staticContextKey()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { metadataLoading.value = false; }
}
watch(() => `${selected.value}:${staticContextKey()}`, () => { metadataOpen.value = false; metadataDiff.value = undefined; });
function openDefinition(isNew = false) { if (readonly.value || !isStaticReal()) return; newDefinition.value = isNew; definitionOpen.value = true; }
const assistantDraft = ref<Record<string, unknown>>();
watch(definitionOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['object'], () => readonly.value || definitionOpen.value, (draft, target) => { assistantDraft.value = { ...draft, ...(target === 'dictionary' ? { kind: '码表' } : {}) }; openDefinition(true); });
async function definitionSaved(result: { id: string; crId: string; published?: boolean }) { if (result.published) { await router.replace({ query: { ...route.query, type: result.id, view: undefined } }); await Promise.all([objectPage.reload(), propPage.reload(), mappingPage.reload()]); return; } const key = staticContextKey(); await loadDraftState(true); if (key !== staticContextKey()) return; await router.replace({ query: { ...route.query, type: result.id, view: 'draft' } }); if (key === staticContextKey()) { await cr.reload(); if (key === staticContextKey()) await workflow.reload(); } }
/** 显示状态：未发布的新对象类型按自身状态；有审核中的变更单 → 审核中（橙）；只有草稿 → 草稿中（灰）；其余已发布（灰） */
const workflow = useRealCrRecords();
const shownStatus = (t: (typeof TYPES)[number]) => {
  if (t.status !== '已发布') return t.status;
  if (isStaticReal()) {
    if (currentApiContext().ver) return t.status;
    const record = crsOf(t.id, workflow.rows.value).find((u) => ['草稿','审核中','已通过','已驳回'].includes(u.cr.status))?.cr;
    return record ? record.status === '草稿' ? '草稿中' : record.status === '已通过' ? '已通过待发布' : record.status : draftOf('object', t.id) ? '草稿中' : t.status;
  }
  if (crsOf(t.id).some((u) => u.cr.status === '审核中')) return '审核中';
  return draftOf('object', t.id) ? '草稿中' : '已发布';
};
const pick = (id: string) => router.replace({ query: { ...route.query, type: id, view: undefined, p: undefined, lcpage: undefined, acpage: undefined, aupage: undefined } });
const dv = useDraftView('object', () => isStaticReal() ? selected.value : publishedCurrent.value.id);
const { draft, isDraft: draftIsDraft, editTip, readonly, reason, setView } = dv;
// real 模式先写库（发起 / 加入、新增属性、提交、放弃），见 parts/useStaticCr.ts
const cr = useStaticCr('object', () => ({ id: isStaticReal() ? selected.value : publishedCurrent.value.id, name: publishedCurrent.value.name }), dv, workflow.reload);
const newTarget = computed(() => !!cr.head.value?.targets.find((t) => t.kind === 'object' && t.id === selected.value)?.isNew);
const isDraft = computed(() => draftIsDraft.value || (isStaticReal() && !readonly.value && !!draft.value && newTarget.value));
const current = computed(() => isStaticReal() && isDraft.value ? { ...publishedCurrent.value, id: selected.value, ...draftFields(cr.items.value, 'def') } as (typeof TYPES)[number] : publishedCurrent.value);
const canEdit = computed(() => isDraft.value && (!isStaticReal() || cr.head.value?.status === '草稿' && !cr.loading.value && !cr.error.value));
const start = (opts: { join?: string; title?: string }) => cr.start(opts);
const changeOpen = ref(false);
const changeTarget = ref('');
const openChange = (name: string) => { changeTarget.value = name; changeOpen.value = true; };

// 左侧列表：搜索 + 简洁分页
const kw = ref('');
const LPAGE = 22;
const listEl = shallowRef<HTMLElement | null>(null);
const listSize = shallowRef(LPAGE);
const fitListSize = () => {
  const h = listEl.value?.clientHeight ?? 0;
  if (h > 0) {
    const next = Math.max(1, Math.min(28, Math.floor((h - 16) / 36)));
    if (next !== listSize.value) listSize.value = next;
  }
};
watch(listEl, (el, _prev, onCleanup) => {
  if (!el) return;
  fitListSize();
  if (typeof ResizeObserver === 'undefined') return;
  const ro = new ResizeObserver(fitListSize);
  ro.observe(el);
  onCleanup(() => ro.disconnect());
}, { flush: 'post', immediate: true });
const lpage = ref(1);
watch(kw, () => { lpage.value = 1; });
const visibleTypes = computed(() => {
  const added = isStaticReal() ? cr.head.value?.targets.filter((t) => t.kind === 'object' && t.isNew && !TYPES.some((o) => o.id === t.id)) ?? [] : [];
  return [...TYPES, ...added.map((t) => ({ id: t.id, name: t.id === selected.value ? current.value.name || t.name || '' : t.name || t.id, api: t.id === selected.value ? current.value.api || t.id : t.id, group: t.id === selected.value ? current.value.group : '', props: t.id === selected.value ? PROPS.value.length : 0, count: '—', status: '草稿' }))];
});
const filtered = computed(() => visibleTypes.value.filter((t) => !kw.value || t.name.includes(kw.value) || t.api.toLowerCase().includes(kw.value.toLowerCase())));
const objectPage = useStaticPage<(typeof MOCK_TYPES)[number]>(() => '/object-types', () => ({ kw: kw.value }), lpage, listSize);
watch(objectPage.items, (rows) => {
  if (!isStaticReal()) return;
  for (const row of rows) { const i = TYPES.findIndex((t) => t.id === row.id); if (i >= 0) TYPES[i] = row; else TYPES.push(row); }
  if (!firstId.value && rows.length) firstId.value = rows[0].id;
});
const list = computed(() => isStaticReal() ? objectPage.items.value : filtered.value.slice((lpage.value - 1) * listSize.value, lpage.value * listSize.value));
const listTotal = computed(() => isStaticReal() ? objectPage.total.value : filtered.value.length);

// —— 属性（每个对象类型各一份，src/mock/objectProps.ts）——
type P = ObjProp;
/** 草稿里新增的属性（只在本页内存里，提交审核时随草稿走），不改 mock */
const ADDED = reactive<Record<string, P[]>>({});
const confirm = useConfirmStore();
const deletingObject = ref(false);
async function deleteCurrentObject() {
  if (readonly.value || deletingObject.value || !current.value.id) return;
  const id = current.value.id, key = staticContextKey();
  deletingObject.value = true;
  try {
    const versions = await objectDeleteVersions(id);
    if (key !== staticContextKey() || id !== current.value.id) return;
    const ok = await confirm.ask({ title: '删除对象类型', target: `${current.value.name}（${current.value.api}）`, okText: '删除', danger: true,
      impact: '删除立即生效，历史修改记录保留；源数据库中的表和数据不会删除。存在引用时无法删除。' });
    if (!ok || key !== staticContextKey() || id !== current.value.id) return;
    await deleteObjectType(id, versions);
    const i = TYPES.findIndex(t => t.id === id); if (i >= 0) TYPES.splice(i, 1);
    firstId.value = '';
    await router.replace({ query: { ...route.query, type: undefined, view: undefined } });
    await objectPage.reload();
    message.success('对象类型已删除');
  } catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
  finally { deletingObject.value = false; }
}
async function discardDraft() {
  const d = draft.value;
  if (!d) return;
  const id = current.value.id;
  const ok = await confirm.ask({ title: '放弃草稿', target: `${d.id} · ${current.value.name}`, okText: '放弃', danger: true,
    impact: '丢弃本对象在草稿里的全部改动（含已保存的），当前已生效内容保留。' });
  if (ok && current.value.id === id && await cr.discard()) delete ADDED[id];
}
const PROPS = computed<P[]>(() => {
  const base = (isStaticReal() ? realProps.value[current.value.id] : OBJECT_PROPS[current.value.id]) ?? [];
  if (isStaticReal()) return isDraft.value ? draftRows(base, cr.items.value, 'properties', (p) => p.api, (r, p) => ({ ...p, ...(r.after as P) })) : base;
  return [...(isDraft.value ? ADDED[current.value.id] ?? [] : []), ...base];
});
const addOpen = ref(false);
const addLock = ref<number>(), addSaving = ref(false);
const addContext = ref('');
const directPropertyEdit = computed(() => isStaticReal() && !readonly.value && !isDraft.value);
const addForm = reactive({ name: '', api: '', type: 'string', required: false });
const addCodeErr = computed(() => !addForm.api.trim() ? '请填写系统编码' : !/^[a-z][a-z0-9_]*$/.test(addForm.api.trim()) ? '系统编码只能用小写字母、数字和下划线，字母开头' : PROPS.value.some(p => p.api === addForm.api.trim()) ? '系统编码已存在' : '');
const addErr = computed(() => !addForm.name.trim() ? '请填写名称' : addCodeErr.value);
async function openAdd() {
  if (directPropertyEdit.value) {
    const key = staticContextKey(), id = current.value.id;
    try { const version = await fetchCurrentAfterWrite(); if (key !== staticContextKey() || id !== current.value.id) return; addLock.value = version.lockVersion; }
    catch (e) { message.error(e instanceof Error ? e.message : String(e)); return; }
  }
  Object.assign(addForm, { name: '', api: createDefinitionCode('field'), type: 'string', required: false }); addContext.value = JSON.stringify([staticContextKey(), current.value.id]); addOpen.value = true;
}
async function saveAdd() {
  if (addErr.value || addSaving.value) return;
  if (addContext.value !== JSON.stringify([staticContextKey(), current.value.id]) || (isStaticReal() && !directPropertyEdit.value)) { message.error('对象或身份已切换，请重新打开编辑'); return; }
  const p: P = { api: addForm.api.trim(), name: addForm.name.trim(), type: addForm.type, group: '其他', source: '--', desc: addForm.required ? '必填' : '选填' };
  // real：properties 段整段替换，本次新增的属性一行（op=add，key=API 名）
  const rows = [{ key: p.api, op: 'add' as const, after: { ...p, required: addForm.required }, type: '属性', field: `${p.name} ${p.api}`, afterText: `${p.name}（${p.type}）` }];
  let ok = false;
  if (directPropertyEdit.value) {
    if (addLock.value === undefined) { message.error('编辑基线尚未加载，请重新打开编辑'); return; }
    const key = staticContextKey(), id = current.value.id; addSaving.value = true;
    try { await applyModelChange({ kind: 'object', id, isNew: false }, [{ section: 'properties', rows }], addLock.value); if (key === staticContextKey() && id === current.value.id) { await propPage.reload(); ok = true; } }
    catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
    finally { addSaving.value = false; }
  } else ok = await cr.save('properties', rows);
  if (!ok) return;
  if (!isStaticReal()) (ADDED[current.value.id] ??= []).unshift(p);
  addOpen.value = false; ppage.value = 1;
  message.success(directPropertyEdit.value ? `已新增属性“${addForm.name.trim()}”` : `已新增属性“${addForm.name.trim()}”，保存到草稿 ${draft.value?.id ?? ''}`);
}
/** 草稿视图里的差异：按草稿单号从 changes.ts 的 diffs 取（门店 CR-0009、会员 CR-0012） */
const pkw = ref('');
const ppage = ref(1);
const propertyViewport = ref<HTMLElement | null>(null);
const { size: PPAGE } = useAdaptivePageSize({ container: propertyViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { ppage.value = 1; } });
watch(pkw, () => { ppage.value = 1; });
watch(() => [current.value.id, isDraft.value], () => { ppage.value = 1; mpage.value = 1; });
// 草稿视图里有改动的属性排在最前，第一页就能看到
const srcProps = computed(() => PROPS.value);
const pfiltered = computed(() => srcProps.value.filter((p) => !pkw.value || p.name.includes(pkw.value) || p.api.includes(pkw.value)));
const propPage = useStaticPage<P>(() => selected.value ? `/object-types/${encodeURIComponent(selected.value)}/properties` : '', () => ({ kw: pkw.value, ...(isDraft.value && draft.value ? { crId: draft.value.id } : {}) }), ppage, PPAGE, () => tab.value === 'properties');
const prows = computed(() => isStaticReal() ? propPage.items.value : pfiltered.value.slice((ppage.value - 1) * PPAGE.value, ppage.value * PPAGE.value));
// 批量编辑（仅 real 草稿可编辑时）：勾选当前页属性，统一改展示层级 / 浏览标记，整批写入 properties 段（op 由 crSave 推断）
const bulkOn = computed(() => isStaticReal() && canEdit.value);
const bulkKeys = ref<string[]>([]);
const bulkOpen = ref(false), bulkSaving = ref(false);
type Tri = '' | 'yes' | 'no';
const BULK_FLAGS = [['searchable', '可搜索'], ['filterable', '可筛选'], ['sortable', '可排序'], ['listed', '列表显示'], ['sensitive', '敏感']] as const;
const bulkForm = reactive<{ visibility: string } & Record<(typeof BULK_FLAGS)[number][0], Tri>>({ visibility: '', searchable: '', filterable: '', sortable: '', listed: '', sensitive: '' });
const bulkDirty = computed(() => !!bulkForm.visibility || BULK_FLAGS.some(([k]) => !!bulkForm[k]));
watch(() => [current.value.id, isDraft.value, ppage.value, pkw.value, bulkOn.value], () => { bulkKeys.value = []; });
function openBulk() { Object.assign(bulkForm, { visibility: '', searchable: '', filterable: '', sortable: '', listed: '', sensitive: '' }); bulkOpen.value = true; }
async function saveBulk() {
  if (!bulkDirty.value || !bulkKeys.value.length || bulkSaving.value) return;
  const picked = (prows.value as (P & Record<string, unknown>)[]).filter((p) => bulkKeys.value.includes(p.api));
  const changes: Record<string, unknown> = bulkForm.visibility ? { visibility: bulkForm.visibility } : {};
  for (const [k] of BULK_FLAGS) if (bulkForm[k]) changes[k] = bulkForm[k] === 'yes';
  const rows = picked.map((p) => {
    const after: Record<string, unknown> = { ...p, ...changes };
    // 与后端写回一致：隐藏不可筛选/排序/列表；敏感不可筛选；长文本不可筛选/排序
    if (after.visibility === 'hidden') Object.assign(after, { filterable: false, sortable: false, listed: false });
    if (after.sensitive) after.filterable = false;
    if (after.type === 'long_text') Object.assign(after, { filterable: false, sortable: false });
    return { key: p.api, before: p, after, type: '属性', field: `${p.name} ${p.api}`, afterText: `批量编辑：${Object.keys(changes).join('、')}` };
  });
  bulkSaving.value = true;
  try {
    if (!await cr.save('properties', rows)) return;
  } finally { bulkSaving.value = false; }
  bulkOpen.value = false; bulkKeys.value = [];
  message.success(`已批量修改 ${rows.length} 个属性，保存到草稿 ${draft.value?.id ?? ''}`);
}
const propCols = [
  { title: '显示名', key: 'name', width: 200, ellipsis: true },
  { title: 'API 名', dataIndex: 'api', width: 180, ellipsis: true },
  { title: '类型', key: 'type', width: 140, ellipsis: true },
  { title: '分组', dataIndex: 'group', width: 72 },
  { title: '标记', key: 'flags', width: 200 },
  { title: '源字段', dataIndex: 'source', width: 150, ellipsis: true },
  { title: '说明', key: 'desc', dataIndex: 'desc', ellipsis: true },
];

// —— 关系 ——
// 与“关系类型”页共用 src/mock/links.ts；这里列当前对象类型作为源端的已发布关系
const realLinks = ref<(typeof ALL_LINKS[number] & { toName?: string })[]>([]);
const relationProperties = ref<Record<string, { api: string; name: string }[]>>({});
let linksSeq = 0;
watch(() => JSON.stringify([selected.value, tab.value, staticContextKey()]), async () => {
  const n = ++linksSeq, key = staticContextKey(), id = selected.value;
  if (!isStaticReal() || tab.value !== 'links' || !id) return;
  realLinks.value = []; relationProperties.value = {};
  try {
    const [rows, catalog] = await Promise.all([
      fetchStaticDetail<typeof realLinks.value>(`/object-types/${encodeURIComponent(id)}/links`),
      fetchStaticDetail<{ properties: typeof relationProperties.value }>('/link-types/catalog').catch(() => null),
    ]);
    if (n === linksSeq && key === staticContextKey() && id === selected.value) { realLinks.value = rows; relationProperties.value = catalog?.properties ?? {}; }
  }
  catch (e) { if (n === linksSeq && key === staticContextKey() && id === selected.value) message.error(e instanceof Error ? e.message : String(e)); }
}, { immediate: true });
const LINKS = computed(() => (isStaticReal() ? realLinks.value : ALL_LINKS).filter((l) => l.from === current.value.id && l.status === '已发布').map((l) => ({
  name: l.name, target: isStaticReal() ? (l as { toName?: string }).toName || l.to : objName(l.to), card: l.card,
  key: l.card === 'N : M' ? `通过 ${l.via || '中间对象'} 关联` : l.fromProp && l.toProp ? `${current.value.name} · ${relationProperties.value[l.from]?.find(p => p.api === l.fromProp)?.name || l.fromProp} 等于 ${(l as { toName?: string }).toName || objName(l.to)} · ${relationProperties.value[l.to]?.find(p => p.api === l.toProp)?.name || l.toProp}` : '未配置关联属性',
  reverse: l.reverse, isDefault: defaultLabel(l.id) !== '需用户指明',
})));
const linkCols = [
  { title: '关系名', dataIndex: 'name', width: 140, ellipsis: true },
  { title: '目标对象', dataIndex: 'target', width: 120, ellipsis: true },
  { title: '基数', dataIndex: 'card', width: 80 },
  { title: '关联条件', dataIndex: 'key', ellipsis: true },
  { title: '反向名称', dataIndex: 'reverse', width: 120, ellipsis: true },
  { title: '问数默认路径', key: 'def', width: 120 },
];

// —— 数据源与映射 ——
const MAP_COLS = [
  { title: '属性', dataIndex: 'prop', width: 180, ellipsis: true },
  { title: '源字段', dataIndex: 'col', width: 170, ellipsis: true },
  { title: '源类型', dataIndex: 'srcType', width: 140, ellipsis: true },
  { title: '转换', dataIndex: 'transform', ellipsis: true },
];
const SRC_TYPE: Record<string, string> = { string: 'VARCHAR2(64)', enum: 'NUMBER(2)', timestamp: 'DATE', decimal: 'NUMBER(14,2)', integer: 'NUMBER(6)', boolean: 'CHAR(1)', json: 'CLOB' };
const OVERRIDE = Object.fromEntries(MAP_ROWS.map((r) => [r.prop, r]));
const srcTable = computed(() => isStaticReal() ? String((isDraft.value ? draftFields(cr.items.value, 'def').table : undefined) ?? realDetail.value.table ?? '--') : LINK_OBJECTS.find((o) => o.id === current.value.id)?.table ?? '--');
const pkProp = computed(() => PROPS.value.find((p) => p.pk));
const MAP_ALL = computed(() => PROPS.value.map((p) => (!isStaticReal() && current.value.id === 'order' && OVERRIDE[p.name]) || { prop: p.name, col: p.source, srcType: SRC_TYPE[p.type] ?? 'VARCHAR2(64)', transform: p.sensitive ? '敏感字段：脱敏显示' : '' }));
// —— 概览（按对象类型取数）——
const realDetail = ref<Partial<DefinitionValues>>({});
const detailError = ref('');
let detailSeq = 0;
const objectDetailKey = () => JSON.stringify([selected.value, staticContextKey(), app.ontologyVersion, route.query.view,
  route.query.view === 'draft' || newTarget.value ? workflow.loading.value : false,
  draft.value?.id, cr.loading.value, cr.error.value, newTarget.value]);
watch(objectDetailKey, async () => {
  const my = ++detailSeq, id = selected.value, key = staticContextKey(); realDetail.value = {}; detailError.value = '';
  if (!isStaticReal() || !selected.value || newTarget.value || (route.query.view === 'draft' && workflow.loading.value)
    || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))) return;
  try { const result = await definitionDetail('object', id); if (my !== detailSeq || id !== selected.value || key !== staticContextKey()) return; realDetail.value = result.fields;
    realProps.value = { ...realProps.value, [id]: result.properties };
    // Per-resource complete metadata for permission/view children; never a paged property fragment.
    OBJECT_PROPS[id] = result.properties;
    const i = TYPES.findIndex((t) => t.id === id);
    const head = { id, name: result.fields.name, api: result.fields.api, group: result.fields.group, props: result.properties.length, count: i >= 0 ? TYPES[i].count : '—', status: String(result.fields.status ?? '已发布') };
    if (i >= 0) TYPES[i] = head; else TYPES.push(head);
  }
  catch (e) { if (my === detailSeq && id === selected.value && key === staticContextKey() && !newTarget.value) detailError.value = e instanceof Error ? e.message : String(e); }
}, { immediate: true });
const meta = computed(() => isStaticReal() ? { domain: '', desc: '', conflict: '', lifecycle: '', sync: '', qs: [], cards: 0, qa30: 0, unused: 0, ...realDetail.value, ...(isDraft.value ? draftFields(cr.items.value, 'def') : {}) } as ReturnType<typeof objectMeta> : objectMeta(current.value.id, current.value.name, current.value.group));
const qo = computed(() => {
  if (!isStaticReal()) return qObjType(current.value.id);
  const fields = { ...realDetail.value, ...(isDraft.value ? draftFields(cr.items.value, 'def') : {}) };
  return { owner: String(fields.owner ?? '—'), source: String(fields.sourceName ?? fields.source ?? '—'), cutoff: String(fields.cutoff ?? '—') };
});
const sourceDb = computed(() => isStaticReal() ? String(realDetail.value.db ?? '—') : dbOf(qo.value?.source));
const sourceSummary = computed(() => {
  const source = qo.value?.source;
  if (!source || source === '—' || source === '--') return '未设置';
  return !sourceDb.value || ['—', '--'].includes(sourceDb.value) ? source : `${source}（${sourceDb.value}）`;
});
const titleProp = computed(() => PROPS.value.find((p) => p.title));
const overviewFields = computed(() => [
  ['显示名', current.value.name], ['系统编码', current.value.api],
  ['业务域', meta.value.domain || current.value.group || '未设置'], ['负责人', qo.value?.owner || '—'],
  ['主键', pkProp.value ? `${pkProp.value.name}（${pkProp.value.api}）` : '—'], ['标题属性', titleProp.value?.name || '—'],
  ['数据源', sourceSummary.value], ['同步方式', meta.value.sync || '未设置'],
  ['冲突策略', meta.value.conflict || '未设置'], ['生命周期', meta.value.lifecycle || '未设置'],
  ...(!isStaticReal() ? [['最近修改', `${lastRev.value.by} · ${lastRev.value.time}`]] : []),
]);
const sourceFields = computed(() => [
  ['数据源', !qo.value?.source || ['—', '--'].includes(qo.value.source) ? '未设置' : qo.value.source],
  ['数据库', !sourceDb.value || ['—', '--'].includes(sourceDb.value) ? '未设置' : sourceDb.value],
  ['源表', srcTable.value], ['主键映射', pkProp.value ? `${pkProp.value.source || '—'} → ${pkProp.value.name}` : '—'],
  ['同步方式', meta.value.sync || '未设置'], ['增量字段', isStaticReal() ? '—' : fullSync.value ? '—' : 'update_time'],
  ['最近同步', freshFail.value ? `${lastSync.value} · 延迟（${freshFail.value.actual}）` : isStaticReal() ? '暂无记录' : `${lastSync.value} · 成功`],
  ['数据截至', qo.value?.cutoff || '—'],
]);
/** 演示数据的最近修订；真实工作修订与正式发布分别展示。 */
const lastRev = computed(() => {
  const cr = crsOf(current.value.id).find((u) => u.cr.release)?.cr;
  if (cr) return { ver: cr.release!, by: cr.owner, time: cr.updatedAt };
  const h = legacyRevs(current.value.id, current.value.name)[0];
  return { ver: h.version, by: h.author, time: h.time };
});
const fullSync = computed(() => meta.value.sync.includes('全量'));
const freshFail = computed(() => isStaticReal() ? undefined : QUALITY_CHECKS.find((c) => c.typeKey === current.value.id && c.kind === '新鲜度' && c.result === '失败'));
const lastSync = computed(() => (fullSync.value ? '2026-10-25 02:00' : '2026-10-25 15:00'));
const mpage = ref(1);
const mappingViewport = ref<HTMLElement | null>(null);
const { size: MPAGE } = useAdaptivePageSize({ container: mappingViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { mpage.value = 1; } });
const linkViewport = ref<HTMLElement | null>(null);
const linkPage = ref(1);
const { size: linkSize } = useAdaptivePageSize({ container: linkViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { linkPage.value = 1; } });
watch(() => current.value.id, () => { linkPage.value = 1; });
const mappingPage = useStaticPage<(typeof MAP_ALL.value)[number]>(() => selected.value ? `/object-types/${encodeURIComponent(selected.value)}/mappings` : '', () => isDraft.value && draft.value ? { crId: draft.value.id } : {}, mpage, MPAGE, () => tab.value === 'mapping');
const mrows = computed(() => isStaticReal() ? mappingPage.items.value : MAP_ALL.value.slice((mpage.value - 1) * MPAGE.value, mpage.value * MPAGE.value));
watch(cr.items, () => { if (isStaticReal()) { void propPage.reload(); void mappingPage.reload(); } });
onBeforeUnmount(() => { ++detailSeq; ++linksSeq; });
useAssistantCurrentDefinition('object', () => selected.value, () => readonly.value || definitionOpen.value || importOpen.value || addOpen.value || bulkOpen.value || isDraft.value);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-tooltip :title="readonly ? reason : ''"><a-button :disabled="readonly || !isStaticReal()" @click="importOpen = true">从数据源导入</a-button></a-tooltip>
    <a-tooltip :title="readonly ? reason : ''"><a-button :disabled="readonly || !isStaticReal()" @click="openDefinition(true)">新建对象类型</a-button></a-tooltip>
  </Teleport>

  <div class="ot">
    <div class="panel ot-list side-list">
      <div class="ot-search"><a-input-search v-model:value="kw" placeholder="搜索名称或 API 名" /></div>
      <a-alert v-if="objectPage.error.value || detailError" type="error" :message="objectPage.error.value || detailError" show-icon />
      <ul ref="listEl" class="ot-items side-list-items" :aria-busy="objectPage.loading.value">
        <li v-for="t in list" :key="t.id" class="side-list-li">
          <button type="button" class="side-list-item" :class="{ active: t.id === current.id }" :title="`${t.name} · ${t.api} · ${t.group}`" @click="pick(t.id)">
            <span class="ot-row side-list-row">
              <span class="t-14 ot-name side-list-name">{{ t.name }}</span>
            </span>
          </button>
        </li>
      </ul>
      <div class="ot-foot side-list-foot">
        <AppPagination v-model:page="lpage" variant="simple" :total="listTotal" :size="listSize" unit="条" :empty="!objectPage.loading.value" />
      </div>
    </div>

    <div v-if="selected && (!isStaticReal() || realDetail.name || newTarget)" class="panel ot-detail">
      <DraftBanner v-if="isDraft && draft && (!isStaticReal() || cr.head.value?.status === '草稿')" :draft="draft"
        @submit="cr.submit" @discard="discardDraft" />
      <div class="ot-head">
        <div class="ot-heading">
          <div class="ot-heading-main">
            <span class="t-20 fw-600 c-1 ot-title" :title="current.name">{{ current.name }}</span>

          </div>
        </div>
        <div class="ot-head-actions">
          <template v-if="tab === 'properties'">
            <a-input-search v-model:value="pkw" placeholder="搜索属性名或编码" aria-label="搜索属性" class="ot-tool-search" />
            <a-tooltip v-if="bulkOn" :title="!bulkKeys.length ? '先勾选要修改的属性' : ''"><a-button :disabled="!bulkKeys.length" @click="openBulk">批量编辑{{ bulkKeys.length ? `（${bulkKeys.length}）` : '' }}</a-button></a-tooltip>
            <a-tooltip :title="directPropertyEdit ? '' : editTip"><a-button :type="directPropertyEdit || (!isStaticReal() && canEdit) ? 'primary' : 'default'" :disabled="!(directPropertyEdit || (!isStaticReal() && canEdit))" @click="openAdd">新增属性</a-button></a-tooltip>
          </template>
          <a-tooltip v-if="tab === 'links'" :title="readonly ? reason : ''"><a-button type="primary" :disabled="readonly" @click="router.push({ path: '/build/ontology/link-types', query: { ontology: route.query.ontology, form: 'new', from: current.id } })">新增关系</a-button></a-tooltip>
          <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : ''"><a-button :disabled="readonly" @click="openDefinition()">编辑定义</a-button></a-tooltip>
          <a-button v-if="isStaticReal() && !newTarget" danger :disabled="readonly || deletingObject" :loading="deletingObject" @click="deleteCurrentObject">删除</a-button>
        </div>
      </div>
      <GroupedTabs v-model="tab" :groups="TAB_GROUPS" />

      <!-- 配置了 component 的页签：统一传 objectId / readonly -->
      <component :is="curTab.component" v-if="curTab?.component" :key="`${current.id}:${curTab.key}`" :object-id="current.id" :readonly="curTab.key === 'lifecycle' && isStaticReal() ? readonly : !canEdit" />

      <!-- 概览 -->
      <div v-else-if="tab === 'overview'" class="ot-body ot-ov">
        <a-alert v-if="detailError" type="error" :message="detailError" show-icon />
        <dl class="ot-facts">
          <div v-for="[label, value] in overviewFields" :key="label" class="ot-fact">
            <dt>{{ label }}</dt><dd :title="value">{{ value }}</dd>
          </div>
          <div class="ot-fact ot-fact-wide"><dt>描述</dt><dd class="ot-fact-description" :title="meta.desc">{{ meta.desc || '—' }}</dd></div>
        </dl>
      </div>

      <!-- 属性 -->
      <div v-else-if="tab === 'properties'" class="ot-body">
        <a-alert v-if="propPage.error.value" type="error" :message="propPage.error.value" show-icon />
        <div ref="propertyViewport" class="paged-scroll"><a-table :columns="fitColumns(propCols)" :data-source="prows" :loading="propPage.loading.value" :pagination="false" size="small" row-key="api" :row-selection="bulkOn ? { selectedRowKeys: bulkKeys, onChange: (keys: (string | number)[]) => { bulkKeys = keys.map(String); } } : undefined">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <span class="c-1" :title="`${record.name} · ${record.api}`">{{ record.name }}</span>
            </template>
            <template v-else-if="column.key === 'type'">{{ record.type }}<span v-if="record.enumName" class="c-3"> · {{ record.enumName }}</span></template>
            <template v-else-if="column.key === 'desc'">
              <span class="ot-desc">{{ record.desc }}</span>
            </template>
            <template v-else-if="column.key === 'flags'">
              <span class="ot-flags">
                <a-tag v-if="record.pk">主键</a-tag>
                <a-tag v-if="record.title">标题</a-tag>
                <a-tag v-if="record.dim">维度</a-tag>
                <a-tag v-if="record.sensitive">敏感</a-tag>
              </span>
            </template>
          </template>
        </a-table></div>
        <div class="ot-pager">
          <AppPagination v-model:page="ppage" variant="simple" :total="isStaticReal() ? propPage.total.value : pfiltered.length" :size="PPAGE" unit="条" />
        </div>
      </div>

      <!-- 关系 -->
      <div v-else-if="tab === 'links'" class="ot-body">
        <div ref="linkViewport" class="paged-scroll"><a-table :columns="fitColumns(linkCols)" :data-source="LINKS.slice((linkPage - 1) * linkSize, linkPage * linkSize)" :pagination="false" size="small" row-key="name">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'def'">
              <template v-if="LINKS.filter((l) => l.target === record.target).length > 1">{{ record.isDefault ? '默认' : '需用户指明' }}</template>
              <span v-else class="c-3">--</span>
            </template>
          </template>
        </a-table></div>
        <AppPagination v-model:page="linkPage" :size="linkSize" :total="LINKS.length" variant="simple" :empty="false" />
      </div>

      <!-- 数据源与映射 -->
      <div v-else-if="tab === 'mapping'" class="ot-body">
        <a-alert v-if="mappingPage.error.value" type="error" :message="mappingPage.error.value" show-icon />
        <dl class="ot-facts ot-source-facts">
          <div v-for="[label, value] in sourceFields" :key="label" class="ot-fact">
            <dt>{{ label }}</dt><dd :title="value" :class="{ 'c-error': label === '最近同步' && freshFail }">{{ value }}</dd>
          </div>
        </dl>
        <div class="ot-tool">
          <span class="t-14 fw-600">字段映射<InfoTip :text="`已映射 ${MAP_ALL.length} / 源表 ${MAP_ALL.length + meta.unused} 个字段，${meta.unused} 个未使用`" /></span>
          <span class="ot-sp" />
          <a-tooltip v-if="isStaticReal() && canProvisionManaged" title="无需外部建表，由平台自动创建带工作空间隔离的物理表并绑定读写字段">
            <a-button type="primary" :loading="provisioningManaged" @click="initManagedStorage">{{ isManagedTable ? '同步托管表结构' : '初始化托管表' }}</a-button>
          </a-tooltip>
          <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : '读取源表结构并比较当前映射，不自动修改定义'"><a-button :disabled="readonly" :loading="metadataLoading" @click="recollectMetadata">重新采集元数据</a-button></a-tooltip>
          <a-button v-else @click="message.success(`已提交重新采集 ${current.name} 源表元数据，完成后映射会自动刷新`)">重新采集元数据</a-button>
        </div>
        <div ref="mappingViewport" class="paged-scroll"><a-table :columns="fitColumns(MAP_COLS)" :data-source="mrows" :loading="mappingPage.loading.value" size="small" row-key="prop" :pagination="false" /></div>
        <div class="ot-pager">
          <AppPagination v-model:page="mpage" variant="simple" :total="isStaticReal() ? mappingPage.total.value : MAP_ALL.length" :size="MPAGE" unit="条" />
        </div>
      </div>

      <div v-else class="ot-body ot-empty">
        <div class="t-14 c-3">{{ tabTitle }} · 待设计</div>
      </div>
    </div>
  </div>
  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="start" />
  <ObjectImportDrawer v-model:open="importOpen" @saved="definitionSaved" />
  <a-modal v-model:open="metadataOpen" title="源表元数据差异" :footer="null" :width="'min(640px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }">
    <template v-if="metadataDiff">
      <p class="t-14 ot-desc" :title="`${metadataDiff.schema}.${metadataDiff.table}`">{{ metadataDiff.schema }}.{{ metadataDiff.table }}</p>
      <a-table size="small" :pagination="{ pageSize: 8, hideOnSinglePage: true }" row-key="name" :columns="[{ title: '变化', dataIndex: 'change' }, { title: '源列', dataIndex: 'name' }, { title: '源类型', dataIndex: 'type' }]" :data-source="[...metadataDiff.added.map(c => ({ ...c, change: '新增列' })), ...metadataDiff.deleted.map(name => ({ name, type: '—', change: '删除列' }))]" />
    </template>
  </a-modal>
  <DefinitionEditor :assistant-draft="newDefinition ? assistantDraft : undefined" v-model:open="definitionOpen" kind="object" :target-id="newDefinition ? undefined : current.id" :cr-id="newDefinition || !isDraft ? undefined : draft?.id" :new-target="!!cr.head.value?.targets.find((t) => t.kind === 'object' && t.id === current.id)?.isNew" @saved="definitionSaved" />
  <a-modal v-model:open="addOpen" :title="`新增属性 · ${current.name}`" ok-text="保存" :width="'min(480px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :confirm-loading="addSaving" :closable="!addSaving" :mask-closable="false" :keyboard="!addSaving" :cancel-button-props="{ disabled: addSaving }" :ok-button-props="{ disabled: !!addErr }" @ok="saveAdd">
    <a-form layout="vertical" :disabled="addSaving">
      <a-form-item label="名称" required><a-input v-model:value="addForm.name" placeholder="如：配送方式" /></a-form-item>
      <a-form-item label="系统编码" :help="addCodeErr || undefined" :validate-status="addCodeErr ? 'error' : undefined"><DefinitionCodeInput v-model:value="addForm.api" :disabled="addSaving || readonly" /></a-form-item>
      <a-form-item label="类型"><a-select v-model:value="addForm.type" :options="['string', 'long_text', 'int', 'decimal', 'date', 'timestamp', 'boolean', 'enum'].map((v) => ({ value: v, label: v }))" /></a-form-item>
      <a-checkbox v-model:checked="addForm.required">必填</a-checkbox>
    </a-form>
  </a-modal>
  <a-modal v-model:open="bulkOpen" :title="`批量编辑属性 · ${current.name}（${bulkKeys.length} 个）`" ok-text="保存到草稿" :width="'min(480px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :confirm-loading="bulkSaving" :closable="!bulkSaving" :mask-closable="false" :keyboard="!bulkSaving" :cancel-button-props="{ disabled: bulkSaving }" :ok-button-props="{ disabled: !bulkDirty }" @ok="saveBulk">
    <a-form layout="vertical" :disabled="bulkSaving">
      <a-form-item label="展示层级"><a-select v-model:value="bulkForm.visibility" :options="[{ value: '', label: '不改' }, { value: 'prominent', label: '突出' }, { value: 'normal', label: '普通' }, { value: 'hidden', label: '隐藏' }]" /></a-form-item>
      <a-form-item v-for="[k, label] in BULK_FLAGS" :key="k" :label="label"><a-radio-group v-model:value="bulkForm[k]" :options="[{ value: '', label: '不改' }, { value: 'yes', label: '是' }, { value: 'no', label: '否' }]" /></a-form-item>
    </a-form>
  </a-modal>
</template>

<style scoped>
.ot { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.ot-list { flex: none; }
.ot-search { padding: 12px 12px 8px; flex: none; }
.ot-items { flex: 1; min-height: 0; }
.ot-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.ot-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-detail { flex: 1; }
.ot-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-3) var(--space-5); padding: var(--detail-header-padding); flex: none; }
.ot-heading { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.ot-heading-main, .ot-head-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ot-heading-main { flex-wrap: nowrap; }
.ot-head-actions { margin-left: auto; }
.ot-head-actions :deep(.ant-btn) { white-space: nowrap; }
.ot-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-detail > :deep(.gt) { padding-inline: var(--detail-inline-padding); }
.ot-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); align-content: start; column-gap: var(--space-5); margin: 0; flex: none; }
.ot-source-facts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.ot-fact { display: grid; grid-template-columns: 88px minmax(0, 1fr); align-items: baseline; column-gap: 16px; min-width: 0; padding: 8px 0; border-bottom: var(--border); }
.ot-fact dt { margin: 0; color: var(--g8); line-height: 22px; }
.ot-fact dd { margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; line-height: 22px; }
.ot-fact-wide { grid-column: 1 / -1; }
.ot-fact .ot-fact-description { white-space: nowrap; }
.ot-sp { flex: 1; }
.ot-body { flex: 1; min-height: 0; min-width: 0; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-3); }
.ot-body :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-body :deep(.ant-table-cell .ant-tag) { margin-inline-end: 2px; }
.ot-empty { align-items: center; justify-content: center; }
@media (max-width: 1440px) {
  .ot-source-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 1200px) {
  .ot-head, .ot-body { padding: 16px; }
  .ot-detail > :deep(.gt) { padding-inline: 16px; }
  .ot-facts { grid-template-columns: minmax(0, 1fr); }
  .ot-head-actions { min-width: 0; }
}
.ot-tool { display: flex; align-items: center; gap: 12px; flex: none; }
.ot-tool-search { width: 240px; max-width: 100%; }
.ot-tool-search :deep(.ant-input), .ot-tool-search :deep(.ant-input-search-button) { height: var(--control-height); }
.ot-flags :deep(.ant-tag) { margin-inline-end: 4px; }
.ot-diff { margin-inline: 8px 0; }
.ot-desc { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-del { text-decoration: line-through; margin-right: 8px; }
.ot-pager { display: flex; align-items: center; justify-content: flex-end; gap: 12px; }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
</style>
