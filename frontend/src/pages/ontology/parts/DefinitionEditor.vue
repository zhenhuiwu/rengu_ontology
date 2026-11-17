<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { createDefinitionCode } from '@/utils/definitionCode';

/** Approved definition forms. All writes are CR sections; no runtime metrics or arbitrary SQL. */
import { computed, nextTick, reactive, ref, toRaw, watch } from 'vue';
import { useRouter } from 'vue-router';


import { message } from 'ant-design-vue';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import { useReadonly } from '@/composables/useReadonly';
import { currentApiContext } from '@/api/http';
import { listSupportedDatasources, listDsTables } from '@/api/datasources';
import type { Datasource, DsTable } from '@/mock/datasources';
import { definitionChoices, definitionDetail, definitionProperties, definitionContext, saveDefinition, type DefinitionKind, type DefinitionValues, type DefinitionProperty, type DefinitionOption } from '@/api/definitionForms';
import { fetchCR, fetchCRItems, fetchCurrentAfterWrite, isStaticReal } from '@/api/static';
import RelationMetricEditor from './RelationMetricEditor.vue';
import type { RelationMetricPlan } from '@/api/definitionForms';
import { draftFields, draftRows } from './useStaticCr';
const props = defineProps<{ kind: DefinitionKind; initialKind?: '维度' | '码表'; targetId?: string; crId?: string; newTarget?: boolean; assistantDraft?: Record<string, unknown> }>();
const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ saved: [result: { id: string; crId: string; published?: boolean }] }>();
const { readonly, reason } = useReadonly();
const router = useRouter();
const confirm = useConfirmStore();
const sources = ref<Datasource[]>([]);
const catalogTables = ref<DsTable[]>([]);
const sourcesError = ref(''), catalogError = ref('');
let catalogSeq = 0;
const kindName = computed(() => props.kind === 'dimension' ? (values.kind === '码表' ? '枚举字典' : '分析维度') : ({ object: '对象类型', metric: '指标', dimension: '维度与字典' })[props.kind]);
const opts = ref<{ join?: string; title?: string; desc?: string }>();
const visible = computed(() => open.value);
const resumeApi = ref('');
const loading = ref(false), busy = ref(false), error = ref(''), sourceError = ref('');
const assistantSourceHint = ref('');
const lockVersion = ref<number>();
const original = ref<DefinitionValues>(), originalProperties = ref<DefinitionProperty[]>([]), resume = ref<string>();
const values = reactive<DefinitionValues>({ name: '', api: '', group: '', owner: '' });
const defaultRange = computed(() => values.defaultRange as { kind?: string; days?: number } | null | undefined);
const defaultRangeMode = computed({ get: () => defaultRange.value == null ? 'none' : 'rolling_days',
  set: (mode: string) => { values.defaultRange = mode === 'none' ? null : { kind: 'rolling_days' }; } });
const defaultRangeDays = computed({ get: () => defaultRange.value?.days,
  set: (days: number | null | undefined) => { values.defaultRange = { kind: 'rolling_days', ...(days == null ? {} : { days }) }; } });
let lockedProperties = new WeakMap<object, string>();
const previousProperties = ref<DefinitionProperty[]>([]);
const openProp = ref<number | null>(null);
const objectSection = ref('basic');
const propertyPage = ref(1), selectedLevel = ref(0), levelPage = ref(1), variantPage = ref(1), focusedVariant = ref(0);
const propertyViewport = ref<HTMLElement | null>(null), levelViewport = ref<HTMLElement | null>(null), variantViewport = ref<HTMLElement | null>(null);
const propertyPaging = useAdaptivePageSize({ container: propertyViewport, rowHeight: 36, rowSelector: '.definition-directory-item', reserve: 8, min: 1, max: 50 });
const levelPaging = useAdaptivePageSize({ container: levelViewport, rowHeight: 36, rowSelector: '.definition-directory-item', reserve: 8, min: 1, max: 50 });
const variantPaging = useAdaptivePageSize({ container: variantViewport, rowHeight: 48, rowSelector: '.definition-variant', reserve: 8, min: 1, max: 32 });
const propTypeOptions = [
  ['string', '文本'], ['int', '整数'], ['integer', '整数'], ['decimal', '小数'], ['boolean', '是否'],
  ['timestamp', '时间'], ['date', '日期'], ['enum', '枚举'], ['json', 'JSON'], ['long_text', '长文本'],
].map(([value, label]) => ({ value, label: `${label} ${value}` }));
const visibilityOptions = [{ value: 'prominent', label: '突出' }, { value: 'normal', label: '普通' }, { value: 'hidden', label: '隐藏' }];
const properties = ref<DefinitionProperty[]>([]), sourceProperties = ref<DefinitionProperty[]>([]);
const choices = reactive<{ owners: DefinitionOption[]; objects: DefinitionOption[]; metrics: DefinitionOption[]; links: DefinitionOption[]; relationCatalogError: string; dimensions: DefinitionOption[]; metricGroups: string[] }>({ owners: [], objects: [], metrics: [], links: [], relationCatalogError: '', dimensions: [], metricGroups: [] });
const relationPlan = computed(() => values.relationPlan as RelationMetricPlan | null | undefined);
const relationValidation = ref('');
const relationEditor = ref<{ focusInvalid: () => void }>();
const relationFields = ref<{ value: string; label: string; type: string }[]>([]);
const relationMode = computed({ get: () => relationPlan.value ? 'relation' : 'formula', set: (mode: string) => {
  values.relationPlan = mode === 'relation' ? { schema: 1, root: { alias: 'base', objectType: '' }, joins: [], measures: [{ id: 'm1', aggregation: 'sum', expression: '', grain: ['base'], allocation: 'exclusive' }], dimensions: [] } : null;
  relationValidation.value = ''; relationFields.value = [];
} });
function insertMeasure(id: string) {
  if (readonly.value || loading.value || busy.value || !visible.value) return;
  const text = String(values.formula ?? '');
  const start = Math.min(formulaSelection.value?.start ?? text.length, text.length);
  const end = Math.min(formulaSelection.value?.end ?? start, text.length);
  values.formula = text.slice(0, start) + id + text.slice(end);
  formulaSelection.value = { start: start + id.length, end: start + id.length };
}
const metricReference = ref(''), metricOperation = ref('');
const metricAmount = ref<number | null>(1), metricPrecision = ref<number | null>(2);
const formulaElement = ref<HTMLTextAreaElement>(), formulaSelection = ref<{ start: number; end: number }>();
const windowOperations = ['PREV', 'MOVING_AVG', 'MOVING_SUM', 'DELTA', 'PCT_CHANGE'];
const metricOperations = [
  ['', '仅引用指标'], ['PREV', '前期值'], ['MOVING_AVG', '移动平均'], ['MOVING_SUM', '移动合计'],
  ['WOW', '周环比'], ['DELTA', '差值'], ['PCT_CHANGE', '变化率'], ['RUNNING_SUM', '累计合计'],
  ['ABS', '绝对值'], ['ROUND', '四舍五入'], ['COALESCE', '缺失补0'],
].map(([value, label]) => ({ value, label: value ? `${label} ${value}` : label }));
const referenceCandidates = computed(() => choices.metrics.filter(m => m.status === '已发布' && m.api && m.version
  && !['current', '草稿'].includes(m.version) && m.id !== props.targetId && m.api !== values.api));
