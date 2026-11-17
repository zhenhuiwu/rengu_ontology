<script setup lang="ts">
/**
 * 维度与字典：左侧维度 / 码表列表，右侧详情（定义 / 取值 / 同义词与问数映射 / 使用情况）。
 * URL：?dim= 选中项，?tab= 页签，?k= 维度或码表，?g= 分组，?q= 搜索，?lv= / ?vq= / ?vs= / ?vp= 取值筛选和页码，
 *      ?conf=1 只看冲突，?try= 试一试的说法，?all=1 试一试在全部维度中匹配，?view=draft 草稿视图，?ver= 历史版本（只读）。
 * 草稿逻辑用公共的 useDraftView('dimension')：已发布只读，唯一入口“发起变更”；草稿里的改动用灰色“新增 / 修改”标出。
 */
import { computed, onMounted, reactive, ref, shallowRef, watch, onBeforeUnmount } from 'vue';
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import StatusDot from '@/components/StatusDot.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import ObjRef from '@/components/ObjRef.vue';
import AppPagination from '@/components/AppPagination.vue';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useAppStore } from '@/stores/app';
import { useConfirmStore } from '@/stores/confirm';
import {
  DIM_ITEMS, metricUsage,
  type DimUsage, type DimItem, type DimValue, type DimMapping, type DimLevel, type DimQa, type ValueStatus, type MapMatch,
} from '@/mock/dimensions';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import DefinitionEditor from './parts/DefinitionEditor.vue';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { loadDraftState } from './parts/useDraftView';
import { useDraftView } from './parts/useDraftView';
import { useStaticCr, draftFields, draftRows } from './parts/useStaticCr';
import { useStaticPage } from './parts/useStaticPage';
import { applyModelChange, deleteDimension, dimensionDeleteVersions, fetchCurrentAfterWrite, fetchStaticDetail, matchDimension, type CRItemIn, type DimensionMatchResult, staticContextKey, isStaticReal } from '@/api/static';

const definitionOpen = ref(false), newDefinition = ref(false), definitionKind = shallowRef<'维度' | '码表'>('维度'), checksOpen = shallowRef(false), levelsOpen = shallowRef(false);
const deleting = ref(false);
let deleteNavigation = 0, deleteMounted = true;
onBeforeRouteLeave(() => { deleteNavigation++; deleting.value = false; });
onBeforeUnmount(() => { deleteMounted = false; });
async function deleteCurrent() {
  if (readonly.value || deleting.value || !isStaticReal() || !cur.value?.id || newTarget.value) return;
  const id = cur.value.id, name = cur.value.name, apiName = cur.value.api, kindName = cur.value.kind, key = staticContextKey();
  const navigation = deleteNavigation, path = route.path;
  const current = () => deleteMounted && navigation === deleteNavigation && path === route.path && key === staticContextKey();
  deleting.value = true;
  try {
    const versions = await dimensionDeleteVersions(id);
    if (!current() || id !== cur.value?.id) return;
    const ok = await confirm.ask({ title: `删除${kindName}`, target: `${name}（${apiName}）`, okText: '删除', danger: true,
      impact: '删除立即生效，历史版本仍保留该定义。已被指标选为允许维度，或还有未完成的变更单时，不能删除。' });
    if (!ok || !current() || id !== cur.value?.id) return;
    await deleteDimension(id, versions);
    if (!current() || id !== cur.value?.id) return;
    baseline.value = baseline.value.filter((d) => d.id !== id);
    firstId.value = '';
    await router.replace({ query: { ...route.query, dim: undefined, view: undefined } });
    if (!current()) return;
    await dimensionPage.reload();
    if (current()) message.success(`${kindName}已删除`);
  } catch (e) { if (current()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { if (current()) deleting.value = false; }
}
function openDefinition(isNew = false, kindType?: '维度' | '码表') { if (readonly.value || !isStaticReal()) return; newDefinition.value = isNew; definitionKind.value = kindType ?? (cur.value?.kind === '码表' ? '码表' : '维度'); definitionOpen.value = true; }
const assistantDraft = ref<Record<string, unknown>>();
watch(definitionOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['dimension', 'dictionary'], () => readonly.value || definitionOpen.value, (draft, target) => { assistantDraft.value = { ...draft, ...(target === 'dictionary' ? { kind: '码表' } : {}) }; openDefinition(true, target === 'dictionary' ? '码表' : '维度'); });
async function definitionSaved(result: { id: string; crId: string; published?: boolean }) { if (result.published) { await router.replace({ query: { ...route.query, dim: result.id, view: undefined } }); await dimensionPage.reload(); await loadDefinition(); await valuesPage.reload(); return; } const key = staticContextKey(); await loadDraftState(true); if (key !== staticContextKey()) return; await router.replace({ query: { ...route.query, dim: result.id, view: 'draft' } }); await cr.reload(); }
const route = useRoute();
const router = useRouter();
const app = useAppStore();
const confirm = useConfirmStore();
const { readonly, reason } = useReadonly();
const pad = (n: number) => String(n).padStart(2, '0');
const nowText = () => { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };
const fmtInt = (n: number) => n.toLocaleString('en-US');

const baseline = shallowRef<DimItem[]>(isStaticReal() ? [] : DIM_ITEMS);
const firstId = ref('');
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const selectedId = computed(() => typeof route.query.dim === 'string' ? route.query.dim : '');
const items = reactive<DimItem[]>(baseline.value.map((d) => ({
  ...d, values: d.values.map((v) => ({ ...v, synonyms: [...v.synonyms] })), mappings: d.mappings.map((m) => ({ ...m })),
  qa: { ...d.qa },
})));
const activeId = computed(() =>
  selectedId.value || (!listMode.value ? (firstId.value || (!isStaticReal() ? items[0]?.id : '') || '') : ''),
);
const ver = computed(() => (readonly.value ? app.viewVersion : null));
/** 在某个历史版本里是否有效：since ≤ 版本 < until */
const live = (x: { since?: string; until?: string }, v: string | null) => (!v ? !x.until : (!x.since || x.since <= v) && (!x.until || v < x.until));
const visible = computed(() => items.filter((d) => !ver.value || d.since <= ver.value));

// —— 列表筛选（写进 URL）——
const q = (k: string) => (route.query[k] as string) || '';
const setQ = (patch: Record<string, string | undefined>, push = false) =>
  (push && router.push ? router.push({ query: { ...route.query, ...patch } }) : router.replace({ query: { ...route.query, ...patch } }));
const kw = computed({ get: () => q('q'), set: (v) => setQ({ q: v || undefined }) });
const kind = computed({ get: () => q('k') || 'all', set: (v) => setQ({ k: v === 'all' ? undefined : v }) });
const grp = computed({ get: () => q('g') || '', set: (v) => setQ({ g: v || undefined }) });
const GROUP_LABELS: Record<string, string> = { ENUM: '枚举', STRUCT: '结构', DERIVED: '派生', TIME: '时间', GEO: '地理', ORG: '组织' };
const GROUP_OPTIONS = computed(() => {
  const raw = isStaticReal()
    ? (dimensionPage.extra.value.groups as string[] ?? [])
    : [...new Set(visible.value.map((d) => d.group))];
  return [
    { value: '', label: '全部分组' },
    ...raw.filter(Boolean).map((g) => ({ value: g, label: GROUP_LABELS[g] ?? g })),
  ];
});
const KIND_OPTIONS = [{ label: '全部类型', value: 'all' }, { label: '分析维度', value: '维度' }, { label: '枚举字典', value: '码表' }];
const filtered = computed(() => visible.value.filter((d) =>
  (kind.value === 'all' || d.kind === kind.value) && (!grp.value || d.group === grp.value)
  && (!kw.value || d.name.includes(kw.value) || d.api.includes(kw.value) || d.objectName.includes(kw.value)
    || d.values.some((v) => v.name.includes(kw.value) || v.synonyms.includes(kw.value)))));
const lpage = ref(Number(q('lp')) || 1);
const LPAGE = shallowRef(DEFAULT_PAGE_SIZE);
watch([kw, kind, grp, LPAGE], () => { lpage.value = 1; });
watch(lpage, (p) => { if (String(p) !== (q('lp') || '1')) setQ({ lp: p > 1 ? String(p) : undefined }); });
const dimensionPage = useStaticPage<DimItem & { valueCount?: number }>(() => '/dimensions', () => ({ q: kw.value, kind: kind.value, group: grp.value }), lpage, LPAGE);
watch(dimensionPage.items, (rows) => { if (isStaticReal() && !firstId.value && rows.length) firstId.value = rows[0].id; });
const list = computed(() => isStaticReal() ? dimensionPage.items.value : filtered.value.slice((lpage.value - 1) * LPAGE.value, lpage.value * LPAGE.value));
const listTotal = computed(() => isStaticReal() ? dimensionPage.total.value : filtered.value.length);
const cur = computed(() => activeId.value
  ? (isStaticReal() ? items.find((d) => d.id === activeId.value) : visible.value.find((d) => d.id === activeId.value))
  : undefined);

const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => {
  const st = shownDimStatus(row);
  return {
    id: row.id,
    name: row.name,
    group: row.kind === '码表' ? '枚举字典' : '分析维度',
    countText: row.objectName || undefined,
    statusText: st,
    statusTone: statusTone(st),
  };
}));
function catalogRowProps(record: { id: string }) {
  return { onClick: () => pick(record.id), class: 'dm-click-row' };
}
function usageRowKey(r: { type: string; name: string }) {
  return r.type + r.name;
}

