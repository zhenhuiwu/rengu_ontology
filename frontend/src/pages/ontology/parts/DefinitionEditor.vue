<script setup lang="ts">
import EditableTable, { type EditableColumn } from '@/components/EditableTable.vue';
import Disclosure from '@/components/Disclosure.vue';
import FormModal from '@/components/layout/FormModal.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { typeLabel } from '@/utils/typeLabels';

/** 定义编辑弹窗（宽档）：承载对象类型、指标、维度与字典的新建与编辑，一次保存。 */
import { computed, nextTick, reactive, ref, toRaw, watch } from 'vue';
import { useRouter } from 'vue-router';
import { ArrowDownOutlined, ArrowUpOutlined, SettingOutlined } from '@ant-design/icons-vue';
import { message } from 'ant-design-vue';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import { useReadonly } from '@/composables/useReadonly';
import { currentApiContext } from '@/api/http';
import { listSupportedDatasources, listDsTables } from '@/api/datasources';
import type { Datasource, DsTable } from '@/mock/datasources';
import {
  definitionChoices, definitionDetail, definitionProperties, definitionContext, saveDefinition,
  type DefinitionKind, type DefinitionValues, type DefinitionProperty, type DefinitionOption, type RelationMetricPlan,
} from '@/api/definitionForms';
import { fetchCR, fetchCRItems, fetchCurrentAfterWrite, isStaticReal } from '@/api/static';
import RelationMetricEditor from './RelationMetricEditor.vue';
import { draftFields, draftRows } from './useStaticCr';

const props = defineProps<{
  kind: DefinitionKind;
  initialKind?: '维度' | '码表';
  targetId?: string;
  crId?: string;
  newTarget?: boolean;
  assistantDraft?: Record<string, unknown>;
  backLabel?: string;
}>();
const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ saved: [result: { id: string; crId: string; published?: boolean }] }>();
const { readonly, reason } = useReadonly();
const router = useRouter();
const confirm = useConfirmStore();
const sources = ref<Datasource[]>([]);
const catalogTables = ref<DsTable[]>([]);
const sourcesError = ref(''), catalogError = ref('');
let catalogSeq = 0;

const kindName = computed(() => props.kind === 'dimension'
  ? (values.kind === '码表' ? '枚举字典' : '分析维度')
  : ({ object: '对象类型', metric: '指标口径', dimension: '维度与字典' })[props.kind]);
const backText = computed(() => props.backLabel || (props.targetId ? '返回详情' : `返回${kindName.value}`));
const pageTitle = computed(() => {
  const prefix = `${props.targetId ? '编辑' : '新建'}${kindName.value}`;
  return props.targetId && values.name ? `${prefix} · ${values.name}` : prefix;
});

const opts = ref<{ join?: string; title?: string; desc?: string }>();
const visible = computed(() => open.value);
const resumeApi = ref('');
const loading = ref(false), busy = ref(false), error = ref(''), sourceError = ref('');
const assistantSourceHint = ref('');
const lockVersion = ref<number>();
const original = ref<DefinitionValues>(), originalProperties = ref<DefinitionProperty[]>([]), resume = ref<string>();
const values = reactive<DefinitionValues>({ name: '', api: '', group: '', owner: '' });
const defaultRange = computed(() => values.defaultRange as { kind?: string; days?: number } | null | undefined);
const defaultRangeMode = computed({
  get: () => defaultRange.value == null ? 'none' : 'rolling_days',
  set: (mode: string) => { values.defaultRange = mode === 'none' ? null : { kind: 'rolling_days' }; },
});
const defaultRangeDays = computed({
  get: () => defaultRange.value?.days,
  set: (days: number | null | undefined) => { values.defaultRange = { kind: 'rolling_days', ...(days == null ? {} : { days }) }; },
});

let lockedProperties = new WeakMap<object, string>();
const previousProperties = ref<DefinitionProperty[]>([]);
const openProp = ref<number | null>(null);
const objectSection = ref('basic');
const selectedLevel = ref(0), focusedVariant = ref(0);
const sectionRoot = ref<HTMLElement | null>(null);

const propTypeOptions = ['string', 'long_text', 'int', 'decimal', 'boolean', 'timestamp', 'date', 'enum', 'json']
  .map(value => ({ value, label: typeLabel(value) }));
const visibilityOptions = [{ value: 'prominent', label: '突出' }, { value: 'normal', label: '普通' }, { value: 'hidden', label: '隐藏' }];
const properties = ref<DefinitionProperty[]>([]), sourceProperties = ref<DefinitionProperty[]>([]);
const choices = reactive<{
  owners: DefinitionOption[];
  objects: DefinitionOption[];
  metrics: DefinitionOption[];
  links: DefinitionOption[];
  relationCatalogError: string;
  dimensions: DefinitionOption[];
  metricGroups: string[];
}>({ owners: [], objects: [], metrics: [], links: [], relationCatalogError: '', dimensions: [], metricGroups: [] });

const relationPlan = computed(() => values.relationPlan as RelationMetricPlan | null | undefined);
const relationValidation = ref('');
const relationEditor = ref<{ focusInvalid: () => void }>();
const relationFields = ref<{ value: string; label: string; type: string }[]>([]);
const relationMode = computed({
  get: () => relationPlan.value ? 'relation' : 'formula',
  set: (mode: string) => {
    values.relationPlan = mode === 'relation'
      ? { schema: 1, root: { alias: 'base', objectType: '' }, joins: [], measures: [{ id: 'm1', aggregation: 'sum', expression: '', grain: ['base'], allocation: 'exclusive' }], dimensions: [] }
      : null;
    relationValidation.value = '';
    relationFields.value = [];
  },
});

