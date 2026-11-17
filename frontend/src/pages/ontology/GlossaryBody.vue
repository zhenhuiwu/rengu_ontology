<script setup lang="ts">
/**
 * 业务知识：左侧知识列表，右侧详情（内容 / 问数中的作用 / 引用）。
 * 收录术语与同义词、业务规则与计算说明、财务日历与大促期、挂在对象和指标上的口径说明。
 * URL：?k= 选中条目，?tab= 页签，?q= / ?type= / ?st= 列表筛选，?view=draft 草稿视图，?ver= 历史版本只读。
 * 草稿逻辑用公共的 useDraftView('knowledge')：已发布只读，唯一入口“发起变更”；新建知识、停用都记入变更单，随整版发布生效。
 */
import { computed, nextTick, onMounted, reactive, ref, shallowRef, watch, onBeforeUnmount } from 'vue';
import { useRoute, useRouter } from 'vue-router';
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
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useAppStore } from '@/stores/app';
import { useConfirmStore } from '@/stores/confirm';
import { CHANGE_REQUESTS, CURRENT_USER } from '@/mock/changes';
import { METRICS } from '@/mock/metrics';
import { Q_OBJECT_TYPES } from '@/mock/quality';
import {
  KNOWLEDGE, K_TYPES, CONFLICT_RULE, synonymConflicts,
  type KEntry, type KFields, type KStatus, type KType, type KApply,
} from '@/mock/knowledge';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import { allDrafts, draftOf, useDraftView } from './parts/useDraftView';
import { useStaticCr, useRealCrRecords, activeTargetCr, draftFields, draftRows } from './parts/useStaticCr';
import { useStaticPage } from './parts/useStaticPage';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { fetchKnowledgeChoices, fetchKnowledgeConflicts, fetchStaticDetail, fetchStaticPage, resolveKnowledge, staticContextKey, isStaticReal, startAllocatedTarget, fetchCurrentAfterWrite, applyModelChange } from '@/api/static';

const route = useRoute();
const router = useRouter();
const app = useAppStore();
const confirm = useConfirmStore();
const { readonly, reason } = useReadonly();
const pad = (n: number) => String(n).padStart(2, '0');
const nowText = () => { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };

const baseline = shallowRef<KEntry[]>(isStaticReal() ? [] : KNOWLEDGE);
const entries = reactive<KEntry[]>(baseline.value.map((e) => ({ ...e })));
const firstId = ref('');
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const selectedId = computed(() => typeof route.query.k === 'string' ? route.query.k : '');
const activeId = computed(() =>
  selectedId.value || (!listMode.value ? (firstId.value || (!isStaticReal() ? entries[0]?.id : '') || '') : ''),
);
/** 查看历史版本时只列出该版本已发布的条目，状态按该版本算 */
const visible = computed(() => {
  const ver = app.viewVersion;
  if (!readonly.value || !ver) return entries;
  return entries.filter((e) => !!e.since && e.since <= ver);
});
const statusOf = (e: KEntry): KStatus => {
  const ver = app.viewVersion;
  if (readonly.value && ver) return e.stoppedIn && e.stoppedIn <= ver ? '已停用' : '已发布';
  return e.status;
};
/** 条目所在的未发布变更单：以 useDraftView 登记为准，没有登记的用条目自带的 cr */
const crOf = (e: KEntry) => draftOf('knowledge', e.id)?.id ?? (e.status === '草稿' ? e.cr : undefined);
/** 显示状态：从变更单推出来（与指标口径一致）。变更单审核中 → 橙色“审核中”；只有草稿 → 灰色“草稿中”（问数仍用已发布版）；已发布、已停用灰色。 */
type Shown = '已发布' | '草稿中' | '审核中' | '已停用' | '已通过待发布' | '已驳回';
const workflow = useRealCrRecords();
const shownStatus = (e: KEntry): Shown => {
  const s = statusOf(e);
  if (readonly.value && app.viewVersion) return s === '已停用' ? '已停用' : '已发布';
  if (s === '已停用') return '已停用';
  if (isStaticReal()) {
    const record = activeTargetCr(workflow.rows.value, 'knowledge', e.id);
    if (record) return record.status === '草稿' ? '草稿中' : record.status === '已通过' ? '已通过待发布' : record.status as Shown;
    return draftOf('knowledge', e.id) || s === '草稿' ? '草稿中' : '已发布';
  }
  const cr = crOf(e);
  if (!cr) return s === '草稿' ? '草稿中' : '已发布';
  return CHANGE_REQUESTS.find((c) => c.id === cr)?.status === '审核中' ? '审核中' : '草稿中';
};
const shownClass = (s: Shown) => (s === '审核中' ? 'c-warning' : 'c-3');

// —— 列表筛选（写进 URL）——
const q = (k: string) => (route.query[k] as string) || '';
const setQ = (patch: Record<string, string | undefined>, push = false) =>
  (push && router.push ? router.push({ query: { ...route.query, ...patch } }) : router.replace({ query: { ...route.query, ...patch } }));
const kw = computed({ get: () => q('q'), set: (v) => setQ({ q: v || undefined }) });
const ktype = computed({ get: () => q('type'), set: (v) => setQ({ type: v || undefined }) });
const st = computed({ get: () => q('st'), set: (v) => setQ({ st: v || undefined }) });
const TYPE_OPTIONS = [{ value: '', label: '全部类型' }, ...K_TYPES.map((t) => ({ value: t, label: t }))];
const ST_OPTIONS = [{ value: '', label: '全部状态' }, ...(['已发布', '草稿中', '审核中', '已停用'] as const).map((v) => ({ value: v, label: v }))];
const filtered = computed(() => visible.value.filter((e) =>
  (!ktype.value || e.type === ktype.value) && (!st.value || shownStatus(e) === st.value)
  && (!kw.value || e.name.includes(kw.value) || e.id.includes(kw.value) || e.synonyms.some((s) => s.includes(kw.value)))));
const LPAGE = DEFAULT_PAGE_SIZE;
const listSize = shallowRef(LPAGE);
const lpage = ref(1);
watch([kw, ktype, st, listSize], () => { lpage.value = 1; });
const knowledgePage = useStaticPage<KEntry>(() => '/knowledge', () => ({ q: kw.value, type: ktype.value, st: st.value }), lpage, listSize);
watch(knowledgePage.items, (rows) => { if (isStaticReal() && !firstId.value && rows.length) firstId.value = rows[0].id; });
const list = computed(() => isStaticReal() ? knowledgePage.items.value : filtered.value.slice((lpage.value - 1) * listSize.value, lpage.value * listSize.value));
const listTotal = computed(() => isStaticReal() ? knowledgePage.total.value : filtered.value.length);

const cur = computed(() => activeId.value
  ? (isStaticReal() ? entries.find((e) => e.id === activeId.value) : visible.value.find((e) => e.id === activeId.value))
  : undefined);

const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => {
  const st = shownStatus(row);
  return {
    id: row.id,
    name: row.name,
    group: row.type,
    countText: row.synonyms?.length ? `${row.synonyms.length} 同义词` : undefined,
    statusText: st,
    statusTone: statusTone(st),
  };
}));
function catalogRowProps(record: { id: string }) {
  return { onClick: () => pick(record.id), class: 'gl-click-row' };
}
function scopeRowKey(row: { kind: string; id: string }) {
  return row.kind + row.id;
}
function calRowKey(row: { name: string; start: string }) {
  return row.name + row.start;
}