const tab = computed({
  get: () => ['def', 'values', 'synonyms', 'usage'].includes(String(route.query.tab)) ? String(route.query.tab) : 'def',
  set: (v) => guard(() => { editing.value = false; setQ({ ...(activeId.value ? { dim: activeId.value } : {}), mode: undefined, tab: v === 'def' ? undefined : v, vp: undefined }); }),
});
const pick = (id: string) => guard(() => {
  editing.value = false;
  checksOpen.value = false;
  levelsOpen.value = false;
  tryOpen.value = false;
  void setQ({ mode: undefined, dim: id, tab: undefined, view: undefined, lv: undefined, vq: undefined, vs: undefined, vp: undefined, conf: undefined, drawer: undefined, drawer2: undefined }, true);
});
const toCatalog = () => guard(() => {
  editing.value = false;
  checksOpen.value = false;
  levelsOpen.value = false;
  tryOpen.value = false;
  void setQ({ mode: 'list', tab: undefined, view: undefined, lv: undefined, vq: undefined, vs: undefined, vp: undefined, conf: undefined, drawer: undefined, drawer2: undefined }, true);
});

// —— 草稿（公共 useDraftView，kind = dimension）——
const targetId = () => isStaticReal() ? activeId.value : cur.value?.id ?? '';
const dv = useDraftView('dimension', targetId);
const { draft, isDraft: draftIsDraft, setView } = dv;
const changeOpen = ref(false);
const openChange = () => { if (!readonly.value) changeOpen.value = true; };
// real 模式先写库（发起 / 加入、取值 / 说法 / 问数设置保存、提交、放弃），见 parts/useStaticCr.ts
const cr = useStaticCr('dimension', () => ({ id: targetId(), name: cur.value?.name }), dv);
const newTarget = computed(() => !!cr.head.value?.targets.find((t) => t.kind === 'dimension' && t.id === targetId())?.isNew);
const isDraft = computed(() => draftIsDraft.value || (isStaticReal() && !readonly.value && !!draft.value && newTarget.value));
const canEdit = computed(() => isDraft.value && (!isStaticReal() || cr.head.value?.status === '草稿' && !cr.loading.value && !cr.error.value));
const start = cr.start;
/** 草稿里改动的计数写回变更单 */
const touch = () => {
  const d = draft.value;
  if (!d) return;
  d.changes += 1; d.updatedAt = nowText();
};

// —— 版本：层级和问数设置（CR-0005 之前组织维度是 省份 → 门店）——
const before = computed(() => {
  const b = cur.value?.levelsBefore;
  return b && ver.value && ver.value < b.ver ? b : null;
});
const levels = computed<DimLevel[]>(() => before.value?.levels ?? (cur.value?.levels ?? []));
const curDesc = computed(() => before.value?.desc ?? cur.value?.desc);
const curAttr = computed(() => before.value?.attr ?? cur.value?.attr);
const qa = computed<DimQa>(() => {
  const b = cur.value?.levelsBefore;
  return { defaultLevel: '', unspecified: '', nullAs: '', sort: '', note: '', ...cur.value?.qa, ...(b && ver.value && ver.value < b.ver ? b.qa : {}) };
});

// —— 取值：已发布版显示 pub 原值，草稿新增的只在草稿视图出现 ——
type Row = DimValue & { diffTag?: '新增' | '修改' };
const inView = (draftId?: string) => !draftId || (isDraft.value && draftId === draft.value?.id);
const valueRows = computed<Row[]>(() => (cur.value?.values ?? [])
  .filter((v) => live(v, ver.value) && inView(v.draft))
  .filter((v) => !ver.value || !v.diff)
  .map((v) => (isDraft.value ? { ...v, diffTag: v.diff } : { ...v, ...(v.pub ?? {}), diffTag: undefined })));
const lv = computed({ get: () => q('lv'), set: (v) => setQ({ lv: v || undefined, vp: undefined }) });
const vq = computed({ get: () => q('vq'), set: (v) => setQ({ vq: v || undefined, vp: undefined }) });
const vs = computed({ get: () => q('vs'), set: (v) => setQ({ vs: v || undefined, vp: undefined }) });
const vp = computed({ get: () => Number(q('vp')) || 1, set: (v) => setQ({ vp: v > 1 ? String(v) : undefined }) });
const valueLevels = computed(() => isStaticReal() ? (valuesPage.extra.value.levels as string[] ?? levels.value.map((l) => l.name)) : [...new Set(valueRows.value.map((v) => v.level))]);
const LV_OPTIONS = computed(() => [{ label: '全部层级', value: '' }, ...valueLevels.value.map((l) => ({ label: l, value: l }))]);
const VS_OPTIONS = [{ value: '', label: '全部状态' }, { value: '启用', label: '启用' }, { value: '停用', label: '停用' }];
const shownValues = computed(() => valueRows.value.filter((v) => (!lv.value || v.level === lv.value) && (!vs.value || v.status === vs.value)
  && (!vq.value || v.name.includes(vq.value) || v.code.includes(vq.value) || v.synonyms.some((s) => s.includes(vq.value)))));
const valueSummary = computed(() => {
  if (isStaticReal()) return String(valuesPage.extra.value.summary ?? '');
  const all = valueRows.value;
  const off = all.filter((v) => v.status === '停用').length;
  const diff = all.filter((v) => v.diffTag).length;
  return `共 ${all.length} 个取值${off ? `，停用 ${off} 个` : ''}${diff ? `，草稿改动 ${diff} 个` : ''}`;
});
const multiLevel = computed(() => valueLevels.value.length > 1);
const needsValueCode = computed(() => !!cur.value?.object);
const VPAGE = 10;
const valueCols = computed(() => [
  ...(needsValueCode.value ? [{ title: '编码', dataIndex: 'code', width: 120 }] : []),
  { title: '名称', key: 'name', width: 260 },
  ...(multiLevel.value ? [{ title: '层级', dataIndex: 'level', width: 88 }, { title: '上级', key: 'parent', width: 120 }] : []),
  { title: '同义词', key: 'synonyms', width: 220 },
  ...(cur.value?.countLabel ? [{ title: cur.value?.countLabel, key: 'count', width: 112, align: 'right' as const }] : []),
  { title: '状态', key: 'status', width: 72 },
  { title: '说明', key: 'note' },
  { title: '操作', key: 'op', width: 112 },
]);