const referencedMetric = computed(() => referenceCandidates.value.find(m => m.id === metricReference.value));
function buildMetricExpression(metric: DefinitionOption | undefined, operation: string, amount?: number | null): string {
  if (!metric?.api || !metric.version || metric.status !== '已发布' || ['current', '草稿'].includes(metric.version)) return '';
  const quoted = (value: string) => `'${value.replace(/'/g, "''")}'`;
  const reference = `METRIC(${quoted(metric.api)},${quoted(metric.version)})`;
  if (!operation) return reference;
  if (['PREV', 'MOVING_AVG', 'MOVING_SUM', 'DELTA', 'PCT_CHANGE', 'ROUND'].includes(operation)) {
    const low = operation === 'ROUND' ? 0 : 1, high = operation === 'ROUND' ? 10 : 93;
    if (!Number.isInteger(amount) || Number(amount) < low || Number(amount) > high) return '';
    return `${operation}(${reference},${amount})`;
  }
  if (operation === 'COALESCE') return `COALESCE(${reference},0)`;
  return ['WOW', 'RUNNING_SUM', 'ABS'].includes(operation) ? `${operation}(${reference})` : '';
}
const metricExpression = computed(() => buildMetricExpression(referencedMetric.value, metricOperation.value,
  metricOperation.value === 'ROUND' ? metricPrecision.value : metricAmount.value));
