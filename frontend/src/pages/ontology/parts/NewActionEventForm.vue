<script setup lang="ts">
import EditableTable, { type EditableColumn } from '@/components/EditableTable.vue';
import FormModal from '@/components/layout/FormModal.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

import { computed, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { apiClient, currentApiContext, isApiError, type PageResult } from '@/api/http';
import { actionContextKey, loadWritebackSystems, crWriteOn, crStart, crErrText, fetchCR, fetchCRItems, saveCRItems, crChanges, type CRKind } from '@/api/action';
import { useReadonly } from '@/composables/useReadonly';
import { useConfirmStore } from '@/stores/confirm';
import { applyModelChange, fetchCurrentAfterWrite } from '@/api/static';
import ActionExecutionEditor from './ActionExecutionEditor.vue';
import ConditionReferencePicker from './ConditionReferencePicker.vue';
import HttpEndpointSelect from './HttpEndpointSelect.vue';
import PayloadSchemaEditor from '../PayloadSchemaEditor.vue';
import type { ActionParam, ActionType } from '@/mock/actionEvent';

interface Field { k: string; label: string; kind?: 'input' | 'select' | 'switch' | 'textarea'; options?: { value: any; label: string }[]; required?: boolean }
interface RowForm { title: string; fields: () => Field[]; blank: () => Record<string, any> }
interface DraftRow { key: string; op: 'add' | 'update' | 'delete'; after?: unknown }
const props = defineProps<{ kind: CRKind; options: { join?: string; title?: string; desc?: string }; rowForms: Record<string, RowForm>; assistantDraft?: Record<string, unknown> }>();
const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ saved: [id: string] }>();
const router = useRouter();
const route = useRoute();
const confirm = useConfirmStore();
const { readonly, reason } = useReadonly();
const api = apiClient('static');
const action = apiClient('action');
const lockVersion = ref<number>();
const dynamic = apiClient('dynamic');
const form = reactive<Record<string, any>>({});
const rows = reactive<Record<string, Record<string, any>[]>>({});
const owners = ref<{ id: string; name: string }[]>([]);
const objects = ref<{ id: string; name: string; api: string; status?: string }[]>([]);
const rules = ref<{ id: string; name: string }[]>([]);
const busy = ref(false);
const loading = ref(false);
const error = ref('');
const saveError = ref('');
const savedState = ref('');
const initialState = ref('');
const fingerprint = computed(() => JSON.stringify([form, rows]));
const saved = computed(() => !!savedState.value && savedState.value === fingerprint.value);
const baseline: Record<string, DraftRow[]> = {};
const crId = ref('');
const version = ref<number>();
const loadedKey = ref('');
const activeTab = ref('def');
const selectedRows = reactive<Record<string, number>>({});
const rowIds = new WeakMap<object, symbol>();
function rowId(row: object) {
  if (!rowIds.has(row)) rowIds.set(row, Symbol());
  return rowIds.get(row)!;
}
const rowNumbers = new WeakMap<object, number>();
let nextRowNumber = 1;
function rowKeyId(row: object) {
  if (!rowNumbers.has(row)) rowNumbers.set(row, nextRowNumber++);
  return rowNumbers.get(row)!;
}
const dirty = computed(() => open.value && !loading.value && fingerprint.value !== (savedState.value || initialState.value));
const formDisabled = computed(() => readonly.value || busy.value || loading.value || !validContext.value);
const INTERNAL_TYPE_LABEL: Record<string, string> = { 字符串: '文本', 文本: '长文本', 布尔: '是/否', 枚举: '枚举选项', 枚举列表: '枚举多选' };
const formatOptionLabels = (options?: { value: any; label: string }[]) =>
  (options ?? []).map((o) => ({ value: o.value, label: INTERNAL_TYPE_LABEL[o.label] ?? o.label }));