// —— 新增 / 编辑取值（只在草稿里）——
interface VForm { code: string; name: string; level: string; parent: string; synonyms: string[]; status: ValueStatus; note: string }
const vOpen = ref(false);
const directEdit = computed(() => isStaticReal() && !readonly.value && !isDraft.value);
const editTip = computed(() => directEdit.value ? '' : dv.editTip.value);
const valueLock = ref<number>(), mapLock = ref<number>(), qaLock = ref<number>();
const valueContext = ref(''), mapContext = ref('');
const vSaving = ref(false), mSaving = ref(false);
async function captureVersion() {
  const key = staticContextKey(), id = cur.value?.id;
  try {
    const version = await fetchCurrentAfterWrite();
    return key === staticContextKey() && id === cur.value?.id ? version.lockVersion : undefined;
  } catch (e) { message.error(e instanceof Error ? e.message : String(e)); return undefined; }
}
async function applyDimension(section: string, rows: CRItemIn[], lockVersion: number | undefined) {
  if (!cur.value || lockVersion === undefined) { message.error('版本信息未加载，请重新打开编辑'); return false; }
  const key = staticContextKey(), id = cur.value.id;
  try {
    await applyModelChange({ kind: 'dimension', id, isNew: false }, [{ section, rows }], lockVersion);
    if (key !== staticContextKey() || id !== cur.value?.id) return false;
    await dimensionPage.reload(); await loadDefinition();
    if (section === 'values') await valuesPage.reload(); else if (section === 'mappings') await mapsPage.reload();
    return key === staticContextKey() && id === cur.value?.id;
  } catch (e) { message.error(e instanceof Error ? e.message : String(e)); return false; }
}
const vEdit = ref<DimValue | null>(null);
const vForm = reactive<VForm>({ code: '', name: '', level: '', parent: '', synonyms: [], status: '启用', note: '' });
const vErr = computed(() => {
  if (levels.value.length > 1 && !vForm.level) return '请选择层级';
  const name = vForm.name.trim();
  const code = vForm.code.trim() || (needsValueCode.value ? '' : name);
  if (!name || (needsValueCode.value && !vForm.code.trim())) return needsValueCode.value ? '编码和名称必填' : '名称必填';
  if (code.length > 64) return '名称最多 64 字';
  const dup = (cur.value?.values ?? []).find((v) => v.key !== vEdit.value?.key && live(v, null) && inView(v.draft) && v.level === vForm.level && (v.code === code || v.name === name));
  return dup ? `已有取值 ${dup.name}${needsValueCode.value ? `（${dup.code}）` : ''}，名称需唯一` : '';
});
const parentLevel = computed(() => { const i = levels.value.findIndex((l) => l.name === vForm.level); return i > 0 ? levels.value[i - 1].name : ''; });
const PARENT_OPTIONS = computed(() => (cur.value?.values ?? []).filter((v) => v.level === parentLevel.value && live(v, null)).map((v) => ({ value: v.name, label: v.name })));
const synConflicts = computed(() => vForm.synonyms.flatMap((s) => (isStaticReal() ? inputHits.value[s] ?? [] : hitsOf(s)).filter((h) => !(h.item === cur.value?.id && h.value === vForm.name)).map((h) => `“${s}”已是 ${h.itemName} · ${h.value}`)));
async function openValue(v?: Row) {
  if (directEdit.value) {
    valueLock.value = await captureVersion(); if (valueLock.value === undefined) return;
    if (v) { await valuesPage.reload(); if (valuesPage.error.value) { message.error(valuesPage.error.value); return; } v = valuePageRows.value.find(row => row.key === v!.key); if (!v) { message.error('取值已变化，请重新选择'); return; } }
  }
  const src = v ? directEdit.value ? v as DimValue : (cur.value?.values ?? []).find((x) => x.key === v.key) ?? null : null;
  vEdit.value = src;
  const lvl = src?.level ?? (lv.value || valueLevels.value[valueLevels.value.length - 1] || levels.value[0]?.name || '');
  Object.assign(vForm, { code: src?.code ?? '', name: src?.name ?? '', level: lvl, parent: src?.parent ?? '', synonyms: [...(src?.synonyms ?? [])], status: src?.status ?? '启用', note: src?.note ?? '' });
  valueContext.value = JSON.stringify([staticContextKey(), cur.value?.id]);
  vOpen.value = true;
}
async function saveValue() {
  if (vErr.value || vSaving.value) return;
  if (valueContext.value !== JSON.stringify([staticContextKey(), cur.value?.id]) || (isStaticReal() && !directEdit.value)) { message.error('对象或身份已切换，请重新打开编辑'); return; }
  const name = vForm.name.trim();
  const f = { code: vForm.code.trim() || name, name, level: vForm.level, parent: vForm.parent || undefined, synonyms: [...vForm.synonyms], status: vForm.status, note: vForm.note || undefined };
  const v = vEdit.value;
  // real：values 段，一个取值一行（key = 层级:编码；已发布取值 before = 发布时的值）
  const pub = v ? (v.diff ? v.pub : { name: v.name, parent: v.parent, synonyms: [...v.synonyms], status: v.status, note: v.note }) : undefined;
  const vrow = { key: v?.key ?? `${f.level}:${f.code}`, op: (!v || v.diff === '新增' ? 'add' : 'update') as 'add' | 'update', before: pub, after: f, type: '取值', field: `${f.name}（${f.code}）` };
  vSaving.value = true;
  let saved: boolean;
  try { saved = directEdit.value ? await applyDimension('values', [vrow], valueLock.value) : await cr.save('values', [vrow]); }
  finally { vSaving.value = false; }
  if (!saved) return;
  if (!isStaticReal()) {
    if (!v) {
      (cur.value?.values ?? []).push({ key: `${f.level}:${f.code}`, ...f, count: 0, draft: draft.value?.id, diff: '新增' });
      touch();
      vs.value = ''; lv.value = '';
      vp.value = Math.ceil((valueRows.value.length) / VPAGE);
    } else {
      if (!v.diff) v.pub = { name: v.name, parent: v.parent, synonyms: [...v.synonyms], status: v.status, note: v.note };
      Object.assign(v, f, { diff: v.diff ?? '修改' });
      touch();
    }
  }
  vOpen.value = false;
  message.success(directEdit.value ? '已保存并生效' : `已保存到草稿 ${draft.value?.id ?? ''}`);
}
async function toggleValue(r: Row) {
  const context = staticContextKey(), selected = cur.value?.id;
  const lock = directEdit.value ? await captureVersion() : undefined;
  if (directEdit.value && lock === undefined) return;
  if (directEdit.value) { await valuesPage.reload(); if (valuesPage.error.value) { message.error(valuesPage.error.value); return; } const fresh = valuePageRows.value.find(row => row.key === r.key); if (!fresh) { message.error('取值已变化，请重新选择'); return; } r = fresh; }
  const v = directEdit.value ? r as DimValue : (cur.value?.values ?? []).find((x) => x.key === r.key);
  if (!v) return;
  const off = v.status === '启用';
  const used = off ? usageRows.value.length : 0;
  const ok = await confirm.ask({
    title: off ? '停用取值' : '启用取值', target: `${cur.value?.name} · ${v.name}（${v.code}）`, tag: draft.value?.id ? `草稿 ${draft.value.id}` : '',
    fields: [{ label: '当前状态', value: v.status }, { label: cur.value?.countLabel ?? '记录数', value: v.count != null ? fmtInt(v.count) : '--' }],
    impact: isStaticReal() ? (off ? '停用后不再参与问数匹配，历史数据保留；使用影响将在发布评审中核对。' : cur.value?.object ? '启用后可以参与问数筛选和拆分。' : '启用后可参与码表取值与说法匹配。') : off ? `停用后问数不再把它当作筛选候选，同义词随之失效；历史数据仍按原取值统计。本${cur.value?.kind}有 ${used} 项使用，发布前会出现在影响分析里。` : '启用后问数可以按它筛选和拆分。',
    okText: off ? '停用' : '启用', danger: off,
  });
  if (!ok || context !== staticContextKey() || selected !== cur.value?.id || !(canEdit.value || directEdit.value)) return;
  const next = off ? '停用' : '启用';
  const vrow = { key: v.key, op: (v.diff === '新增' ? 'add' : 'update') as 'add' | 'update', before: v.diff ? v.pub : { status: v.status }, after: { code: v.code, name: v.name, level: v.level, parent: v.parent, synonyms: [...v.synonyms], status: next, note: v.note }, type: '取值', field: `${v.name}（${v.code}）` };
  if (!(directEdit.value ? await applyDimension('values', [vrow], lock) : await cr.save('values', [vrow]))) return;
  if (!isStaticReal()) {
    if (!v.diff) v.pub = { status: v.status };
    v.status = off ? '停用' : '启用';
    v.diff = v.diff ?? '修改';
    touch();
  }
  message.success(directEdit.value ? `已${off ? '停用' : '启用'}` : `已${off ? '停用' : '启用'}，保存到草稿 ${draft.value?.id ?? ''}`);
}

// —— 同义词与问数映射 ——
interface Hit { item: string; itemName: string; value: string }
/** 全部维度和码表里，说法 → 取值（启用的取值名称、同义词、映射） */
const PHRASES = computed(() => {
  if (isStaticReal()) return new Map<string, Hit[]>();
  const m = new Map<string, Hit[]>();
  const add = (p: string, h: Hit) => { const a = m.get(p) ?? []; if (!a.some((x) => x.item === h.item && x.value === h.value)) a.push(h); m.set(p, a); };
  visible.value.forEach((d) => {
    d.values.filter((v) => live(v, ver.value) && v.status === '启用' && inView(v.draft)).forEach((v) => {
      add(v.name, { item: d.id, itemName: d.name, value: v.name });
      v.synonyms.forEach((s) => add(s, { item: d.id, itemName: d.name, value: v.name }));
    });
    d.mappings.filter((x) => inView(x.draft)).forEach((x) => x.targets.forEach((t) => add(x.phrase, { item: d.id, itemName: d.name, value: t })));
  });
  return m;
});
const hitsOf = (p: string) => PHRASES.value.get(p) ?? [];
type MapRow = DimMapping & { auto?: string; diffTag?: string };
const mapRows = computed<MapRow[]>(() => {
  const d = cur.value;
  if (!d) return [];
  const explicit = d.mappings.filter((m) => inView(m.draft) && (!ver.value || !m.diff));
  const seen = new Set(explicit.map((m) => m.phrase));
  const rows: MapRow[] = explicit.map((m) => ({ ...m, diffTag: isDraft.value ? m.diff : undefined }));
  valueRows.value.filter((v) => v.status === '启用').forEach((v) => {
    const add = (p: string, src: '取值同义词' | '取值名称') => {
      if (seen.has(p)) return;
      const others = hitsOf(p).filter((h) => !(h.item === d.id && h.value === v.name));
      if (src === '取值名称' && !others.length) return;
      seen.add(p);
      rows.push({ key: `${p}>${v.name}`, phrase: p, targets: [v.name], match: '精确', source: src, hits: isStaticReal() ? 0 : hitsFor(p), auto: others.map((h) => `${h.itemName} · ${h.value}`).join('、'), diffTag: v.diffTag });
    };
    add(v.name, '取值名称');
    v.synonyms.forEach((s) => add(s, '取值同义词'));
  });
  return rows.map((r) => {
    if (r.auto !== undefined || r.conflict) return r;
    const others = hitsOf(r.phrase).filter((h) => !(h.item === d.id && r.targets.includes(h.value)));
    return others.length ? { ...r, auto: others.map((h) => `${h.itemName} · ${h.value}`).join('、') } : r;
  });
});
const hitsFor = (p: string) => { let h = 0; for (const c of p) h = (h * 31 + c.charCodeAt(0)) % 997; return 20 + h * 3; };
const hitsText = (r: MapRow) => isStaticReal() && (r.auto !== undefined || r.hits == null) ? '—' : fmtInt(r.hits);
const conflictText = (r: MapRow & { conflictText?: string }) => r.conflictText ?? r.conflict ?? (r.auto ? `与 ${r.auto} 同名` : '');
const conf = computed({ get: () => q('conf') === '1', set: (v) => setQ({ conf: v ? '1' : undefined, vp: undefined }) });
const shownMaps = computed(() => (conf.value ? mapRows.value.filter((r) => conflictText(r)) : mapRows.value));
const conflictCount = computed(() => isStaticReal() ? Number(mapsPage.extra.value.conflictCount ?? 0) : mapRows.value.filter((r) => conflictText(r)).length);
const mapCols = [
  { title: '说法', key: 'phrase', width: 160 },
  { title: '匹配到', key: 'targets', width: 260 },
  { title: '匹配方式', dataIndex: 'match', width: 88 },
  { title: '来源', dataIndex: 'source', width: 104 },
  { title: '近 7 天命中', key: 'hits', width: 104, align: 'right' as const },
  { title: '歧义与处理', key: 'conflict' },
];

