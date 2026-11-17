<script setup lang="ts">
/**
 * 维度与字典：左侧维度 / 码表列表，右侧详情（定义 / 取值 / 同义词与问数映射 / 使用情况）。
 * URL：?dim= 选中项，?tab= 页签，?k= 维度或码表，?g= 分组，?q= 搜索，?lv= / ?vq= / ?vs= / ?vp= 取值筛选和页码，
 *      ?conf=1 只看冲突，?try= 试一试的说法，?all=1 试一试在全部维度中匹配，?view=draft 草稿视图，?ver= 历史版本（只读）。
 * 草稿逻辑用公共的 useDraftView('dimension')：已发布只读，唯一入口“发起变更”；草稿里的改动用灰色“新增 / 修改”标出。
 */
import { computed, reactive, ref, shallowRef, watch, onBeforeUnmount } from 'vue';
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import ObjRef from '@/components/ObjRef.vue';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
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
const selectedId = computed(() => typeof route.query.dim === 'string' ? route.query.dim : firstId.value);
const items = reactive<DimItem[]>(baseline.value.map((d) => ({
  ...d, values: d.values.map((v) => ({ ...v, synonyms: [...v.synonyms] })), mappings: d.mappings.map((m) => ({ ...m })),
  qa: { ...d.qa },
})));
const ver = computed(() => (readonly.value ? app.viewVersion : null));
/** 在某个历史版本里是否有效：since ≤ 版本 < until */
const live = (x: { since?: string; until?: string }, v: string | null) => (!v ? !x.until : (!x.since || x.since <= v) && (!x.until || v < x.until));
const visible = computed(() => items.filter((d) => !ver.value || d.since <= ver.value));

// —— 列表筛选（写进 URL）——
const q = (k: string) => (route.query[k] as string) || '';
const setQ = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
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
const KIND_OPTIONS = [{ label: '全部', value: 'all' }, { label: '维度', value: '维度' }, { label: '字典', value: '码表' }];
const filtered = computed(() => visible.value.filter((d) =>
  (kind.value === 'all' || d.kind === kind.value) && (!grp.value || d.group === grp.value)
  && (!kw.value || d.name.includes(kw.value) || d.api.includes(kw.value) || d.objectName.includes(kw.value)
    || d.values.some((v) => v.name.includes(kw.value) || v.synonyms.includes(kw.value)))));
const lpage = ref(Number(q('lp')) || 1);
const listViewport = ref<HTMLElement | null>(null);
const { size: LPAGE } = useAdaptivePageSize({ container: listViewport, rowHeight: 36, rowSelector: '.side-list-item', reserve: 16, min: 1, max: 50, onSizeChange: () => { lpage.value = 1; } });
watch([kw, kind, grp], () => { lpage.value = 1; });
watch(lpage, (p) => { if (String(p) !== (q('lp') || '1')) setQ({ lp: p > 1 ? String(p) : undefined }); });
const dimensionPage = useStaticPage<DimItem & { valueCount?: number }>(() => '/dimensions', () => ({ q: kw.value, kind: kind.value, group: grp.value }), lpage, LPAGE);
watch(dimensionPage.items, (rows) => { if (isStaticReal() && !firstId.value && rows.length) firstId.value = rows[0].id; });
const list = computed(() => isStaticReal() ? dimensionPage.items.value : filtered.value.slice((lpage.value - 1) * LPAGE.value, lpage.value * LPAGE.value));
const listTotal = computed(() => isStaticReal() ? dimensionPage.total.value : filtered.value.length);
const cur = computed(() => isStaticReal() ? items.find((d) => d.id === selectedId.value) : visible.value.find((d) => d.id === route.query.dim) ?? filtered.value[0] ?? visible.value[0]);
watch(() => cur.value?.id, (id) => {
  if (isStaticReal() || !route.query.dim) return;
  const i = filtered.value.findIndex((d) => d.id === id);
  if (i >= 0) lpage.value = Math.floor(i / LPAGE.value) + 1;
}, { immediate: true });

const tab = computed({
  get: () => ['def', 'values', 'synonyms', 'usage'].includes(String(route.query.tab)) ? String(route.query.tab) : 'def',
  set: (v) => guard(() => { editing.value = false; setQ({ tab: v, vp: undefined }); }),
});
const pick = (id: string) => guard(() => {
  editing.value = false;
  checksOpen.value = false;
  levelsOpen.value = false;
  tryOpen.value = false;
  router.replace({ query: { ...route.query, dim: id, view: undefined, lv: undefined, vq: undefined, vs: undefined, vp: undefined, conf: undefined, drawer: undefined, drawer2: undefined } });
});