const basicFields = computed(() => fields.value.filter(f => f.k !== 'api'));
const paramEditColumns: EditableColumn[] = [
  { key: 'name', title: '参数名称', width: '22%' },
  { key: 'type', title: '数据类型', width: '20%' },
  { key: 'required', title: '必填', width: '68px', align: 'center' },
  { key: 'def', title: '默认值', width: '22%' },
  { key: 'rule', title: '校验规则' },
];
const condEditColumns: EditableColumn[] = [
  { key: 'kind', title: '模板', width: '128px' },
  { key: 'name', title: '条件名称', width: '18%' },
  { key: 'expr', title: '表达式与引用' },
  { key: 'fail', title: '不满足时提示', width: '24%' },
];
const payloadEditColumns: EditableColumn[] = [
  { key: 'name', title: '字段名称', width: '18%' },
  { key: 'type', title: '数据类型', width: '140px' },
  { key: 'required', title: '必填', width: '72px', align: 'center' },
  { key: 'desc', title: '说明与结构' },
  { key: 'sample', title: '示例值', width: '20%' },
];
const subEditColumns: EditableColumn[] = [
  { key: 'kind', title: '类型', width: '128px' },
  { key: 'name', title: '订阅方', width: '24%' },
  { key: 'filter', title: '过滤条件', width: '20%' },
  { key: 'then', title: '收到后动作' },
  { key: 'status', title: '状态', width: '110px' },
];
function tableColumns(section: string): EditableColumn[] {
  if (section === 'params') return paramEditColumns;
  if (section === 'conds') return condEditColumns;
  if (section === 'payload') return payloadEditColumns;
  return subEditColumns;
}
function ensureSectionBlank(section: string) {
  return props.rowForms[section].blank();
}
const executionEditors = ref<{ validate: () => boolean; section: string; row: Record<string, any> }[]>([]);
const newAction = computed(() => ({ ...form, id: form.api, target: objects.value.find(o => o.id === form.targetKind)?.name ?? '', targetApi: objects.value.find(o => o.id === form.targetKind)?.api ?? '' }) as ActionType);
const label = computed(() => props.kind === 'action' ? '动作类型' : '事件类型');
const validContext = computed(() => loadedKey.value === actionContextKey());
const platformActionEvent = computed(() => props.kind === 'event' && form.api === 'ActionExecuted' && form.source === '动作');
const fields = computed<Field[]>(() => [
  { k: 'name', label: '名称', required: true }, { k: 'api', label: '标识', required: false },
  ...(props.kind === 'action' ? [
    { k: 'group', label: '分组' }, { k: 'targetKind', label: '关联对象', kind: 'select', required: true },
  ] : [
    { k: 'source', label: '来源', kind: 'select', required: true, options: ['数据同步', '规则', '动作', '外部系统'].map(value => ({ value, label: value })) },
    { k: 'sourceRef', label: '来源说明' }, { k: 'ruleId', label: '来源规则', kind: 'select' },
    { k: 'objKind', label: '关联对象', kind: 'select', required: true },
  ]) as Field[],
  { k: 'owner', label: '负责人', kind: 'select', required: true }, { k: 'desc', label: '说明', kind: 'textarea' },
  ...(props.kind === 'action' ? [
    { k: 'runners', label: '允许发起人' },
  ] : [
    { k: 'dedupKey', label: '去重键' }, { k: 'dedupWindow', label: '去重窗口' },
    { k: 'retention', label: '保留时长' }, { k: 'delivery', label: '投递保证' }, { k: 'ordering', label: '顺序保证' },
  ]) as Field[],
]);
const choices = (field: Field) => field.k === 'owner' ? owners.value.map(u => ({ value: u.id, label: u.name }))
  : ['targetKind', 'objKind'].includes(field.k) ? [
    ...objects.value.map(o => ({ value: o.id, label: o.name })),
    ...(field.k === 'objKind' && platformActionEvent.value ? [{ value: 'platform:ActionRun', label: '动作执行记录（平台）' }] : []),
  ]
    : field.k === 'ruleId' ? rules.value.map(r => ({ value: r.id, label: r.name })) : field.options;