const tab = computed({
  get: () => ['content', 'scope', 'calendar', 'qa', 'refs'].includes(String(route.query.tab)) ? String(route.query.tab) : 'content',
  set: (v) => guard(() => { editing.value = false; setQ({ ...(activeId.value ? { k: activeId.value } : {}), mode: undefined, tab: v === 'content' ? undefined : v }); }),
});
const pick = (id: string) => guard(() => {
  editing.value = false;
  tryOpen.value = false;
  void setQ({ mode: undefined, k: id, tab: undefined, view: undefined, drawer: undefined, drawer2: undefined }, true);
});
const toCatalog = () => guard(() => {
  editing.value = false;
  tryOpen.value = false;
  void setQ({ mode: 'list', tab: undefined, view: undefined, drawer: undefined, drawer2: undefined }, true);
});

// —— 草稿（公共 useDraftView，kind = knowledge）——
const targetId = () => isStaticReal() ? activeId.value : cur.value?.id ?? '';
const dv = useDraftView('knowledge', targetId);
const { draft, setView } = dv;
// real 模式先写库（发起 / 加入、保存到草稿、停用、提交、放弃），见 parts/useStaticCr.ts
const cr = useStaticCr('knowledge', () => ({ id: targetId(), name: cur.value?.name, isNew: cur.value?.status === '草稿' }), dv, workflow.reload);
/** 只存在于草稿里的条目（新增的），直接看草稿 */
const draftOnly = computed(() => cur.value?.status === '草稿');
const isDraft = computed(() => dv.isDraft.value || (!readonly.value && !!draft.value && draftOnly.value));
const canEdit = computed(() => isStaticReal() ? !readonly.value && cur.value?.status === '已发布' && !draft.value : isDraft.value);
const editTip = computed(() => dv.editTip.value);
const changeOpen = ref(false);
const changeTarget = ref('');
const creating = ref(false);
const pendingNewCr = ref<string>();
const openChange = (name: string, isNew = false) => { if (readonly.value) return; if (isStaticReal() && isNew) { void openNew(); return; } creating.value = isNew; changeTarget.value = name; changeOpen.value = true; };
async function start(opts: { join?: string; title?: string; desc?: string }) {
  if (readonly.value) return;
  if (!creating.value) { await cr.start(opts); return; }
  let nid: string, crId: string | undefined, at: string, by: string;
  if (isStaticReal()) {
    const key = staticContextKey();
    try {
      const result = await startAllocatedTarget('knowledge', opts, '未命名知识', pendingNewCr.value);
      if (key !== staticContextKey()) return;
      nid = result.target.id; crId = result.crId; at = result.updatedAt; by = result.owner;
      dv.start({ join: crId, target: nid }); pendingNewCr.value = undefined; await workflow.reload(); if (key !== staticContextKey()) return;
    } catch (e) { if (key !== staticContextKey()) return; pendingNewCr.value = (e as { crId?: string }).crId ?? pendingNewCr.value; message.error(`${e instanceof Error ? e.message : String(e)}${pendingNewCr.value ? `（草稿 ${pendingNewCr.value} 已保留，可重试）` : ''}`); return; }
  } else {
    const n = entries.filter((e) => e.id.startsWith('K-N')).length + 1;
    nid = `K-N${String(n).padStart(2, '0')}`; crId = await cr.start(opts, { id: nid, isNew: true, name: '未命名知识' }); at = nowText(); by = CURRENT_USER;
  }
  if (!crId) return;
  const ne: KEntry = {
    id: nid, name: '未命名知识', type: (ktype.value as KType) || '术语', status: '草稿', cr: crId, updatedAt: at, owner: by,
    definition: '', calc: '', synonyms: [], applies: [], period: '随下一次整版发布生效', maps: '', filters: [], tries: [], refs: [],
    history: [],
  };
  entries.unshift(ne);
  router.replace({ query: { ...route.query, k: nid, tab: 'content', view: 'draft', type: undefined, st: undefined, q: undefined } })
    .then(async () => { if (isStaticReal()) { await nextTick(); await cr.reload(); } if (canEdit.value) beginEdit(); });
}

/** 当前视图下的字段：草稿视图叠加草稿改动 */
const view = computed<KFields & { status: KStatus }>(() => {
  const e = cur.value;
  if (!e) return { name: '', type: '术语', definition: '', calc: '', synonyms: [], applies: [], period: '', owner: '', maps: '', filters: [], status: '草稿' };
  const base = { name: e.name, type: e.type, definition: e.definition, calc: e.calc, synonyms: e.synonyms, applies: e.applies, period: e.period, owner: e.owner, maps: e.maps, filters: e.filters, status: statusOf(e) };
  return isDraft.value ? { ...base, ...(e.draft ?? {}), status: e.draftStatus ?? base.status } : base;
});
const appliesView = computed(() => view.value.applies);

