<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { canonicalPropertyType, interfaceChoices, saveImplementations, propertyTypeLabel, type ConcreteProperty, type Implementation, type InterfaceDefinition } from '@/api/interfaces';
import { staticContextKey } from '@/api/static';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import AppPagination from '@/components/AppPagination.vue';
import { fitColumns } from '@/tableColumns';
const props = defineProps<{ definition: InterfaceDefinition; readonly: boolean }>();
const emit = defineEmits<{ saved: [] }>();
const open = ref(false), loading = ref(false), busy = ref(false), error = ref(''), selected = ref('');
const objects = ref<{ id: string; name: string; api: string; status: string }[]>([]), rows = ref<Implementation[]>([]);
const viewedObject = ref(''), editingObject = ref('');
const viewPage = ref(1), editPage = ref(1);
const viewViewport = ref<HTMLElement | null>(null), editViewport = ref<HTMLElement | null>(null);
const viewPaging = useAdaptivePageSize({ container: viewViewport, rowHeight: 37, reserve: 72, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { viewPage.value = 1; } });
const editPaging = useAdaptivePageSize({ container: editViewport, rowHeight: 48, reserve: 48, rowSelector: '.mapping-field', min: 1, max: 50, onSizeChange: () => { editPage.value = 1; } });
const visibleImplementations = computed(() => props.definition.implementations.filter(row => row.objectType === viewedObject.value));
const visibleEdits = computed(() => rows.value.filter(row => row.objectType === editingObject.value));
watch(() => props.definition.implementations, implementations => { if (!implementations.some(row => row.objectType === viewedObject.value)) viewedObject.value = implementations[0]?.objectType ?? ''; }, { immediate: true });
watch(rows, implementations => { if (!implementations.some(row => row.objectType === editingObject.value)) editingObject.value = implementations[0]?.objectType ?? ''; }, { deep: true });
watch(viewedObject, () => { viewPage.value = 1; });
watch(editingObject, () => { editPage.value = 1; });
const mappingColumns = fitColumns([{ title: '共享属性', dataIndex: 'name', ellipsis: true }, { title: '类型', key: 'type' }, { title: '对象属性', key: 'mapping', ellipsis: true }]);
let sequence = 0;
const key = () => `${staticContextKey()}:${props.definition.id}:${props.definition.lockVersion}`;
watch(key, () => { sequence++; open.value = false; busy.value = false; loading.value = false; });
onBeforeUnmount(() => sequence++);
const options = computed(() => objects.value.filter(o => o.status==='已发布' && !rows.value.some(r => r.objectType === o.id)).map(o => ({ value:o.id, label:`${o.name} · ${o.api}` })));
const candidates = (row: Implementation, property: InterfaceDefinition['resolvedProperties'][number]) => (row.properties || []).filter(c=>!c.sensitive && c.visibility!=='hidden' && canonicalPropertyType(c.type)===property.type && (c.unit || '').trim()===(property.unit || '').trim());
async function edit() {
  if (props.readonly) return;
  const seq = ++sequence, context = key(); open.value = true; loading.value = true; error.value = ''; selected.value = '';
  rows.value = JSON.parse(JSON.stringify((props.definition.ownImplementations ?? props.definition.implementations).map(row => ({ ...props.definition.implementations.find(item => item.objectType === row.objectType), ...row }))));
  try { const result = await interfaceChoices<{id:string;name:string;api:string;status:string}>('/object-types'); if (seq === sequence && context === key()) objects.value = result; }
  catch(e) { if (seq === sequence && context === key()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (seq === sequence && context === key()) loading.value = false; }
}
async function add() {
  const id = selected.value; if (!id || rows.value.some(r => r.objectType === id)) return;
  const seq = sequence, context = key(); loading.value = true; error.value = '';
  try {
    const properties = await interfaceChoices<ConcreteProperty>(`/object-types/${encodeURIComponent(id)}/properties`);
    if (seq !== sequence || context !== key()) return;
    const mapping: Record<string,string> = {};
    for (const p of props.definition.resolvedProperties) if (candidates({objectType:id,mapping,properties},p).some(c=>c.api===p.id)) mapping[p.id] = p.id;
    rows.value.push({objectType:id,name:objects.value.find(o => o.id === id)?.name,mapping,properties}); selected.value = '';
  } catch(e) { if (seq === sequence && context === key()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (seq === sequence && context === key()) loading.value = false; }
}
async function save() {
  if (props.readonly || busy.value || loading.value) return;
  const missing = rows.value.find(r => props.definition.resolvedProperties.some(p => p.required && !r.mapping[p.id]));
  if (missing) { editingObject.value = missing.objectType; editPage.value = Math.floor(props.definition.resolvedProperties.findIndex(property => property.required && !missing.mapping[property.id]) / editPaging.size.value) + 1; error.value = `请补全 ${missing.name || missing.objectType} 的必填属性映射`; return; }
  const seq = sequence, context = key(); busy.value = true; error.value = '';
  try { await saveImplementations(props.definition, rows.value); if(seq !== sequence || context !== key()) return; open.value = false; message.success('实现对象已保存'); emit('saved'); }
  catch(e) { if(seq === sequence && context === key()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if(seq === sequence && context === key()) busy.value = false; }
}
function close() { if (busy.value) return; sequence++; open.value = false; loading.value = false; }
</script>
<template>
  <div class="mapping-body">
    <div class="interface-toolbar"><a-select v-model:value="viewedObject" :options="definition.implementations.map(row => ({value:row.objectType,label:row.name || row.objectType}))" :disabled="!definition.implementations.length" aria-label="查看实现对象" placeholder="选择实现对象" class="mapping-select" /><a-button :disabled="readonly" @click="edit">管理实现对象</a-button></div>
    <div ref="viewViewport" class="mapping-list">
      <a-empty v-if="!definition.implementations.length" description="尚未添加实现对象" />
      <section v-for="row in visibleImplementations" :key="row.objectType" class="mapping-section">
        <div class="mapping-title"><router-link :to="{name:'object-types',query:{...$route.query,type:row.objectType,tab:'properties'}}">{{ row.name || row.objectType }}</router-link><span class="c-3 t-12">{{ row.objectType }}</span></div>
        <a-table size="small" :pagination="false" row-key="id" :data-source="definition.resolvedProperties.slice((viewPage - 1) * viewPaging.size.value, viewPage * viewPaging.size.value)" :columns="mappingColumns" table-layout="fixed">
          <template #bodyCell="{column,record}"><span v-if="column.key==='type'">{{propertyTypeLabel(record.type)}}</span><span v-else-if="column.key==='mapping'">{{row.properties?.find(p=>p.api===row.mapping[record.id])?.name || row.mapping[record.id] || '未映射'}}<span v-if="row.mapping[record.id]" class="c-3 t-12"> · {{row.mapping[record.id]}}</span></span></template>
        </a-table>
      </section>
    </div>
    <AppPagination v-model:page="viewPage" :size="viewPaging.size.value" :total="definition.resolvedProperties.length" variant="simple" :empty="false" />
    <a-drawer :body-style="{display:'flex',flexDirection:'column',minHeight:0}" :open="open" title="管理实现对象" :width="'min(760px, 100vw)'" :mask-closable="!busy" :closable="!busy" :keyboard="!busy" @close="close">
      <a-alert v-if="error" type="error" show-icon :message="error" class="drawer-error" />
      <a-space class="mapping-add"><a-select v-model:value="selected" show-search option-filter-prop="label" :options="options" :disabled="loading || busy" placeholder="选择对象类型" class="mapping-select" /><a-button :disabled="!selected || busy" :loading="loading" @click="add">添加对象</a-button></a-space>
      <a-empty v-if="!rows.length && !loading" description="选择对象并配置属性映射" />
      <a-select v-if="rows.length" v-model:value="editingObject" :options="rows.map(row => ({value:row.objectType,label:row.name || row.objectType}))" aria-label="编辑实现对象" :disabled="busy || loading" />
      <div ref="editViewport" class="mapping-editor-viewport">
      <section v-for="row in visibleEdits" :key="row.objectType" class="mapping-section">
        <div class="mapping-title"><strong>{{row.name || row.objectType}}</strong><a-button type="text" danger :disabled="busy || loading" @click="rows = rows.filter(item => item.objectType !== row.objectType)">移除对象</a-button></div>
        <div v-for="p in definition.resolvedProperties.slice((editPage - 1) * editPaging.size.value, editPage * editPaging.size.value)" :key="p.id" class="mapping-field"><span>{{p.name}}<span v-if="p.required" class="c-error"> *</span><span class="c-3 t-12"> · {{propertyTypeLabel(p.type)}} {{p.unit}}</span></span><a-select v-model:value="row.mapping[p.id]" allow-clear show-search option-filter-prop="label" :disabled="busy || loading" :options="candidates(row,p).map(c=>({value:c.api,label:`${c.name} · ${c.api}`}))" placeholder="选择类型、单位兼容的对象属性" /></div>
      </section>
      </div>
      <AppPagination v-model:page="editPage" :size="editPaging.size.value" :total="definition.resolvedProperties.length" variant="simple" :empty="false" />
      <template #footer><div class="ui-drawer-foot"><a-button :disabled="busy" @click="close">取消</a-button><a-button type="primary" :loading="busy" :disabled="readonly || loading" @click="save">保存映射</a-button></div></template>
    </a-drawer>
  </div>
</template>
<style scoped>
.mapping-body { flex:1;min-height:0;display:flex;flex-direction:column; }
.interface-toolbar,.mapping-title { display:flex;align-items:center;justify-content:space-between;gap:var(--space-3);flex-wrap:wrap; }
.interface-toolbar { padding-bottom:var(--space-3);flex:none; }
.mapping-list :deep(.ant-table-cell) { white-space:nowrap;overflow:hidden;text-overflow:ellipsis; }
.mapping-editor-viewport { flex:1;min-height:0; }
.mapping-list { flex:1;min-height:0; }
.mapping-section { margin-bottom:var(--space-4); }
.mapping-section:last-child { margin-bottom:0; }
.mapping-title { padding-bottom:var(--space-3);font-size:var(--font-section);line-height:22px; }
.mapping-field { display:grid;grid-template-columns:minmax(160px,1fr) minmax(240px,1fr);gap:var(--space-4);align-items:center;padding:var(--space-2) 0; }
.mapping-add { margin-bottom:var(--space-4); }
.mapping-select { width: min(400px, 100%); }
.drawer-error { margin-bottom:var(--space-4); }
@media(max-width:700px) {.mapping-field {grid-template-columns:1fr;gap:8px;} }
</style>