// —— 草稿（公共 useDraftView，kind = dimension）——
const targetId = () => isStaticReal() ? selectedId.value : cur.value?.id ?? '';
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
  { title: '层级', key: 'name', width: 160 }, { title: 'API 名', dataIndex: 'api', width: 140 },
  { title: '取自', dataIndex: 'source', width: 240 }, { title: '取值数', key: 'count', width: 96, align: 'right' as const }, { title: '说明', key: 'note' },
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
const usageRows = computed(() => isStaticReal() ? usagePage.items.value : [...metricUsage(cur.value!), ...cur.value!.usage]);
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
  const n = ++definitionSeq, key = staticContextKey(), id = selectedId.value;
  definitionError.value = '';
  if (!isStaticReal() || !id || newTarget.value
    || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))) return;
  try {
    const data = await fetchStaticDetail<DimItem>(`/dimensions/${encodeURIComponent(id)}`, { full: true });
    if (n !== definitionSeq || key !== staticContextKey() || id !== selectedId.value) return;
    baseline.value = [...baseline.value.filter((d) => d.id !== id), data];
  } catch (e) { if (n === definitionSeq && key === staticContextKey() && id === selectedId.value && !newTarget.value) definitionError.value = e instanceof Error ? e.message : String(e); }
}
watch(() => JSON.stringify([selectedId.value, staticContextKey(), route.query.view,
  draft.value?.id, cr.loading.value, cr.error.value, newTarget.value]), loadDefinition, { immediate: true });
watch(cr.items, () => { if (isStaticReal()) { void valuesPage.reload(); void mapsPage.reload(); } });
onBeforeUnmount(() => { ++definitionSeq; });