const metricReference = ref(''), metricOperation = ref('');
const metricAmount = ref<number | null>(1), metricPrecision = ref<number | null>(2);
const formulaElement = ref<HTMLTextAreaElement>(), formulaSelection = ref<{ start: number; end: number }>();
const ratioOpen = ref(false), numerator = ref<string>(), denominator = ref<string>(), ratioPrecision = ref<number | null>(null);
const windowOperations = ['PREV', 'MOVING_AVG', 'MOVING_SUM', 'DELTA', 'PCT_CHANGE'];
const metricOperations = [
  ['', '仅引用指标'], ['PREV', '前期值'], ['MOVING_AVG', '移动平均'], ['MOVING_SUM', '移动合计'],
  ['WOW', '周环比'], ['MOM', '月环比'], ['YOY', '同比'], ['DELTA', '差值'], ['PCT_CHANGE', '变化率'], ['RUNNING_SUM', '累计合计'],
  ['ABS', '绝对值'], ['ROUND', '四舍五入'], ['COALESCE', '缺失补 0'],
].map(([value, label]) => ({ value, label }));

const referenceCandidates = computed(() => choices.metrics.filter(m => m.status === '已发布' && m.api && m.version
  && !['current', '草稿'].includes(m.version) && m.id !== props.targetId && m.api !== values.api));
const referencedMetric = computed(() => referenceCandidates.value.find(m => m.id === metricReference.value));
const ratioOptions = computed(() => relationPlan.value
  ? relationPlan.value.measures.filter(measure => /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(measure.id))
    .map(measure => ({ value: measure.id, label: measure.id, expression: measure.id }))
  : referenceCandidates.value.map(metric => ({ value: metric.id, label: cleanLabel(referenceCandidates.value, metric),
    expression: buildMetricExpression(metric, '') })));
const ratioPending = computed(() => !!numerator.value || !!denominator.value || ratioPrecision.value != null);
const ratioExpression = computed(() => {
  const left = ratioOptions.value.find(option => option.value === numerator.value)?.expression;
  const right = ratioOptions.value.find(option => option.value === denominator.value)?.expression;
  const precision = ratioPrecision.value;
  if (!left || !right || (precision != null && (!Number.isInteger(precision) || precision < 0 || precision > 12))) return '';
  const division = `(${left} / ${right})`;
  return precision == null ? division : `ROUND(${division}, ${precision})`;
});
function clearRatio() {
  numerator.value = undefined;
  denominator.value = undefined;
  ratioPrecision.value = null;
}
watch(relationMode, clearRatio);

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
  return ['WOW', 'MOM', 'YOY', 'RUNNING_SUM', 'ABS'].includes(operation) ? `${operation}(${reference})` : '';
}

const metricExpression = computed(() => buildMetricExpression(referencedMetric.value, metricOperation.value,
  metricOperation.value === 'ROUND' ? metricPrecision.value : metricAmount.value));

function captureFormulaSelection(event: Event) {
  if (!(event.target instanceof HTMLTextAreaElement)) return;
  formulaElement.value = event.target;
  formulaSelection.value = { start: event.target.selectionStart, end: event.target.selectionEnd };
}

function putFormula(expression: string) {
  const text = String(values.formula ?? '');
  const start = Math.min(formulaSelection.value?.start ?? text.length, text.length);
  const end = Math.min(formulaSelection.value?.end ?? start, text.length);
  values.formula = text.slice(0, start) + expression + text.slice(end);
  const cursor = start + expression.length;
  formulaSelection.value = { start: cursor, end: cursor };
  return cursor;
}

async function insertFormula(expression: string) {
  if (readonly.value || loading.value || busy.value || error.value || !expression || !visible.value) return;
  const cursor = putFormula(expression);
  await nextTick();
  if (visible.value && props.kind === 'metric' && formulaElement.value?.isConnected) {
    formulaElement.value.focus();
    formulaElement.value.setSelectionRange(cursor, cursor);
  }
}

function insertRatio() {
  if (!ratioExpression.value || !canSubmit.value) return;
  void insertFormula(ratioExpression.value);
  clearRatio();
}

interface Level { name: string; api: string; source: string; note?: string }
interface Variant { code: string; label: string; default: boolean; api?: string; version?: string }
const previousLevels = ref<Level[]>([]);
const levels = ref<Level[]>([]), variants = ref<Variant[]>([]);

const propertyColumns: EditableColumn[] = [
  { key: 'name', title: '属性名称', width: '20%' },
  { key: 'type', title: '数据类型', width: '16%' },
  { key: 'source', title: '来源字段', width: '18%' },
  { key: 'roles', title: '角色与约束', width: '24%' },
  { key: 'desc', title: '业务说明' },
];
const levelColumns: EditableColumn[] = [
  { key: 'order', title: '顺序', width: '88px' },
  { key: 'name', title: '层级名称', width: '24%' },
  { key: 'source', title: '来源说明', width: '28%' },
  { key: 'note', title: '说明' },
];
const variantColumns: EditableColumn[] = [
  { key: 'code', title: '关联指标', width: '38%' },
  { key: 'label', title: '口径标签', width: '38%' },
  { key: 'default', title: '默认口径', width: '100px', align: 'center' },
];