// 试一试：输入问句里的词，看会匹配到哪些取值
const tryOpen = shallowRef(Boolean(q('try')));
const tryText = ref(q('try'));
watch(() => route.query.try, (v) => { tryText.value = (v as string) || ''; if (v) tryOpen.value = true; });
const tryAll = computed({ get: () => q('all') === '1', set: (v) => setQ({ all: v ? '1' : undefined }) });
const mockTryResult = computed(() => {
  const p = tryText.value.trim();
  if (!p) return null;
  const inScope = (h: Hit) => tryAll.value || h.item === cur.value?.id;
  const exact = hitsOf(p).filter(inScope);
  const contains: Hit[] = [];
  if (p.length >= 2) {
    PHRASES.value.forEach((hs, k) => { if (k !== p && k.includes(p)) hs.filter(inScope).forEach((h) => { if (!contains.some((x) => x.item === h.item && x.value === h.value) && !exact.some((x) => x.item === h.item && x.value === h.value)) contains.push(h); }); });
  }
  const dims = tryAll.value ? visible.value : cur.value ? [cur.value] : [];
  const rule = [...(cur.value ? [cur.value] : []), ...dims].flatMap((d) => d.mappings).find((m) => m.phrase === p && inView(m.draft));
  // 跨维度：按维度归并命中，精确命中的维度排前面
  const byDim = new Map<string, { name: string; vals: string[] }>();
  [...exact, ...contains].forEach((h) => { const g = byDim.get(h.item) ?? { name: h.itemName, vals: [] }; if (!g.vals.includes(h.value)) g.vals.push(h.value); byDim.set(h.item, g); });
  const groups = [...byDim.entries()].sort(([a], [b]) => (a === 'org' ? -1 : b === 'org' ? 1 : 0))
    .map(([, g]) => `${g.name} › ${g.vals.slice(0, 2).join('、')}${g.vals.length > 2 ? ` 等 ${g.vals.length} 个` : ''}`);
  return { exact, contains: contains.slice(0, 6), more: Math.max(0, contains.length - 6), rule, groups, crossDim: tryAll.value && byDim.size > 1 };
});
const trialKey = computed(() => JSON.stringify([staticContextKey(), cur.value?.id, q('try'), tryAll.value, isDraft.value, draft.value?.id, cr.head.value?.lockVersion, cr.loading.value, cr.error.value]));
const realTrial = ref<DimensionMatchResult | null>(null), trialBusy = ref(false), trialError = ref(''), trialLoadedKey = ref('');
let trialSeq = 0;
async function loadTrial() {
  const seq = ++trialSeq, key = trialKey.value, text = q('try').trim();
  realTrial.value = null; trialError.value = ''; trialBusy.value = false; trialLoadedKey.value = key;
  if (!isStaticReal() || !text || !cur.value || (isDraft.value && (!cr.head.value || cr.loading.value || cr.error.value))) return;
  trialBusy.value = true;
  try {
    const result = await matchDimension({ text, dimension: cur.value?.id, all: tryAll.value, ...(isDraft.value ? { crId: draft.value?.id } : {}) });
    if (seq === trialSeq && key === trialKey.value) realTrial.value = result;
  } catch (e) { if (seq === trialSeq && key === trialKey.value) trialError.value = e instanceof Error ? e.message : String(e); }
  finally { if (seq === trialSeq && key === trialKey.value) trialBusy.value = false; }
}
watch(trialKey, loadTrial, { immediate: true });
const tryResult = computed(() => isStaticReal() ? (trialLoadedKey.value === trialKey.value && tryText.value.trim() === q('try').trim() ? realTrial.value : null) : mockTryResult.value);
const runTry = (v: string) => v.trim() === q('try') ? loadTrial() : setQ({ try: v.trim() || undefined });

// 新增同义词 / 映射（只在草稿里），实时提示重名
const mOpen = ref(false);
const mForm = reactive<{ phrase: string; targets: string[]; match: MapMatch; resolve: string }>({ phrase: '', targets: [], match: '精确', resolve: '' });
const inputHits = shallowRef<Record<string, Hit[]>>({});
const inputMatchError = ref('');
let inputSeq = 0;
let inputTimer: ReturnType<typeof setTimeout> | undefined;
watch(() => JSON.stringify([staticContextKey(), cur.value?.id, draft.value?.id, cr.head.value?.lockVersion, vOpen.value, mOpen.value, vForm.synonyms, mForm.phrase]), () => {
  const n = ++inputSeq, key = staticContextKey(), id = cur.value?.id;
  clearTimeout(inputTimer); inputHits.value = {}; inputMatchError.value = '';
  if (!isStaticReal() || !id || !vOpen.value && !mOpen.value) return;
  const phrases = [...new Set(vOpen.value ? vForm.synonyms : [mForm.phrase.trim()])].filter(Boolean);
  inputTimer = setTimeout(async () => {
    try {
      const results = await Promise.all(phrases.map(async (text) => [text, (await matchDimension({ text, dimension: id, all: true, ...(isDraft.value && draft.value ? { crId: draft.value.id } : {}) })).exact] as const));
      if (n === inputSeq && key === staticContextKey()) inputHits.value = Object.fromEntries(results);
    } catch (e) { if (n === inputSeq && key === staticContextKey()) inputMatchError.value = e instanceof Error ? e.message : String(e); }
  }, 250);
});
onBeforeUnmount(() => { ++inputSeq; clearTimeout(inputTimer); });
const TARGET_OPTIONS = computed(() => valueRows.value.filter((v) => v.status === '启用').map((v) => ({ value: v.name, label: `${v.name}（${v.code}）` })));
const mHits = computed(() => (mForm.phrase.trim() ? (isStaticReal() ? inputHits.value[mForm.phrase.trim()] ?? [] : hitsOf(mForm.phrase.trim())).filter((h) => !(h.item === cur.value?.id && mForm.targets.includes(h.value))) : []));
const openMap = async () => { if (directEdit.value) { mapLock.value = await captureVersion(); if (mapLock.value === undefined) return; } Object.assign(mForm, { phrase: '', targets: [], match: '精确', resolve: '' }); mapContext.value = JSON.stringify([staticContextKey(), cur.value?.id]); mOpen.value = true; };
async function saveMap() {
  const p = mForm.phrase.trim();
  if (!p || !mForm.targets.length || mSaving.value) return;
  if (mapContext.value !== JSON.stringify([staticContextKey(), cur.value?.id]) || (isStaticReal() && !directEdit.value)) { message.error('对象或身份已切换，请重新打开编辑'); return; }
  const others = mHits.value.map((h) => `${h.itemName} · ${h.value}`).join('、');
  // real：mappings 段，新增说法一行（key = 说法>取值）
  const after = { phrase: p, targets: [...mForm.targets], match: mForm.targets.length > 1 ? '多值' : mForm.match, resolve: mForm.resolve || undefined };
  const rows = [{ key: `${p}>${mForm.targets.join('|')}`, op: 'add' as const, after, type: '说法', field: p, afterText: mForm.targets.join('、') }];
  mSaving.value = true;
  let saved: boolean;
  try { saved = directEdit.value ? await applyDimension('mappings', rows, mapLock.value) : await cr.save('mappings', rows); }
  finally { mSaving.value = false; }
  if (!saved) return;
  if (!isStaticReal()) {
    (cur.value?.mappings ?? []).unshift({
      key: `${p}>${mForm.targets.join('|')}`, phrase: p, targets: [...mForm.targets], match: mForm.targets.length > 1 ? '多值' : mForm.match, source: '业务知识', hits: 0,
      conflict: others ? `与 ${others} 同名` : undefined, resolve: mForm.resolve || undefined, draft: draft.value?.id, diff: '新增',
    });
    touch();
  }
  mOpen.value = false; vp.value = 1;
  message.success(directEdit.value ? '已保存并生效' : `已保存到草稿 ${draft.value?.id ?? ''}`);
}

// —— 定义：问数设置在草稿里可编辑 ——
const editing = ref(false);
const form = reactive<DimQa & { desc: string }>({ defaultLevel: '', unspecified: '', nullAs: '', sort: '', note: '', desc: '' });
const snap = ref('');
async function beginEdit() {
  if (!cur.value) return;
  if (directEdit.value) { qaLock.value = await captureVersion(); if (qaLock.value === undefined) return; }
  const blank: DimQa & { desc: string } = { defaultLevel: '', unspecified: '', nullAs: '', sort: '', note: '', desc: '' };
  const qa = cur.value.qa ?? {};
  (Object.keys(blank) as (keyof typeof blank)[]).forEach((k) => {
    const v = k === 'desc' ? cur.value!.desc : qa[k as keyof DimQa];
    form[k] = typeof v === 'string' ? v : '';
  });
  snap.value = JSON.stringify(form); editing.value = true;
}
const dirty = computed(() => editing.value && JSON.stringify(form) !== snap.value);
const guard = useUnsavedGuard(dirty);
/** 问数设置字段 → 改动列表「字段」列 */
const QA_LABEL: Record<keyof typeof form, string> = { defaultLevel: '默认层级', unspecified: '未指定时', nullAs: '空值显示为', sort: '排序', note: '问数说明', desc: '说明' };
async function save() {
  const was = JSON.parse(snap.value) as typeof form;
  const changes = (Object.keys(QA_LABEL) as (keyof typeof form)[])
    .filter((k) => form[k] !== was[k])
    .map((k) => ({ key: k, op: 'update' as const, before: was[k], after: form[k], type: '问数设置', field: QA_LABEL[k] }));
  if (directEdit.value) { if (!(await applyDimension('qa', changes, qaLock.value))) return; }
  else if (!(await cr.save('qa', changes))) return;
  if (!isStaticReal()) {
    const { desc, ...rest } = form;
    Object.assign(cur.value!.qa, rest);
    if (cur.value) cur.value.desc = desc;
  }
  editing.value = false;
  if (!isStaticReal()) touch();
  message.success(directEdit.value ? '已保存并生效' : `已保存到草稿 ${draft.value?.id ?? ''}`);
}
const cancelEdit = () => guard(() => { editing.value = false; });
const LEVEL_OPTIONS = computed(() => levels.value.map((l) => ({ value: l.name, label: l.name })));

