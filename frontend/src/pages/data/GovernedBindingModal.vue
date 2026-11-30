<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard } from '@/composables/useUnsavedGuard';
import OverlayShell from '@/components/layout/OverlayShell.vue';

const props = defineProps<{ objectId: string; external?: boolean; inline?: boolean }>();
const emit = defineEmits<{ saved: [] }>();
const open = defineModel<boolean>('open', { default: false });
const api = apiClient('data');
const { readonly } = useReadonly();
interface Column { column: string; name: string; api: string; writable: boolean }
interface Property { api: string; name: string; column: string; type: string }
type Operation = 'sum' | 'avg' | 'min' | 'max' | 'count' | 'countDistinct';
interface Field { column: string; aggregate: Operation | null; conflict: 'reject' | 'preferMain' | 'preferSource' | 'coalesce' }
interface Source { table: string; objectType?: string; mainKey: string; joinKey: string; cardinality: 'one' | 'many'; fields: Record<string, Field> }
interface Legacy { table: string; mainKey: string; joinKey: string; fields: Record<string, string> }
interface Composition { version: 2; sources: Source[] }
interface SourceOption { objectType: string; table: string; name?: string }
interface GovernedSourceOption extends SourceOption { kind: 'local' | 'managed' | 'mirror' }
interface Binding { table: string; columns: Column[]; properties: Property[]; mirrorSources: SourceOption[]; supplementarySources?: GovernedSourceOption[]; readColumns: string[]; writeColumns: string[]; bound: boolean; supplementaryAvailable: boolean; bindingVersion: string | null; compositionVersion?: number; supplementary: Composition | Legacy | null }
interface Candidates { table: string; columns: { name: string; type: string }[]; sourceColumns: { name: string; type: string }[]; objectType?: string }
interface SourceEditor { source: Source; candidates?: Candidates; inspecting: boolean; kind: 'table' | 'object' }
const data = ref<Binding>(), reads = ref<string[]>([]), writes = ref<string[]>([]), busy = ref(false), error = ref('');
const sources = ref<SourceEditor[]>([]);
const legacy = ref<Legacy>(), initial = ref('');
const conflict = ref(false);
const operations = [{ value: 'sum', label: '求和' }, { value: 'avg', label: '平均值' }, { value: 'min', label: '最小值' }, { value: 'max', label: '最大值' }, { value: 'count', label: '非空计数' }, { value: 'countDistinct', label: '去重计数' }];
const conflicts = [{ value: 'reject', label: '拒绝同名冲突' }, { value: 'preferMain', label: '优先主表' }, { value: 'preferSource', label: '优先补充来源' }, { value: 'coalesce', label: '主表为空时补充' }];
const sourceKind = { local: '本地绑定', managed: '平台托管', mirror: '同步镜像' };
const objectSources = computed<GovernedSourceOption[]>(() => (data.value?.supplementarySources
  ?? data.value?.mirrorSources.map(source => ({ ...source, kind: 'mirror' as const })) ?? [])
  .filter(source => source.objectType !== props.objectId));