// —— 内容：草稿里可编辑 ——
interface Form { name: string; type: KType; definition: string; calc: string; synonyms: string[]; applies: string[]; period: string; owner: string }
const editing = ref(false);
const form = reactive<Form>({ name: '', type: '术语', definition: '', calc: '', synonyms: [], applies: [], period: '', owner: '' });
const snap = ref(''), baseVersion = ref<number>(), newOpen = ref(false), saving = ref(false);
const realCandidates = ref<KApply[]>([]), candidateLoading = ref(false), candidateError = ref('');
const realConflicts = ref<{ word: string; ids: string[] }[]>([]);
const realConflictRules = ref<Record<string, string>>({}), ruleError = ref('');
let candidateSeq = 0, ruleSeq = 0;
async function loadCandidates() {
  const my = ++candidateSeq, key = staticContextKey();
  realCandidates.value = []; candidateError.value = ''; candidateLoading.value = false;
  if (!isStaticReal()) return;
  candidateLoading.value = true;
  try { const rows = await fetchKnowledgeChoices(); if (my === candidateSeq && key === staticContextKey() && rows) realCandidates.value = rows; }
  catch (e) { if (my === candidateSeq && key === staticContextKey()) candidateError.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === candidateSeq && key === staticContextKey()) candidateLoading.value = false; }
}
async function loadConflictRules() {
  const my = ++ruleSeq, key = staticContextKey(); realConflictRules.value = {}; realConflicts.value = []; ruleError.value = '';
  if (!isStaticReal()) return;
  try { const data = await fetchKnowledgeConflicts(isDraft.value ? draft.value?.id : undefined); if (my === ruleSeq && key === staticContextKey()) { realConflictRules.value = data.rule; realConflicts.value = data.conflicts; } }
  catch (e) { if (my === ruleSeq && key === staticContextKey()) ruleError.value = e instanceof Error ? e.message : String(e); }
}
watch([staticContextKey, editing], () => { if (editing.value) void loadCandidates(); });
watch(() => JSON.stringify([staticContextKey(), isDraft.value, draft.value?.id, cr.head.value?.lockVersion]), loadConflictRules, { immediate: true });
const APPLY_ALL = computed<KApply[]>(() => isStaticReal() ? realCandidates.value : [
  ...Q_OBJECT_TYPES.map((t) => ({ kind: 'object-type' as const, id: t.key, name: t.name })),
  ...METRICS.map((m) => ({ kind: 'metric' as const, id: m.id, name: m.name })),
]);
const unavailableApplies = computed(() => isStaticReal() && cur.value && !newOpen.value ? view.value.applies.filter((a) => !realCandidates.value.some((x) => x.kind === a.kind && x.id === a.id) && form.applies.includes(`${a.kind}:${a.id}`)) : []);
const APPLY_OPTIONS = computed(() => isStaticReal() ? [
  ...(['object-type', 'metric'] as const).map((kind) => ({ label: kind === 'metric' ? '指标' : '对象类型', options: realCandidates.value.filter((a) => a.kind === kind).map((a) => ({ value: `${a.kind}:${a.id}`, label: a.name, disabled: false })) })),
  { label: '已失效或不可见的已存引用（仅可移除）', options: unavailableApplies.value.map((a) => ({ value: `${a.kind}:${a.id}`, label: `${a.name || a.id}（不可选）`, disabled: true })) },
] : [
  { label: '对象类型', options: Q_OBJECT_TYPES.map((t) => ({ value: `object-type:${t.key}`, label: t.name, disabled: false })) },
  { label: '指标', options: METRICS.map((m) => ({ value: `metric:${m.id}`, label: m.name, disabled: false })) },
]);
async function beginEdit() {
  const entry = cur.value; if (!entry) return;
  let v: KFields = view.value;
  if (isStaticReal()) { const context = staticContextKey(), id = entry.id; try { const current = await fetchCurrentAfterWrite(); const fresh = await fetchStaticDetail<KEntry>(`/knowledge/${encodeURIComponent(id)}`); const after = await fetchCurrentAfterWrite(); if (context !== staticContextKey() || id !== cur.value?.id) return; if (current.lockVersion !== after.lockVersion) throw new Error('定义已更新，请重新打开编辑'); baseVersion.value = current.lockVersion; v = fresh; baseline.value = [...baseline.value.filter(item => item.id !== id), { ...fresh, refs: [] }]; } catch (e) { message.error(e instanceof Error ? e.message : String(e)); return; } }
  Object.assign(form, { name: v.name, type: v.type, definition: v.definition, calc: v.calc, synonyms: [...v.synonyms], applies: v.applies.map((a) => `${a.kind}:${a.id}`), period: v.period, owner: v.owner });
  snap.value = JSON.stringify(form);
  editing.value = true;
}
async function openNew(expected?: string | MouseEvent) {
  const context = staticContextKey(), page = route.fullPath;
  try {
    const current = await fetchCurrentAfterWrite(); if (context !== staticContextKey() || page !== route.fullPath || (typeof expected === 'string' && (expected !== JSON.stringify(form) || newOpen.value || editing.value || saving.value))) return;
    baseVersion.value = current.lockVersion;
    Object.assign(form, { name: '', type: '术语', definition: '', calc: '', synonyms: [], applies: [], period: '', owner: '' });
    newOpen.value = true; const initial = JSON.stringify(form); await loadCandidates(); return initial;
  } catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
}
useAssistantDraft(['knowledge'], () => readonly.value || newOpen.value || editing.value || saving.value, async (draft) => {
  const context = staticContextKey(), page = route.fullPath;
  const initial = await openNew(JSON.stringify(form));
  if (context !== staticContextKey() || page !== route.fullPath || !newOpen.value || editing.value || saving.value || initial !== JSON.stringify(form)) return;
  for (const key of ['name', 'type', 'definition', 'calc', 'period', 'owner'] as const) {
    if (typeof draft[key] === 'string') (form as unknown as Record<string, unknown>)[key] = key === 'type' && !K_TYPES.includes(draft[key] as typeof K_TYPES[number]) ? '' : draft[key];
  }
  if (Array.isArray(draft.synonyms)) form.synonyms = draft.synonyms.filter((s): s is string => typeof s === 'string');
  message.info('AI 建议已填入表单，请核对后保存');
});
async function saveNew() {
  if (saving.value || baseVersion.value == null || candidateLoading.value || candidateError.value) return;
  if (!form.name.trim()) { message.error('请填写知识名称'); return; }
  if (!K_TYPES.includes(form.type as typeof K_TYPES[number])) { message.error('请选择有效的知识类型'); return; }
  const applies = form.applies.map(k => realCandidates.value.find(a => `${a.kind}:${a.id}` === k));
  if (applies.some(a => !a)) { message.error('适用范围无效，请重新选择'); return; }
  const context = staticContextKey(); saving.value = true;
  try {
    const values = { ...form, applies };
    const rows = (Object.keys(FIELD_LABEL) as (keyof Form)[]).map(k => ({ key: k, op: 'add' as const, after: values[k] }));
    const result = await applyModelChange({ kind: 'knowledge', name: form.name, isNew: true }, [{ section: 'content', rows }], baseVersion.value);
    if (context !== staticContextKey()) return;
    newOpen.value = false; await knowledgePage.reload(); await setQ({ k: result.targetId, tab: 'content', view: undefined });
    message.success('业务知识已保存并生效');
  } catch (e) { if (context === staticContextKey()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { saving.value = false; }
}
const dirty = computed(() => editing.value && JSON.stringify(form) !== snap.value);
const guard = useUnsavedGuard(dirty);
/** 内容字段 → 改动列表「字段」列 */
const FIELD_LABEL: Record<keyof Form, string> = { name: '名称', type: '类型', definition: '定义', calc: '计算方式', synonyms: '同义词', applies: '适用范围', period: '生效时间', owner: '负责人' };
async function save() {
  const e = cur.value;
  if (!e) return;
  if (isStaticReal() && (candidateLoading.value || candidateError.value)) { message.error('请先成功加载真实适用对象和指标目录'); return; }
  const pool = [...APPLY_ALL.value, ...view.value.applies];
  const applies = form.applies.map((k) => pool.find((a) => `${a.kind}:${a.id}` === k));
  if (applies.some((a) => !a)) { message.error('存在未识别的引用，输入已保留，请重新选择'); return; }
  const next: Partial<KFields> = { name: form.name, type: form.type, definition: form.definition, calc: form.calc, synonyms: [...form.synonyms], applies: applies as KApply[], period: form.period, owner: form.owner };
  // real：content 段，一个字段一行（新条目全部 add；已发布条目对比已发布值，改回原值的行去掉）
  const changes = (Object.keys(FIELD_LABEL) as (keyof Form)[])
    .filter((k) => draftOnly.value || JSON.stringify(next[k]) !== JSON.stringify(e[k]) || (e.draft && k in e.draft))
    .map((k) => ({ key: k, before: draftOnly.value ? undefined : e[k], after: next[k], type: '业务知识', field: FIELD_LABEL[k] }));
  if (isStaticReal()) {
    if (saving.value || baseVersion.value == null) return;
    const context = staticContextKey(); saving.value = true;
    try {
      await applyModelChange({ kind: 'knowledge', id: e.id, name: e.name }, [{ section: 'content', rows: changes.map(c => ({ ...c, op: 'update' as const })) }], baseVersion.value);
      if (context !== staticContextKey()) return;
      const data = await fetchStaticDetail<KEntry>(`/knowledge/${encodeURIComponent(e.id)}`);
      baseline.value = [...baseline.value.filter(item => item.id !== e.id), { ...data, refs: [] }];
      await knowledgePage.reload();
    } catch (error) { if (context === staticContextKey()) message.error(error instanceof Error ? error.message : String(error)); return; }
    finally { saving.value = false; }
  } else if (!(await cr.save('content', changes))) return;
  if (!isStaticReal()) {
    if (draftOnly.value) Object.assign(e, next);
    else {
      const d: Partial<KFields> = { ...(e.draft ?? {}) };
      (Object.keys(next) as (keyof KFields)[]).forEach((k) => {
        if (JSON.stringify(next[k]) === JSON.stringify(e[k])) delete d[k];
        else (d as Record<string, unknown>)[k] = next[k];
      });
      e.draft = d;
    }
    e.updatedAt = nowText();
  }
  editing.value = false;
  message.success(isStaticReal() ? '业务知识已保存并生效' : `已保存到草稿 ${draft.value?.id ?? ''}`);
}
const cancelEdit = () => guard(() => { editing.value = false; });

// —— 停用：确认卡列出影响，记入变更单 ——
const refCount = (e: KEntry, t: string) => e.refs.filter((r) => r.type === t).length;
async function stop() {
  const e = cur.value;
  if (!e) return;
  const words = [e.name, ...e.synonyms];
  const join = draft.value?.id;
  const context = staticContextKey();
  let version: number | undefined;
  let references = 0;
  if (isStaticReal()) {
    try { const [data, current] = await Promise.all([fetchStaticPage<KEntry['refs'][number]>(`/knowledge/${encodeURIComponent(e.id)}/refs`, { page: 1, size: 1 }), fetchCurrentAfterWrite()]); references = data.total; version = current.lockVersion; }
    catch (error) { if (context === staticContextKey()) message.error(error instanceof Error ? error.message : String(error)); return; }
    if (context !== staticContextKey() || e.id !== cur.value?.id) return;
  }
  const ok = await confirm.ask({
    title: '停用业务知识', target: `${e.name}（${e.id} · ${e.type}）`, tag: '待确认', danger: true, okText: isStaticReal() ? '停用' : '记入变更单',
    fields: [
      { label: '识别词', value: words.join('、') },
      { label: '引用', value: isStaticReal() ? `共 ${references} 项` : `指标 ${refCount(e, '指标')} · 认证问答 ${refCount(e, '认证问答')} · 规则 ${refCount(e, '规则')} · 看板 ${refCount(e, '看板')}` },
      { label: '默认过滤', value: e.filters.length ? e.filters.map((f) => `${f.field} ${f.cond}`).join('；') : '无' },
      { label: '生效', value: isStaticReal() ? '确认后立即生效' : '发布后生效' },
    ],
    impact: `发布后问数不再识别“${words.slice(0, 3).join('”“')}”${e.filters.length ? '，也不再自动加默认过滤' : ''}；引用它的 ${isStaticReal() ? references : e.refs.length} 项会出现在变更单影响分析里，认证问答需要重新认证。历史版本和已保存的回答不受影响。`,
    picker: isStaticReal() || join ? undefined : {
      label: '记入变更单', placeholder: '选择变更单', required: true,
      options: [{ value: '__new', label: `新建变更单：停用业务知识“${e.name}”` }, ...allDrafts().map((d) => ({ value: d.id, label: `${d.id}　${d.title}` }))],
    },
  });
  if (!ok || context !== staticContextKey() || e.id !== cur.value?.id || readonly.value) return;
  if (isStaticReal()) {
    if (version == null) return;
    try {
      await applyModelChange({ kind: 'knowledge', id: e.id, name: e.name }, [{ section: 'status', rows: [{ key: 'status', op: 'update', before: e.status, after: '已停用', type: '业务知识', field: '状态' }] }], version);
      if (context !== staticContextKey()) return;
      const data = await fetchStaticDetail<KEntry>(`/knowledge/${encodeURIComponent(e.id)}`);
      baseline.value = [...baseline.value.filter(item => item.id !== e.id), { ...data, refs: [] }]; await knowledgePage.reload();
      message.success('业务知识已停用');
    } catch (error) { if (context === staticContextKey()) message.error(error instanceof Error ? error.message : String(error)); }
    return;
  }
  const pv = confirm.pickValue;
  const id = join ?? (await cr.start(pv && pv !== '__new' ? { join: pv } : { title: `停用业务知识“${e.name}”` }));
  if (!id || context !== staticContextKey() || e.id !== cur.value?.id || readonly.value) return;
  // real：status 段一行（已发布条目 → 已停用）
  if (!(await cr.save('status', [{ key: 'status', before: e.status, after: '已停用', type: '业务知识', field: '状态' }], id))) return;
  if (!isStaticReal()) e.draftStatus = '已停用';
  if (context !== staticContextKey() || e.id !== cur.value?.id) return;
  setView('draft');
  message.success(`已记入 ${id}：${e.name} 停用（待审核）`);
}

// —— 问数中的作用 ——
const conflicts = computed(() => isStaticReal() ? new Map(realConflicts.value.map((r) => [r.word, r.ids])) : synonymConflicts(entries.filter((e) => e.status !== '已停用' || e.id === cur.value?.id)));
const words = computed(() => [view.value.name, ...view.value.synonyms]);
const isConflict = (w: string) => (conflicts.value.get(w)?.length ?? 0) > 1 && conflicts.value.get(w)!.includes(cur.value?.id ?? '');
const conflictRows = computed(() => words.value.filter(isConflict).map((w) => ({
  word: w,
  others: conflicts.value.get(w)!.filter((id) => id !== cur.value?.id).map((id) => entries.find((x) => x.id === id) ?? { id, name: id }),
  rule: isStaticReal() ? realConflictRules.value[w] : CONFLICT_RULE[w],
})));
const nameOf = (id: string) => entries.find((e) => e.id === id)?.name ?? id;
const filterCols = [{ title: '字段', dataIndex: 'field', width: 220 }, { title: '条件', dataIndex: 'cond', width: 260 }, { title: '说明', dataIndex: 'note' }];

const tryOpen = ref(false);
const tryQ = ref('');
const tried = ref('');
watch(() => cur.value?.id, () => { tryQ.value = isStaticReal() ? '' : cur.value?.tries[0] ?? ''; tried.value = tryQ.value; }, { immediate: true });
const knowledgeTrialKey = computed(() => JSON.stringify([staticContextKey(), cur.value?.id, isDraft.value, draft.value?.id, cr.head.value?.lockVersion, cr.loading.value, cr.error.value]));
const trialRows = ref<TryRow[]>([]), trialBusy = ref(false), trialError = ref(''), trialLoadedKey = ref('');
let trialSeq = 0;
watch(knowledgeTrialKey, () => { ++trialSeq; trialRows.value = []; tried.value = ''; trialError.value = ''; trialBusy.value = false; });
async function runTry(s?: string) {
  if (s) tryQ.value = s;
  if (!isStaticReal()) { tried.value = tryQ.value.trim(); return; }
  const seq = ++trialSeq, key = knowledgeTrialKey.value, text = tryQ.value.trim();
  trialRows.value = []; trialError.value = ''; trialBusy.value = false; tried.value = text; trialLoadedKey.value = key;
  if (!cur.value || (isDraft.value && (!cr.head.value || cr.loading.value || cr.error.value))) { trialError.value = '请先成功加载草稿定义'; return; }
  trialBusy.value = true;
  try {
    const result = await resolveKnowledge({ text, knowledge: cur.value?.id, ...(isDraft.value ? { crId: draft.value?.id } : {}) });
    if (seq === trialSeq && key === knowledgeTrialKey.value && text === tryQ.value.trim()) trialRows.value = result.rows;
  } catch (e) { if (seq === trialSeq && key === knowledgeTrialKey.value && text === tryQ.value.trim()) trialError.value = e instanceof Error ? e.message : String(e); }
  finally { if (seq === trialSeq && key === knowledgeTrialKey.value) trialBusy.value = false; }
}
const METRIC_WORDS: [string, string][] = [['含税销售额', 'gmv_tax'], ['销售额', 'gmv'], ['GMV', 'gmv'], ['毛利率', 'gross_margin'], ['毛利', 'gross_margin'], ['客单价', 'atv'], ['出库及时率', 'ship_ontime'], ['订单数', 'order_cnt'], ['有效单', 'order_cnt']];
const TIME_WORDS: [RegExp, string][] = [
  [/上个?月/, '2026-09-01 至 2026-09-30'], [/上周/, '2026-10-12 至 2026-10-18'], [/本周/, '2026-10-19 至 2026-10-25'], [/昨天/, '2026-10-24'],
  [/近\s*3\s*个月/, '2026-07-26 至 2026-10-25'], [/本财年/, 'FY2026（2026-02-01 至今）'], [/FY2026 Q3/, '2026-08-02 至 2026-10-31（财务日历）'],
];
interface TryRow { k: string; v: string; cls?: string; by?: string }
const tryRows = computed<TryRow[]>(() => {
  if (isStaticReal()) return trialLoadedKey.value === knowledgeTrialKey.value && tried.value === tryQ.value.trim() ? trialRows.value : [];
  const s = tried.value;
  if (!s) return [];
  const rows: TryRow[] = [];
  const pool = entries.filter((e) => (e.status === '已发布' || e.id === cur.value?.id) && (statusOf(e) !== '已停用' || e.id === cur.value?.id));
  const hitIds = new Set<string>();
  const seen = new Set<string>();
  pool.forEach((e) => {
    const f = e.id === cur.value?.id ? view.value : e;
    [f.name, ...f.synonyms].filter((w) => s.includes(w) && !seen.has(w)).forEach((w) => {
      const ids = conflicts.value.get(w);
      if (ids && ids.length > 1) {
        seen.add(w);
        rows.push({ k: `“${w}”`, v: `同义词冲突：${ids.map(nameOf).join(' / ')}。${CONFLICT_RULE[w] ?? '未设置默认，问数会先追问用户'}`, cls: 'c-1' });
        ids.forEach((id) => hitIds.add(id));
      } else {
        seen.add(w);
        rows.push({ k: `“${w}”`, v: `${f.name}（${e.type}）→ ${f.maps || '--'}`, by: e.id });
        hitIds.add(e.id);
      }
    });
  });
  const m = METRIC_WORDS.find(([w]) => s.includes(w));
  const met = m ? METRICS.find((x) => x.id === m[1]) : undefined;
  rows.push(met ? { k: '指标', v: met.name } : { k: '指标', v: '未识别到指标，问数会追问要看什么', cls: 'c-3' });
  const cal = [...hitIds].map((id) => entries.find((e) => e.id === id)!).find((e) => e.type === '财务日历' && e.periods?.length);
  const t = TIME_WORDS.find(([re]) => re.test(s));
  rows.push(cal && !t ? { k: '时间', v: `${cal.periods![cal.periods!.length > 2 ? 2 : cal.periods!.length - 1].start} 至 ${cal.periods![cal.periods!.length - 1].end}（${cal.name}）` }
    : t ? { k: '时间', v: t[1] } : { k: '时间', v: '未指明，默认近 30 天（2026-09-26 至 2026-10-25）', cls: 'c-3' });
  const dim = s.match(/各(大区|区域|门店|品类|渠道|仓|品牌)/);
  if (dim) rows.push({ k: '分组', v: `按${dim[1] === '区域' ? '大区' : dim[1] === '仓' ? '仓库' : dim[1]}` });
  const fs = [...hitIds].flatMap((id) => {
    const e = entries.find((x) => x.id === id)!;
    return (id === cur.value?.id ? view.value.filters : e.filters).map((f) => `${f.field} ${f.cond}`);
  });
  rows.push(fs.length ? { k: '默认过滤', v: fs.join('；') } : { k: '默认过滤', v: '无', cls: 'c-3' });
  if (!hitIds.has(cur.value?.id ?? '')) rows.push({ k: '本条知识', v: `问题里没有出现“${words.value.slice(0, 3).join('”“')}”，未使用本条`, cls: 'c-3' });
  return rows;
});

// —— 引用 ——
const rpage = ref(1);
const referenceViewport = ref<HTMLElement | null>(null);
const { size: REF_PAGE } = useAdaptivePageSize({ container: referenceViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 });
const detailViewport = ref<HTMLElement | null>(null);
const detailPage = ref(1);
const { size: detailSize } = useAdaptivePageSize({ container: detailViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { detailPage.value = 1; } });
watch([tab, () => cur.value?.id], () => { detailPage.value = 1; });
const scopeColumns = fitColumns([{ title: '资源类型', key: 'kind', width: 140 }, { title: '名称', key: 'name' }]);
const calendarColumns = fitColumns([{ title: '名称', dataIndex: 'name', ellipsis: true }, { title: '开始', dataIndex: 'start', width: 140 }, { title: '结束', dataIndex: 'end', width: 140 }, { title: '说明', dataIndex: 'note', ellipsis: true }]);
watch(() => cur.value?.id, () => { rpage.value = 1; });
const refsPage = useStaticPage<KEntry['refs'][number]>(() => targetId() ? `/knowledge/${encodeURIComponent(targetId())}/refs` : '', () => ({}), rpage, REF_PAGE, () => tab.value === 'refs' && !draftOnly.value);
const refRows = computed(() => isStaticReal() ? refsPage.items.value : (cur.value?.refs ?? []).slice((rpage.value - 1) * REF_PAGE.value, rpage.value * REF_PAGE.value));
const refTotal = computed(() => isStaticReal() ? refsPage.total.value : cur.value?.refs.length ?? 0);
const refCols = [{ title: '类型', dataIndex: 'type', width: 120 }, { title: '名称', key: 'name', width: 360 }, { title: '使用方式', dataIndex: 'note' }];
const refSummary = computed(() => {
  const m = new Map<string, number>();
  (cur.value?.refs ?? []).forEach((r) => m.set(r.type, (m.get(r.type) ?? 0) + 1));
  return [...m].map(([k, v]) => `${k} ${v}`).join(' · ');
});
const canStop = computed(() => !readonly.value && view.value.status === '已发布' && !draftOnly.value);
const canResolve = (a: KApply) => isStaticReal() ? !!a.id : (a.kind === 'metric' ? METRICS.some((m) => m.id === a.id) : Q_OBJECT_TYPES.some((t) => t.key === a.id));

watch([baseline, cr.items, cr.head, isDraft, cr.loading], () => {
  if (!isStaticReal()) return;
  const base = structuredClone(baseline.value);
  const target = cr.head.value?.targets.find((t) => t.kind === 'knowledge' && t.id === targetId());
  if (target?.isNew && !base.some((e) => e.id === target.id)) base.push({ id: target.id, name: target.name ?? '', type: '术语', status: '草稿', cr: cr.head.value!.id, updatedAt: cr.head.value!.updatedAt, owner: cr.head.value!.owner, definition: '', calc: '', synonyms: [], applies: [], period: '', maps: '', filters: [], tries: [], refs: [], history: [] });
  const item = base.find((e) => e.id === targetId());
  if (item && isDraft.value) {
    item.draft = draftFields(cr.items.value, 'content');
    item.draftStatus = draftFields(cr.items.value, 'status').status as KStatus | undefined;
  }
  entries.splice(0, entries.length, ...base);
});

let definitionSeq = 0;
const definitionError = ref('');
const knowledgeDetailKey = () => JSON.stringify([activeId.value, staticContextKey(), route.query.view,
  route.query.view === 'draft' || draftOnly.value ? workflow.loading.value : false,
  draft.value?.id, cr.loading.value, cr.error.value, cr.head.value?.targets]);
watch(knowledgeDetailKey, async () => {
  const n = ++definitionSeq, key = staticContextKey(), id = activeId.value;
  definitionError.value = '';
  if (!isStaticReal() || !id || (route.query.view === 'draft' && workflow.loading.value)
    || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))
    || cr.head.value?.targets.some((t) => t.kind === 'knowledge' && t.id === id && t.isNew)) return;
  try {
    const data = await fetchStaticDetail<KEntry>(`/knowledge/${encodeURIComponent(id)}`);
    if (n !== definitionSeq || key !== staticContextKey() || id !== activeId.value) return;
    baseline.value = [...baseline.value.filter((e) => e.id !== id), { ...data, refs: [] }];
  } catch (e) { if (n === definitionSeq && key === staticContextKey() && id === activeId.value && !cr.head.value?.targets.some((t) => t.kind === 'knowledge' && t.id === id && t.isNew)) definitionError.value = e instanceof Error ? e.message : String(e); }
}, { immediate: true });
watch([() => cur.value?.id, staticContextKey], () => { tryOpen.value = false; });
onBeforeUnmount(() => { ++definitionSeq; ++ruleSeq; ++candidateSeq; });