const DEF_ITEMS = computed(() => {
  const d = cur.value;
  if (!d) return [];
  return [
    { k: '取值来源', v: d.valueSrc }, { k: '同步说明', v: d.sync },
    { k: '物理字段', v: before.value?.column ?? d.column, num: true }, { k: '负责人', v: d.owner },
    { k: '分组', v: GROUP_LABELS[d.group] ?? (d.group || '未分组') },
  ];
});
const levelCols = [
  { title: '层级名称', key: 'name', width: 200 },
  { title: '来源说明', dataIndex: 'source', width: 260 },
  { title: '取值数', key: 'count', width: 100, align: 'right' as const },
  { title: '说明', key: 'note' },
];
const CHECKS = computed(() => {
  const rows: { code: string; name: string; result: '通过' | '警告' | '阻断'; note: string }[] = [];
  const vals = valueRows.value;
  const dupCode = vals.find((v, i) => vals.findIndex((x) => x.level === v.level && x.code === v.code) !== i);
  rows.push(dupCode ? { code: 'V5', name: '取值唯一', result: '阻断', note: `编码 ${dupCode.code} 重复` } : { code: 'V5', name: '取值唯一', result: '通过', note: `${vals.length} 个取值，同一层级编码和名称不重复` });
  rows.push(cur.value?.kind === '码表' || (isStaticReal() && !cur.value?.object)
    ? { code: 'V6', name: '默认层级', result: '通过', note: '枚举字典按取值和说法匹配，无需默认层级' }
    : !levels.value.length
      ? { code: 'V6', name: '默认层级', result: '通过', note: '单层维度，无需默认层级' }
      : levels.value.some((l) => l.name === qa.value.defaultLevel)
        ? { code: 'V6', name: '默认层级', result: '通过', note: `问数未指明层级时按“${qa.value.defaultLevel}”` }
        : { code: 'V6', name: '默认层级', result: '阻断', note: '默认层级不在层级里' });
  rows.push(isStaticReal() && mapsPage.extra.value.conflictCount === undefined ? { code: 'V9', name: '同义词歧义', result: '警告', note: '尚未取得说法检查结果' } : conflictCount.value ? { code: 'V9', name: '同义词歧义', result: '警告', note: `${conflictCount.value} 个说法有歧义，已写处理方式的不阻断发布` } : { code: 'V9', name: '同义词歧义', result: '通过', note: '没有重名的说法' });
  const off = vals.filter((v) => v.status === '停用' && (v.count ?? 0) > 0);
  rows.push(off.length ? { code: 'V12', name: '停用取值', result: '警告', note: `${off.map((v) => v.name).join('、')} 已停用但仍有数据` } : { code: 'V12', name: '停用取值', result: '通过', note: '停用的取值没有当前数据' });
  return rows;
});
const checkClass = (r: string) => (r === '阻断' ? 'c-error' : r === '警告' ? 'c-warning' : 'c-3');
const checksSummary = computed(() => {
  const blocked = CHECKS.value.filter((c) => c.result === '阻断').length;
  const warned = CHECKS.value.filter((c) => c.result === '警告').length;
  if (blocked) return { text: `${blocked} 项阻断${warned ? ` · ${warned} 项警告` : ''}`, cls: 'c-error' };
  if (warned) return { text: `${warned} 项提示`, cls: 'c-warning' };
  return { text: `全部通过 (${CHECKS.value.length})`, cls: 'c-2' };
});

// —— 使用情况 ——
const up = ref(1);
const hp = ref(1);
watch(() => cur.value?.id, () => { up.value = 1; });
const savedDraft = () => isDraft.value && draft.value ? { crId: draft.value.id } : {};
const valueViewport = ref<HTMLElement | null>(null);
const mapViewport = ref<HTMLElement | null>(null);
const usageViewport = ref<HTMLElement | null>(null);
const { size: valueSize } = useAdaptivePageSize({ container: valueViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 });
watch(valueSize, () => { vp.value = 1; });
const valuesPage = useStaticPage<Row>(() => targetId() ? `/dimensions/${encodeURIComponent(targetId())}/values` : '', () => ({ level: lv.value, q: vq.value, status: vs.value, ...savedDraft() }), vp, valueSize, () => tab.value === 'values');
const { size: mapSize } = useAdaptivePageSize({ container: mapViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 });
watch(mapSize, () => { vp.value = 1; });
const mapsPage = useStaticPage<MapRow>(() => targetId() ? `/dimensions/${encodeURIComponent(targetId())}/mappings` : '', () => ({ conflict: conf.value, ...savedDraft() }), vp, mapSize, () => tab.value === 'synonyms' || tab.value === 'def');
const { size: usageSize } = useAdaptivePageSize({ container: usageViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 });
watch(usageSize, () => { up.value = 1; });
const usagePage = useStaticPage<DimUsage>(() => targetId() ? `/dimensions/${encodeURIComponent(targetId())}/usage` : '', () => ({}), up, usageSize, () => tab.value === 'usage' && !newTarget.value);
const valuePageRows = computed(() => valuesPage.items.value.map((row) => ({ ...row, diffTag: row.diffTag ?? row.diff })));
const mapPageRows = computed(() => mapsPage.items.value.map((row) => ({ ...row, diffTag: row.diffTag ?? row.diff })));
const usageState = computed(() => newTarget.value ? 'unpublished' : usagePage.loading.value ? 'loading' : usagePage.error.value ? 'error' : 'ready');
const usageError = usagePage.error;
const loadUsage = usagePage.reload;
const usageRows = computed(() => isStaticReal() ? usagePage.items.value : (cur.value ? [...metricUsage(cur.value), ...cur.value.usage] : []));
const usageCols = [{ title: '类型', dataIndex: 'type', width: 96 }, { title: '名称', key: 'name', width: 320 }, { title: '使用方式', dataIndex: 'note' }];
const usageSummary = computed(() => {
  if (isStaticReal()) return `共 ${usagePage.total.value} 项使用`;
  const m = new Map<string, number>();
  usageRows.value.forEach((u) => m.set(u.type, (m.get(u.type) ?? 0) + 1));
  return [...m].map(([k, v]) => `${k} ${v}`).join(' · ');
});
const levelText = (d: DimItem) => (d.levelsBefore && ver.value && ver.value < d.levelsBefore.ver ? d.levelsBefore.levels : d.levels).map((l) => l.name).join(' › ');
const hasDraft = (d: DimItem) => !readonly.value && (d.values ?? []).some((v) => v.draft) ;

watch([baseline, cr.items, cr.head, isDraft, cr.loading], () => {
  if (!isStaticReal()) return;
  const base = structuredClone(baseline.value);
  const target = cr.head.value?.targets.find((t) => t.kind === 'dimension' && t.id === targetId());
  if (target?.isNew && !base.some((d) => d.id === target.id)) base.push({ id: target.id, name: target.name ?? '', api: target.id, kind: '维度', group: '', status: '草稿', owner: cr.head.value!.owner, object: '', objectName: '', attr: '', column: '', valueSrc: '', sync: '', desc: '', levels: [], qa: { defaultLevel: '', unspecified: '', nullAs: '', sort: '', note: '' }, values: [], mappings: [], metricDims: [], usage: [], history: [], since: '' });
  const item = base.find((d) => d.id === targetId());
  if (item && isDraft.value) {
    const rows = cr.items.value;
    Object.assign(item, draftFields(rows, 'def'));
    const { desc, ...settings } = draftFields(rows, 'qa');
    Object.assign(item.qa, settings);
    if (desc !== undefined) item.desc = String(desc);
    item.values = draftRows(item.values, rows, 'values', (v) => v.key, (r, v) => ({ ...v, ...(r.after as DimValue), key: r.key, draft: r.op === 'add' ? draft.value?.id : undefined, diff: r.op === 'add' ? '新增' : '修改', pub: v }));
    item.mappings = draftRows(item.mappings, rows, 'mappings', (m) => m.key, (r, m) => ({ ...m, ...(r.after as DimMapping), source: m?.source ?? '业务知识', hits: m?.hits ?? 0, key: r.key, draft: r.op === 'add' ? draft.value?.id : undefined, diff: r.op === 'add' ? '新增' : '修改' }));
  }
  items.splice(0, items.length, ...base);
});

let definitionSeq = 0;
const definitionError = ref('');
async function loadDefinition() {
  const n = ++definitionSeq, key = staticContextKey(), id = activeId.value;
  definitionError.value = '';
  if (!isStaticReal() || !id || newTarget.value
    || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))) return;
  try {
    const data = await fetchStaticDetail<DimItem>(`/dimensions/${encodeURIComponent(id)}`, { full: true });
    if (n !== definitionSeq || key !== staticContextKey() || id !== activeId.value) return;
    baseline.value = [...baseline.value.filter((d) => d.id !== id), data];
  } catch (e) { if (n === definitionSeq && key === staticContextKey() && id !== '' && id === activeId.value && !newTarget.value) definitionError.value = e instanceof Error ? e.message : String(e); }
}
watch(() => JSON.stringify([activeId.value, staticContextKey(), route.query.view,
  draft.value?.id, cr.loading.value, cr.error.value, newTarget.value]), loadDefinition, { immediate: true });