useAssistantCurrentDefinition(() => cur.value?.kind === '码表' ? 'dictionary' : 'dimension', () => selectedId.value, () => readonly.value || definitionOpen.value || editing.value || vOpen.value || mOpen.value || isDraft.value);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-tooltip :title="readonly ? reason : '枚举字典可关联对象属性或独立维护'">
      <a-button :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '码表')">新建枚举字典</a-button>
    </a-tooltip>
    <a-tooltip :title="readonly ? reason : '分析维度需先在对象类型里有对应属性'">
      <a-button type="primary" :disabled="readonly || !isStaticReal()" @click="openDefinition(true, '维度')">新建分析维度</a-button>
    </a-tooltip>
  </Teleport>

  <div class="dm">
    <div class="panel dm-list side-list">
      <div class="dm-filter">
        <a-input-search :value="kw" placeholder="搜索名称、API 名、对象或取值" allow-clear @change="(e: any) => (kw = e.target.value)" />
        <div class="dm-selects">
          <a-segmented v-model:value="kind" :options="KIND_OPTIONS" />
          <a-select v-if="GROUP_OPTIONS.length > 1" v-model:value="grp" :options="GROUP_OPTIONS" class="dm-sel" />
        </div>
      </div>
      <a-alert v-if="dimensionPage.error.value || definitionError" type="error" :message="dimensionPage.error.value || definitionError" show-icon />
      <ul ref="listViewport" class="dm-items side-list-items" :aria-busy="dimensionPage.loading.value">
        <li v-for="d in list" :key="d.id" class="side-list-li">
          <button type="button" class="side-list-item" :class="{ active: d.id === cur?.id }" :title="`${d.name} · ${d.kind === '维度' ? levelText(d) : d.attr} · ${isStaticReal() ? (d as any).valueCount ?? '—' : d.values.filter((v) => live(v, ver) && !v.draft).length} 个取值`" @click="pick(d.id)">
            <span class="dm-row side-list-row">
              <span class="t-14 dm-name dm-ell side-list-name">{{ d.name }}</span>
            </span>
          </button>
        </li>
      </ul>
      <div class="dm-foot side-list-foot">
        <AppPagination v-model:page="lpage" variant="simple" :total="listTotal" :size="LPAGE" unit="项" class="dm-pager" :empty="!dimensionPage.loading.value" empty-text="没有匹配的维度或码表" />
      </div>
    </div>

    <div v-if="cur" class="panel dm-detail">
      <DraftBanner v-if="isDraft && draft && (!isStaticReal() || cr.head.value?.status === '草稿')" :draft="draft"
        @submit="cr.submit" @discard="cr.discard" />
      <div class="dm-head">
        <span class="t-20 fw-600 c-1" :title="cur.name">{{ cur.name }}</span>
        <span class="dm-sp" />
        <a-button v-if="isStaticReal() && !newTarget" size="small" danger :disabled="readonly || deleting" :loading="deleting" @click="deleteCurrent">删除</a-button>
      </div>
      <a-tabs v-model:activeKey="tab" class="dm-tabs">
        <a-tab-pane key="def" tab="定义" />
        <a-tab-pane key="values" :tab="cur.kind === '码表' ? '取值字典' : '取值'" />
        <a-tab-pane key="synonyms" tab="同义词与问数映射" />
        <a-tab-pane key="usage" tab="使用情况" />
      </a-tabs>

      <!-- 定义 -->
      <div v-if="tab === 'def'" class="dm-body dm-def">
        <div class="dm-def-left">
          <a-descriptions :column="1" bordered size="small" class="dm-desc">
            <a-descriptions-item label="显示名">{{ cur.name }}</a-descriptions-item>
            <a-descriptions-item label="API 名"><span class="num">{{ cur.api }}</span></a-descriptions-item>
            <a-descriptions-item label="来源对象">
              <ObjRef v-if="cur.object" kind="object-type" :id="cur.object">{{ cur.objectName }}</ObjRef>
              <span v-else>{{ cur.kind === '码表' ? '独立枚举字典' : '未绑定对象' }}</span>
            </a-descriptions-item>
            <a-descriptions-item v-if="cur.kind !== '码表' || curAttr" label="来源属性">{{ curAttr || '--' }}</a-descriptions-item>
            <a-descriptions-item v-for="d in DEF_ITEMS" :key="d.k" :label="d.k"><span class="dm-read-value" :class="{ num: d.num }" :title="d.v">{{ d.v }}</span></a-descriptions-item>
            <a-descriptions-item label="说明"><span class="dm-read-value" :title="curDesc">{{ curDesc || '--' }}</span></a-descriptions-item>
          </a-descriptions>
          <template v-if="cur.kind !== '码表'">
            <div class="dm-check-trigger">
              <div class="dm-check-summary">
                <span class="t-14 fw-600 c-1 dm-nowrap">层级结构</span>
                <span class="t-12 c-2 dm-ell" :title="levels.length ? levels.map((l) => l.name).join(' › ') : '单层'">
                  {{ levels.length ? levels.map((l) => l.name).join(' › ') : '单层' }}
                </span>
                <a-tag v-if="levels.length > 1">{{ levels.length }} 级</a-tag>
              </div>
              <a-button v-if="levels.length" size="small" @click="levelsOpen = true">层级明细</a-button>
            </div>
            <div v-if="before?.footnote" class="t-12 c-3">{{ before.footnote }}</div>
            <div v-else-if="cur.id === 'org'" class="t-12 c-3">门店的“区域”（华东一区—五区）见“运营片区”；按行政省份统计见“行政区域”。</div>
          </template>
          <div v-else class="t-12 c-3 dm-dict-note">枚举字典按扁平取值与同义词映射维护，无层级下钻关系。</div>
        </div>
        <div class="dm-def-right">
          <div class="dm-sec t-14 fw-600 dm-sec-row">
            <span>{{ isStaticReal() && !cur.object ? '匹配设置' : '问数设置' }}</span>
            <a-space v-if="editing">
              <a-button size="small" @click="cancelEdit">取消</a-button>
              <a-button size="small" :disabled="!dirty" @click="save">{{ directEdit ? '保存并生效' : '保存到草稿' }}</a-button>
            </a-space>
            <a-space v-else><a-tooltip :title="editTip"><a-button size="small" :disabled="!(directEdit || canEdit)" @click="beginEdit">{{ isStaticReal() && !cur.object ? '编辑匹配设置' : '编辑问数设置' }}</a-button></a-tooltip><a-tooltip v-if="isStaticReal()" :title="readonly ? reason : ''"><a-button size="small" :disabled="readonly" @click="openDefinition()">编辑定义</a-button></a-tooltip></a-space>
          </div>
          <a-descriptions v-if="!editing" :column="1" bordered size="small" class="dm-desc">
            <a-descriptions-item v-if="cur.kind !== '码表'" label="默认层级">{{ qa.defaultLevel || '--' }}</a-descriptions-item>
            <a-descriptions-item v-if="cur.kind !== '码表'" label="未指明层级">{{ qa.unspecified || '--' }}</a-descriptions-item>
            <a-descriptions-item label="空值显示为">{{ qa.nullAs || '--' }}</a-descriptions-item>
            <a-descriptions-item label="排序">{{ qa.sort || '--' }}</a-descriptions-item>
            <a-descriptions-item label="补充说明">{{ qa.note || '--' }}</a-descriptions-item>
          </a-descriptions>
          <a-form v-else layout="horizontal" :label-col="{ style: { width: '96px' } }" class="dm-form">
            <a-form-item v-if="cur.kind !== '码表'" label="默认层级"><a-select v-model:value="form.defaultLevel" :options="LEVEL_OPTIONS" /></a-form-item>
            <a-form-item v-if="cur.kind !== '码表'" label="未指明层级"><a-input v-model:value="form.unspecified" /></a-form-item>
            <a-form-item label="空值显示为"><a-input v-model:value="form.nullAs" /></a-form-item>
            <a-form-item label="排序"><a-input v-model:value="form.sort" /></a-form-item>
            <a-form-item label="补充说明"><a-textarea v-model:value="form.note" :rows="2" /></a-form-item>
            <a-form-item label="说明"><a-textarea v-model:value="form.desc" :rows="2" /></a-form-item>
          </a-form>
          <div class="dm-check-trigger">
            <div class="dm-check-summary">
              <span class="t-14 fw-600 c-1">发布校验</span>
              <span class="t-12" :class="checksSummary.cls">{{ checksSummary.text }}</span>
            </div>
            <a-button size="small" @click="checksOpen = true">查看详情</a-button>
          </div>
        </div>
      </div>

      <!-- 取值 -->
      <div v-else-if="tab === 'values'" class="dm-body">
        <a-alert v-if="valuesPage.error.value" type="error" :message="valuesPage.error.value" show-icon />
        <div class="dm-bar">
          <a-select v-if="multiLevel" v-model:value="lv" :options="LV_OPTIONS" size="small" class="dm-bar-sel" />
          <a-input-search :value="vq" placeholder="搜索编码、名称或同义词" allow-clear size="small" class="dm-bar-search" @change="(e: any) => (vq = e.target.value)" />
          <a-select v-model:value="vs" :options="VS_OPTIONS" size="small" class="dm-bar-sel" />
          <span class="t-12 c-3">{{ valueSummary }}</span>
          <span class="dm-sp" />
          <a-tooltip :title="editTip"><a-button size="small" :disabled="!(directEdit || (!isStaticReal() && canEdit))" @click="openValue()">新增取值</a-button></a-tooltip>
        </div>
        <div ref="valueViewport" class="paged-scroll"><a-table :columns="fitColumns(valueCols)" :data-source="isStaticReal() ? valuePageRows : shownValues.slice((vp - 1) * valueSize, vp * valueSize)" :loading="valuesPage.loading.value" :pagination="false" size="small" row-key="key" table-layout="fixed" class="dm-table">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <ObjRef v-if="record.ref" :kind="record.ref.kind" :id="record.ref.id">{{ record.name }}</ObjRef>
              <span v-else :class="record.status === '停用' ? 'c-3' : 'c-1'">{{ record.name }}</span>
            </template>
            <template v-else-if="column.key === 'parent'"><span class="c-2">{{ record.parent || '--' }}</span></template>
            <template v-else-if="column.key === 'synonyms'">
              <span v-if="record.synonyms.length" class="c-2 dm-ell1" :title="record.synonyms.join('、')">{{ record.synonyms.join('、') }}</span>
              <span v-else class="c-3">--</span>
            </template>
            <template v-else-if="column.key === 'count'"><span class="num">{{ record.count != null ? fmtInt(record.count) : '--' }}</span></template>
            <template v-else-if="column.key === 'status'"><span :class="record.status === '停用' ? 'c-3' : 'c-1'">{{ record.status }}</span></template>
            <template v-else-if="column.key === 'note'">
              <span class="c-3 dm-ell1" :title="[record.src, record.note].filter(Boolean).join(' · ')">{{ [record.src, record.note].filter(Boolean).join(' · ') || '--' }}</span>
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
        </a-table></div>
        <AppPagination v-model:page="vp" variant="full" :total="isStaticReal() ? valuesPage.total.value : shownValues.length" v-model:size="valueSize" unit="条" :empty="false" />
        <div v-if="isDraft && cur.draftNote" class="t-12 c-3">{{ cur.draftNote }}。</div>
        <div class="t-12 c-3">{{ cur.valuesNote ? `${cur.valuesNote}。` : '' }}{{ cur.valueSrc ? `取值来自 ${cur.valueSrc}` : '取值由本体定义维护' }}；停用的取值不参与问数匹配，历史数据仍按原取值统计。</div>
      </div>

      <!-- 同义词与问数映射 -->
      <div v-else-if="tab === 'synonyms'" class="dm-body">
        <a-alert v-if="mapsPage.error.value" type="error" :message="mapsPage.error.value" show-icon />
        <div class="dm-bar">
          <span class="t-12 c-2">共 {{ isStaticReal() ? mapsPage.total.value : mapRows.length }} 个说法</span>
          <span v-if="conflictCount" class="t-12 c-warning" title="同一说法对应多个取值，按处理方式回答，没有处理方式时追问用户">{{ conflictCount }} 个有歧义</span>
          <a-checkbox v-model:checked="conf" class="t-12">只看有歧义的</a-checkbox>
          <span class="dm-sp" />
          <a-button size="small" @click="tryOpen = true">问数匹配试测</a-button>
          <a-tooltip :title="editTip"><a-button size="small" :disabled="!(directEdit || (!isStaticReal() && canEdit))" @click="openMap">新增说法</a-button></a-tooltip>
        </div>
        <div ref="mapViewport" class="paged-scroll"><a-table :columns="fitColumns(mapCols)" :data-source="isStaticReal() ? mapPageRows : shownMaps.slice((vp - 1) * mapSize, vp * mapSize)" :loading="mapsPage.loading.value" :pagination="false" size="small" row-key="key" table-layout="fixed" class="dm-table">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'phrase'">
              <span class="c-1">{{ record.phrase }}</span>
            </template>
            <template v-else-if="column.key === 'targets'">
              <span v-if="record.targets.length" class="c-2 dm-ell1" :title="record.targets.join('、')">{{ record.targets.join('、') }}</span>
              <span v-else class="c-1">没有对应取值</span>
            </template>
            <template v-else-if="column.key === 'hits'"><span class="num">{{ hitsText(record) }}</span></template>
            <template v-else-if="column.key === 'conflict'">
              <span v-if="conflictText(record) || record.resolve" class="dm-ell1" :title="[conflictText(record), record.resolve].filter(Boolean).join('；')">
                <span v-if="conflictText(record)" class="c-1">{{ conflictText(record) }}</span>
                <span v-if="record.resolve" class="c-3">{{ conflictText(record) ? '；' : '' }}{{ record.resolve }}</span>
              </span>
              <span v-else class="c-3">--</span>
            </template>
          </template>
        </a-table></div>
        <AppPagination v-model:page="vp" variant="full" :total="isStaticReal() ? mapsPage.total.value : shownMaps.length" v-model:size="mapSize" unit="条" :empty="false" />
        <div class="t-12 c-3">匹配顺序：精确命中 › 同义词 › 包含匹配；同一说法对应多个取值时按“处理方式”回答，没有处理方式时追问用户。有歧义不阻断发布（V9 警告）。</div>
      </div>

      <!-- 使用情况 -->
      <div v-else-if="tab === 'usage'" class="dm-body">
        <a-alert v-if="isStaticReal() && usageError" type="error" :message="usageError" show-icon><template #action><a-button size="small" @click="loadUsage">重试</a-button></template></a-alert>
        <a-spin v-if="isStaticReal() && usageState === 'loading'" />
        <div class="t-14 c-2">{{ isStaticReal() && usageState !== 'ready' ? usageState === 'unpublished' ? '新定义尚未发布，未提供当前引用统计' : '使用情况未提供' : usageRows.length ? `共 ${usageRows.length} 项使用本${cur.kind}：${usageSummary}` : `暂无指标、视图或规则使用本${cur.kind}` }}</div>
        <div ref="usageViewport" class="paged-scroll"><a-table v-if="usageRows.length" :columns="fitColumns(usageCols)" :data-source="isStaticReal() ? usageRows : usageRows.slice((up - 1) * usageSize, up * usageSize)" :pagination="false" size="small" :row-key="(r: any) => r.type + r.name">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <ObjRef v-if="record.hover" :kind="record.hover.kind" :id="record.hover.id">{{ record.name }}</ObjRef>
              <span v-else class="c-1">{{ record.name }}</span>
            </template>
          </template>
        </a-table></div>
        <AppPagination v-model:page="up" variant="full" :total="isStaticReal() ? usagePage.total.value : usageRows.length" v-model:size="usageSize" unit="条" :empty="false" />
        <div class="t-12 c-3">指标按“允许的维度”统计（见指标口径）。停用取值、改层级或改同义词时，以上各项会出现在变更单的影响分析里。</div>
      </div>

    </div>
  </div>

  <StartChangeModal v-model:open="changeOpen" :target-name="cur ? `${cur.name}（${cur.api}）` : ''" @ok="start" />

  <DefinitionEditor :assistant-draft="newDefinition ? assistantDraft : undefined" v-model:open="definitionOpen" kind="dimension" :initial-kind="definitionKind" :target-id="newDefinition ? undefined : cur?.id" :cr-id="newDefinition || !isDraft ? undefined : draft?.id" :new-target="!!cr.head.value?.targets.find((t) => t.kind === 'dimension' && t.id === cur?.id)?.isNew" @saved="definitionSaved" />
  <a-modal v-model:open="vOpen" :title="vEdit ? `编辑取值 · ${vEdit.name}` : `新增取值 · ${cur?.name}`" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="保存" :confirm-loading="vSaving" :closable="!vSaving" :mask-closable="false" :keyboard="!vSaving" :cancel-button-props="{ disabled: vSaving }" :ok-button-props="{ disabled: !!vErr }" @ok="saveValue">
    <a-form layout="horizontal" :label-col="{ style: { width: '80px' } }" :disabled="vSaving" class="dm-form">
      <a-form-item v-if="levels.length > 1" label="层级" required><a-select v-model:value="vForm.level" :options="LEVEL_OPTIONS" :disabled="!!vEdit" /></a-form-item>
      <a-form-item v-if="parentLevel" label="上级"><a-select v-model:value="vForm.parent" :options="PARENT_OPTIONS" show-search allow-clear :placeholder="`选择${parentLevel}`" /></a-form-item>
      <a-form-item v-if="needsValueCode" label="编码" required><a-tooltip :title="vEdit ? '已发布取值的编码不可修改（V7）' : ''"><a-input v-model:value="vForm.code" :disabled="!!vEdit" placeholder="与源列中的取值一致" /></a-tooltip></a-form-item>
      <a-form-item label="名称" required><a-input v-model:value="vForm.name" /></a-form-item>
      <a-form-item label="同义词"><a-select v-model:value="vForm.synonyms" mode="tags" :open="false" placeholder="输入后回车" /></a-form-item>
      <a-form-item label="状态"><a-radio-group v-model:value="vForm.status"><a-radio value="启用">启用</a-radio><a-radio value="停用">停用</a-radio></a-radio-group></a-form-item>
      <a-form-item label="说明"><a-input v-model:value="vForm.note" /></a-form-item>
    </a-form>
    <div v-if="vErr" class="t-12 c-error">{{ vErr }}</div>
    <a-alert v-if="inputMatchError" type="warning" :message="inputMatchError" show-icon />
    <div v-for="c in synConflicts" :key="c" class="t-12 c-1">{{ c }}，问数会出现歧义</div>
  </a-modal>

  <a-modal v-model:open="mOpen" :title="`新增说法 · ${cur?.name}`" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="保存" :confirm-loading="mSaving" :closable="!mSaving" :mask-closable="false" :keyboard="!mSaving" :cancel-button-props="{ disabled: mSaving }" :ok-button-props="{ disabled: !mForm.phrase.trim() || !mForm.targets.length }" @ok="saveMap">
    <a-alert v-if="inputMatchError" type="warning" :message="inputMatchError" show-icon />
    <a-form layout="horizontal" :label-col="{ style: { width: '80px' } }" :disabled="mSaving" class="dm-form">
      <a-form-item label="说法" required><a-input v-model:value="mForm.phrase" placeholder="用户在问题里的说法" /></a-form-item>
      <a-form-item label="匹配到" required><a-select v-model:value="mForm.targets" mode="multiple" :options="TARGET_OPTIONS" option-filter-prop="label" placeholder="可选多个取值" /></a-form-item>
      <a-form-item label="匹配方式"><a-radio-group v-model:value="mForm.match"><a-radio value="精确">精确</a-radio><a-radio value="包含">包含</a-radio></a-radio-group></a-form-item>
      <a-form-item label="处理方式"><a-input v-model:value="mForm.resolve" placeholder="有歧义时问数怎么理解" /></a-form-item>
    </a-form>
    <div v-if="mHits.length" class="t-12 c-1">“{{ mForm.phrase.trim() }}”已对应 {{ mHits.map((h) => `${h.itemName} · ${h.value}`).join('、') }}，保存后会标为有歧义，建议写明处理方式</div>
    <div v-else-if="mForm.phrase.trim()" class="t-12 c-3">没有重名的说法</div>
  </a-modal>

  <a-drawer v-model:open="checksOpen" :title="cur ? `发布校验 · ${cur.name}` : '发布校验'" :width="'min(600px, 100vw)'">
    <div class="dm-check-list">
      <div v-for="c in CHECKS" :key="c.code" class="dm-check-row">
        <span class="t-12 c-3 num dm-check-code">{{ c.code }}</span>
        <span class="t-14 fw-600 c-1 dm-check-name">{{ c.name }}</span>
        <span class="t-12" :class="checkClass(c.result)">{{ c.result }}</span>
        <span class="t-12 c-3 dm-check-note">{{ c.note }}</span>
      </div>
    </div>
  </a-drawer>

  <a-drawer v-model:open="levelsOpen" :title="cur ? `层级明细 · ${cur.name}` : '层级明细'" :width="'min(720px, 100vw)'">
    <div class="dm-try-box">
      <div class="t-12 c-3">{{ levels.length > 1 ? `从上到下逐级下钻：${levels.map((l) => l.name).join(' › ')}` : '单层' }}{{ before ? `（${before.ver} 起改为 ${cur?.levels.map((l) => l.name).join(' › ')}）` : '' }}</div>
      <a-table :columns="levelCols" :data-source="levels" :pagination="false" size="small" row-key="api">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'">
            <span class="dm-nowrap"><span class="c-1">{{ record.name }}</span><a-tag v-if="record.name === qa.defaultLevel" class="dm-tag-gap">问数默认</a-tag></span>
          </template>
          <template v-else-if="column.key === 'count'"><span class="num">{{ fmtInt(record.count) }}</span></template>
          <template v-else-if="column.key === 'note'"><span class="c-3">{{ record.note || '--' }}</span></template>
        </template>
      </a-table>
    </div>
  </a-drawer>

  <a-drawer v-model:open="tryOpen" :title="cur ? `问数匹配试测 · ${cur.name}` : '问数匹配试测'" :width="'min(640px, 100vw)'" @close="tryAll && setQ({ try: undefined, all: undefined })">
    <div class="dm-try-box">
      <a-input-search v-model:value="tryText" placeholder="输入问句里的说法，例如 华东、前置仓、已发货" @search="runTry">
        <template #enterButton><a-button>匹配</a-button></template>
      </a-input-search>
      <a-checkbox v-model:checked="tryAll" class="t-12">在全部维度与字典中匹配</a-checkbox>
      <div class="dm-try-panel">
        <span v-if="isStaticReal() && trialBusy" class="t-12 c-3">正在匹配已保存定义…</span>
        <a-alert v-else-if="isStaticReal() && trialError" type="warning" show-icon :message="`匹配失败：${trialError}`" />
        <template v-else-if="tryResult">
          <div v-if="!tryResult.exact.length && !tryResult.contains.length" class="t-14 c-1">
            {{ tryAll ? '没有匹配到取值，问数会追问用户。' : `“${cur?.name}”里没有匹配到，可勾选“在全部维度与字典中匹配”。` }}
          </div>
          <div v-else-if="tryResult.crossDim" class="t-14 c-1">
            歧义：命中 {{ tryResult.groups.length }} 个维度，{{ isStaticReal() ? '请明确所需维度' : '默认按“组织”解析，写明维度时按写明的' }} · {{ tryResult.groups.join('；') }}
          </div>
          <div v-else class="dm-try-hits">
            <div v-if="tryResult.exact.length" class="t-14 c-1">精确命中：{{ tryResult.exact.map((h) => `${h.itemName} · ${h.value}`).join('、') }}</div>
            <div v-if="tryResult.contains.length" class="t-14 c-2">包含命中：{{ tryResult.contains.map((h) => `${h.itemName} · ${h.value}`).join('、') }}{{ tryResult.more ? ` 等 ${tryResult.contains.length + tryResult.more} 个` : '' }}</div>
            <div v-if="tryResult.exact.length + tryResult.contains.length > 1" class="t-12 c-warning">有歧义{{ tryResult.rule?.resolve ? `：${tryResult.rule.resolve}` : '，精确命中优先，仍有多个时追问' }}</div>
          </div>
        </template>
        <div v-else class="t-12 c-3">{{ tryAll ? `在全部 ${visible.length} 个维度与字典里按名称、同义词和映射匹配。` : `只在“${cur?.name}”里按名称、同义词和映射匹配。` }}</div>
      </div>
    </div>
  </a-drawer>