const deletion = useDefinitionDelete('knowledge', {
  target: () => cur.value ? { id: cur.value.id, name: `${cur.value.name}（${cur.value.id}）` } : undefined,
  enabled: () => isStaticReal() && !readonly.value && !editing.value && !newOpen.value && !saving.value && !draftOnly.value,
  context: staticContextKey,
  afterDelete: async (id, current) => {
    ++definitionSeq;
    baseline.value = baseline.value.filter(item => item.id !== id);
    const index = entries.findIndex(item => item.id === id); if (index >= 0) entries.splice(index, 1);
    firstId.value = ''; definitionError.value = '';
    await router.replace({ query: { ...route.query, k: undefined, view: undefined, drawer: undefined, drawer2: undefined } });
    if (current()) await knowledgePage.reload();
  },
});
const catalogColumns = [
  { title: '知识名称', key: 'name', width: 220, ellipsis: true },
  { title: '知识类型', key: 'type', width: 130 },
  { title: '同义词', key: 'synonyms', ellipsis: true },
  { title: '负责人', key: 'owner', width: 130, ellipsis: true },
  { title: '状态', key: 'status', width: 140 },
];
const statusTone = (s: Shown | KStatus) =>
  s === '已发布' ? 'normal' : s === '草稿' || s === '草稿中' ? 'draft' : s === '已驳回' ? 'error' : 'warning';

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'content', label: '知识内容' },
  { key: 'scope', label: '适用范围', count: appliesView.value.length || undefined },
  ...(cur.value?.periods?.length ? [{ key: 'calendar', label: '日历区间', count: cur.value.periods.length }] : []),
  { key: 'qa', label: '问数解析规则' },
  { key: 'refs', label: '引用与影响' },
]);

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  ...(canStop.value ? [{ key: 'stop', label: '停用本条知识' }] : []),
  { key: 'copy', label: '复制知识标识', disabled: !cur.value?.id },
  ...(isStaticReal() ? [{ key: 'delete', label: '删除业务知识', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: readonly.value ? reason.value : deletion.error.value }] : []),
]);