watch(cr.items, () => { if (isStaticReal()) { void valuesPage.reload(); void mapsPage.reload(); } });
onBeforeUnmount(() => { ++definitionSeq; });

const catalogColumns = [
  { title: '名称', key: 'name', ellipsis: true },
  { title: '类型', key: 'kind', width: 120 },
  { title: '来源对象', key: 'object', width: 180, ellipsis: true },
  { title: '分组', key: 'group', width: 140 },
  { title: '状态', key: 'status', width: 140 },
];
const statusTone = (s?: string) =>
  !s || s === '已发布' ? 'normal' : s.startsWith('草稿') ? 'draft' : s === '已驳回' ? 'error' : 'warning';
const shownDimStatus = (d: DimItem) => hasDraft(d) ? '草稿中' : (d.status || '已发布');

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'def', label: '定义与层级' },
  { key: 'values', label: cur.value?.kind === '码表' ? '取值字典' : '取值' },
  { key: 'synonyms', label: '同义词与映射' },
  { key: 'usage', label: '使用情况' },
]);

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'qa', label: isStaticReal() && !cur.value?.object ? '编辑匹配设置' : '编辑问数设置', disabled: !(directEdit.value || canEdit.value), tip: editTip.value },
  { key: 'try', label: '问数匹配试测' },
  { key: 'checks', label: `发布校验（${checksSummary.value.text}）` },
  { key: 'copy', label: '复制调用标识', disabled: !cur.value?.api },
  ...(isStaticReal() && !newTarget.value ? [{ key: 'delete', label: `删除${cur.value?.kind || '定义'}`, danger: true, disabled: readonly.value || deleting.value, tip: reason.value }] : []),
]);

async function copyIdentifier() {
  if (!cur.value?.api) return;
  try {
    await navigator.clipboard?.writeText(cur.value.api);
    message.success('已复制调用标识');
  } catch {
    message.info(`调用标识：${cur.value.api}`);
  }
}