function captureFormulaSelection(event: Event) {
  if (!(event.target instanceof HTMLTextAreaElement)) return;
  formulaElement.value = event.target;
  formulaSelection.value = { start: event.target.selectionStart, end: event.target.selectionEnd };
}
async function insertMetricReference() {
  if (readonly.value || loading.value || busy.value || error.value || !metricExpression.value || !visible.value) return;
  const text = String(values.formula ?? ''), expression = metricExpression.value;
  const start = Math.min(formulaSelection.value?.start ?? text.length, text.length);
  const end = Math.min(formulaSelection.value?.end ?? start, text.length);
  values.formula = text.slice(0, start) + expression + text.slice(end);
  const cursor = start + expression.length;
  formulaSelection.value = { start: cursor, end: cursor };
  await nextTick();
  if (visible.value && props.kind === 'metric' && formulaElement.value?.isConnected) {
    formulaElement.value.focus(); formulaElement.value.setSelectionRange(cursor, cursor);
  }
}
interface Level { name: string; api: string; source: string; note?: string }
interface Variant { code: string; label: string; default: boolean; api?: string; version?: string }
const previousLevels = ref<Level[]>([]);
const levels = ref<Level[]>([]), variants = ref<Variant[]>([]);
const currentProperty = computed(() => properties.value[openProp.value ?? 0]);
const propertyEntries = computed(() => properties.value.map((property, index) => ({ property, index })).slice((propertyPage.value - 1) * propertyPaging.size.value, propertyPage.value * propertyPaging.size.value));
const currentLevel = computed(() => levels.value[selectedLevel.value]);
const levelEntries = computed(() => levels.value.map((level, index) => ({ level, index })).slice((levelPage.value - 1) * levelPaging.size.value, levelPage.value * levelPaging.size.value));
const variantEntries = computed(() => variants.value.map((variant, index) => ({ variant, index })).slice((variantPage.value - 1) * variantPaging.size.value, variantPage.value * variantPaging.size.value));
watch([() => properties.value.length, propertyPaging.size], () => { propertyPage.value = Math.min(propertyPage.value, Math.max(1, Math.ceil(properties.value.length / propertyPaging.size.value))); });
watch([() => levels.value.length, levelPaging.size], () => { levelPage.value = Math.min(levelPage.value, Math.max(1, Math.ceil(levels.value.length / levelPaging.size.value))); selectedLevel.value = Math.min(selectedLevel.value, Math.max(0, levels.value.length - 1)); });
watch([() => variants.value.length, variantPaging.size], () => { focusedVariant.value = Math.min(focusedVariant.value, Math.max(0, variants.value.length - 1)); variantPage.value = Math.min(variantPage.value, Math.max(1, Math.ceil(variants.value.length / variantPaging.size.value))); });
watch([openProp, propertyPaging.size], () => { propertyPage.value = Math.floor((openProp.value ?? 0) / propertyPaging.size.value) + 1; });
watch([selectedLevel, levelPaging.size], () => { levelPage.value = Math.floor(selectedLevel.value / levelPaging.size.value) + 1; });
watch(variantPaging.size, () => { variantPage.value = Math.floor(focusedVariant.value / variantPaging.size.value) + 1; });
const initialSnapshot = ref('');
const formSignature = () => JSON.stringify([values, properties.value, variants.value, values.kind === '码表' ? [] : levels.value]);
const dirty = computed(() => visible.value && !loading.value && !!initialSnapshot.value && initialSnapshot.value !== formSignature());
const guard = useUnsavedGuard(dirty);
function close() { if (!busy.value) void guard(() => { open.value = false; }); }
let seq = 0, sourceSeq = 0;
const contextKey = () => JSON.stringify(currentApiContext());
watch(open, (v) => { if (v) { opts.value = undefined; resume.value = props.crId; resumeApi.value = props.targetId ?? ''; busy.value = false; } });
watch(() => [visible.value, props.kind, props.targetId, props.crId, props.newTarget, contextKey()], () => { void load(); });
async function load() {
  const my = ++seq, key = contextKey();
  if (!visible.value) return;
  if (!isStaticReal()) { error.value = '定义表单仅用于真实接口模式'; loading.value = false; return; }
  loading.value = true; error.value = ''; assistantSourceHint.value = ''; lockVersion.value = undefined; choices.metricGroups = []; sourceProperties.value = []; initialSnapshot.value = ''; objectSection.value = 'basic'; propertyPage.value = 1; levelPage.value = 1; selectedLevel.value = 0; variantPage.value = 1; focusedVariant.value = 0;
  metricReference.value = ''; metricOperation.value = ''; metricAmount.value = 1; metricPrecision.value = 2;
  formulaSelection.value = undefined; formulaElement.value = undefined;
  sources.value = []; catalogTables.value = []; sourcesError.value = ''; catalogError.value = ''; catalogSeq++;
  const defaults: DefinitionValues = { name: '', api: props.targetId ?? createDefinitionCode(props.kind), group: '', owner: '', domain: '', desc: '', conflict: '用户编辑优先', source: '', table: '', pk: '', sync: '', unit: '', version: 'v1', formula: '', timeField: '', defaultFilter: '', defaultRange: null, relationPlan: null, dims: [], kind: props.initialKind ?? '维度', object: '', attr: '', column: '', valueSrc: '', levels: [], variants: [] };
  Object.keys(values).forEach((k) => delete values[k]); Object.assign(values, defaults);
  properties.value = []; openProp.value = null; variants.value = []; levels.value = []; original.value = undefined; originalProperties.value = [];
  try {
    const version = await fetchCurrentAfterWrite();
    const options = await definitionChoices(props.kind);
    if (my !== seq || key !== contextKey()) return;
    lockVersion.value = version.lockVersion;
    Object.assign(choices, options);
    if (props.targetId) {
      let fields = defaults, baseProperties: DefinitionProperty[] = [], items;
      if (props.newTarget) {
        if (!props.crId) throw new Error('新定义草稿未关联变更单');
        const ctx = definitionContext();
        await fetchCR(props.crId, ctx.options); if (my !== seq || key !== contextKey()) return;
        items = await fetchCRItems(props.crId, { kind: props.kind, targetId: props.targetId }, ctx.options);
      } else {
        const detail = await definitionDetail(props.kind, props.targetId, props.crId);
        fields = detail.fields; baseProperties = detail.properties; items = detail.items;
        original.value = structuredClone(fields); originalProperties.value = structuredClone(baseProperties);
      }
      if (my !== seq || key !== contextKey()) return;
      Object.assign(values, fields, draftFields(items, 'def'));
      properties.value = draftRows(baseProperties, items, 'properties', (p) => p.api, (r, p) => ({ ...p, ...(r.after as DefinitionProperty) }));
    }
    if (props.targetId) resumeApi.value = values.api;
    previousProperties.value = properties.value.map((p) => ({ ...p }));
    lockedProperties = new WeakMap(properties.value.map((p) => [p, p.api]));
    if (!choices.owners.some((o) => o.id === values.owner)) {
      const matching = choices.owners.filter((o) => o.name === values.owner);
      if (matching.length === 1) values.owner = matching[0].id;
    }
    variants.value = ((values.variants ?? []) as Variant[]).map((v) => ({ ...v }));
    levels.value = ((values.levels ?? []) as Level[]).map(({ name, api, source, note }) => ({ name, api, source, note }));
    previousLevels.value = levels.value.map((l) => ({ ...l }));
    if (props.kind === 'object') {
      try { sources.value = await listSupportedDatasources(); }
      catch (e) { sources.value = []; sourcesError.value = e instanceof Error ? e.message : String(e); }
      if (my !== seq || key !== contextKey()) return;
      values.source = matchSource(String(values.source ?? ''), sources.value);
      await loadCatalog(String(values.source ?? ''));
      if (my !== seq || key !== contextKey()) return;
      values.table = matchTable(String(values.table ?? ''), catalogTables.value);
    }
    initialSnapshot.value = formSignature();
    if (!props.targetId && props.assistantDraft) {
      const draft = props.assistantDraft;
      for (const field of ['name', 'api', 'group', 'domain', 'desc', 'pk', 'unit', 'formula', 'timeField', 'defaultFilter', 'kind', 'object', 'attr'] as const) {
        if (typeof draft[field] === 'string') values[field] = draft[field];
      }
      if (props.kind === 'metric' && draft.relationPlan && typeof draft.relationPlan === 'object' && !Array.isArray(draft.relationPlan)) values.relationPlan = structuredClone(toRaw(draft.relationPlan));
      if (props.kind === 'object' && Array.isArray(draft.properties)) {
        properties.value = draft.properties.filter(p => p && typeof p === 'object').map(p => ({
          api: String(p.api ?? ''), name: String(p.name ?? ''), type: String(p.type ?? 'string'),
          group: '其他', source: '', desc: String(p.desc ?? ''), title: !!p.title,
          visibility: 'normal' as const, searchable: false, filterable: false, sortable: false, listed: true,
        }));
      }
      if (props.kind === 'dimension' && typeof draft.object === 'string' && draft.object.trim()) {
        const requested = draft.object.trim();
        const matches = choices.objects.filter(o => [o.id, o.api, o.name].includes(requested));
        if (matches.length === 1) values.object = matches[0].id;
        else { values.object = ''; values.attr = ''; assistantSourceHint.value = `助手建议来源对象“${requested}”未唯一匹配，请手动选择。`; }
      }
      if (props.kind === 'dimension' && Array.isArray(draft.levels)) {
        levels.value = draft.levels.filter(l => l && typeof l === 'object').map(l => ({ name: String(l.name ?? ''), api: String(l.api ?? ''), source: String(l.source ?? ''), note: String(l.note ?? '') }));
      }
    }
  } catch (e) { if (my === seq && key === contextKey()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === seq && key === contextKey()) loading.value = false; }
}
async function loadSourceProperties() {
  const id = values.object;
  const my = ++sourceSeq, key = contextKey(); sourceProperties.value = []; sourceError.value = '';
  if (props.kind !== 'dimension' || !id || !visible.value) return;
  try {
    const rows = await definitionProperties(String(id));
    if (my !== sourceSeq || key !== contextKey() || !visible.value) return;
    sourceProperties.value = rows;
    const wanted = values.attr;
    if (!props.targetId && props.assistantDraft && typeof wanted === 'string' && wanted) {
      const matches = rows.filter(p => [p.api, p.name].includes(wanted));
      if (matches.length === 1) { values.attr = matches[0].api; values.column = matches[0].source ?? ''; }
      else { values.attr = ''; values.column = ''; assistantSourceHint.value = `助手建议来源属性“${wanted}”未唯一匹配，请手动选择。`; }
    }
  }
  catch (e) { if (my === sourceSeq && key === contextKey() && visible.value) sourceError.value = `来源属性加载失败：${e instanceof Error ? e.message : String(e)}`; }
}
function matchSource(raw: string, rows: Datasource[]) {
  const text = raw.trim();
  if (!text || rows.some((s) => s.id === text)) return text;
  const named = rows.filter((s) => s.name === text);
  return named.length === 1 ? named[0].id : text;
}
function matchTable(raw: string, rows: DsTable[]) {
  const text = raw.trim();
  if (!text) return '';
  const exact = rows.find((t) => `${t.schema}.${t.name}` === text);
  if (exact) return `${exact.schema}.${exact.name}`;
  if (!text.includes('.')) {
    const named = rows.filter((t) => t.name === text);
    if (named.length === 1) return `${named[0].schema}.${named[0].name}`;
    const pub = named.find((t) => t.schema === 'public');
    if (pub) return `public.${pub.name}`;
  }
  return text;
}
async function loadCatalog(id: string) {
  const my = ++catalogSeq;
  catalogTables.value = []; catalogError.value = '';
  if (!sources.value.some((s) => s.id === id)) return;
  try {
    const rows = await listDsTables(id);
    if (my !== catalogSeq) return;
    catalogTables.value = rows;
  } catch (e) { if (my === catalogSeq) catalogError.value = e instanceof Error ? e.message : String(e); }
}
async function pickSource(id?: string) {
  values.table = '';
  await loadCatalog(String(id ?? ''));
}
async function openConnection() {
  if (dirty.value && !await confirmDiscard()) return;
  const id = sources.value.some((s) => s.id === values.source) ? String(values.source) : undefined;
  open.value = false;
  await router.push({ path: '/build/data/connections', query: { ...router.currentRoute.value.query, ...(id ? { ds: id } : {}) } });
}
watch(() => values.object, loadSourceProperties);
const sourceOptions = computed(() => {
  const options: { value:string; label:string; disabled?:boolean }[] = sources.value.map((s) => ({ value: s.id, label: `${s.name} · ${s.type}` }));
  const current = String(values.source ?? '');
  if (current && !options.some((o) => o.value === current)) options.unshift({ value: current, label: `${current}（历史来源，当前不可选择）`, disabled: true });
  return options;
});
const tableOptions = computed(() => {
  const options = catalogTables.value.map((t) => ({ value: `${t.schema}.${t.name}`, label: t.comment ? `${t.schema}.${t.name} · ${t.comment}` : `${t.schema}.${t.name}` }));
  const current = String(values.table ?? '');
  if (current && !options.some((o) => o.value === current)) options.unshift({ value: current, label: current });
  return options;
});
const sourceUnmatched = computed(() => { const current = String(values.source ?? ''); return !!current && !sources.value.some((s) => s.id === current); });
const tableUnmatched = computed(() => { const current = String(values.table ?? ''); return !!current && !catalogTables.value.some((t) => `${t.schema}.${t.name}` === current); });
watch(contextKey, () => { if (open.value) { open.value = false; message.info('身份或版本已切换，请重新打开定义表单'); } });
const metricGroupOptions = computed(() => choices.metricGroups.map(value => ({ value })));
const ownerOptions = computed(() => choices.owners.map((o) => ({ value: o.id, label: o.name })));
const objectOptions = computed(() => choices.objects.map((o) => ({ value: o.id, label: `${o.name}（${o.api}）` })));
const propertyOptions = computed(() => sourceProperties.value.map((p) => ({ value: p.api, label: `${p.name}（${p.api}）` })));
const metricOptions = computed(() => choices.metrics.filter((m) => m.status === '已发布').map((m) => ({ value: m.id, label: `${m.name}（${m.api}）` })));
const dimensionOptions = computed(() => choices.dimensions.filter((d) => d.object).map((d) => ({ value: d.name, label: `${d.name}（${d.api}）` })));
const validation = computed(() => {
  if (!values.name.trim() || !values.owner || !choices.owners.some((o) => o.id === values.owner)) return '请填写名称并选择负责人';
  if (values.name.length > 64 || values.group.length > 32) return '名称最多64字，分组最多32字';
  if (!/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(values.api)) return 'API名需字母开头，仅含字母、数字和下划线，最多64位';
  if (resume.value && resumeApi.value && values.api !== resumeApi.value) return '已保存草稿的API名不能改，请继续编辑原目标';
  const existing = props.kind === 'object' ? choices.objects : props.kind === 'metric' ? choices.metrics : choices.dimensions;
  if (!props.targetId && existing.some((item) => item.api === values.api || item.id === values.api)) return 'API名已存在，请使用新的API名';
  if (props.kind === 'object') {
    if (properties.value.some((p) => !p.api.trim() || !p.name.trim() || (!/^[a-z][a-z0-9_]*$/.test(p.api) && !(lockedProperties.get(p) === p.api && originalProperties.value.some((original) => original.api === p.api))))) return '属性名称必填，新增属性API需小写字母开头，仅含字母、数字和下划线';
    if (new Set(properties.value.map((p) => p.api)).size !== properties.value.length) return '属性API名不能重复';
    if (values.pk && !properties.value.some((p) => p.api === values.pk)) return '主键须引用当前属性';
    if (properties.value.filter((p) => p.title).length > 1) return '标题属性只能有一个';
  }
  if (props.kind === 'dimension') {
    if (!['维度', '码表'].includes(String(values.kind))) return '请选择有效的维度或码表类型';
    if (values.kind === '维度' && !values.object) return '请选择来源对象';
    if (values.object && !choices.objects.some(o => o.id === values.object)) return '请选择真实来源对象';
    if (values.attr && !sourceProperties.value.some((p) => p.api === values.attr)) return '请选择该对象的真实属性';
    if (values.kind !== '码表' && levels.value.length > 32) return '层级至多32行';
    if (values.kind !== '码表' && levels.value.some((l) => !l.name.trim() || !l.api.trim())) return '层级名称和API名必填';
    if (values.kind !== '码表' && (new Set(levels.value.map((l) => l.api)).size !== levels.value.length || new Set(levels.value.map((l) => l.name)).size !== levels.value.length)) return '层级API名和名称分别不能重复';
  }
  if (props.kind === 'metric') {
    if (relationPlan.value && choices.relationCatalogError) return choices.relationCatalogError;
    if (relationPlan.value && relationValidation.value) return relationValidation.value;
    const range = defaultRange.value;
    if (range != null && (range.kind !== 'rolling_days' || !Number.isInteger(range.days) || Number(range.days) < 1 || Number(range.days) > 93 || Object.keys(range).some(key => !['kind', 'days'].includes(key)))) return '默认时间范围须明确填写1至93天';
    if ([values.timeField, values.defaultFilter].some((v) => String(v ?? '').length > 256 || String(v ?? '').includes('\u0000'))) return '时间字段和默认过滤最多256字';
    if (variants.value.length > 32) return '口径变体至多32行';
    if (variants.value.some((v) => !v.code || !v.label.trim() || !choices.metrics.some((m) => m.id === v.code && m.status === '已发布'))) return '口径变体须选择已发布指标并填写标签';
    if (new Set(variants.value.map((v) => v.code)).size !== variants.value.length || new Set(variants.value.map((v) => v.label.trim())).size !== variants.value.length) return '变体指标和标签分别不能重复';
    if (variants.value.length && variants.value.filter((v) => v.default).length !== 1) return '非空口径变体须有且只有一个默认项';
  }
  return '';
});
const canSubmit = computed(() => isStaticReal() && !readonly.value && !loading.value && !busy.value && !error.value && !sourceError.value);
const canSave = computed(() => canSubmit.value && !validation.value);
function isExistingProperty(p: DefinitionProperty) { return lockedProperties.has(p); }
function addProperty() {
  properties.value.push({ api: createDefinitionCode('field'), name: '', type: 'string', group: '其他', source: '', desc: '', visibility: 'normal', searchable: false, filterable: false, sortable: false, listed: true });
  openProp.value = properties.value.length - 1;
  propertyPage.value = Math.floor(openProp.value / propertyPaging.size.value) + 1;
}
function removeProperty(index: number) {
  if (values.pk === properties.value[index]?.api) values.pk = '';
  properties.value.splice(index, 1);
  if (openProp.value === index) openProp.value = null;
  else if (openProp.value != null && openProp.value > index) openProp.value -= 1;
}
function setPrimary(p: DefinitionProperty, checked: boolean) {
  values.pk = checked && p.api ? p.api : values.pk === p.api ? '' : values.pk;
}
function changeAttr(value: string) { const p = sourceProperties.value.find((p) => p.api === value); values.column = p?.source ?? ''; }
function setDefault(index: number) { variants.value.forEach((v, i) => v.default = i === index); }
function moveLevel(index: number, by: number) {
  const other = index + by;
  if (other < 0 || other >= levels.value.length) return;
  [levels.value[index], levels.value[other]] = [levels.value[other], levels.value[index]];
  selectedLevel.value = other;
  levelPage.value = Math.floor(other / levelPaging.size.value) + 1;
}
function variantTarget(code: string) { return choices.metrics.find((m) => m.id === code); }
function focusValidation() {
  const text = validation.value;
  objectSection.value = 'basic';
  if (props.kind === 'object' && /属性|主键/.test(text)) {
    objectSection.value = 'properties';
    const index = properties.value.findIndex((property, at) => !property.name.trim() || !property.api.trim() || (!/^[a-z][a-z0-9_]*$/.test(property.api) && !(lockedProperties.get(property) === property.api && originalProperties.value.some(original => original.api === property.api))) || properties.value.findIndex(other => other.api === property.api) !== at);
    openProp.value = Math.max(0, index);
    propertyPage.value = Math.floor(openProp.value / propertyPaging.size.value) + 1;
  }
  if (props.kind === 'dimension') {
    if (/来源对象|真实属性|来源属性/.test(text)) objectSection.value = 'dimension-source';
    if (/层级/.test(text)) {
      objectSection.value = 'levels';
      selectedLevel.value = Math.max(0, levels.value.findIndex((level, at) => !level.name.trim() || !level.api.trim() || levels.value.findIndex(other => other.api === level.api || other.name === level.name) !== at));
      levelPage.value = Math.floor(selectedLevel.value / levelPaging.size.value) + 1;
    }
  }
  if (props.kind === 'metric') {
    if (relationPlan.value && (text === relationValidation.value || text === choices.relationCatalogError)) {
      objectSection.value = 'aggregation';
      void nextTick(() => relationEditor.value?.focusInvalid());
    }
    else if (/默认时间|时间字段|默认过滤/.test(text)) objectSection.value = 'defaults';
    else if (/变体|默认项/.test(text)) {
      objectSection.value = 'variants';
      const index = variants.value.findIndex((variant, at) => !variant.code || !variant.label.trim() || !choices.metrics.some(metric => metric.id === variant.code && metric.status === '已发布') || variants.value.findIndex(other => other.code === variant.code || other.label.trim() === variant.label.trim()) !== at);
      focusedVariant.value = Math.max(0, index);
      variantPage.value = Math.floor(focusedVariant.value / variantPaging.size.value) + 1;
    }
  }
}
function addLevel() {
  levels.value.push({ name: '', api: createDefinitionCode('level'), source: '', note: '' });
  selectedLevel.value = levels.value.length - 1;
  levelPage.value = Math.floor(selectedLevel.value / levelPaging.size.value) + 1;
}
function addVariant() {
  variants.value.push({ code: '', label: '', default: !variants.value.length });
  focusedVariant.value = variants.value.length - 1;
  variantPage.value = Math.floor(focusedVariant.value / variantPaging.size.value) + 1;
}
async function save() {
  if (!canSubmit.value) return;
  if (!canSave.value) { focusValidation(); message.warning(validation.value); return; }
  const key = contextKey(), my = seq; busy.value = true;
  try {
    const removed = props.kind === 'object' ? previousProperties.value.filter((p) => !properties.value.some((v) => v.api === p.api)).map((p) => p.name) : props.kind === 'dimension' && values.kind !== '码表' ? previousLevels.value.filter((l) => !levels.value.some((v) => v.api === l.api)).map((l) => l.name) : [];
    if (removed.length && !await confirm.ask({ title: '确认从定义中移除', target: values.name, fields: [{ label: '移除条目', value: removed.join('、') }], impact: '保存后立即生效，后续查询和操作将使用更新后的定义。', okText: '保存移除改动', danger: true })) return;
    if (my !== seq || key !== contextKey() || readonly.value) return;
    const payload = { ...values, levels: values.kind === '码表' ? [] : levels.value.map(({ name, api, source, note }) => ({ name, api, source, note })), variants: variants.value.map((v) => ({ code: v.code, label: v.label.trim(), default: v.default })) };
    const rows = properties.value.map((p) => ({ ...p, pk: p.api === values.pk ? true : p.pk ? false : undefined, ...(p.visibility === 'hidden' ? { filterable: false, sortable: false, listed: false } : {}), ...(p.sensitive ? { filterable: false } : {}), ...(p.type === 'long_text' ? { filterable: false, sortable: false } : {}) }));
    const result = await saveDefinition(props.kind, payload, rows, original.value, originalProperties.value, opts.value ?? { join: props.crId }, resume.value, previousProperties.value, lockVersion.value);
    if (my !== seq || key !== contextKey()) return;
    initialSnapshot.value = formSignature();
    message.success('已保存并生效'); emit('saved', result); open.value = false;
  } catch (e) { if (my === seq && key === contextKey()) { resume.value = (e as { crId?: string }).crId ?? resume.value; if (resume.value && !resumeApi.value) resumeApi.value = values.api; message.error(`${e instanceof Error ? e.message : String(e)}${resume.value ? `（草稿 ${resume.value}，输入已保留）` : ''}`); } }
  finally { if (my === seq && key === contextKey()) busy.value = false; }
}
</script>
<template>
  <a-modal centered :open="visible" :title="`${targetId ? '编辑' : '新建'}${kindName}`" :width="'min(1120px, 94vw)'" :closable="!busy" :mask-closable="!busy" :keyboard="!busy" :body-style="{height:'min(720px, calc(100dvh - 180px))', display:'flex', flexDirection:'column', minHeight:0}" @cancel="close">
    <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
    <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" @click="load">重试加载</a-button></template></a-alert>
    <a-alert v-if="sourceError" type="error" :message="sourceError" show-icon><template #action><a-button size="small" @click="loadSourceProperties">重试来源属性</a-button></template></a-alert>
    <a-spin :spinning="loading" class="definition-loading">
      <a-form layout="vertical" :disabled="readonly || busy || loading || !!error" class="definition-form">
        <a-tabs v-model:active-key="objectSection" class="definition-tabs">
          <a-tab-pane key="basic" tab="基本信息" force-render>
            <div class="definition-grid">
              <a-form-item label="名称" required><a-input v-model:value="values.name" :maxlength="64" /></a-form-item>
              <a-form-item label="系统编码"><DefinitionCodeInput v-model:value="values.api" :disabled="!!targetId || !!resume || readonly || busy || loading || !!error" /></a-form-item>
              <a-form-item label="分组"><a-auto-complete v-if="kind === 'metric'" v-model:value="values.group" :options="metricGroupOptions" :filter-option="(input: string, option: { value: string }) => option.value.toLowerCase().includes(input.toLowerCase())" placeholder="选择已有分类或输入新分类"><a-input :maxlength="32" /></a-auto-complete><a-input v-else v-model:value="values.group" :maxlength="32" /></a-form-item>
              <a-form-item label="负责人" required><a-select v-model:value="values.owner" :options="ownerOptions" placeholder="选择负责人" /></a-form-item>
              <a-form-item v-if="kind === 'object'" label="业务域"><a-input v-model:value="values.domain" :maxlength="64" /></a-form-item>
              <a-form-item v-if="kind === 'metric'" label="单位"><a-input v-model:value="values.unit" :maxlength="16" /></a-form-item>
              <a-form-item v-if="kind === 'metric'" label="计算方式"><a-select v-model:value="relationMode" :options="[{value:'formula',label:'公式或引用指标'},{value:'relation',label:'关系明细聚合'}]" /></a-form-item>
            </div>
            <a-form-item v-if="kind === 'object'" label="说明"><a-textarea v-model:value="values.desc" :rows="3" /></a-form-item>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'metric'" key="formula" tab="计算公式" force-render>
          <a-form-item :label="relationPlan ? '最终公式' : '公式（口径定义）'">
            <a-select v-if="relationPlan" :value="undefined" class="metric-measures" aria-label="插入度量" placeholder="插入已配置度量" :options="relationPlan.measures.map(measure => ({value:measure.id,label:measure.id}))" @change="(id: string) => insertMeasure(id)" />
            <div v-else class="metric-inserter">
              <div class="metric-inserter-controls">
                <a-select v-model:value="metricReference" aria-label="引用已发布指标" show-search option-filter-prop="label" allow-clear placeholder="引用已发布指标" :options="referenceCandidates.map(m => ({ value: m.id, label: `${m.name}（${m.api}）` }))" />
                <a-select v-model:value="metricOperation" aria-label="指标引用运算" :options="metricOperations" />
                <a-button :disabled="!metricExpression || readonly || loading || busy || !!error" @click="insertMetricReference">插入</a-button>
              </div>
              <div v-if="windowOperations.includes(metricOperation) || metricOperation === 'ROUND'" class="metric-inserter-parameter">
                <label v-if="metricOperation === 'ROUND'">小数位数<a-input-number v-model:value="metricPrecision" aria-label="小数位数" :min="0" :max="10" :precision="0" /></label>
                <label v-else>窗口期数<a-input-number v-model:value="metricAmount" aria-label="窗口期数" :min="1" :max="93" :precision="0" /></label>
                <span v-if="metricOperation !== 'ROUND'" class="t-12 c-3">按查询选择的时间粒度计算，需要时间序列。</span>
              </div>
              <code v-if="metricExpression" class="metric-inserter-preview num">{{ metricExpression }}</code>
            </div>
            <a-textarea v-model:value="values.formula" :rows="5" placeholder="填写指标计算公式" @focus="captureFormulaSelection" @click="captureFormulaSelection" @keyup="captureFormulaSelection" @select="captureFormulaSelection" @input="captureFormulaSelection" />
            <span class="t-12 c-3">在公式光标处插入，可先选中待替换内容。{{ relationPlan ? '最终公式引用上方度量编码。' : '引用所选指标的当前已发布定义。' }}</span>
          </a-form-item>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'metric' && relationPlan" key="aggregation" tab="关系聚合" force-render>
            <a-alert v-if="choices.relationCatalogError" type="error" :message="choices.relationCatalogError" show-icon />
            <RelationMetricEditor ref="relationEditor" v-if="relationPlan && !loading" :plan="relationPlan" :objects="choices.objects" :links="choices.links" :disabled="readonly || busy || !!error" @fields="relationFields = $event" @invalid="relationValidation = $event" />
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'metric'" key="defaults" tab="时间与维度" force-render>
          <div class="definition-grid"><a-form-item label="时间字段" :extra="relationPlan ? '时间范围使用所选对象字段' : '时间范围使用此字段；格式 对象API.属性API'"><a-select v-if="relationPlan" v-model:value="values.timeField" :options="relationFields.filter(f => ['date', 'timestamp', 'datetime', '日期', '日期时间'].includes(f.type))" show-search option-filter-prop="label" placeholder="选择关系图中的时间字段" allow-clear /><a-input v-else v-model:value="values.timeField" :maxlength="256" placeholder="对象API.属性API" allow-clear /></a-form-item><a-form-item label="默认过滤" extra="问题里没写时自动加上；多个条件用；分隔"><a-input v-model:value="values.defaultFilter" :maxlength="256" placeholder="对象API.属性API = 值" allow-clear /></a-form-item></div>
          <a-form-item v-if="relationPlan" label="向默认过滤插入字段"><a-select :value="undefined" :options="relationFields" show-search option-filter-prop="label" placeholder="选择真实对象属性" @change="(field: string) => values.defaultFilter = `${values.defaultFilter || ''}${field}`" /></a-form-item>
          <div class="definition-grid"><a-form-item label="缺少时间时" extra="发布后，提问未指定时间时使用；未设置则追问"><a-select v-model:value="defaultRangeMode" :options="[{ value: 'none', label: '未设置' }, { value: 'rolling_days', label: '最近若干天（含今天）' }]" /></a-form-item><a-form-item v-if="defaultRangeMode === 'rolling_days'" label="天数" required><a-input-number v-model:value="defaultRangeDays" :min="1" :max="93" :precision="0" placeholder="填写天数" /></a-form-item></div>
          <a-form-item label="允许维度"><a-select v-model:value="values.dims" mode="multiple" max-tag-count="responsive" :options="dimensionOptions" /></a-form-item>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'metric'" key="variants" tab="口径变体" force-render>
            <div class="definition-panel">
              <div class="definition-heading"><span>口径变体</span><a-button size="small" :disabled="variants.length >= 32" @click="addVariant">新增变体</a-button></div>
              <div ref="variantViewport" class="definition-variant-viewport">
                <div v-for="entry in variantEntries" :key="entry.index" class="definition-variant" @focusin="focusedVariant = entry.index">
                  <a-select v-model:value="entry.variant.code" :options="metricOptions" placeholder="已发布指标" />
                  <a-input v-model:value="entry.variant.label" placeholder="口径标签" :maxlength="64" />
                  <span class="t-12 c-3" :title="variantTarget(entry.variant.code)?.api">{{ variantTarget(entry.variant.code)?.api ?? '—' }}</span>
                  <a-radio :checked="entry.variant.default" @change="setDefault(entry.index)">默认</a-radio>
                  <a-button size="small" @click="variants.splice(entry.index, 1)">移除</a-button>
                </div>
              </div>
              <AppPagination v-model:page="variantPage" :size="variantPaging.size.value" :total="variants.length" variant="simple" :empty="false" />
            </div>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'dimension'" key="dimension-source" tab="来源设置" force-render>
          <a-alert v-if="assistantSourceHint" type="warning" :message="assistantSourceHint" show-icon />
          <div class="definition-grid"><a-form-item label="类型"><a-select v-model:value="values.kind" :options="[{ value: '维度', label: '分析维度' }, { value: '码表', label: '枚举字典' }]" /></a-form-item><a-form-item label="来源对象" :required="values.kind === '维度'"><a-select v-model:value="values.object" :allow-clear="values.kind === '码表'" :placeholder="values.kind === '码表' ? '可选，留空作为独立码表' : '请选择来源对象'" :options="objectOptions" @change="values.object = values.object || ''; values.attr = ''; values.column = ''" /></a-form-item><a-form-item label="来源属性"><a-select v-model:value="values.attr" allow-clear :disabled="!values.object" :options="propertyOptions" @change="changeAttr" /></a-form-item><a-form-item label="源列"><a-input v-model:value="values.column" disabled /></a-form-item><a-form-item label="取值来源"><a-input v-model:value="values.valueSrc" :maxlength="256" /></a-form-item><a-form-item label="同步说明"><a-input v-model:value="values.sync" :maxlength="128" /></a-form-item></div>
          <a-form-item label="说明"><a-textarea v-model:value="values.desc" :rows="2" /></a-form-item>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'dimension' && values.kind !== '码表'" key="levels" tab="层级定义" force-render>
            <div class="definition-panel">
              <div class="definition-heading"><span>层级顺序</span><a-button size="small" :disabled="levels.length >= 32" @click="addLevel">新增层级</a-button></div>
              <div class="definition-split">
                <aside class="definition-directory"><div ref="levelViewport" class="definition-directory-viewport"><button v-for="entry in levelEntries" :key="entry.index" type="button" class="definition-directory-item" :class="{active:selectedLevel===entry.index}" :title="entry.level.name || '未命名层级'" @click="selectedLevel=entry.index">{{ entry.index + 1 }}. {{ entry.level.name || '未命名层级' }}</button></div><AppPagination v-model:page="levelPage" :size="levelPaging.size.value" :total="levels.length" variant="simple" :empty="false" /></aside>
                <section v-for="level in currentLevel ? [currentLevel] : []" :key="selectedLevel" class="definition-selected">
                  <div class="definition-grid">
                    <a-form-item label="名称" required><a-input v-model:value="level.name" :disabled="previousLevels.some(savedLevel => savedLevel.api === level.api)" :maxlength="64" /></a-form-item>
                    <a-form-item label="系统编码"><DefinitionCodeInput v-model:value="level.api" :disabled="previousLevels.some(savedLevel => savedLevel.api === level.api) || readonly || busy || loading" /></a-form-item>
                    <a-form-item label="来源说明"><a-input v-model:value="level.source" :maxlength="256" /></a-form-item>
                    <a-form-item label="层级说明"><a-input v-model:value="level.note" :maxlength="4000" /></a-form-item>
                  </div>
                  <a-space><a-button :disabled="selectedLevel === 0" @click="moveLevel(selectedLevel, -1)">上移</a-button><a-button :disabled="selectedLevel === levels.length - 1" @click="moveLevel(selectedLevel, 1)">下移</a-button><a-button danger @click="levels.splice(selectedLevel, 1)">移除层级</a-button></a-space>
                </section>
                <a-empty v-if="!currentLevel" description="暂无层级" />
              </div>
            </div>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'object'" key="properties" tab="属性定义" force-render>
            <div class="definition-panel" aria-label="对象属性定义">
              <div class="definition-heading"><a-form-item label="主键属性"><a-select v-model:value="values.pk" allow-clear :options="properties.filter(property => property.api).map(property => ({value:property.api,label:property.name || property.api}))" placeholder="选择主键属性" class="property-key" /></a-form-item><a-button @click="addProperty"><PlusOutlined />新增属性</a-button></div>
              <div class="definition-split">
                <aside class="definition-directory"><div ref="propertyViewport" class="definition-directory-viewport"><button v-for="entry in propertyEntries" :key="entry.index" type="button" class="definition-directory-item" :class="{active:(openProp ?? 0)===entry.index}" :title="entry.property.name || '未命名属性'" @click="openProp=entry.index">{{ entry.property.name || '未命名属性' }}</button></div><AppPagination v-model:page="propertyPage" :size="propertyPaging.size.value" :total="properties.length" variant="simple" :empty="false" /></aside>
                <section v-for="property in currentProperty ? [currentProperty] : []" :key="openProp ?? 0" class="definition-selected">
                  <div class="definition-grid">
                    <a-form-item label="名称" required><a-input v-model:value="property.name" :maxlength="64" /></a-form-item>
                    <a-form-item label="系统编码"><DefinitionCodeInput v-model:value="property.api" :disabled="isExistingProperty(property) || readonly || busy || loading" /></a-form-item>
                    <a-form-item label="类型"><a-select v-model:value="property.type" :options="propTypeOptions" /></a-form-item>
                    <a-form-item label="来源列"><a-input v-model:value="property.source" :maxlength="256" /></a-form-item>
                  </div>
                <div class="prop-more-grid">
                  <label class="t-12 c-3">分组<a-input v-model:value="property.group" :maxlength="32" /></label>
                  <label v-if="property.type === 'enum'" class="t-12 c-3">枚举字典<a-input v-model:value="property.enumName" :maxlength="64" /></label>
                  <label class="t-12 c-3">展示<a-select v-model:value="property.visibility" :options="visibilityOptions" /></label>
                  <label class="t-12 c-3">排序<a-input-number v-model:value="property.order" :min="0" :precision="0" /></label>
                  <label class="t-12 c-3">列宽<a-input-number v-model:value="property.listWidth" :min="1" :precision="0" /></label>
                  <label class="t-12 c-3">格式<a-input v-model:value="property.format" :maxlength="32" /></label>
                  <label class="t-12 c-3">单位<a-input v-model:value="property.unit" :maxlength="16" /></label>
                </div>
                  <a-form-item label="属性说明"><a-input v-model:value="property.desc" placeholder="属性说明" /></a-form-item>
                <div class="prop-flags">
                  <a-checkbox :checked="!!property.api && values.pk === property.api" :disabled="!property.api" @change="setPrimary(property, $event.target.checked)">主键</a-checkbox>
                  <a-checkbox v-model:checked="property.title">标题</a-checkbox>
                  <a-checkbox v-model:checked="property.dim">可分组</a-checkbox>
                  <a-checkbox v-model:checked="property.sensitive">敏感</a-checkbox>
                  <a-checkbox v-model:checked="property.searchable">可搜索</a-checkbox>
                  <a-checkbox v-model:checked="property.filterable" :disabled="property.visibility === 'hidden' || property.sensitive || property.type === 'long_text'">可筛选</a-checkbox>
                  <a-checkbox v-model:checked="property.sortable" :disabled="property.visibility === 'hidden' || property.type === 'long_text'">可排序</a-checkbox>
                  <a-checkbox v-model:checked="property.listed" :disabled="property.visibility === 'hidden'">列表显示</a-checkbox>
                </div>
                  <div class="definition-selected-actions"><a-button danger @click="removeProperty(openProp ?? 0)">移除属性</a-button></div>
                </section>
                <a-empty v-if="!currentProperty" description="暂无属性" />
              </div>
            </div>
          </a-tab-pane>
          <a-tab-pane v-if="kind === 'object'" key="source" tab="数据来源" force-render>
          <section aria-label="对象数据来源">
          <div class="definition-grid">
            <a-form-item label="数据连接" tooltip="记录对象来源；读取授权在数据源与映射中配置。">
              <a-select v-model:value="values.source" show-search allow-clear option-filter-prop="label" :options="sourceOptions" placeholder="选择数据连接" @change="pickSource" />
              <div v-if="sourcesError" class="t-12 c-3">连接列表加载失败：{{ sourcesError }}</div>
              <div v-else-if="sourceUnmatched" class="t-12 c-3">原来源当前不可选择，可保留历史记录或改选已支持的连接。</div>
            </a-form-item>
            <a-form-item label="源表">
              <a-select v-model:value="values.table" show-search allow-clear option-filter-prop="label" :options="tableOptions" :disabled="!values.source" placeholder="选择源表" />
              <div v-if="tableUnmatched && !catalogError" class="t-12 c-3">这条源表不在当前连接的库表目录里，保存时会原样保留。</div>
              <div v-if="sources.some((s) => s.id === values.source) && !catalogTables.length && !catalogError" class="t-12 c-3">还没有库表目录。<a-button type="link" size="small" @click="openConnection">去数据连接刷新</a-button></div>
              <div v-if="catalogError" class="t-12 c-3">库表加载失败：{{ catalogError }}</div>
            </a-form-item>
            <a-form-item label="冲突策略"><a-select v-model:value="values.conflict" :options="['用户编辑优先','源系统优先'].map((v) => ({ value: v }))" /></a-form-item>
            <a-form-item label="同步说明" tooltip="仅作为说明；实际同步方式在数据连接中配置。"><a-input v-model:value="values.sync" :maxlength="128" placeholder="例如：每天凌晨全量" /></a-form-item>
          </div>
          </section>
          </a-tab-pane>
        </a-tabs>
      </a-form>
    </a-spin>
    <template #footer><div class="definition-footer"><span class="t-12 c-3" aria-live="polite">{{ validation }}</span><a-button :disabled="busy" @click="close">取消</a-button><a-button type="primary" :loading="busy" :disabled="!canSubmit" @click="save">保存</a-button></div></template>
  </a-modal>