const initialSnapshot = ref('');
const formSignature = () => JSON.stringify([values, properties.value, variants.value, values.kind === '码表' ? [] : levels.value]);
const dirty = computed(() => visible.value && !loading.value && !!initialSnapshot.value
  && (initialSnapshot.value !== formSignature() || ratioPending.value));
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
  loading.value = true; error.value = ''; assistantSourceHint.value = ''; lockVersion.value = undefined; choices.metricGroups = []; sourceProperties.value = []; initialSnapshot.value = ''; objectSection.value = 'basic'; selectedLevel.value = 0; focusedVariant.value = 0;
  metricReference.value = ''; metricOperation.value = ''; metricAmount.value = 1; metricPrecision.value = 2;
  clearRatio(); ratioOpen.value = false;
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
          api: String(p.api || createDefinitionCode('field')), name: String(p.name ?? ''), type: String(p.type ?? 'string'),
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
        levels.value = draft.levels.filter(l => l && typeof l === 'object').map(l => ({ name: String(l.name ?? ''), api: String(l.api || createDefinitionCode('level')), source: String(l.source ?? ''), note: String(l.note ?? '') }));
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
  await router.push({ path: '/build/data/connections', query: { ...router.currentRoute.value.query, sub: undefined, ...(id ? { ds: id } : {}) } });
}
watch(() => values.object, loadSourceProperties);

const sourceOptions = computed(() => {
  const options: { value: string; label: string; disabled?: boolean }[] = sources.value.map((s) => ({ value: s.id, label: `${s.name} · ${s.type}` }));
  const current = String(values.source ?? '');
  if (current && !options.some((o) => o.value === current)) options.unshift({ value: current, label: `${current}（历史来源，当前不可选择）`, disabled: true });
  return options;
});
const tableOptions = computed(() => {
  const options = catalogTables.value.map((t) => ({ value: `${t.schema}.${t.name}`, label: t.comment ? `${t.comment} · ${t.schema}.${t.name}` : `${t.schema}.${t.name}` }));
  const current = String(values.table ?? '');
  if (current && !options.some((o) => o.value === current)) options.unshift({ value: current, label: current });
  return options;
});
const sourceUnmatched = computed(() => { const current = String(values.source ?? ''); return !!current && !sources.value.some((s) => s.id === current); });
const tableUnmatched = computed(() => { const current = String(values.table ?? ''); return !!current && !catalogTables.value.some((t) => `${t.schema}.${t.name}` === current); });

watch(contextKey, () => { if (open.value) { open.value = false; message.info('身份或版本已切换，请重新打开定义表单'); } });

function cleanLabel<T extends { name: string; group?: string }>(rows: T[], item: T) {
  const duplicated = rows.filter(other => other.name === item.name).length > 1;
  return duplicated && item.group ? `${item.name}（${item.group}）` : item.name;
}
const metricGroupOptions = computed(() => choices.metricGroups.map(value => ({ value })));
const ownerOptions = computed(() => choices.owners.map((o) => ({ value: o.id, label: o.name })));
const objectOptions = computed(() => choices.objects.map((o) => ({ value: o.id, label: cleanLabel(choices.objects, o) })));
const propertyOptions = computed(() => sourceProperties.value.map((p) => ({ value: p.api, label: cleanLabel(sourceProperties.value, p) })));
const publishedMetrics = computed(() => choices.metrics.filter((m) => m.status === '已发布'));
const metricOptions = computed(() => publishedMetrics.value.map((m) => ({ value: m.id, label: cleanLabel(publishedMetrics.value, m) })));
const dimensionRows = computed(() => choices.dimensions.filter((d) => d.object));
const dimensionOptions = computed(() => dimensionRows.value.map((d) => ({ value: d.name, label: cleanLabel(dimensionRows.value, d) })));

function ensureGeneratedCodes() {
  const existing = props.kind === 'object' ? choices.objects : props.kind === 'metric' ? choices.metrics : choices.dimensions;
  if (!props.targetId && !resume.value) {
    while (!/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(values.api) || existing.some((item) => item.api === values.api || item.id === values.api)) {
      values.api = createDefinitionCode(props.kind);
    }
  }
  if (props.kind === 'object') {
    const used = new Set<string>();
    for (const p of properties.value) {
      const locked = lockedProperties.get(p) === p.api && originalProperties.value.some((orig) => orig.api === p.api);
      if (!locked && (!p.api?.trim() || !/^[a-z][a-z0-9_]*$/.test(p.api) || used.has(p.api))) {
        let next = createDefinitionCode('field');
        while (used.has(next)) next = createDefinitionCode('field');
        if (values.pk === p.api) values.pk = next;
        p.api = next;
      }
      used.add(p.api);
    }
  }
  if (props.kind === 'dimension' && values.kind !== '码表') {
    const used = new Set<string>();
    for (const l of levels.value) {
      const saved = isSavedLevel(l);
      if (!saved && (!l.api?.trim() || used.has(l.api))) {
        let next = createDefinitionCode('level');
        while (used.has(next)) next = createDefinitionCode('level');
        l.api = next;
      }
      used.add(l.api);
    }
  }
}