</template>

<style scoped>
.dm { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.dm-list { flex: none; }
.dm-filter { padding: 12px 12px 8px; display: flex; flex-direction: column; gap: 8px; flex: none; }
.dm-selects { display: flex; gap: 8px; align-items: center; }
.dm-sel { flex: 1; min-width: 0; }
.dm-items { flex: 1; min-height: 0; }
.dm-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.dm-ell { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.dm-ell1 { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.dm-pager { flex: 1; min-height: 0; }
.dm-detail { flex: 1; min-width: 0; }
.dm-head > .t-20 { min-width: 0; max-width: 65%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dm-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); padding: var(--detail-header-padding); flex: none; }
.dm-sp { flex: 1; }
.dm-tabs { padding: 0 var(--detail-inline-padding); flex: none; }
.dm-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.dm-body :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dm-read-value { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dm-desc :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.dm-desc :deep(.ant-descriptions-item-content) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 0; }
.dm-body { flex: 1; min-height: 0; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-3); }
.dm-def { flex-direction: row; gap: 16px; }
.dm-def-left { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
.dm-def-right { width: clamp(310px, 36%, 440px); flex: none; display: flex; flex-direction: column; gap: 8px; padding-left: 16px; border-left: var(--border); }
.dm-sec { margin-top: 4px; }
.dm-sec-row { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.dm-desc :deep(.ant-descriptions-item-label) { width: 112px; }
@media (max-width: 1440px) {
  .dm-desc :deep(.ant-descriptions-item-label) { width: 92px; }
  .dm-desc :deep(.ant-descriptions-item-label),
  .dm-desc :deep(.ant-descriptions-item-content) { padding: 6px 10px; }
}
.dm-form :deep(.ant-form-item) { margin-bottom: 12px; }
.dm-dict-note { padding: 8px 12px; border: var(--border); border-radius: var(--radius); background: var(--g2); }
.dm-check-trigger { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--g2); margin-top: 4px; }
.dm-check-summary { display: flex; align-items: center; gap: 12px; min-width: 0; }
.dm-check-list { display: flex; flex-direction: column; }
.dm-check-row { display: flex; align-items: baseline; gap: 12px; padding: 10px 0; border-bottom: var(--border); }
.dm-check-code { width: 36px; flex: none; }
.dm-check-name { width: 96px; flex: none; }
.dm-check-note { flex: 1; min-width: 0; text-align: right; }
.dm-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; flex: none; }
.dm-bar-sel { width: 120px; }
.dm-bar-search { width: 240px; }
/* 固定列宽：长文本单行省略、悬停看全文，表格不会把页面撑出横向滚动 */
.dm-table :deep(.ant-table-cell) { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.dm-tag-gap { margin-left: 8px; }
.dm-nowrap { white-space: nowrap; }

.dm-try-box { display: flex; flex-direction: column; gap: 12px; }
.dm-try-panel { padding: 12px; border: var(--border); border-radius: var(--radius); background: var(--g2); }
.dm-try-hits { display: flex; flex-direction: column; gap: 8px; }

.dm-ell { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dm-ft { flex-shrink: 0; }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
</style>