const rowKey = (section: string, row: Record<string, any>) => section === 'config' ? 'cfg'
  : section === 'edits' ? `${row.op}:${row.obj}` : String(row.api ?? row.target ?? row.name ?? '');
const rowChoices = (section: string | number, field: Field) => props.kind === 'action' && section === 'params' && field.k === 'type' ? [
  ...(field.options ?? []).filter(option => !String(option.value).startsWith('对象引用')),
  ...objects.value.map(o => ({ value: `对象引用 · ${o.api}`, label: `对象引用 · ${o.name}` })),
] : field.options;
function validSchema(node: any, depth = 0): boolean {
  if (depth > 4) return false;
  if (node.type === '对象') {
    const fields = node.schema?.fields;
    return Array.isArray(fields) && fields.length > 0 && fields.length <= 100 && new Set(fields.map((f: any) => f.api)).size === fields.length && fields.every((f: any) => f.name?.trim() && /^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(f.api) && validSchema(f, depth + 1));
  }
  if (node.type === '数组') return !!node.schema?.item && validSchema(node.schema.item, depth + 1);
  return true;
}
const canSave = computed(() => !readonly.value && action.isReal() && lockVersion.value !== undefined && !busy.value && !loading.value && validContext.value && !error.value
  && fields.value.every(f => !f.required || String(form[f.k] ?? '').trim())
  && /^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(form.api ?? '')
  && (props.kind !== 'event' || form.source !== '规则' || !!form.ruleId)
  && Object.entries(props.rowForms).every(([section, spec]) => {
    const values = rows[section] ?? [];
    return new Set(values.map(row => rowKey(section, row))).size === values.length
      && values.every(row => (section !== 'payload' || validSchema(row))
        && (section !== 'subs' || row.kind !== '规则' || !!String(row.ruleId ?? '').trim())
        && spec.fields().every(f => !f.required || (section === 'config' && !row.sysId) || String(row[f.k] ?? '').trim()));
  }));