const validation = computed(() => {
  if (!values.name.trim() || !values.owner || !choices.owners.some((o) => o.id === values.owner)) return '请填写名称并选择负责人';
  if (values.name.length > 64 || values.group.length > 32) return '名称最多64字，分组最多32字';
  if (props.kind === 'object') {
    if (properties.value.some((p) => !p.name.trim())) return '请填写全部属性名称';
    if (values.pk && !properties.value.some((p) => p.api === values.pk)) return '主键须引用当前属性';
    if (properties.value.filter((p) => p.title).length > 1) return '标题属性只能有一个';
  }
  if (props.kind === 'dimension') {
    if (!['维度', '码表'].includes(String(values.kind))) return '请选择有效的维度或码表类型';
    if (values.kind === '维度' && !values.object) return '请选择来源对象';
    if (values.object && !choices.objects.some(o => o.id === values.object)) return '请选择真实来源对象';
    if (values.attr && !sourceProperties.value.some((p) => p.api === values.attr)) return '请选择该对象的真实属性';
    if (values.kind !== '码表' && levels.value.length > 32) return '层级至多32行';
    if (values.kind !== '码表' && levels.value.some((l) => !l.name.trim())) return '请填写全部层级名称';
    if (values.kind !== '码表' && new Set(levels.value.map((l) => l.name)).size !== levels.value.length) return '层级名称不能重复';
  }
  if (props.kind === 'metric') {
    if (ratioPending.value && !ratioExpression.value) return '请选择比率的分子和分母，小数位数可留空或填0至12';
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

function createPropertyRow(): DefinitionProperty {
  return {
    api: createDefinitionCode('field'), name: '', type: 'string', group: '其他', source: '', desc: '',
    visibility: 'normal', searchable: false, filterable: false, sortable: false, listed: true,
  };
}
function onRemoveProperty(row: DefinitionProperty) {
  if (values.pk === row.api) values.pk = '';
}
function setPrimary(p: DefinitionProperty, checked: boolean) {
  values.pk = checked && p.api ? p.api : values.pk === p.api ? '' : values.pk;
}
function setTitle(p: DefinitionProperty, checked: boolean) {
  if (checked) properties.value.forEach((other) => { if (other !== p) other.title = false; });
  p.title = checked;
}
function changeAttr(value: string) {
  const p = sourceProperties.value.find((item) => item.api === value);
  values.column = p?.source ?? '';
}
function setDefault(index: number) { variants.value.forEach((v, i) => v.default = i === index); }
function moveLevel(index: number, by: number) {
  const other = index + by;
  if (other < 0 || other >= levels.value.length) return;
  [levels.value[index], levels.value[other]] = [levels.value[other], levels.value[index]];
  selectedLevel.value = other;
}
function createLevelRow(): Level {
  return { name: '', api: createDefinitionCode('level'), source: '', note: '' };
}
function createVariantRow(): Variant {
  return { code: '', label: '', default: !variants.value.length };
}
function isSavedLevel(level: Level) {
  return previousLevels.value.some(saved => saved.api === level.api);
}

function scrollToSection(section: string) {
  void nextTick(() => {
    sectionRoot.value?.querySelector<HTMLElement>(`[data-def-section="${section}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

function focusValidation() {
  const text = validation.value;
  objectSection.value = 'basic';
  if (props.kind === 'object' && /属性|主键/.test(text)) {
    objectSection.value = 'properties';
    const index = properties.value.findIndex((property, at) => !property.name.trim() || !property.api.trim() || (!/^[a-z][a-z0-9_]*$/.test(property.api) && !(lockedProperties.get(property) === property.api && originalProperties.value.some(orig => orig.api === property.api))) || properties.value.findIndex(other => other.api === property.api) !== at);
    openProp.value = Math.max(0, index);
    scrollToSection('properties');
    return;
  }
  if (props.kind === 'dimension') {
    if (/来源对象|真实属性|来源属性/.test(text)) { objectSection.value = 'dimension-source'; scrollToSection('dimension-source'); return; }
    if (/层级/.test(text)) {
      objectSection.value = 'levels';
      selectedLevel.value = Math.max(0, levels.value.findIndex((level, at) => !level.name.trim() || !level.api.trim() || levels.value.findIndex(other => other.api === level.api || other.name === level.name) !== at));
      scrollToSection('levels');
      return;
    }
  }
  if (props.kind === 'metric') {
    if (/比率/.test(text)) { objectSection.value = 'formula'; ratioOpen.value = true; scrollToSection('formula'); return; }
    if (relationPlan.value && (text === relationValidation.value || text === choices.relationCatalogError)) {
      objectSection.value = 'aggregation';
      scrollToSection('aggregation');
      void nextTick(() => relationEditor.value?.focusInvalid());
      return;
    }
    if (/默认时间|时间字段|默认过滤/.test(text)) { objectSection.value = 'defaults'; scrollToSection('defaults'); return; }
    if (/变体|默认项/.test(text)) {
      objectSection.value = 'variants';
      focusedVariant.value = Math.max(0, variants.value.findIndex((variant, at) => !variant.code || !variant.label.trim() || !choices.metrics.some(metric => metric.id === variant.code && metric.status === '已发布') || variants.value.findIndex(other => other.code === variant.code || other.label.trim() === variant.label.trim()) !== at));
      scrollToSection('variants');
      return;
    }
  }
  scrollToSection('basic');
}

async function save() {
  if (!canSubmit.value) return;
  ensureGeneratedCodes();
  if (!canSave.value) { focusValidation(); message.warning(validation.value); return; }
  if (props.kind === 'metric' && ratioExpression.value) {
    putFormula(ratioExpression.value);
    clearRatio();
  }
  const key = contextKey(), my = seq; busy.value = true;
  try {
    const removed = props.kind === 'object'
      ? previousProperties.value.filter((p) => !properties.value.some((v) => v.api === p.api)).map((p) => p.name)
      : props.kind === 'dimension' && values.kind !== '码表'
        ? previousLevels.value.filter((l) => !levels.value.some((v) => v.api === l.api)).map((l) => l.name)
        : [];
    if (removed.length && !await confirm.ask({
      title: '确认从定义中移除',
      target: values.name,
      fields: [{ label: '移除条目', value: removed.join('、') }],
      impact: '保存后立即生效，后续查询和操作将使用更新后的定义。',
      okText: '保存移除改动',
      danger: true,
    })) return;
    if (my !== seq || key !== contextKey() || readonly.value) return;
    const payload = {
      ...values,
      levels: values.kind === '码表' ? [] : levels.value.map(({ name, api, source, note }) => ({ name, api, source, note })),
      variants: variants.value.map((v) => ({ code: v.code, label: v.label.trim(), default: v.default })),
    };
    const rows = properties.value.map((p) => ({
      ...p,
      pk: p.api === values.pk ? true : p.pk ? false : undefined,
      ...(p.visibility === 'hidden' ? { filterable: false, sortable: false, listed: false } : {}),
      ...(p.sensitive ? { filterable: false } : {}),
      ...(p.type === 'long_text' ? { filterable: false, sortable: false } : {}),
    }));
    const result = await saveDefinition(props.kind, payload, rows, original.value, originalProperties.value, opts.value ?? { join: props.crId }, resume.value, previousProperties.value, lockVersion.value);
    if (my !== seq || key !== contextKey()) return;
    initialSnapshot.value = formSignature();
    message.success('已保存并生效');
    emit('saved', result);
    open.value = false;
  } catch (e) {
    if (my === seq && key === contextKey()) {
      resume.value = (e as { crId?: string }).crId ?? resume.value;
      if (resume.value && !resumeApi.value) resumeApi.value = values.api;
      message.error(`${e instanceof Error ? e.message : String(e)}${resume.value ? `（草稿 ${resume.value}，输入已保留）` : ''}`);
    }
  } finally {
    if (my === seq && key === contextKey()) busy.value = false;
  }
}
</script>

<template>
  <FormModal :open="visible" size="wide" :title="pageTitle" :dirty="dirty" :saving="busy" :can-save="canSubmit"
    :readonly="readonly" @back="close" @cancel="close" @save="save">
    <div ref="sectionRoot" class="de-wrap">
      <a-alert v-if="readonly" type="warning" :message="reason" show-icon class="de-alert" />
      <a-alert v-if="error" type="error" :message="error" show-icon class="de-alert">
        <template #action><a-button size="small" @click="load">重试加载</a-button></template>
      </a-alert>
      <a-alert v-if="sourceError" type="error" :message="sourceError" show-icon class="de-alert">
        <template #action><a-button size="small" @click="loadSourceProperties">重试来源属性</a-button></template>
      </a-alert>

      <a-spin :spinning="loading">
        <a-form layout="vertical" :disabled="readonly || busy || loading || !!error" class="de-form">
          <!-- 基本信息 -->
          <section data-def-section="basic" class="de-section">
            <h3 class="de-h3">基本信息</h3>
            <div class="de-grid">
              <a-form-item label="名称" required><a-input v-model:value="values.name" :maxlength="64" placeholder="填写业务名称" /></a-form-item>
              <a-form-item label="负责人" required><a-select v-model:value="values.owner" :options="ownerOptions" placeholder="选择负责人" show-search option-filter-prop="label" /></a-form-item>
              <a-form-item :label="kind === 'metric' ? '指标分类' : '业务分组'">
                <a-auto-complete
                  v-if="kind === 'metric'"
                  :value="values.group"
                  :options="metricGroupOptions"
                  :default-active-first-option="false"
                  :filter-option="(input: string, option: { value: string }) => option.value.toLowerCase().includes(input.toLowerCase())"
                  placeholder="选择或输入分类"
                  allow-clear
                  @update:value="(v: unknown) => { values.group = String(v ?? '').slice(0, 32); }"
                />
                <a-input v-else v-model:value="values.group" :maxlength="32" placeholder="例如：交易、设备、组织" />
              </a-form-item>
              <a-form-item v-if="kind === 'object'" label="业务域"><a-input v-model:value="values.domain" :maxlength="64" placeholder="所属业务域" /></a-form-item>
              <a-form-item v-if="kind === 'metric'" label="单位"><a-input v-model:value="values.unit" :maxlength="16" placeholder="例如：元、单、%" /></a-form-item>
              <a-form-item v-if="kind === 'metric'" label="计算方式">
                <a-select v-model:value="relationMode" :options="[{ value: 'formula', label: '公式或引用指标' }, { value: 'relation', label: '关系明细聚合' }]" />
              </a-form-item>
            </div>
            <a-form-item v-if="kind === 'object'" label="业务说明"><a-textarea v-model:value="values.desc" :auto-size="{ minRows: 2, maxRows: 4 }" placeholder="简要说明该对象承载的业务含义" /></a-form-item>
          </section>

          <!-- 对象：数据来源 -->
          <section v-if="kind === 'object'" data-def-section="source" class="de-section" aria-label="对象数据来源">
            <h3 class="de-h3">数据来源</h3>
            <div class="de-grid">
              <a-form-item label="数据连接" tooltip="记录对象来源；读写授权在数据源与同步中管理。">
                <a-select v-model:value="values.source" show-search allow-clear option-filter-prop="label" :options="sourceOptions" placeholder="选择数据连接" @change="pickSource" />
                <div v-if="sourcesError" class="de-hint c-error">连接列表加载失败：{{ sourcesError }}</div>
                <div v-else-if="sourceUnmatched" class="de-hint">原来源当前不可选择，可保留历史记录或改选已支持的连接。</div>
              </a-form-item>
              <a-form-item label="源表">
                <a-select v-model:value="values.table" show-search allow-clear option-filter-prop="label" :options="tableOptions" :disabled="!values.source" placeholder="选择源表" />
                <div v-if="tableUnmatched && !catalogError" class="de-hint">当前源表不在连接目录中，保存时原样保留。</div>
                <div v-if="sources.some((s) => s.id === values.source) && !catalogTables.length && !catalogError" class="de-hint">
                  尚未获取库表目录。<a-button type="link" size="small" @click="openConnection">前往数据连接刷新</a-button>
                </div>
                <div v-if="catalogError" class="de-hint c-error">库表加载失败：{{ catalogError }}</div>
              </a-form-item>
              <a-form-item label="冲突策略"><a-select v-model:value="values.conflict" :options="['用户编辑优先', '源系统优先'].map((v) => ({ value: v, label: v }))" /></a-form-item>
              <a-form-item label="同步周期说明" tooltip="实际同步计划在数据连接中配置。"><a-input v-model:value="values.sync" :maxlength="128" placeholder="例如：实时同步、每日凌晨全量" /></a-form-item>
            </div>
          </section>

          <!-- 对象：属性定义（可编辑表格，全量可见） -->
          <section v-if="kind === 'object'" data-def-section="properties" class="de-section" aria-label="对象属性定义">
            <div class="de-section-head">
              <h3 class="de-h3">属性定义</h3>
              <div class="de-pk-pick">
                <span class="de-pk-label">主键属性</span>
                <a-select v-model:value="values.pk" allow-clear placeholder="选择主键" class="de-pk-select"
                  :options="properties.filter(property => property.api).map(property => ({ value: property.api, label: property.name || '未命名属性' }))" />
              </div>
            </div>
            <EditableTable v-model:rows="properties" :columns="propertyColumns" :row-key="(row, idx) => row.api || idx"
              :create-row="createPropertyRow" add-text="添加属性" empty-text="尚未添加属性" :disabled="readonly || busy || loading"
              @remove="onRemoveProperty">
              <template #cell-name="{ row, index }">
                <a-input v-model:value="row.name" :maxlength="64" placeholder="属性名称" :status="openProp === index && !row.name.trim() ? 'error' : undefined" />
              </template>
              <template #cell-type="{ row }">
                <div class="de-type-cell">
                  <a-select v-model:value="row.type" :options="propTypeOptions" />
                  <a-input v-if="row.type === 'enum'" v-model:value="row.enumName" :maxlength="64" placeholder="枚举字典名" />
                </div>
              </template>
              <template #cell-source="{ row }">
                <a-input v-model:value="row.source" :maxlength="256" placeholder="物理列名" />
              </template>
              <template #cell-roles="{ row }">
                <div class="de-role-cell">
                  <a-checkbox :checked="!!row.api && values.pk === row.api" :disabled="!row.api" @change="setPrimary(row, $event.target.checked)">主键</a-checkbox>
                  <a-checkbox :checked="!!row.title" @change="setTitle(row, $event.target.checked)">标题</a-checkbox>
                  <a-checkbox v-model:checked="row.filterable" :disabled="row.visibility === 'hidden' || row.sensitive || row.type === 'long_text'">可筛选</a-checkbox>
                  <a-checkbox v-model:checked="row.sensitive">敏感</a-checkbox>
                  <a-popover trigger="click" placement="bottomRight">
                    <template #content>
                      <div class="de-prop-more">
                        <div class="de-prop-more-grid">
                          <label>分组<a-input v-model:value="row.group" :maxlength="32" /></label>
                          <label>展示层级<a-select v-model:value="row.visibility" :options="visibilityOptions" /></label>
                          <label>单位<a-input v-model:value="row.unit" :maxlength="16" /></label>
                          <label>格式<a-input v-model:value="row.format" :maxlength="32" /></label>
                          <label>排序序号<a-input-number v-model:value="row.order" :min="0" :precision="0" /></label>
                          <label>列宽<a-input-number v-model:value="row.listWidth" :min="1" :precision="0" /></label>
                        </div>
                        <div class="de-prop-more-flags">
                          <a-checkbox v-model:checked="row.dim">可分组</a-checkbox>
                          <a-checkbox v-model:checked="row.searchable">可搜索</a-checkbox>
                          <a-checkbox v-model:checked="row.sortable" :disabled="row.visibility === 'hidden' || row.type === 'long_text'">可排序</a-checkbox>
                          <a-checkbox v-model:checked="row.listed" :disabled="row.visibility === 'hidden'">列表显示</a-checkbox>
                        </div>
                      </div>
                    </template>
                    <button type="button" class="de-more-btn" title="更多属性设置" aria-label="更多属性设置"><SettingOutlined /></button>
                  </a-popover>
                </div>
              </template>
              <template #cell-desc="{ row }">
                <a-input v-model:value="row.desc" placeholder="业务说明" />
              </template>
            </EditableTable>
          </section>

          <!-- 指标：关系明细聚合 -->
          <section v-if="kind === 'metric' && relationPlan" data-def-section="aggregation" class="de-section">
            <h3 class="de-h3">关系聚合</h3>
            <a-alert v-if="choices.relationCatalogError" type="error" :message="choices.relationCatalogError" show-icon class="de-alert" />
            <RelationMetricEditor v-if="relationPlan && !loading" ref="relationEditor" :plan="relationPlan" :objects="choices.objects"
              :links="choices.links" :disabled="readonly || busy || !!error" @fields="relationFields = $event" @invalid="relationValidation = $event" />
          </section>

          <!-- 指标：计算公式 -->
          <section v-if="kind === 'metric'" data-def-section="formula" class="de-section">
            <h3 class="de-h3">{{ relationPlan ? '最终计算公式' : '计算公式' }}</h3>
            <a-form-item>
              <a-select v-if="relationPlan" :value="undefined" class="de-measure-pick" aria-label="插入度量" placeholder="插入上方已配置的度量"
                :options="relationPlan.measures.map(measure => ({ value: measure.id, label: measure.id }))" @change="(id: string) => insertFormula(id)" />
              <div v-else class="de-inserter">
                <div class="de-inserter-controls">
                  <a-select v-model:value="metricReference" aria-label="引用已发布指标" show-search option-filter-prop="label" allow-clear
                    placeholder="选择要引用的已发布指标" :options="referenceCandidates.map(m => ({ value: m.id, label: cleanLabel(referenceCandidates, m) }))" />
                  <a-select v-model:value="metricOperation" aria-label="指标引用运算" :options="metricOperations" />
                  <a-button :disabled="!metricExpression || readonly || loading || busy || !!error" @click="insertFormula(metricExpression)">插入光标处</a-button>
                </div>
                <div v-if="windowOperations.includes(metricOperation) || metricOperation === 'ROUND'" class="de-inserter-param">
                  <label v-if="metricOperation === 'ROUND'">小数位数<a-input-number v-model:value="metricPrecision" aria-label="小数位数" :min="0" :max="10" :precision="0" /></label>
                  <label v-else>窗口期数<a-input-number v-model:value="metricAmount" aria-label="窗口期数" :min="1" :max="93" :precision="0" /></label>
                </div>
                <code v-if="metricExpression" class="de-inserter-preview num">{{ metricExpression }}</code>
              </div>
              <Disclosure v-model:open="ratioOpen" title="插入比率">
                <div class="de-inserter">
                  <div class="de-inserter-controls">
                    <a-select v-model:value="numerator" aria-label="比率分子" show-search option-filter-prop="label" allow-clear
                      placeholder="选择分子" :options="ratioOptions" />
                    <a-select v-model:value="denominator" aria-label="比率分母" show-search option-filter-prop="label" allow-clear
                      placeholder="选择分母" :options="ratioOptions" />
                    <a-button :disabled="!ratioExpression || !canSubmit" @click="insertRatio">插入光标处</a-button>
                  </div>
                  <div class="de-inserter-param">
                    <label>小数位数<a-input-number v-model:value="ratioPrecision" aria-label="比率小数位数"
                      :min="0" :max="12" :precision="0" placeholder="不舍入" /></label>
                  </div>
                </div>
              </Disclosure>
              <a-textarea v-model:value="values.formula" :rows="5" placeholder="填写指标计算公式"
                @focus="captureFormulaSelection" @click="captureFormulaSelection" @keyup="captureFormulaSelection" @select="captureFormulaSelection" @input="captureFormulaSelection" />
            </a-form-item>
          </section>

          <!-- 指标：时间与维度 -->
          <section v-if="kind === 'metric'" data-def-section="defaults" class="de-section">
            <h3 class="de-h3">时间与允许维度</h3>
            <div class="de-grid">
              <a-form-item label="时间字段" tooltip="按时间范围查询时使用该字段。">
                <a-select v-if="relationPlan" v-model:value="values.timeField"
                  :options="relationFields.filter(f => ['date', 'timestamp', 'datetime', '日期', '日期时间'].includes(f.type))"
                  show-search option-filter-prop="label" placeholder="选择关系图中的时间字段" allow-clear />
                <a-input v-else v-model:value="values.timeField" :maxlength="256" placeholder="例如：SalesOrder.created_at" allow-clear />
              </a-form-item>
              <a-form-item label="默认过滤条件" tooltip="提问未限定时自动附加；多个条件用分号分隔。">
                <a-input v-model:value="values.defaultFilter" :maxlength="256" placeholder="例如：status = 已完成" allow-clear />
              </a-form-item>
              <a-form-item v-if="relationPlan" label="向默认过滤插入字段">
                <a-select :value="undefined" :options="relationFields" show-search option-filter-prop="label" placeholder="选择属性插入"
                  @change="(field: string) => values.defaultFilter = `${values.defaultFilter || ''}${field}`" />
              </a-form-item>
              <a-form-item label="未指定时间范围时">
                <a-select v-model:value="defaultRangeMode" :options="[{ value: 'none', label: '追问时间范围' }, { value: 'rolling_days', label: '默认最近若干天（含今天）' }]" />
              </a-form-item>
              <a-form-item v-if="defaultRangeMode === 'rolling_days'" label="默认天数" required>
                <a-input-number v-model:value="defaultRangeDays" :min="1" :max="93" :precision="0" placeholder="1–93" />
              </a-form-item>
            </div>
            <a-form-item label="允许拆分的维度"><a-select v-model:value="values.dims" mode="multiple" max-tag-count="responsive" :options="dimensionOptions" placeholder="选择可按其分组统计的维度" /></a-form-item>
          </section>

          <!-- 指标：口径变体 -->
          <section v-if="kind === 'metric'" data-def-section="variants" class="de-section">
            <h3 class="de-h3">口径变体</h3>
            <EditableTable v-model:rows="variants" :columns="variantColumns" :row-key="(_, idx) => idx"
              :create-row="createVariantRow" :max="32" add-text="添加口径变体" empty-text="未配置多口径变体" :disabled="readonly || busy || loading">
              <template #cell-code="{ row }">
                <a-select v-model:value="row.code" :options="metricOptions" show-search option-filter-prop="label" placeholder="选择已发布指标" />
              </template>
              <template #cell-label="{ row }">
                <a-input v-model:value="row.label" :maxlength="64" placeholder="口径标签，如：含税、不含税" />
              </template>
              <template #cell-default="{ row, index }">
                <a-radio :checked="row.default" @change="setDefault(index)">默认</a-radio>
              </template>
            </EditableTable>
          </section>

          <!-- 维度与字典：来源设置 -->
          <section v-if="kind === 'dimension'" data-def-section="dimension-source" class="de-section">
            <h3 class="de-h3">来源设置</h3>
            <a-alert v-if="assistantSourceHint" type="warning" :message="assistantSourceHint" show-icon class="de-alert" />
            <div class="de-grid">
              <a-form-item label="类型"><a-select v-model:value="values.kind" :options="[{ value: '维度', label: '分析维度' }, { value: '码表', label: '枚举字典' }]" /></a-form-item>
              <a-form-item label="来源对象" :required="values.kind === '维度'">
                <a-select v-model:value="values.object" :allow-clear="values.kind === '码表'" show-search option-filter-prop="label"
                  :placeholder="values.kind === '码表' ? '可选，留空作为独立枚举字典' : '选择来源对象'" :options="objectOptions"
                  @change="values.object = values.object || ''; values.attr = ''; values.column = ''" />
              </a-form-item>
              <a-form-item label="来源属性"><a-select v-model:value="values.attr" allow-clear :disabled="!values.object" :options="propertyOptions" show-search option-filter-prop="label" @change="changeAttr" /></a-form-item>
              <a-form-item label="物理源列"><a-input v-model:value="values.column" disabled /></a-form-item>
              <a-form-item label="取值来源"><a-input v-model:value="values.valueSrc" :maxlength="256" /></a-form-item>
              <a-form-item label="同步说明"><a-input v-model:value="values.sync" :maxlength="128" /></a-form-item>
            </div>
            <a-form-item label="说明"><a-textarea v-model:value="values.desc" :auto-size="{ minRows: 2, maxRows: 4 }" /></a-form-item>
          </section>

          <!-- 维度：层级定义 -->
          <section v-if="kind === 'dimension' && values.kind !== '码表'" data-def-section="levels" class="de-section">
            <h3 class="de-h3">层级定义</h3>
            <EditableTable v-model:rows="levels" :columns="levelColumns" :row-key="(row, idx) => row.api || idx"
              :create-row="createLevelRow" :max="32" add-text="添加层级" empty-text="单层维度（可添加多级下钻层级）" :disabled="readonly || busy || loading">
              <template #cell-order="{ index }">
                <span class="de-level-order">
                  <span class="num">{{ index + 1 }}</span>
                  <button type="button" class="de-icon-btn" :disabled="index === 0" title="上移" @click="moveLevel(index, -1)"><ArrowUpOutlined /></button>
                  <button type="button" class="de-icon-btn" :disabled="index === levels.length - 1" title="下移" @click="moveLevel(index, 1)"><ArrowDownOutlined /></button>
                </span>
              </template>
              <template #cell-name="{ row }">
                <a-input v-model:value="row.name" :disabled="isSavedLevel(row)" :maxlength="64" placeholder="层级名称" />
              </template>
              <template #cell-source="{ row }">
                <a-input v-model:value="row.source" :maxlength="256" placeholder="来源对象或字段说明" />
              </template>
              <template #cell-note="{ row }">
                <a-input v-model:value="row.note" :maxlength="4000" placeholder="说明" />
              </template>
            </EditableTable>
          </section>
        </a-form>
      </a-spin>
    </div>
  </FormModal>
</template>

<style scoped>
.de-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.de-alert { margin-bottom: 4px; }
.de-form { display: flex; flex-direction: column; font-size: var(--font-body); }
.de-section { padding: 16px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.de-section:first-child { padding-top: 4px; }
.de-section:last-child { border-bottom: 0; }
.de-section-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-bottom: 12px; }
.de-section-head .de-h3 { margin: 0; }
.de-h3 { margin: 0 0 14px; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.de-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.de-form :deep(.ant-form-item) { margin-bottom: 14px; }
.de-code-item { max-width: 420px; margin-bottom: 0 !important; }
.de-hint { margin-top: 4px; font-size: var(--font-secondary); color: var(--text-3); }
.de-pk-pick { display: inline-flex; align-items: center; gap: 8px; }
.de-pk-label { font-size: var(--font-secondary); color: var(--text-2); white-space: nowrap; }
.de-pk-select { width: 220px; }
.de-type-cell { display: flex; flex-direction: column; gap: 4px; }
.de-role-cell { display: flex; align-items: center; flex-wrap: wrap; gap: 2px 8px; }
.de-role-cell :deep(.ant-checkbox-wrapper) { margin-inline-start: 0; font-size: var(--font-secondary); }
.de-more-btn { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; padding: 0; border: 0; border-radius: var(--radius-control); background: transparent; color: var(--text-3); cursor: pointer; }
.de-more-btn:hover { background: var(--surface-subtle, var(--g2)); color: var(--text-1); }
.de-prop-more { width: 340px; display: flex; flex-direction: column; gap: 10px; font-size: var(--font-secondary); }
.de-prop-more-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; }
.de-prop-more-grid label { display: flex; flex-direction: column; gap: 4px; color: var(--text-3); }
.de-prop-more-grid :deep(.ant-input-number), .de-prop-more-grid :deep(.ant-select) { width: 100%; }
.de-prop-more-flags { display: flex; flex-wrap: wrap; gap: 4px 12px; padding-top: 4px; border-top: 1px solid var(--line-subtle, var(--g4)); }
.de-prop-more-code { display: flex; flex-direction: column; gap: 4px; padding-top: 6px; border-top: 1px solid var(--line-subtle, var(--g4)); color: var(--text-3); }
.de-measure-pick { width: min(360px, 100%); margin-bottom: 10px; }
.de-inserter { display: grid; gap: 8px; margin-bottom: 10px; padding: 12px; border: var(--border); border-radius: var(--radius-panel); background: var(--surface-subtle, var(--g2)); }
.de-inserter-controls { display: grid; grid-template-columns: minmax(180px, 1fr) minmax(150px, 0.6fr) auto; gap: 8px; }
.de-inserter-param, .de-inserter-param label { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-size: var(--font-secondary); color: var(--text-2); }
.de-inserter-preview { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.de-level-order { display: inline-flex; align-items: center; gap: 4px; }
.de-icon-btn { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; padding: 0; border: 0; border-radius: 3px; background: transparent; color: var(--text-3); cursor: pointer; }
.de-icon-btn:hover:not(:disabled) { color: var(--text-1); background: var(--surface-subtle, var(--g2)); }
.de-icon-btn:disabled { opacity: 0.35; cursor: not-allowed; }
@media (max-width: 760px) {
  .de-wrap { padding: 12px 16px 32px; }
  .de-grid { grid-template-columns: minmax(0, 1fr); }
  .de-inserter-controls { grid-template-columns: minmax(0, 1fr); }
}
</style>