async function copyIdentifier() {
  if (!cur.value?.id) return;
  try {
    await navigator.clipboard?.writeText(cur.value.id);
    message.success('已复制知识标识');
  } catch {
    message.info(`知识标识：${cur.value.id}`);
  }
}

function onMoreSelect(key: string) {
  if (key === 'stop') { void stop(); return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete') deletion.run();
}

const newDirty = computed(() => newOpen.value && Boolean(form.name.trim() || form.definition.trim() || form.synonyms.length));
const newGuard = useUnsavedGuard(newDirty);
const cancelNew = () => newGuard(() => { newOpen.value = false; });

useAssistantCurrentDefinition('knowledge', () => activeId.value, () => readonly.value || newOpen.value || editing.value || saving.value || isDraft.value);
</script>

<template>
  <!-- 第 3 级：新建或编辑业务知识子界面 -->
  <SubPage v-if="newOpen || (editing && cur)" :title="newOpen ? '新建业务知识' : `编辑知识 · ${view.name}`"
    :back-label="newOpen ? '返回业务知识' : '返回知识详情'" :dirty="newOpen ? newDirty : dirty" :saving="saving"
    :can-save="newOpen ? (!saving && !candidateLoading && !candidateError) : (!saving && dirty && !(isStaticReal() && (candidateLoading || !!candidateError)))"
    @back="newOpen ? cancelNew() : cancelEdit()" @cancel="newOpen ? cancelNew() : cancelEdit()" @save="newOpen ? saveNew() : save()">
    <div class="gl-sub-wrap">
      <a-alert v-if="candidateError" type="error" :message="candidateError" show-icon class="gl-alert">
        <template #action><a-button size="small" @click="loadCandidates">重试目录</a-button></template>
      </a-alert>
      <a-form layout="vertical" :disabled="saving" class="gl-form">
        <div class="gl-grid">
          <a-form-item label="知识名称" required><a-input v-model:value="form.name" placeholder="例如：有效订单、前置仓" /></a-form-item>
          <a-form-item label="知识类型"><a-select v-model:value="form.type" :options="K_TYPES.map((t) => ({ value: t, label: t }))" /></a-form-item>
          <a-form-item label="负责人"><a-input v-model:value="form.owner" placeholder="负责人" /></a-form-item>
          <a-form-item v-if="form.type === '财务日历' || !!form.period" label="生效期"><a-input v-model:value="form.period" /></a-form-item>
        </div>
        <a-form-item label="业务定义"><a-textarea v-model:value="form.definition" :auto-size="{ minRows: 3, maxRows: 6 }" placeholder="说明该术语、规则或口径的业务含义" /></a-form-item>
        <a-form-item v-if="form.type === '业务规则' || form.type === '口径说明' || !!form.calc" label="计算与口径条件">
          <a-textarea v-model:value="form.calc" :auto-size="{ minRows: 2, maxRows: 4 }" placeholder="补充判定条件或口径说明" />
        </a-form-item>
        <a-form-item label="同义词与口头说法">
          <a-select v-model:value="form.synonyms" max-tag-count="responsive" mode="tags" :open="false" placeholder="输入后按回车添加" />
        </a-form-item>
        <a-form-item label="适用范围">
          <a-select v-model:value="form.applies" :loading="candidateLoading" :disabled="candidateLoading || !!candidateError" mode="multiple" max-tag-count="responsive" :options="APPLY_OPTIONS" option-filter-prop="label" placeholder="选择关联的对象类型或指标" />
          <div v-for="a in unavailableApplies" :key="`${a.kind}:${a.id}`" class="gl-unavailable">
            <span>{{ a.name || a.id }}（已失效或无权限）</span>
            <button type="button" class="ui-text-btn" @click="form.applies = form.applies.filter((k) => k !== `${a.kind}:${a.id}`)">移除引用</button>
          </div>
        </a-form-item>
      </a-form>
    </div>
  </SubPage>

  <!-- 第 1 / 2 级 -->
  <template v-else>
    <Teleport v-if="extraMounted" to="#page-extra">
      <a-tooltip :title="readonly ? reason : ''">
        <a-button :disabled="readonly" @click="openChange('新建业务知识', true)">新建知识</a-button>
      </a-tooltip>
    </Teleport>

    <!-- 第 1 级：业务知识目录（仅 ?mode=list 或空库时展示） -->
    <CatalogPage v-if="listMode || !activeId" title="业务知识">
      <template #filters>
        <a-select v-model:value="ktype" :options="TYPE_OPTIONS" class="gl-type-sel" />
        <a-select v-model:value="st" :options="ST_OPTIONS" class="gl-st-sel" />
        <a-input-search v-model:value="kw" placeholder="搜索名称或同义词..." allow-clear class="gl-search-input" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pick(activeId)">返回知识详情</a-button>
        <a-tooltip :title="readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly" @click="openChange('新建业务知识', true)">新建知识</a-button>
        </a-tooltip>
      </template>

      <a-alert v-if="knowledgePage.error.value" type="error" :message="knowledgePage.error.value" show-icon class="gl-inline-alert" />
      <a-table :columns="catalogColumns" :data-source="list" :loading="knowledgePage.loading.value" :pagination="false" row-key="id" size="middle"
        :custom-row="catalogRowProps">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="gl-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'type'"><span class="c-2">{{ record.type }}</span></template>
          <template v-else-if="column.key === 'synonyms'"><span class="c-2">{{ record.synonyms?.length ? record.synonyms.join('、') : '—' }}</span></template>
          <template v-else-if="column.key === 'owner'"><span class="c-2">{{ record.owner || '—' }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(shownStatus(record))" :text="shownStatus(record)" /></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="条" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 2 级：知识详情（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="tab" :title="view.name || activeId" :tabs="detailTabs" :seed="view.type || activeId">
      <template v-if="!isStaticReal() && isDraft && draft" #banner>
        <DraftBanner :draft="draft" @submit="cr.submit" @discard="draftOnly ? message.info('这条知识只在草稿里，放弃请到变更单处理') : cr.discard()" />
      </template>

      <template #switcher>
        <EntitySwitcher
          :current-name="view.name || activeId"
          :active-id="activeId"
          :current-group="view.type"
          :items="switcherItems"
          :loading="knowledgePage.loading.value"
          :total="listTotal"
          :page="lpage"
          :size="listSize"
          :kw="kw"
          :group-filter="ktype"
          :group-options="TYPE_OPTIONS"
          search-placeholder="搜索名称或同义词..."
          empty-text="没有匹配的业务知识"
          aria-label="切换业务知识"
          unit="条"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:group-filter="ktype = $event"
          @update:page="lpage = $event"
          @update:size="listSize = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button type="primary" size="small" :disabled="readonly" @click="openChange('新建业务知识', true)">新建知识</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template #status>
        <span v-if="cur" class="gl-type-chip">{{ view.type }}</span>
        <StatusDot v-if="cur" :tone="statusTone(shownStatus(cur))" :text="shownStatus(cur)" />
      </template>

      <template #actions>
        <a-button @click="tryOpen = true">解析试测</a-button>
        <a-tooltip v-if="readonly" :title="reason"><a-button disabled>编辑知识</a-button></a-tooltip>
        <a-button v-else-if="!isStaticReal() && !draft && cur" type="primary" @click="openChange(cur.name)">发起变更</a-button>
        <a-button v-else-if="!isStaticReal() && draft && !isDraft" type="primary" @click="setView('draft')">继续编辑草稿</a-button>
        <a-tooltip v-else :title="editTip"><a-button type="primary" :disabled="!canEdit" @click="beginEdit">编辑知识</a-button></a-tooltip>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="cur" #meta>
        <div class="gl-fact-bar">
          <span><span class="gl-fact-label">类型：</span><span class="gl-fact-val">{{ view.type }}</span></span>
          <span v-if="view.synonyms.length"><span class="gl-fact-label">同义词：</span><span class="gl-fact-val">{{ view.synonyms.join('、') }}</span></span>
          <span v-if="view.owner"><span class="gl-fact-label">负责人：</span><span class="gl-fact-val">{{ view.owner }}</span></span>
        </div>
      </template>

    <a-alert v-if="deletion.error.value || definitionError" type="error" :message="deletion.error.value || definitionError" show-icon class="gl-inline-alert" />

    <div v-if="!cur" class="gl-empty-pad c-3">正在读取知识定义…</div>

    <!-- 知识内容 -->
    <div v-else-if="tab === 'content'" class="gl-def-pane">
      <section class="gl-section">
        <h3 class="gl-h3">业务定义</h3>
        <p class="gl-definition">{{ view.definition || '暂无定义说明' }}</p>
        <div v-if="view.calc" class="gl-calc-box num">{{ view.calc }}</div>
      </section>

      <section class="gl-section">
        <h3 class="gl-h3">识别与治理信息</h3>
        <dl class="gl-kv-grid">
          <div class="gl-kv-row gl-kv-wide"><dt>同义词</dt><dd>{{ view.synonyms.join('、') || '—' }}</dd></div>
          <div v-if="view.type === '财务日历' || !!view.period" class="gl-kv-row"><dt>生效期</dt><dd>{{ view.period || '—' }}</dd></div>
          <div class="gl-kv-row"><dt>负责人</dt><dd>{{ view.owner || '—' }}</dd></div>
          <div class="gl-kv-row">
            <dt>知识标识</dt>
            <dd class="gl-code-cell">
              <code class="num">{{ cur.id }}</code>
              <button type="button" class="ui-text-btn" @click="copyIdentifier">复制</button>
            </dd>
          </div>
        </dl>
      </section>
    </div>

    <!-- 适用范围 -->
    <div v-else-if="tab === 'scope'" class="gl-tab-pane">
      <div ref="detailViewport" class="paged-scroll">
        <a-table :columns="scopeColumns" :data-source="appliesView.slice((detailPage - 1) * detailSize, detailPage * detailSize)" size="middle" table-layout="fixed" :pagination="false" :row-key="scopeRowKey">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'kind'">{{ record.kind === 'metric' ? '指标' : '对象类型' }}</span>
            <span v-else-if="column.key === 'name'" :title="record.name">
              <ObjRef v-if="canResolve(record)" :kind="record.kind" :id="record.id">{{ record.name }}</ObjRef>
              <template v-else>{{ record.name }}</template>
            </span>
          </template>
        </a-table>
      </div>
    </div>

    <!-- 日历区间 -->
    <div v-else-if="tab === 'calendar'" class="gl-tab-pane">
      <div ref="detailViewport" class="paged-scroll">
        <a-table :columns="calendarColumns" :data-source="cur.periods?.slice((detailPage - 1) * detailSize, detailPage * detailSize) || []" :pagination="false" size="middle" table-layout="fixed" :row-key="calRowKey" />
      </div>
    </div>

    <!-- 问数解析规则 -->
    <div v-else-if="tab === 'qa'" class="gl-def-pane">
      <section class="gl-section">
        <h3 class="gl-h3">词义映射</h3>
        <dl class="gl-kv-grid">
          <div class="gl-kv-row gl-kv-wide"><dt>识别词</dt><dd>{{ words.join('、') }}</dd></div>
          <div class="gl-kv-row gl-kv-wide"><dt>映射解释</dt><dd>{{ view.maps || '—' }}</dd></div>
        </dl>
      </section>

      <section class="gl-section">
        <h3 class="gl-h3">默认过滤条件</h3>
        <a-table v-if="view.filters.length" :columns="filterCols" :data-source="view.filters" :pagination="false" size="small" row-key="field" />
        <p v-else class="c-3 gl-zero">未配置默认过滤条件</p>
      </section>

      <section v-if="conflictRows.length || ruleError" class="gl-section">
        <h3 class="gl-h3">同名冲突处理</h3>
        <a-alert v-if="ruleError" type="warning" :message="`冲突配置未提供：${ruleError}`" show-icon />
        <div v-for="c in conflictRows" :key="c.word" class="gl-conflict-row">
          <span class="gl-row-title">“{{ c.word }}”</span>
          <span class="c-2">
            同时指向
            <template v-for="(o, i) in c.others" :key="o.id">
              <button type="button" class="ui-text-btn" @click="pick(o.id)">{{ o.name }}</button>{{ i < c.others.length - 1 ? '、' : '' }}
            </template>
          </span>
          <span class="c-3">{{ c.rule ?? (isStaticReal() ? '未提供冲突处理配置' : '未设置默认，问数时追问用户') }}</span>
        </div>
      </section>
    </div>

    <!-- 引用与影响 -->
    <div v-else-if="tab === 'refs'" class="gl-tab-pane">
      <a-alert v-if="refsPage.error.value" type="error" :message="refsPage.error.value" show-icon class="gl-inline-alert" />
      <div ref="referenceViewport" class="paged-scroll">
        <a-table :columns="fitColumns(refCols)" :data-source="refRows" :loading="refsPage.loading.value" :pagination="false" size="middle" row-key="name">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <ObjRef v-if="record.hover" :kind="record.hover.kind" :id="record.hover.id">{{ record.name }}</ObjRef>
              <span v-else class="c-1">{{ record.name }}</span>
            </template>
          </template>
        </a-table>
      </div>
    </div>

      <template v-if="cur && (tab === 'scope' || tab === 'calendar' || tab === 'refs')" #footer>
        <AppPagination v-if="tab === 'scope'" v-model:page="detailPage" v-model:size="detailSize" :total="appliesView.length" unit="项" :empty="false" />
        <AppPagination v-else-if="tab === 'calendar'" v-model:page="detailPage" v-model:size="detailSize" :total="cur.periods?.length || 0" unit="项" :empty="false" />
        <AppPagination v-else v-model:page="rpage" v-model:size="REF_PAGE" :total="refTotal" unit="项" :empty="false" />
      </template>
    </DetailPage>
  </template>

  <!-- 单层轻量抽屉（560px） -->
  <a-drawer v-if="cur" v-model:open="tryOpen" :title="`解析试测 · ${view.name}`" :width="'min(560px, 100vw)'">
    <div class="gl-try">
      <a-alert v-if="isStaticReal() && trialError" type="error" :message="trialError" show-icon />
      <div class="gl-try-in">
        <a-input v-model:value="tryQ" placeholder="输入业务问句查看词义解析结果" @press-enter="runTry()" />
        <a-button type="primary" :loading="trialBusy" @click="runTry()">解析</a-button>
      </div>
      <div v-if="!isStaticReal() && cur.tries.length" class="gl-try-ex">
        <span class="c-3">示例：</span>
        <button v-for="s in cur.tries" :key="s" type="button" class="ui-text-btn" @click="runTry(s)">{{ s }}</button>
      </div>
      <div v-if="tryRows.length" class="gl-try-out">
        <div v-for="(r, i) in tryRows" :key="i" class="gl-try-row">
          <span class="c-3 gl-try-k">{{ r.k }}</span>
          <span :class="r.cls ?? 'c-1'">{{ r.v }}</span>
        </div>
      </div>
      <div v-else class="c-3">输入问句后点击“解析”。</div>
    </div>
  </a-drawer>

  <StartChangeModal v-model:open="changeOpen" :target-name="pendingNewCr && creating ? `${changeTarget}（重试保留草稿 ${pendingNewCr}）` : changeTarget" :title-placeholder="creating ? '例如：新增术语“前置仓”' : undefined" @ok="start" />
</template>

<style scoped>
.gl-type-sel { width: 132px; }
.gl-st-sel { width: 120px; }
.gl-search-input { width: 220px; }
.gl-row-title { color: var(--text-1); font-weight: 500; }
.gl-type-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
:deep(.gl-click-row) { cursor: pointer; }
.gl-inline-alert { margin: 12px 24px 0; }
.gl-alert { margin-bottom: 8px; }
.gl-empty-pad { padding: 20px 24px; }
.gl-draft-banner { margin-bottom: 8px; }
.gl-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.gl-fact-label { color: var(--text-3); }
.gl-fact-val { color: var(--text-2); }
.gl-def-pane, .gl-sub-wrap { max-width: 980px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.gl-section { padding: 10px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.gl-section:last-child { border-bottom: 0; }
.gl-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.gl-definition { margin: 0; color: var(--text-1); line-height: 1.65; white-space: pre-wrap; }
.gl-calc-box { padding: 10px 14px; background: var(--surface-subtle, var(--g2)); border: var(--border); border-radius: var(--radius-panel); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; color: var(--text-1); overflow-wrap: anywhere; }
.gl-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.gl-form :deep(.ant-form-item) { margin-bottom: 14px; }
.gl-unavailable { display: flex; align-items: center; gap: 12px; margin-top: 6px; font-size: var(--font-secondary); color: var(--warning); }
.gl-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.gl-kv-row { display: grid; grid-template-columns: 96px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.gl-kv-wide { grid-column: 1 / -1; }
.gl-kv-row dt { margin: 0; color: var(--text-3); }
.gl-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow-wrap: anywhere; }
.gl-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.gl-zero { margin: 0; }
.gl-conflict-row { display: grid; grid-template-columns: 140px minmax(0, 1fr) auto; align-items: baseline; gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); font-size: var(--font-secondary); }
.gl-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.gl-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.gl-tab-pane :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.gl-try { display: flex; flex-direction: column; gap: 12px; }
.gl-try-in { display: flex; gap: 8px; }
.gl-try-ex { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: center; font-size: var(--font-secondary); }
.gl-try-out { display: flex; flex-direction: column; border-top: 1px solid var(--line-subtle, var(--g4)); }
.gl-try-row { display: grid; grid-template-columns: 80px minmax(0, 1fr); gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.gl-try-k { font-size: var(--font-secondary); }
@media (max-width: 900px) {
  .gl-def-pane, .gl-sub-wrap { padding: 12px 16px 28px; }
  .gl-grid, .gl-kv-grid, .gl-conflict-row { grid-template-columns: minmax(0, 1fr); }
}
</style>