async function load() {
  const ctx = { ...currentApiContext() }, key = actionContextKey(ctx);
  loadedKey.value = key; loading.value = true; error.value = ''; saveError.value = ''; savedState.value = ''; lockVersion.value = undefined;
  for (const section of Object.keys(baseline)) delete baseline[section];
  owners.value = []; objects.value = []; rules.value = []; crId.value = ''; version.value = undefined;
  for (const k of Object.keys(form)) delete form[k];
  Object.assign(form, { name: '', api: createDefinitionCode(props.kind), group: '', targetKind: null, objKind: null, owner: '', desc: '', source: '外部系统', sourceRef: '', ruleId: null, retention: '30 天', runners: '', approval: '免审', dedupKey: '', dedupWindow: '24 小时', delivery: '', ordering: '' });
  for (const section of Object.keys(props.rowForms)) { rows[section] = []; selectedRows[section] = 0; }
  initialState.value = fingerprint.value;
  const options = { readonlyParams: false, headers: { 'X-Demo-As': ctx.demoAs ?? '', 'X-Ontology-Id': ctx.ontologyId ?? '' }, query: { ver: ctx.ver, previewAs: ctx.previewAs } };
  try {
    lockVersion.value = (await fetchCurrentAfterWrite()).lockVersion;
    const [people, first] = await Promise.all([
      api.get<{ id: string; name: string }[]>('/build/owners', { ...options, query: { ...options.query, kind: props.kind } }),
      api.get<PageResult<{ id: string; name: string; api: string; status?: string }>>('/object-types', { ...options, query: { ...options.query, page: 1, size: 200 } }),
      props.kind === 'action' ? loadWritebackSystems() : Promise.resolve(),
    ]);
    if (key !== actionContextKey() || !open.value) return;
    const all = [...first.items];
    for (let page = 2; all.length < first.total; page++) {
      const next = await api.get<typeof first>('/object-types', { ...options, query: { ...options.query, page, size: 200 } });
      if (key !== actionContextKey() || !open.value) return;
      if (!next.items.length) throw new Error('对象目录分页不完整');
      all.push(...next.items);
    }
    owners.value = people; objects.value = all.filter(o => !o.status || o.status === '已发布');
    form.owner = people.find(u => u.id === ctx.demoAs)?.id ?? '';
    initialState.value = fingerprint.value;
    if (props.kind === 'action' && props.assistantDraft) for (const field of ['name', 'api', 'group', 'targetKind', 'desc']) {
      if (typeof props.assistantDraft[field] === 'string') form[field] = props.assistantDraft[field];
    }
    if (props.kind === 'event' && props.assistantDraft) {
      for (const field of ['name', 'api', 'sourceRef', 'desc', 'dedupKey', 'dedupWindow', 'retention']) {
        if (typeof props.assistantDraft[field] === 'string') form[field] = props.assistantDraft[field];
      }
      const source = props.assistantDraft.source;
      form.source = typeof source === 'string' && ['数据同步', '规则', '动作', '外部系统'].includes(source) ? source : '';
      const object = props.assistantDraft.objKind;
      if (typeof object === 'string') {
        const matches = objects.value.filter(o => [o.id, o.api, o.name].includes(object));
        if (matches.length === 1) form.objKind = matches[0].id;
      }
    }
    const restoredId = String(route.query.createType ?? '');
    const restoredCr = String(route.query.createCr ?? '');
    if (restoredId && restoredCr) {
      const header = await fetchCR(restoredCr);
      const items = await fetchCRItems(restoredCr, { kind: props.kind, targetId: restoredId });
      if (key !== actionContextKey() || !open.value) return;
      crId.value = header.id; version.value = header.lockVersion; form.api = restoredId;
      for (const item of items) {
        (baseline[item.section] ??= []).push({ key: item.key, op: item.op, after: item.after });
        if (item.op === 'delete') continue;
        if (item.section === 'def') form[item.key] = item.after;
        else if (item.section in props.rowForms) rows[item.section].push(item.after as Record<string, any>);
      }
      if (!people.some(u => u.id === form.owner)) {
        const matches = people.filter(u => u.name === form.owner);
        form.owner = matches.length === 1 ? matches[0].id : '';
      }
      savedState.value = fingerprint.value;
    }
  } catch (e) { if (key === actionContextKey() && open.value) error.value = crErrText(e); }
  finally { if (key === actionContextKey()) loading.value = false; }
}
watch(open, value => { if (value) { activeTab.value = 'def'; void load(); } }, { immediate: true });
watch(platformActionEvent, enabled => { if (!enabled && form.objKind === 'platform:ActionRun') form.objKind = null; });
watch(() => actionContextKey(), () => { if (open.value) { open.value = false; owners.value = []; objects.value = []; rules.value = []; } }, { flush: 'sync' });
watch(() => form.source, async source => {
  if (!open.value || props.kind !== 'event' || source !== '规则') return;
  const key = actionContextKey();
  try {
    const all: { id: string; name: string }[] = [];
    for (let page = 1;; page++) {
      const result = await dynamic.get<PageResult<{ id: string; name: string }>>('/rules', { query: { page, size: 200, status: '已发布' } });
      if (key !== actionContextKey() || !open.value) return;
      all.push(...result.items);
      if (all.length >= result.total) break;
      if (!result.items.length) throw new Error('规则目录分页不完整');
    }
    rules.value = all;
  } catch (e) { if (key === actionContextKey()) message.error(`来源规则读取失败：${crErrText(e)}`); }
});
async function remove(section: string, index: number) {
  if (readonly.value || busy.value || loading.value || !validContext.value) return;
  const key = actionContextKey(), row = rows[section][index];
  if (await confirm.ask({ title: '删除草稿条目', target: `${props.rowForms[section].title} · ${rowKey(section, row)}`, impact: '保存草稿后生效' }) && open.value && key === actionContextKey() && rows[section][index] === row && !readonly.value && !busy.value) {
    rows[section].splice(index, 1);
    selectedRows[section] = Math.max(0, Math.min(selectedRows[section], rows[section].length - 1));
  }
}
function addRow(section: string) {
  if (readonly.value || busy.value || loading.value || !validContext.value || (section === 'config' && rows[section].length)) return;
  rows[section].push(section === 'config' ? { sysId: null, endpoint: '—', idemKey: '{actionRunId}' } : props.rowForms[section].blank());
  selectedRows[section] = rows[section].length - 1;
}
function onConfigSystemChange(row: Record<string, any>, value: unknown) {
  row.sysId = value || null;
  if (value && !String(row.idemKey ?? '').trim()) {
    row.idemKey = '{actionRunId}';
  }
}
function mergeRows(base: DraftRow[], local: DraftRow[], remote: DraftRow[]): DraftRow[] {
  const encode = (row?: DraftRow) => JSON.stringify(row, (_key, value) => value && typeof value === 'object' && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a.localeCompare(b))) : value);
  const maps = [base, local, remote].map(items => new Map(items.map(row => [row.key, row])));
  const result: DraftRow[] = [];
  for (const key of new Set([...maps[2].keys(), ...maps[1].keys(), ...maps[0].keys()])) {
    const [before, ours, theirs] = maps.map(map => map.get(key));
    const same = (a?: DraftRow, b?: DraftRow) => encode(a) === encode(b);
    if (!same(ours, before) && !same(theirs, before) && !same(ours, theirs)) throw new Error(`字段 ${key} 已在别处修改，本地输入已保留，请重新载入后比较`);
    const row = same(ours, before) ? theirs : ours;
    if (row) result.push(row);
  }
  return result;
}
async function save() {
  if (!canSave.value || lockVersion.value === undefined) return;
  const invalidEditor = props.kind === 'action' ? executionEditors.value.find(editor => !editor.validate()) : undefined;
  if (invalidEditor) {
    activeTab.value = invalidEditor.section;
    selectedRows[invalidEditor.section] = rows[invalidEditor.section].indexOf(invalidEditor.row);
    message.error('请检查本体编辑或副作用的映射配置'); return;
  }
  if (!/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(form.api ?? '')) form.api = createDefinitionCode(props.kind);
  const key = actionContextKey(), id = String(form.api);
  if (crId.value) { message.error('历史草稿不能直接保存，请先处理该草稿'); return; }
  saveError.value = '';
  busy.value = true;
  try {
    const definitions = fields.value.map(f => ({ key: f.k, op: 'add' as const, after: form[f.k] ?? '' }));
    if (props.kind === 'action') definitions.push({ key: 'approval', op: 'add', after: '免审' });
    const sections = [{ section: 'def', rows: definitions }, ...Object.keys(props.rowForms).map(section => ({ section, rows: rows[section].map(row => ({ key: rowKey(section, row), op: 'add' as const, after: section === 'config' && !row.sysId ? { sysId: null, endpoint: '—', idemKey: '' } : row })) }))];
    const result = await applyModelChange({ kind: props.kind, id, name: form.name, isNew: true }, sections, lockVersion.value);
    if (key !== actionContextKey() || !open.value) return;
    savedState.value = fingerprint.value;
    message.success('已保存并生效'); open.value = false; emit('saved', result.targetId);
  } catch (e) { if (key === actionContextKey() && open.value) { saveError.value = crErrText(e); message.error(saveError.value); } }
  finally { busy.value = false; }
}