const objectSourceOptions = computed(() => objectSources.value.map(source => ({
  value: source.objectType, label: `${source.name ?? source.objectType} · ${sourceKind[source.kind]}`,
})));
const key = () => JSON.stringify(currentApiContext());
const bindingPath = () => props.external ? `/external-read-bindings/${encodeURIComponent(props.objectId)}/composition` : `/governed-bindings/${encodeURIComponent(props.objectId)}`;
const specs = () => sources.value.map(editor => editor.source);
const valid = computed(() => !readonly.value && !busy.value && !conflict.value && !!data.value && reads.value.length > 0 && sources.value.every(e => !e.inspecting && e.candidates?.table === e.source.table && (e.candidates?.objectType || undefined) === e.source.objectType && reads.value.includes(e.source.mainKey) && e.candidates.columns.some(c => c.name === e.source.joinKey) && Object.entries(e.source.fields).length > 0 && Object.entries(e.source.fields).every(([target, f]) => data.value?.properties.some(p => p.api === target) && e.candidates?.sourceColumns.some(c => c.name === f.column) && (e.source.cardinality === 'one' || !!f.aggregate))));
let seq = 0;
const current = (n: number, ctx: string, id: string) => n === seq && ctx === key() && id === props.objectId && open.value;
watch(() => [open.value, props.objectId, key()], () => { if (open.value) void load(); else { seq++; busy.value = false; } }, { immediate: true });
onScopeDispose(() => { seq++; });
watch(reads, value => { writes.value = writes.value.filter(v => value.includes(v)); });
async function load() {
  const n = ++seq, ctx = key(), id = props.objectId; data.value = undefined; error.value = ''; conflict.value = false; busy.value = true; sources.value = []; legacy.value = undefined;
  try {
    const result = await api.get<Binding>(bindingPath());
    if (!current(n, ctx, id)) return;
    data.value = result; reads.value = [...result.readColumns]; writes.value = [...result.writeColumns];
    const saved = result.supplementary;
    let values: Source[] = [];
    if (saved && 'version' in saved) values = structuredClone(saved.sources);
    else if (saved) {
      legacy.value = structuredClone(saved);
      values = [{ table: saved.table, mainKey: saved.mainKey, joinKey: saved.joinKey, cardinality: 'one', fields: Object.fromEntries(Object.entries(saved.fields).map(([api, column]) => [api, { column, aggregate: null, conflict: 'preferSource' }])) }];
    }
    sources.value = values.map(source => ({ source, inspecting: false, kind: source.objectType ? 'object' : 'table' }));
    initial.value = JSON.stringify(specs());
    for (const editor of sources.value) await inspectSource(editor);
  } catch (e) { if (current(n, ctx, id)) error.value = e instanceof Error ? e.message : '加载失败'; }
  finally { if (n === seq) busy.value = false; }
}
function addSource() {
  sources.value.push({ source: { table: '', mainKey: '', joinKey: '', cardinality: 'one', fields: {} },
    inspecting: false, kind: objectSources.value.length ? 'object' : 'table' });
}
function changeKind(editor: SourceEditor) { editor.source.table = ''; delete editor.source.objectType; editor.source.joinKey = ''; editor.source.fields = {}; editor.candidates = undefined; }
function selectObjectSource(editor: SourceEditor, value: unknown) {
  const source = objectSources.value.find(item => item.objectType === value);
  if (!source) return;
  editor.source.objectType = source.objectType;
  editor.source.table = source.table;
  editor.source.joinKey = '';
  editor.source.fields = {};
  void inspectSource(editor);
}
async function inspectSource(editor: SourceEditor) {
  const table = editor.source.table.trim(), objectType = editor.source.objectType, ctx = key(), n = seq;
  editor.candidates = undefined; error.value = '';
  if (!/^[a-zA-Z_][a-zA-Z0-9_]{0,127}$/.test(table)) { error.value = '请输入有效的本地业务表名'; return; }
  editor.inspecting = true;
  try {
    const result = await api.get<Candidates>(`/governed-bindings/${encodeURIComponent(props.objectId)}/supplementary-columns`, { query: { table, ...(objectType ? { objectType } : {}) } });
    if (n === seq && ctx === key() && open.value && table === editor.source.table && objectType === editor.source.objectType) editor.candidates = result;
  } catch (e) { if (n === seq && ctx === key()) error.value = e instanceof Error ? e.message : '检查来源失败'; }
  finally { if (n === seq) editor.inspecting = false; }
}
function addField(editor: SourceEditor, target: string) {
  const property = data.value?.properties.find(p => p.api === target);
  if (!property) return;
  editor.source.fields[target] = { column: editor.candidates?.sourceColumns.some(c => c.name === property.column) ? property.column : '', aggregate: editor.source.cardinality === 'many' ? 'count' : null, conflict: 'reject' };
}
function changeCardinality(editor: SourceEditor) { for (const field of Object.values(editor.source.fields)) field.aggregate = editor.source.cardinality === 'many' ? field.aggregate ?? 'count' : null; }
function availableProperties(editor: SourceEditor) { return (data.value?.properties ?? []).filter(p => !sources.value.some(e => p.api in e.source.fields) || p.api in editor.source.fields).filter(p => !(p.api in editor.source.fields)); }
async function save() {
  if (!valid.value) return;
  const n = seq, ctx = key(), id = props.objectId;
  busy.value = true;
  try {
    const supplementary = sources.value.length ? legacy.value && initial.value === JSON.stringify(specs()) ? legacy.value : { version: 2, sources: specs() } : null;
    await api.put(bindingPath(), props.external ? { compositionVersion: data.value?.compositionVersion, supplementary } : { readColumns: reads.value, writeColumns: writes.value, ...(data.value?.supplementaryAvailable ? { bindingVersion: data.value.bindingVersion, supplementary } : {}) });
    if (!current(n, ctx, id)) return;
    message.success('受控绑定与对象组合已保存'); emit('saved'); open.value = false;
  } catch (e) {
    if (!current(n, ctx, id)) return;
    conflict.value = isApiError(e) && e.code === 'VERSION_CONFLICT';
    error.value = conflict.value ? '配置已更新，当前输入已保留。请重新加载后编辑。' : e instanceof Error ? e.message : '保存失败';
  }
  finally { if (n === seq) busy.value = false; }
}
async function reload() {
  if (busy.value) return;
  const n = seq, ctx = key(), id = props.objectId;
  if (data.value && !(await confirmDiscard())) return;
  if (current(n, ctx, id)) await load();
}
function onAddField(editor: SourceEditor, value: unknown) {
  addField(editor, String(value ?? ''));
}
async function remove() {
  if (readonly.value || busy.value || conflict.value) return;
  const n = seq, ctx = key(), id = props.objectId;
  busy.value = true;
  try { await api.delete(`/governed-bindings/${encodeURIComponent(id)}`); if (!current(n, ctx, id)) return; message.success('受控绑定已解除'); emit('saved'); open.value = false; }
  catch (e) { if (current(n, ctx, id)) error.value = e instanceof Error ? e.message : '解除失败'; }
  finally { if (n === seq) busy.value = false; }
}
</script>
<template>
  <OverlayShell
    v-model:open="open"
    :inline="inline"
    title="受控读取与对象组合"
    :z-index="external ? 1050 : 1020"
    width="min(840px, 94vw)"
    :body-style="{ maxHeight: 'calc(100vh - 190px)', overflowY: 'auto' }"
    :closable="!busy"
    :mask-closable="!busy"
    :keyboard="!busy"
    :cancel-disabled="busy"
    :confirm-loading="busy"
    :ok-disabled="!valid"
    ok-text="保存授权"
    @ok="save"
  >
    <a-alert v-if="error" :type="conflict ? 'warning' : 'error'" :message="error" show-icon class="ui-mb-16"><template #action><a-button size="small" :disabled="busy" @click="reload">重新加载</a-button></template></a-alert>
    <a-spin :spinning="busy"><template v-if="data">
      <a-form layout="vertical" :disabled="readonly || busy">
        <p class="t-12 c-3">主身份来源 {{ data.table }}</p>
        <p v-if="external" class="t-12 c-3">主来源已授权读取 {{ reads.length }} 个字段，补充属性仅用于读取。</p>
        <a-form-item v-else label="主表允许读取的属性"><a-checkbox-group v-model:value="reads" :options="data.columns.map(c => ({ label: `${c.name}（${c.column}）`, value: c.column }))" /></a-form-item>
        <a-form-item v-if="!external" label="允许动作修改的属性"><a-checkbox-group v-model:value="writes" :options="data.columns.filter(c => c.writable && reads.includes(c.column)).map(c => ({ label: `${c.name}（${c.column}）`, value: c.column }))" /></a-form-item>
        <a-divider orientation="left">补充来源 <span class="t-12 c-3">{{ sources.length }} / 8</span></a-divider>
        <div class="composition-sources">
          <a-card v-for="(editor, index) in sources" :key="index" size="small" :title="`来源 ${index + 1}`">
            <template #extra><a-button type="text" danger :disabled="readonly || busy" @click="sources.splice(index, 1)">移除</a-button></template>
            <div class="composition-source-grid">
              <a-form-item label="来源类型"><a-select v-model:value="editor.kind" :options="[{value:'object',label:'已发布对象'},{value:'table',label:'本地归一表'}]" @change="changeKind(editor)" /></a-form-item>
              <a-form-item label="补充来源">
                <a-select v-if="editor.kind === 'object'" :value="editor.source.objectType" show-search option-filter-prop="label" placeholder="选择有受控读取绑定的对象" :options="objectSourceOptions" @change="selectObjectSource(editor, $event)" />
                <a-input-group v-else compact><a-input v-model:value="editor.source.table" placeholder="public 业务表名" class="composition-table-input" @change="editor.candidates = undefined" /><a-button :loading="editor.inspecting" @click="inspectSource(editor)">检查表</a-button></a-input-group>
              </a-form-item>
              <a-form-item label="基数"><a-select v-model:value="editor.source.cardinality" :options="[{value:'one',label:'一对一 · 唯一键'},{value:'many',label:'一对多 · 先聚合'}]" @change="changeCardinality(editor)" /></a-form-item>
              <a-form-item label="主表关联键"><a-select v-model:value="editor.source.mainKey" :options="data.columns.filter(c => reads.includes(c.column)).map(c => ({value:c.column,label:`${c.name}（${c.column}）`}))" /></a-form-item>
              <a-form-item label="来源关联键"><a-select v-model:value="editor.source.joinKey" :loading="editor.inspecting" :options="(editor.candidates?.columns ?? []).map(c => ({value:c.name,label:`${c.name} · ${c.type}`}))" /></a-form-item>
            </div>
            <div v-if="Object.keys(editor.source.fields).length" class="composition-fields">
              <div class="composition-field composition-field-head"><span>对象属性</span><span>来源字段</span><span>聚合方式</span><span>主表字段冲突</span><span /></div>
              <div v-for="(field, target) in editor.source.fields" :key="target" class="composition-field">
                <span>{{ data.properties.find(p => p.api === target)?.name ?? target }}</span>
                <a-select v-model:value="field.column" :aria-label="`${target} 来源字段`" :options="(editor.candidates?.sourceColumns ?? []).map(c => ({value:c.name,label:`${c.name} · ${c.type}`}))" />
                <a-select v-if="editor.source.cardinality === 'many'" v-model:value="field.aggregate" :aria-label="`${target} 聚合方式`" :options="operations" /><span v-else class="c-3">直接读取</span>
                <a-select v-model:value="field.conflict" :aria-label="`${target} 冲突策略`" :options="conflicts" />
                <a-button type="text" danger :aria-label="`移除 ${target}`" @click="delete editor.source.fields[target]">移除</a-button>
              </div>
            </div>
            <a-select :value="undefined" placeholder="添加目标属性映射" class="composition-add-prop" :disabled="readonly || busy || !editor.candidates" :options="availableProperties(editor).map(p => ({value:p.api,label:`${p.name} · ${p.type}`}))" @change="onAddField(editor, $event)" />
            <p v-if="editor.source.cardinality === 'many'" class="t-12 c-3 composition-note">按关联键分别聚合后关联；计数针对非空来源值，去重计数先去重。未匹配的补充结果为空。</p>
          </a-card>
        </div>
        <a-button type="dashed" block class="ui-my-12" :disabled="readonly || busy || !data.supplementaryAvailable || sources.length >= 8" @click="addSource">添加补充来源</a-button>
        <p v-if="!data.supplementaryAvailable" class="t-12 c-3">请先完成受控补充绑定存储升级。</p>
      </a-form>
      <a-popconfirm v-if="data.bound && !external" title="解除后该对象将无法通过此绑定查询或修改，确定解除？" @confirm="remove"><a-button danger :disabled="readonly || busy || conflict">解除绑定</a-button></a-popconfirm>
    </template></a-spin>
  </OverlayShell>
</template>
<style scoped>
.composition-sources { display:grid; gap:16px; }
.composition-source-grid { display:grid; grid-template-columns: 1fr 2fr 1fr; gap:0 16px; }
.composition-source-grid :deep(.ant-form-item) { margin-bottom:12px; }
.composition-fields { min-width:0; }
.composition-field { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.2fr) minmax(0,.8fr) minmax(0,1fr) 48px; align-items:center; gap:8px; padding:8px 0; min-width:0; border-bottom:var(--border); }
.composition-field > * { min-width:0; }
.composition-field small { display:block; font-size:var(--fs-12); }
.composition-field-head { color:var(--g8); font-size:var(--fs-12); }
.composition-table-input { width:calc(100% - 82px); }
.composition-add-prop { width:280px; margin-top:12px; }
.composition-note { margin:12px 0 0; }
@media (max-width:760px) { .composition-source-grid { grid-template-columns:1fr; } }
</style>