function onMoreSelect(key: string) {
  if (key === 'qa') { void beginEdit(); return; }
  if (key === 'try') { tryOpen.value = true; return; }
  if (key === 'checks') { checksOpen.value = true; return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete') { void deleteCurrent(); }
}

useAssistantCurrentDefinition(() => cur.value?.kind === '码表' ? 'dictionary' : 'dimension', () => activeId.value, () => readonly.value || definitionOpen.value || editing.value || vOpen.value || mOpen.value || isDraft.value);
</script>

<template>
  <!-- 第 3 级：新建 / 编辑维度或字典子界面 -->
  <DefinitionEditor :assistant-draft="newDefinition ? assistantDraft : undefined" v-model:open="definitionOpen" kind="dimension"
    :initial-kind="definitionKind" :target-id="newDefinition ? undefined : cur?.id" :cr-id="newDefinition || !isDraft ? undefined : draft?.id"
    :new-target="!!cr.head.value?.targets.find((t) => t.kind === 'dimension' && t.id === cur?.id)?.isNew"
    :back-label="newDefinition || !activeId ? '返回维度与字典' : '返回详情'" @saved="definitionSaved" />

  <template v-if="!definitionOpen">
    <Teleport v-if="extraMounted && !editing" to="#page-extra">
      <a-tooltip :title="readonly ? reason : ''">
        <a-button :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '码表')">新建枚举字典</a-button>
      </a-tooltip>
      <a-tooltip :title="readonly ? reason : ''">
        <a-button :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '维度')">新建分析维度</a-button>
      </a-tooltip>
    </Teleport>

    <!-- 第 1 级：维度与字典目录（仅 ?mode=list 或空库时展示） -->
    <CatalogPage v-if="listMode || !activeId" title="维度与字典">
      <template #filters>
        <a-select v-model:value="kind" :options="KIND_OPTIONS" class="dm-kind-sel" />
        <a-select v-if="GROUP_OPTIONS.length > 1" v-model:value="grp" :options="GROUP_OPTIONS" class="dm-group-sel" />
        <a-input-search v-model:value="kw" placeholder="搜索名称、对象或取值..." allow-clear class="dm-search-input" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pick(activeId)">返回详情</a-button>
        <a-tooltip :title="readonly ? reason : ''">
          <a-button :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '码表')">新建枚举字典</a-button>
        </a-tooltip>
        <a-tooltip :title="readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '维度')">新建分析维度</a-button>
        </a-tooltip>
      </template>

      <a-alert v-if="dimensionPage.error.value" type="error" :message="dimensionPage.error.value" show-icon class="dm-inline-alert" />
      <a-table :columns="catalogColumns" :data-source="list" :loading="dimensionPage.loading.value" :pagination="false" row-key="id" size="middle"
        :custom-row="catalogRowProps">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="dm-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'kind'"><span class="c-2">{{ record.kind === '码表' ? '枚举字典' : '分析维度' }}</span></template>
          <template v-else-if="column.key === 'object'"><span class="c-2">{{ record.objectName || (record.kind === '码表' ? '独立字典' : '—') }}</span></template>
          <template v-else-if="column.key === 'group'"><span class="c-2">{{ GROUP_LABELS[record.group] ?? (record.group || '—') }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(shownDimStatus(record))" :text="shownDimStatus(record)" /></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="lpage" v-model:size="LPAGE" :total="listTotal" unit="项" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 3 级：编辑问数/匹配设置子界面 -->
    <SubPage v-else-if="editing && cur" :title="`编辑${isStaticReal() && !cur.object ? '匹配设置' : '问数设置'} · ${cur.name}`" back-label="返回详情"
      :dirty="dirty" :can-save="dirty" :save-text="directEdit ? '保存并生效' : '保存到草稿'" @back="cancelEdit" @cancel="cancelEdit" @save="save">
      <div class="dm-sub-wrap">
        <a-form layout="vertical" class="dm-qa-form">
          <div class="dm-grid">
            <a-form-item v-if="cur.kind !== '码表'" label="默认层级"><a-select v-model:value="form.defaultLevel" :options="LEVEL_OPTIONS" allow-clear placeholder="选择默认统计层级" /></a-form-item>
            <a-form-item v-if="cur.kind !== '码表'" label="未指明层级时的说明"><a-input v-model:value="form.unspecified" /></a-form-item>
            <a-form-item label="空值显示为"><a-input v-model:value="form.nullAs" placeholder="例如：未填写" /></a-form-item>
            <a-form-item label="默认排序"><a-input v-model:value="form.sort" /></a-form-item>
          </div>
          <a-form-item label="问数补充说明"><a-textarea v-model:value="form.note" :auto-size="{ minRows: 2, maxRows: 4 }" /></a-form-item>
          <a-form-item label="业务说明"><a-textarea v-model:value="form.desc" :auto-size="{ minRows: 2, maxRows: 4 }" /></a-form-item>
        </a-form>
      </div>
    </SubPage>

    <!-- 第 2 级：维度 / 字典详情（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="tab" :title="cur?.name || activeId" :tabs="detailTabs" :seed="cur?.kind || activeId">
      <template v-if="isDraft && draft && (!isStaticReal() || cr.head.value?.status === '草稿')" #banner>
        <DraftBanner :draft="draft" @submit="cr.submit" @discard="cr.discard" />
      </template>

      <template #switcher>
        <EntitySwitcher
          :current-name="cur?.name || activeId"
          :active-id="activeId"
          :current-group="cur?.kind === '码表' ? '枚举字典' : '分析维度'"
          :items="switcherItems"
          :loading="dimensionPage.loading.value"
          :total="listTotal"
          :page="lpage"
          :size="LPAGE"
          :kw="kw"
          :group-filter="kind"
          :group-options="[{ value: 'all', label: '全部' }, { value: '维度', label: '分析维度' }, { value: '码表', label: '枚举字典' }]"
          search-placeholder="搜索维度或字典..."
          empty-text="没有匹配的定义"
          aria-label="切换维度或字典"
          unit="项"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:group-filter="kind = $event"
          @update:page="lpage = $event"
          @update:size="LPAGE = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button size="small" :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '码表')">新建字典</a-button>
            <a-button type="primary" size="small" :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '维度')">新建维度</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template #status>
        <span v-if="cur" class="dm-kind-chip">{{ cur.kind === '码表' ? '枚举字典' : '分析维度' }}</span>
        <StatusDot v-if="cur" :tone="statusTone(shownDimStatus(cur))" :text="shownDimStatus(cur)" />
      </template>

      <template #actions>
        <a-button @click="tryOpen = true">匹配试测</a-button>
        <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly" @click="openDefinition()">编辑定义</a-button>
        </a-tooltip>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="curDesc" #description>
        <p class="dm-hero-desc">{{ curDesc }}</p>
      </template>

      <template v-if="cur" #meta>
        <div class="dm-fact-bar">
          <span><span class="dm-fact-label">类型：</span><span class="dm-fact-val">{{ cur.kind === '码表' ? '枚举字典' : '分析维度' }}</span></span>
          <span>
            <span class="dm-fact-label">来源对象：</span>
            <ObjRef v-if="cur.object" kind="object-type" :id="cur.object">{{ cur.objectName }}</ObjRef>
            <span v-else class="dm-fact-val">{{ cur.kind === '码表' ? '独立枚举字典' : '未绑定' }}</span>
          </span>
          <span v-if="curAttr"><span class="dm-fact-label">来源属性：</span><span class="dm-fact-val">{{ curAttr }}</span></span>
          <span v-if="cur.owner"><span class="dm-fact-label">负责人：</span><span class="dm-fact-val">{{ cur.owner }}</span></span>
        </div>
      </template>

      <template #toolbar>
        <template v-if="tab === 'values'">
          <a-select v-if="multiLevel" v-model:value="lv" :options="LV_OPTIONS" class="dm-bar-sel" />
          <a-select v-model:value="vs" :options="VS_OPTIONS" class="dm-bar-sel" />
          <a-input-search v-model:value="vq" placeholder="搜索名称或同义词..." allow-clear class="dm-bar-search" />
          <a-tooltip :title="editTip">
            <a-button :disabled="!(directEdit || (!isStaticReal() && canEdit))" @click="openValue()">新增取值</a-button>
          </a-tooltip>
        </template>
        <template v-else-if="tab === 'synonyms'">
          <a-checkbox v-model:checked="conf">只看有歧义{{ conflictCount ? `（${conflictCount}）` : '' }}</a-checkbox>
          <a-tooltip :title="editTip">
            <a-button :disabled="!(directEdit || (!isStaticReal() && canEdit))" @click="openMap">新增说法</a-button>
          </a-tooltip>
        </template>
      </template>

      <a-alert v-if="definitionError" type="error" :message="definitionError" show-icon class="dm-inline-alert" />

      <div v-if="!cur" class="dm-empty-pad c-3">正在读取定义…</div>

      <!-- 定义与层级 -->
      <div v-else-if="tab === 'def'" class="dm-def-pane">
        <section class="dm-section">
          <div class="dm-section-head">
            <h3 class="dm-h3">来源与{{ isStaticReal() && !cur.object ? '匹配' : '问数' }}设置</h3>
            <a-tooltip :title="editTip">
              <a-button size="small" :disabled="!(directEdit || canEdit)" @click="beginEdit">编辑{{ isStaticReal() && !cur.object ? '匹配设置' : '问数设置' }}</a-button>
            </a-tooltip>
          </div>
          <dl class="dm-kv-grid">
            <div v-for="d in DEF_ITEMS" :key="d.k" class="dm-kv-row">
              <dt>{{ d.k }}</dt><dd :class="{ num: d.num }" :title="d.v">{{ d.v || '—' }}</dd>
            </div>
            <div v-if="cur.kind !== '码表'" class="dm-kv-row"><dt>默认层级</dt><dd>{{ qa.defaultLevel || '—' }}</dd></div>
            <div v-if="cur.kind !== '码表'" class="dm-kv-row"><dt>未指明层级</dt><dd>{{ qa.unspecified || '—' }}</dd></div>
            <div class="dm-kv-row"><dt>空值显示为</dt><dd>{{ qa.nullAs || '—' }}</dd></div>
            <div class="dm-kv-row"><dt>默认排序</dt><dd>{{ qa.sort || '—' }}</dd></div>
            <div class="dm-kv-row dm-kv-wide"><dt>补充说明</dt><dd>{{ qa.note || '—' }}</dd></div>
            <div class="dm-kv-row">
              <dt>调用标识</dt>
              <dd class="dm-code-cell">
                <code class="num">{{ cur.api || '—' }}</code>
                <button v-if="cur.api" type="button" class="ui-text-btn" @click="copyIdentifier">复制</button>
              </dd>
            </div>
          </dl>
        </section>

        <section v-if="cur.kind !== '码表' && levels.length" class="dm-section">
          <h3 class="dm-h3">层级结构</h3>
          <a-table :columns="levelCols" :data-source="levels" :pagination="false" size="middle" row-key="api">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <span class="dm-row-title">{{ record.name }}</span>
                <span v-if="record.name === qa.defaultLevel" class="dm-default-flag">默认层级</span>
              </template>
              <template v-else-if="column.key === 'count'"><span class="num">{{ record.count != null ? fmtInt(record.count) : '—' }}</span></template>
              <template v-else-if="column.key === 'note'"><span class="c-2">{{ record.note || '—' }}</span></template>
            </template>
          </a-table>
        </section>
      </div>

      <!-- 取值 -->
      <div v-else-if="tab === 'values'" class="dm-tab-pane">
        <a-alert v-if="valuesPage.error.value" type="error" :message="valuesPage.error.value" show-icon class="dm-inline-alert" />
        <div ref="valueViewport" class="paged-scroll">
          <a-table :columns="fitColumns(valueCols)" :data-source="isStaticReal() ? valuePageRows : shownValues.slice((vp - 1) * valueSize, vp * valueSize)" :loading="valuesPage.loading.value" :pagination="false" size="middle" row-key="key" table-layout="fixed" class="dm-table">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <ObjRef v-if="record.ref" :kind="record.ref.kind" :id="record.ref.id">{{ record.name }}</ObjRef>
                <span v-else :class="record.status === '停用' ? 'c-3' : 'dm-row-title'">{{ record.name }}</span>
              </template>
              <template v-else-if="column.key === 'parent'"><span class="c-2">{{ record.parent || '—' }}</span></template>
              <template v-else-if="column.key === 'synonyms'">
                <span v-if="record.synonyms.length" class="c-2 dm-ell1" :title="record.synonyms.join('、')">{{ record.synonyms.join('、') }}</span>
                <span v-else class="c-3">—</span>
              </template>
              <template v-else-if="column.key === 'count'"><span class="num">{{ record.count != null ? fmtInt(record.count) : '—' }}</span></template>
              <template v-else-if="column.key === 'status'"><StatusDot :tone="record.status === '停用' ? 'warning' : 'normal'" :text="record.status" /></template>
              <template v-else-if="column.key === 'note'">
                <span class="c-2 dm-ell1" :title="[record.src, record.note].filter(Boolean).join(' · ')">{{ [record.src, record.note].filter(Boolean).join(' · ') || '—' }}</span>
              </template>
              <template v-else-if="column.key === 'op'">
                <a-tooltip :title="editTip">
                  <a-space :size="12">
                    <button type="button" class="ui-text-btn" :disabled="!(directEdit || (!isStaticReal() && canEdit))" @click="(directEdit || (!isStaticReal() && canEdit)) && openValue(record)">编辑</button>
                    <button type="button" class="ui-text-btn" :disabled="!(directEdit || (!isStaticReal() && canEdit))" @click="(directEdit || (!isStaticReal() && canEdit)) && toggleValue(record)">{{ record.status === '启用' ? '停用' : '启用' }}</button>
                  </a-space>
                </a-tooltip>
              </template>
            </template>
          </a-table>
        </div>
      </div>

      <!-- 同义词与映射 -->
      <div v-else-if="tab === 'synonyms'" class="dm-tab-pane">
        <a-alert v-if="mapsPage.error.value" type="error" :message="mapsPage.error.value" show-icon class="dm-inline-alert" />
        <div ref="mapViewport" class="paged-scroll">
          <a-table :columns="fitColumns(mapCols)" :data-source="isStaticReal() ? mapPageRows : shownMaps.slice((vp - 1) * mapSize, vp * mapSize)" :loading="mapsPage.loading.value" :pagination="false" size="middle" row-key="key" table-layout="fixed" class="dm-table">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'phrase'"><span class="dm-row-title">{{ record.phrase }}</span></template>
              <template v-else-if="column.key === 'targets'">
                <span v-if="record.targets.length" class="c-2 dm-ell1" :title="record.targets.join('、')">{{ record.targets.join('、') }}</span>
                <span v-else class="c-3">未绑定取值</span>
              </template>
              <template v-else-if="column.key === 'hits'"><span class="num">{{ hitsText(record) }}</span></template>
              <template v-else-if="column.key === 'conflict'">
                <span v-if="conflictText(record) || record.resolve" class="dm-ell1" :title="[conflictText(record), record.resolve].filter(Boolean).join('；')">
                  <span v-if="conflictText(record)" class="c-warning">{{ conflictText(record) }}</span>
                  <span v-if="record.resolve" class="c-2">{{ conflictText(record) ? '；' : '' }}{{ record.resolve }}</span>
                </span>
                <span v-else class="c-3">—</span>
              </template>
            </template>
          </a-table>
        </div>
      </div>

      <!-- 使用情况 -->
      <div v-else-if="tab === 'usage'" class="dm-tab-pane">
        <a-alert v-if="isStaticReal() && usageError" type="error" :message="usageError" show-icon class="dm-inline-alert">
          <template #action><a-button size="small" @click="loadUsage">重试</a-button></template>
        </a-alert>
        <div ref="usageViewport" class="paged-scroll">
          <a-table :columns="fitColumns(usageCols)" :data-source="isStaticReal() ? usageRows : usageRows.slice((up - 1) * usageSize, up * usageSize)" :loading="isStaticReal() && usageState === 'loading'" :pagination="false" size="middle" :row-key="usageRowKey">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <ObjRef v-if="record.hover" :kind="record.hover.kind" :id="record.hover.id">{{ record.name }}</ObjRef>
                <span v-else class="c-1">{{ record.name }}</span>
              </template>
            </template>
          </a-table>
        </div>
      </div>

      <template v-if="cur && tab !== 'def'" #footer>
        <AppPagination v-if="tab === 'values'" v-model:page="vp" v-model:size="valueSize" :total="isStaticReal() ? valuesPage.total.value : shownValues.length" unit="条" :empty="false" />
        <AppPagination v-else-if="tab === 'synonyms'" v-model:page="vp" v-model:size="mapSize" :total="isStaticReal() ? mapsPage.total.value : shownMaps.length" unit="条" :empty="false" />
        <AppPagination v-else v-model:page="up" v-model:size="usageSize" :total="isStaticReal() ? usagePage.total.value : usageRows.length" unit="条" :empty="false" />
      </template>
    </DetailPage>
  </template>

  <StartChangeModal v-model:open="changeOpen" :target-name="cur ? cur.name : ''" @ok="start" />

  <!-- 单层轻量浮层（宽度 <= 560px） -->
  <a-modal v-model:open="vOpen" :title="vEdit ? `编辑取值 · ${vEdit.name}` : `新增取值 · ${cur?.name}`" :width="'min(560px, 94vw)'"
    :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="保存" :confirm-loading="vSaving" :closable="!vSaving" :mask-closable="false"
    :keyboard="!vSaving" :cancel-button-props="{ disabled: vSaving }" :ok-button-props="{ disabled: !!vErr }" @ok="saveValue">
    <a-form layout="vertical" :disabled="vSaving" class="dm-form">
      <a-form-item v-if="levels.length > 1" label="所属层级" required><a-select v-model:value="vForm.level" :options="LEVEL_OPTIONS" :disabled="!!vEdit" /></a-form-item>
      <a-form-item v-if="parentLevel" label="上级取值"><a-select v-model:value="vForm.parent" :options="PARENT_OPTIONS" show-search allow-clear :placeholder="`选择${parentLevel}`" /></a-form-item>
      <a-form-item v-if="needsValueCode" label="源数据编码" required><a-input v-model:value="vForm.code" :disabled="!!vEdit" placeholder="与物理源列中的编码一致" /></a-form-item>
      <a-form-item label="显示名称" required><a-input v-model:value="vForm.name" /></a-form-item>
      <a-form-item label="同义词"><a-select v-model:value="vForm.synonyms" mode="tags" :open="false" placeholder="输入后按回车添加" /></a-form-item>
      <a-form-item label="状态"><a-radio-group v-model:value="vForm.status"><a-radio value="启用">启用</a-radio><a-radio value="停用">停用</a-radio></a-radio-group></a-form-item>
      <a-form-item label="说明"><a-input v-model:value="vForm.note" /></a-form-item>
    </a-form>
    <div v-if="vErr" class="t-13 c-error">{{ vErr }}</div>
    <a-alert v-if="inputMatchError" type="warning" :message="inputMatchError" show-icon />
    <div v-for="c in synConflicts" :key="c" class="t-13 c-warning">{{ c }}，问数时可能产生歧义</div>
  </a-modal>

  <a-modal v-model:open="mOpen" :title="`新增说法 · ${cur?.name}`" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }"
    ok-text="保存" :confirm-loading="mSaving" :closable="!mSaving" :mask-closable="false" :keyboard="!mSaving"
    :cancel-button-props="{ disabled: mSaving }" :ok-button-props="{ disabled: !mForm.phrase.trim() || !mForm.targets.length }" @ok="saveMap">
    <a-alert v-if="inputMatchError" type="warning" :message="inputMatchError" show-icon />
    <a-form layout="vertical" :disabled="mSaving" class="dm-form">
      <a-form-item label="说法" required><a-input v-model:value="mForm.phrase" placeholder="提问中可能使用的说法" /></a-form-item>
      <a-form-item label="匹配取值" required><a-select v-model:value="mForm.targets" mode="multiple" :options="TARGET_OPTIONS" option-filter-prop="label" placeholder="选择对应的标准取值" /></a-form-item>
      <a-form-item label="匹配方式"><a-radio-group v-model:value="mForm.match"><a-radio value="精确">精确匹配</a-radio><a-radio value="包含">包含匹配</a-radio></a-radio-group></a-form-item>
      <a-form-item label="歧义处理说明"><a-input v-model:value="mForm.resolve" placeholder="存在同名说法时按什么口径解释" /></a-form-item>
    </a-form>
    <div v-if="mHits.length" class="t-13 c-warning">“{{ mForm.phrase.trim() }}”已对应 {{ mHits.map((h) => `${h.itemName} · ${h.value}`).join('、') }}，建议补充歧义处理说明</div>
  </a-modal>

  <a-drawer v-model:open="checksOpen" :title="cur ? `发布校验 · ${cur.name}` : '发布校验'" :width="'min(560px, 100vw)'">
    <div class="dm-check-list">
      <div v-for="c in CHECKS" :key="c.code" class="dm-check-row">
        <span class="dm-row-title dm-check-name">{{ c.name }}</span>
        <StatusDot :tone="c.result === '阻断' ? 'error' : c.result === '警告' ? 'warning' : 'normal'" :text="c.result" />
        <span class="c-2 dm-check-note">{{ c.note }}</span>
      </div>
    </div>
  </a-drawer>

  <a-drawer v-model:open="tryOpen" :title="cur ? `匹配试测 · ${cur.name}` : '匹配试测'" :width="'min(560px, 100vw)'" @close="tryAll && setQ({ try: undefined, all: undefined })">
    <div class="dm-try-box">
      <a-input-search v-model:value="tryText" placeholder="输入问句中的词，例如：华东、已发货" @search="runTry">
        <template #enterButton><a-button>匹配</a-button></template>
      </a-input-search>
      <a-checkbox v-model:checked="tryAll">在全部维度与字典中匹配</a-checkbox>
      <div class="dm-try-panel">
        <span v-if="isStaticReal() && trialBusy" class="c-3">正在匹配已保存定义…</span>
        <a-alert v-else-if="isStaticReal() && trialError" type="warning" show-icon :message="`匹配失败：${trialError}`" />
        <template v-else-if="tryResult">
          <div v-if="!tryResult.exact.length && !tryResult.contains.length" class="c-1">
            {{ tryAll ? '未匹配到取值，问数时会追问用户。' : `在“${cur?.name}”中未匹配到，可勾选跨全部维度与字典匹配。` }}
          </div>
          <div v-else-if="tryResult.crossDim" class="c-1">
            跨维度同名：命中 {{ tryResult.groups.length }} 个维度 · {{ tryResult.groups.join('；') }}
          </div>
          <div v-else class="dm-try-hits">
            <div v-if="tryResult.exact.length" class="c-1">精确命中：{{ tryResult.exact.map((h) => `${h.itemName} · ${h.value}`).join('、') }}</div>
            <div v-if="tryResult.contains.length" class="c-2">包含命中：{{ tryResult.contains.map((h) => `${h.itemName} · ${h.value}`).join('、') }}{{ tryResult.more ? ` 等 ${tryResult.contains.length + tryResult.more} 个` : '' }}</div>
            <div v-if="tryResult.exact.length + tryResult.contains.length > 1" class="c-warning">存在多值命中{{ tryResult.rule?.resolve ? `：${tryResult.rule.resolve}` : '，精确命中优先' }}</div>
          </div>
        </template>
        <div v-else class="c-3">输入说法后查看命中的维度取值。</div>
      </div>
    </div>
  </a-drawer>