const actionParams = computed(() => (rows.params ?? []) as ActionParam[]);

async function close() {
  if (busy.value) return;
  const key = actionContextKey(), state = fingerprint.value;
  if (fingerprint.value !== (savedState.value || initialState.value) && !await confirm.ask({ title: '关闭新建表单', target: label.value, impact: '未保存输入将丢失；已入库的草稿仍保留' })) return;
  if (!open.value || busy.value || key !== actionContextKey() || state !== fingerprint.value) return;
  open.value = false;
  if (route.query.createType) await router.replace({ query: { ...route.query, createType: undefined, createCr: undefined } });
}
</script>

<template>
  <FormModal :open="open" size="wide" :title="`新建${label}`" :dirty="dirty" :saving="busy" :can-save="canSave"
    @back="close" @cancel="close" @save="save">
    <template v-if="crId" #actions>
      <a-button :disabled="busy || loading" @click="async () => { if (await confirm.ask({ title: '重新载入草稿', target: crId, impact: '未保存输入将被数据库中的草稿替换' })) await load(); }">重新载入草稿</a-button>
    </template>

    <div class="nt-wrap">
      <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
      <a-alert v-if="saveError" type="error" :message="saveError" show-icon />
      <a-alert v-if="error" type="error" :message="error" show-icon>
        <template #action><a-button size="small" @click="load">重新读取</a-button></template>
      </a-alert>

      <a-spin :spinning="loading">
        <div class="nt-form">
          <section data-new-section="def" class="nt-section">
            <h3 class="nt-h3">基本信息</h3>
            <a-form layout="vertical" :disabled="formDisabled" class="nt-grid">
              <a-form-item v-for="f in basicFields" :key="f.k" :label="f.label" :required="f.required" :class="{ 'nt-wide': f.kind === 'textarea' }">
                <a-select v-if="f.kind === 'select'" v-model:value="form[f.k]" :options="choices(f)" allow-clear show-search option-filter-prop="label" />
                <a-textarea v-else-if="f.kind === 'textarea'" v-model:value="form[f.k]" :rows="3" :maxlength="4000" />
                <a-input v-else v-model:value="form[f.k]" :maxlength="f.k === 'group' ? 32 : 64" />
              </a-form-item>
            </a-form>
          </section>

          <section v-for="(spec, section) in rowForms" :key="section" :data-new-section="section" class="nt-section">
            <div class="nt-sec-head">
              <h3 class="nt-h3">{{ spec.title }}</h3>
              <a-button v-if="section === 'edits' || section === 'effects'" :disabled="formDisabled" @click="addRow(String(section))">+ 添加{{ spec.title }}</a-button>
              <a-button v-else-if="section === 'config' && !rows[section]?.length" :disabled="formDisabled" @click="addRow('config')">配置外部写回</a-button>
            </div>

            <!-- 可编辑表格：params / conds / payload / subs -->
            <EditableTable v-if="['params', 'conds', 'payload', 'subs'].includes(String(section))"
              v-model:rows="rows[section]" :columns="tableColumns(String(section))"
              :row-key="(row) => rowKeyId(row)" :create-row="() => ensureSectionBlank(String(section))"
              :add-text="`添加${spec.title}`" :empty-text="`暂无${spec.title}`" :disabled="formDisabled">
              <template v-if="section === 'params'" #cell-name="{ row }">
                <a-input v-model:value="row.name" :disabled="formDisabled" placeholder="参数名称" />
              </template>
              <template v-if="section === 'params'" #cell-type="{ row }">
                <a-select v-model:value="row.type" :disabled="formDisabled"
                  :options="formatOptionLabels(rowChoices(section, spec.fields().find(f => f.k === 'type') ?? { k: 'type', label: '类型' }))" />
              </template>
              <template v-if="section === 'params'" #cell-required="{ row }">
                <a-switch v-model:checked="row.required" :disabled="formDisabled" />
              </template>
              <template v-if="section === 'params'" #cell-def="{ row }">
                <a-input v-model:value="row.def" :disabled="formDisabled" placeholder="默认值（可选）" />
              </template>
              <template v-if="section === 'params'" #cell-rule="{ row }">
                <a-input v-model:value="row.rule" :disabled="formDisabled" placeholder="校验规则（可选）" />
              </template>

              <template v-if="section === 'conds'" #cell-kind="{ row }">
                <a-select v-model:value="row.kind" :disabled="formDisabled"
                  :options="spec.fields().find(f => f.k === 'kind')?.options" />
              </template>
              <template v-if="section === 'conds'" #cell-name="{ row }">
                <a-input v-model:value="row.name" :disabled="formDisabled" placeholder="条件名称" />
              </template>
              <template v-if="section === 'conds'" #cell-expr="{ row }">
                <div class="nt-stack">
                  <ConditionReferencePicker v-model:value="row.expr" :object-type="form.targetKind" :disabled="formDisabled"
                    @selected="condition => Object.assign(row, { kind: '上下文对象', name: row.name || '核验已发布业务条件', fail: '未满足：' + condition.name })" />
                  <a-textarea v-model:value="row.expr" :disabled="formDisabled" :rows="2" placeholder="表达式" />
                </div>
              </template>
              <template v-if="section === 'conds'" #cell-fail="{ row }">
                <a-input v-model:value="row.fail" :disabled="formDisabled" placeholder="不满足时提示" />
              </template>

              <template v-if="section === 'payload'" #cell-name="{ row }">
                <a-input v-model:value="row.name" :disabled="formDisabled" placeholder="字段名称" />
              </template>
              <template v-if="section === 'payload'" #cell-type="{ row }">
                <a-select v-model:value="row.type" :disabled="formDisabled"
                  :options="formatOptionLabels(spec.fields().find(f => f.k === 'type')?.options)" />
              </template>
              <template v-if="section === 'payload'" #cell-required="{ row }">
                <a-switch v-model:checked="row.required" :disabled="formDisabled" />
              </template>
              <template v-if="section === 'payload'" #cell-desc="{ row }">
                <div class="nt-stack">
                  <a-input v-model:value="row.desc" :disabled="formDisabled" placeholder="字段说明" />
                  <PayloadSchemaEditor v-if="row.type === '对象' || row.type === '数组'" :node="row" :disabled="formDisabled" />
                </div>
              </template>
              <template v-if="section === 'payload'" #cell-sample="{ row }">
                <a-input v-model:value="row.sample" :disabled="formDisabled" placeholder="示例值" />
              </template>

              <template v-if="section === 'subs'" #cell-kind="{ row }">
                <a-select v-model:value="row.kind" :disabled="formDisabled"
                  :options="spec.fields().find(f => f.k === 'kind')?.options" />
              </template>
              <template v-if="section === 'subs'" #cell-name="{ row }">
                <div class="nt-stack">
                  <a-input v-model:value="row.name" :disabled="formDisabled" placeholder="订阅方名称" />
                  <a-input v-if="row.kind === '规则'" v-model:value="row.ruleId" :disabled="formDisabled" placeholder="关联规则编号" />
                </div>
              </template>
              <template v-if="section === 'subs'" #cell-filter="{ row }">
                <a-input v-model:value="row.filter" :disabled="formDisabled" placeholder="留空匹配全部" />
              </template>
              <template v-if="section === 'subs'" #cell-then="{ row }">
                <a-input v-model:value="row.then" :disabled="formDisabled" placeholder="触发后续处理" />
              </template>
              <template v-if="section === 'subs'" #cell-status="{ row }">
                <a-select v-model:value="row.status" :disabled="formDisabled"
                  :options="spec.fields().find(f => f.k === 'status')?.options" />
              </template>
            </EditableTable>

            <!-- 本体编辑 / 副作用：所有行同时可见，1px 分隔 -->
            <template v-else-if="section === 'edits' || section === 'effects'">
              <div v-if="!rows[section]?.length" class="nt-empty">暂无{{ spec.title }}</div>
              <div v-for="(row, index) in rows[section]" :key="rowKeyId(row)" class="nt-block-item">
                <div class="nt-row-head">
                  <span class="nt-row-title">{{ row.name || row.target || `${spec.title} ${index + 1}` }}</span>
                  <button type="button" class="ui-text-btn nt-remove-btn" :disabled="formDisabled" @click="remove(String(section), index)">移除</button>
                </div>
                <ActionExecutionEditor ref="executionEditors" v-model="rows[section][index]" :disabled="formDisabled"
                  :section="section" :action="newAction" :params="actionParams" />
              </div>
            </template>

            <!-- 外部写回配置 -->
            <template v-else-if="section === 'config'">
              <div v-if="!rows.config?.length" class="nt-empty">默认仅在本体内生效，未配置外部写回</div>
              <div v-for="(row, index) in rows.config" :key="rowKeyId(row)" class="nt-block-item">
                <div class="nt-row-head">
                  <span class="nt-row-title">外部写回配置</span>
                  <button type="button" class="ui-text-btn nt-remove-btn" :disabled="formDisabled" @click="remove('config', index)">移除</button>
                </div>
                <a-form layout="vertical" class="nt-grid" :disabled="formDisabled">
                  <a-form-item v-for="f in spec.fields()" :key="f.k" :label="f.label" :required="f.required && !!row.sysId">
                    <HttpEndpointSelect v-if="f.k === 'endpoint'" v-model="rows.config[index]" :disabled="formDisabled" />
                    <a-select v-else-if="f.kind === 'select' && f.k === 'sysId'" :value="row.sysId" :options="rowChoices(section, f)" @update:value="onConfigSystemChange(row, $event)" />
                    <a-select v-else-if="f.kind === 'select'" v-model:value="row[f.k]" :options="rowChoices(section, f)" />
                    <template v-else-if="f.k === 'idemKey'">
                      <a-input v-model:value="row.idemKey" :disabled="formDisabled || !row.sysId" placeholder="例如 {actionRunId}" />
                      <div v-if="row.sysId && !formDisabled" class="nt-idem-presets">
                        <span class="c-3 t-12">快捷填充：</span>
                        <button type="button" class="ui-text-btn t-12" @click="row.idemKey = '{actionRunId}'">执行编号（推荐）</button>
                        <button type="button" class="ui-text-btn t-12" @click="row.idemKey = '{objectId}:{actionRunId}'">对象 + 执行编号</button>
                      </div>
                    </template>
                    <a-input v-else v-model:value="row[f.k]" :disabled="formDisabled || !row.sysId" />
                  </a-form-item>
                </a-form>
              </div>
            </template>
          </section>
        </div>
      </a-spin>
    </div>
  </FormModal>
</template>

<style scoped>
.nt-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.nt-form { display: flex; flex-direction: column; font-size: var(--font-body); }
.nt-section { padding: 16px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.nt-section:first-child { padding-top: 4px; }
.nt-section:last-child { border-bottom: 0; }
.nt-sec-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.nt-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.nt-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0 24px; }
.nt-wide { grid-column: 1 / -1; }
.nt-code-item { max-width: 420px; margin-bottom: 0 !important; }
.nt-stack { display: flex; flex-direction: column; gap: 6px; }
.nt-block-item { padding: 12px 0; border-top: 1px solid var(--line-subtle, var(--g4)); }
.nt-row-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.nt-row-title { font-weight: 500; color: var(--text-1); }
.nt-remove-btn { color: var(--text-3); }
.nt-remove-btn:hover:not(:disabled) { color: var(--error); }
.nt-empty { color: var(--text-3); padding: 8px 0; }
.nt-idem-presets { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 4px; }
@media (max-width: 720px) {
  .nt-wrap { padding: 12px 16px 32px; }
  .nt-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