</template>
<style scoped>
.definition-loading { flex: 1; min-height: 0; }
.definition-loading :deep(.ant-spin-container) { height: 100%; min-height: 0; display: flex; flex-direction: column; }
.definition-form { flex: 1; min-height: 0; display: flex; flex-direction: column; font-size: var(--font-body); }
.definition-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 var(--space-5); }
.definition-tabs { flex: 1; min-height: 0; }
.definition-tabs :deep(.ant-tabs-nav) { flex: none; margin-bottom: var(--space-4); }
.definition-tabs :deep(.ant-tabs-content-holder), .definition-tabs :deep(.ant-tabs-content), .definition-tabs :deep(.ant-tabs-tabpane) { min-height: 0; height: 100%; }
.definition-tabs :deep(.ant-tabs-content-holder) { flex: 1; }
.definition-tabs :deep(.ant-form-item) { margin-bottom: var(--space-3); }
.definition-panel { display: flex; flex-direction: column; min-height: 0; height: 100%; gap: var(--space-3); }
.definition-heading, .definition-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--space-3); flex: none; }
.definition-heading :deep(.ant-form-item) { margin-bottom: 0; }
.property-key { min-width: 220px; }
.definition-split { display: grid; grid-template-columns: 228px minmax(0, 1fr); gap: var(--space-5); flex: 1; min-height: 0; }
.definition-directory { display: flex; flex-direction: column; min-height: 0; border-right: var(--border); padding-right: var(--space-3); }
.definition-directory-viewport { flex: 1; min-height: 0; }
.definition-directory-item { display: block; width: 100%; min-width: 0; height: 36px; padding: 8px 10px; border: 0; border-radius: var(--radius-control); background: transparent; color: var(--text-1); text-align: left; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
.definition-directory-item:hover, .definition-directory-item.active { background: var(--brand-bg); }
.definition-directory-item:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.definition-selected { min-width: 0; }
.definition-selected :deep(.ant-select), .definition-selected :deep(.ant-input-number) { width: 100%; }
.definition-selected-actions { display: flex; justify-content: flex-end; padding-top: var(--space-3); }
.prop-more-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--space-2) var(--space-3); margin-bottom: var(--space-3); }
.prop-more-grid label { display: grid; gap: var(--space-1); min-width: 0; }
.prop-flags { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); }
.definition-variant-viewport { flex: 1; min-height: 0; }
.definition-variant { display: grid; grid-template-columns: minmax(140px, 1.4fr) minmax(120px, 1fr) minmax(80px, 1fr) auto auto; gap: var(--space-2); align-items: center; padding: 8px 0; }
.definition-variant > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.definition-footer { justify-content: flex-end; }
.definition-footer > span { flex: 1; min-width: 0; }
.metric-measures { width: min(400px, 100%); margin-bottom: var(--space-3); }
.metric-inserter { display: grid; gap: var(--space-2); margin-bottom: var(--space-2); padding: var(--space-3); border: var(--border); border-radius: var(--radius); background: var(--g2); }
.metric-inserter-controls { display: grid; grid-template-columns: minmax(180px, 1fr) minmax(156px, .7fr) auto; gap: var(--space-2); }
.metric-inserter-controls > * { min-width: 0; }
.metric-inserter-parameter, .metric-inserter-parameter label { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.metric-inserter-preview { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 1000px) { .definition-split { grid-template-columns: 196px minmax(0, 1fr); gap: var(--space-3); } .prop-more-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 700px) { .definition-grid { gap: 0 var(--space-3); } .definition-directory { padding-right: var(--space-2); } .definition-split { grid-template-columns: 160px minmax(0, 1fr); } .metric-inserter-controls { grid-template-columns: minmax(0, 1fr) 112px; } }
</style>