</template>

<style scoped>
.dm-kind-sel { width: 132px; }
.dm-group-sel { width: 140px; }
.dm-search-input { width: 220px; }
.dm-bar-sel { width: 124px; }
.dm-bar-search { width: 210px; }
.dm-row-title { color: var(--text-1); font-weight: 500; }
.dm-kind-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
.dm-hero-desc { margin: 0 0 0 48px; color: var(--text-2); font-size: var(--font-body); line-height: 1.6; }
:deep(.dm-click-row) { cursor: pointer; }
.dm-inline-alert { margin: 12px 24px 0; }
.dm-empty-pad { padding: 20px 24px; }
.dm-title-desc { min-width: 0; max-width: 440px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.dm-draft-banner { margin-bottom: 8px; }
.dm-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.dm-fact-label { color: var(--text-3); }
.dm-fact-val { color: var(--text-2); }
.dm-def-pane { max-width: 1040px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.dm-section { padding: 10px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.dm-section:last-child { border-bottom: 0; }
.dm-section-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.dm-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.dm-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.dm-kv-row { display: grid; grid-template-columns: 100px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.dm-kv-wide { grid-column: 1 / -1; }
.dm-kv-row dt { margin: 0; color: var(--text-3); }
.dm-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dm-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.dm-default-flag { margin-left: 8px; font-size: var(--font-caption); color: var(--brand); }
html[data-chrome="navy"] .dm-default-flag { color: #93C5FD; }
.dm-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.dm-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.dm-table :deep(.ant-table-cell) { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.dm-ell1 { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.dm-sub-wrap { max-width: 880px; padding: 20px 24px 36px; }
.dm-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.dm-form :deep(.ant-form-item), .dm-qa-form :deep(.ant-form-item) { margin-bottom: 14px; }
.dm-check-list { display: flex; flex-direction: column; }
.dm-check-row { display: grid; grid-template-columns: 96px 76px minmax(0, 1fr); align-items: baseline; gap: 12px; padding: 10px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.dm-check-note { font-size: var(--font-secondary); }
.dm-try-box { display: flex; flex-direction: column; gap: 12px; }
.dm-try-panel { padding: 12px; border: var(--border); border-radius: var(--radius-panel); background: var(--surface-subtle, var(--g2)); font-size: var(--font-secondary); }
.dm-try-hits { display: flex; flex-direction: column; gap: 6px; }
@media (max-width: 900px) {
  .dm-title-desc { display: none; }
  .dm-def-pane, .dm-sub-wrap { padding: 12px 16px 28px; }
  .dm-kv-grid, .dm-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
