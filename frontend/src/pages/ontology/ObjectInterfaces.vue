<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { PROPERTY_TYPES, deleteInterface, deleteSharedProperty, getInterface, interfaceChoices, listInterfaces, listSharedProperties, propertyTypeLabel, saveInterface, saveSharedProperty, type InterfaceDefinition, type SharedProperty } from '@/api/interfaces';
import { staticContextKey } from '@/api/static';
import { useReadonly } from '@/composables/useReadonly';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { usePreviewStore } from '@/stores/preview';
import { useConfirmStore } from '@/stores/confirm';
import { loadMyProfile } from '@/api/profile';
import AppPagination from '@/components/AppPagination.vue';
import InterfaceMappings from './parts/interfaces/InterfaceMappings.vue';
import InterfaceRules from './parts/interfaces/InterfaceRules.vue';
import InterfaceData from './parts/interfaces/InterfaceData.vue';
const route=useRoute(),router=useRouter(),preview=usePreviewStore(),confirm=useConfirmStore();
const read=useReadonly();
const mayManage=ref(false);
const readonly=computed(()=>read.readonly.value || !mayManage.value || preview.level('object-types')!=='manage');
const mode=computed<'properties'|'interfaces'>({get:()=>route.query.section==='properties'?'properties':'interfaces',set:(v)=>router.replace({query:{...route.query,section:v,interface:undefined,tab:undefined}})});
const tab=computed({get:()=>typeof route.query.tab==='string' && ['properties','implementations','rules','data'].includes(route.query.tab)?route.query.tab:'properties',set:(v:string)=>router.replace({query:{...route.query,tab:v}})});
const firstId=ref(''),selected=computed(()=>typeof route.query.interface==='string'?route.query.interface:firstId.value);
const kw=ref(''),page=ref(1),total=ref(0),loading=ref(false),error=ref(''),detailLoading=ref(false),detailError=ref('');
const interfaces=ref<InterfaceDefinition[]>([]),properties=ref<SharedProperty[]>([]),definition=ref<InterfaceDefinition>();
const viewport=ref<HTMLElement>();
const adaptive=useAdaptivePageSize({container:viewport,rowHeight:64,rowSelector:'.interface-row, .ant-table-tbody > tr',reserve:()=>mode.value==='interfaces'?0:40,max:100,initialSize:10,onSizeChange:()=>{page.value=1;}});
let listSequence=0,detailSequence=0,editSequence=0,profileSequence=0;
const editorOpen=ref(false),edit=ref(false),busy=ref(false),formError=ref(''),choiceLoading=ref(false);
interface EditForm {id:string;name:string;description:string;type:string;unit:string;lockVersion:number;parents:string[];properties:{propertyId:string;required:boolean}[]}
const blank=():EditForm=>({id:'',name:'',description:'',type:'string',unit:'',lockVersion:0,parents:[],properties:[]});
const form=ref<EditForm>(blank()),choices=ref<SharedProperty[]>([]),parentChoices=ref<InterfaceDefinition[]>([]);
const editorKind=ref<'properties'|'interfaces'>('interfaces');
const context=()=>`${staticContextKey()}:${mode.value}:${selected.value}`;
const valid=computed(()=>/^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.value.id) && !!form.value.name.trim() && (editorKind.value!=='interfaces' || form.value.properties.length>0 || form.value.parents.length>0));
async function loadList(){const seq=++listSequence,key=staticContextKey(),section=mode.value;loading.value=true;error.value='';
  try{const result=section==='interfaces'?await listInterfaces(page.value,adaptive.size.value,kw.value):await listSharedProperties(page.value,adaptive.size.value,kw.value);if(seq!==listSequence || key!==staticContextKey() || section!==mode.value)return;total.value=result.total;if(section==='interfaces'){interfaces.value=result.items as InterfaceDefinition[];if(!firstId.value)firstId.value=result.items[0]?.id ?? '';}else properties.value=result.items as SharedProperty[];if(page.value>1 && !result.items.length){page.value=Math.max(1,Math.ceil(result.total/adaptive.size.value));}}
  catch(e){if(seq===listSequence && key===staticContextKey() && section===mode.value){error.value=e instanceof Error?e.message:String(e);interfaces.value=[];properties.value=[];total.value=0;}}
  finally{if(seq===listSequence && key===staticContextKey() && section===mode.value)loading.value=false;}
}
async function loadDetail(){const seq=++detailSequence,key=context();definition.value=undefined;detailError.value='';detailLoading.value=false;if(mode.value!=='interfaces' || !selected.value)return;detailLoading.value=true;try{const row=await getInterface(selected.value);if(seq===detailSequence && key===context())definition.value=row;}catch(e){if(seq===detailSequence && key===context())detailError.value=e instanceof Error?e.message:String(e);}finally{if(seq===detailSequence && key===context())detailLoading.value=false;}}
watch(staticContextKey,async()=>{const seq=++profileSequence,key=staticContextKey();mayManage.value=false;try{const profile=await loadMyProfile();if(seq===profileSequence && key===staticContextKey())mayManage.value=profile?.func['object-types']==='manage';}catch{/* Editing requires a confirmed permission. */}},{immediate:true});
watch([staticContextKey,mode],()=>{firstId.value='';interfaces.value=[];properties.value=[];total.value=0;page.value=1;kw.value='';});
watch([staticContextKey,mode,kw,page,adaptive.size],loadList,{immediate:true});
watch(kw,()=>{page.value=1;});
watch(context,()=>{editSequence++;editorOpen.value=false;busy.value=false;choiceLoading.value=false;void loadDetail();},{immediate:true});
onBeforeUnmount(()=>{listSequence++;detailSequence++;editSequence++;profileSequence++;});
function pick(id:string){void router.replace({query:{...route.query,interface:id,tab:'properties'}});}
async function editDefinition(row?:InterfaceDefinition|SharedProperty){if(readonly.value)return;const seq=++editSequence,key=context();editorKind.value=mode.value;edit.value=!!row;formError.value='';form.value=row?{...blank(),...JSON.parse(JSON.stringify(row))}:blank();editorOpen.value=true;if(editorKind.value!=='interfaces')return;choiceLoading.value=true;
  try{const [result,parents]=await Promise.all([interfaceChoices<SharedProperty>('/shared-properties'),interfaceChoices<InterfaceDefinition>('/object-interfaces')]);if(seq===editSequence && key===context()){choices.value=result;parentChoices.value=parents.filter(p=>p.id!==form.value.id);}}catch(e){if(seq===editSequence && key===context())formError.value=e instanceof Error?e.message:String(e);}finally{if(seq===editSequence && key===context())choiceLoading.value=false;}
}
const selectedProperties=computed(()=>form.value.properties.map(row=>({...row,definition:choices.value.find(p=>p.id===row.propertyId)})));
const availableProperties=computed(()=>choices.value.filter(p=>!form.value.properties.some(r=>r.propertyId===p.id)).map(p=>({value:p.id,label:`${p.name} · ${p.id} · ${propertyTypeLabel(p.type)}`})));
async function save(){if(readonly.value || !valid.value || busy.value || choiceLoading.value)return;const seq=editSequence,key=context(),kind=editorKind.value;busy.value=true;formError.value='';try{const common={id:form.value.id,name:form.value.name.trim(),description:form.value.description,...(edit.value?{lockVersion:form.value.lockVersion}:{})};const row=kind==='interfaces'?await saveInterface({...common,properties:form.value.properties,parents:form.value.parents},edit.value):await saveSharedProperty({...common,type:form.value.type,unit:form.value.unit},edit.value);if(seq!==editSequence || key!==context())return;editorOpen.value=false;message.success(kind==='interfaces'?'接口已保存':'共享属性已保存');if(kind==='interfaces'){await router.replace({query:{...route.query,interface:row.id}});await loadDetail();}await loadList();}catch(e){if(seq===editSequence && key===context())formError.value=e instanceof Error?e.message:String(e);}finally{if(seq===editSequence && key===context())busy.value=false;}}
async function remove(row:InterfaceDefinition|SharedProperty){if(readonly.value || busy.value)return;const key=context(),seq=editSequence,kind=mode.value;const ok=await confirm.ask({title:kind==='interfaces'?'删除对象接口':'删除共享属性',target:`${row.name} · ${row.id}`,impact:kind==='interfaces'?'删除接口定义和实现映射，保留对象及其原始数据。已有通用规则时需先删除规则。':'删除共享属性定义。仍被接口引用的属性无法删除。',danger:true,okText:'删除'});if(!ok || key!==context() || seq!==editSequence || readonly.value)return;busy.value=true;try{if(kind==='interfaces')await deleteInterface(row as InterfaceDefinition);else await deleteSharedProperty(row as SharedProperty);if(key!==context() || seq!==editSequence)return;message.success('已删除');if(kind==='interfaces'){firstId.value='';await router.replace({query:{...route.query,interface:undefined,tab:undefined}});}await loadList();await loadDetail();}catch(e){if(key===context() && seq===editSequence)message.error(e instanceof Error?e.message:String(e));}finally{if(key===context() && seq===editSequence)busy.value=false;}}
function close(){if(busy.value)return;editSequence++;editorOpen.value=false;choiceLoading.value=false;}
async function refresh(){await Promise.all([loadList(),loadDetail()]);}
</script>
<template>
  <div class="interface-page">
    <div class="page-toolbar"><a-segmented v-model:value="mode" :options="[{value:'interfaces',label:'对象接口'},{value:'properties',label:'共享属性'}]" /><a-space><a-button :loading="loading || detailLoading" @click="refresh">刷新</a-button><a-button type="primary" :disabled="readonly" @click="editDefinition()">{{mode==='interfaces'?'新建接口':'新建共享属性'}}</a-button></a-space></div>
    <div v-if="mode==='interfaces'" class="interface-layout">
      <aside class="panel interface-sidebar">
        <div class="search"><a-input-search v-model:value="kw" placeholder="搜索接口名称或编号" allow-clear /></div>
        <a-alert v-if="error" type="error" show-icon :message="error" />
        <div ref="viewport" class="scroll-area interface-directory"><a-spin :spinning="loading"><button v-for="row in interfaces" :key="row.id" type="button" class="interface-row" :class="{selected:row.id===selected}" @click="pick(row.id)"><span class="fw-600">{{row.name}}</span><span class="c-3 t-12">{{row.id}}</span></button><div v-if="!loading && !interfaces.length && !error" class="interface-empty c-3">暂无接口</div></a-spin></div>
        <AppPagination v-model:page="page" v-model:size="adaptive.size.value" variant="simple" :total="total" :empty="false" />
      </aside>
      <section class="panel interface-detail">
        <a-spin v-if="detailLoading" class="detail-loading" />
        <a-result v-else-if="detailError" status="error" title="无法加载接口" :sub-title="detailError"><template #extra><a-button @click="loadDetail">重试</a-button></template></a-result>
        <template v-else-if="definition">
          <div class="detail-heading"><div><h2 class="t-20">{{definition.name}}</h2><span class="t-12 c-3">{{definition.id}}</span><p v-if="definition.description" class="c-2 description">{{definition.description}}</p></div><a-space><a-button :disabled="readonly || busy" @click="editDefinition(definition)">编辑接口</a-button><a-button danger :disabled="readonly || busy" @click="remove(definition)">删除</a-button></a-space></div>
          <a-tabs v-model:activeKey="tab" class="detail-tabs"><a-tab-pane key="properties" tab="属性"/><a-tab-pane key="implementations" tab="实现对象"/><a-tab-pane key="rules" tab="通用规则"/><a-tab-pane key="data" tab="对象数据"/></a-tabs>
          <div class="detail-content">
            <div v-if="tab==='properties'" class="paged-scroll"><a-table size="small" :pagination="false" row-key="id" :data-source="definition.resolvedProperties" :columns="[{title:'属性名称',dataIndex:'name'},{title:'属性编号',dataIndex:'id'},{title:'类型',key:'type'},{title:'单位',dataIndex:'unit'},{title:'必须映射',key:'required'},{title:'说明',dataIndex:'description'}]"><template #bodyCell="{column,record}"><span v-if="column.key==='type'">{{propertyTypeLabel(record.type)}}</span><span v-else-if="column.key==='required'">{{record.required?'是':'否'}}</span></template></a-table></div>
            <InterfaceMappings v-else-if="tab==='implementations'" :definition="definition" :readonly="readonly" @saved="refresh" />
            <InterfaceRules v-else-if="tab==='rules'" :definition="definition" :readonly="readonly" @saved="refresh" />
            <InterfaceData v-else-if="tab==='data'" :definition="definition" />
          </div>
        </template>
        <div v-else class="detail-loading c-3">选择一个接口查看详情</div>
      </section>
    </div>
    <section v-else class="panel property-panel">
      <div class="property-search"><a-input-search v-model:value="kw" placeholder="搜索共享属性名称或编号" allow-clear style="width:320px"/><span class="c-3">共 {{total}} 个共享属性</span></div>
      <a-alert v-if="error" type="error" show-icon :message="error" />
      <div ref="viewport" class="paged-scroll"><a-table size="small" :pagination="false" :loading="loading" :data-source="properties" row-key="id" :columns="[{title:'属性名称',dataIndex:'name'},{title:'属性编号',dataIndex:'id'},{title:'类型',key:'type'},{title:'单位',dataIndex:'unit'},{title:'说明',dataIndex:'description'},{title:'操作',key:'action',width:150}]"><template #bodyCell="{column,record}"><span v-if="column.key==='type'">{{propertyTypeLabel(record.type)}}</span><a-space v-else-if="column.key==='action'"><a-button type="link" size="small" :disabled="readonly || busy" @click="editDefinition(record)">编辑</a-button><a-button type="link" size="small" danger :disabled="readonly || busy" @click="remove(record)">删除</a-button></a-space></template></a-table></div>
      <AppPagination v-model:page="page" v-model:size="adaptive.size.value" v-model:mode="adaptive.mode.value" :total="total" :empty="false" />
    </section>
    <a-drawer :open="editorOpen" :title="`${edit?'编辑':'新建'}${editorKind==='interfaces'?'对象接口':'共享属性'}`" :width="720" :mask-closable="!busy" :closable="!busy" @close="close">
      <a-alert v-if="formError" type="error" show-icon :message="formError" class="form-error" />
      <a-form layout="vertical" :disabled="busy || readonly"><div class="form-grid"><a-form-item label="编号" required><a-input v-model:value="form.id" :disabled="edit" :maxlength="64" placeholder="字母或下划线开头，如 temperature"/><div v-if="form.id && !/^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.id)" class="c-error t-12">使用字母、数字、下划线、点、冒号或连字符</div></a-form-item><a-form-item label="名称" required><a-input v-model:value="form.name" :maxlength="128"/></a-form-item></div>
        <div v-if="editorKind==='properties'" class="form-grid"><a-form-item label="数据类型" required><a-select v-model:value="form.type" :options="PROPERTY_TYPES" /></a-form-item><a-form-item label="单位"><a-input v-model:value="form.unit" :maxlength="32" placeholder="如 ℃、元、%"/></a-form-item></div>
        <a-form-item label="说明"><a-textarea v-model:value="form.description" :rows="3" :maxlength="2000"/></a-form-item>
        <a-form-item v-if="editorKind==='interfaces'" label="继承接口"><a-select v-model:value="form.parents" mode="multiple" show-search option-filter-prop="label" :loading="choiceLoading" :disabled="choiceLoading || busy" :options="parentChoices.map(p=>({value:p.id,label:p.name}))" placeholder="选择父接口" /></a-form-item><a-form-item v-if="editorKind==='interfaces'" label="接口属性"><a-select :value="undefined" show-search option-filter-prop="label" :loading="choiceLoading" :disabled="choiceLoading || busy" :options="availableProperties" placeholder="添加已有共享属性" @change="(v:any)=>form.properties.push({propertyId:v,required:false})"/><a-empty v-if="!form.properties.length && !choiceLoading" description="选择接口使用的共享属性" class="property-empty"/><div v-for="(row,index) in selectedProperties" :key="row.propertyId" class="selected-property"><div><span>{{row.definition?.name || row.propertyId}}</span><span class="c-3 t-12">{{row.propertyId}} · {{propertyTypeLabel(row.definition?.type || '')}}</span></div><a-space><a-checkbox v-model:checked="form.properties[index].required">必须映射</a-checkbox><a-button type="text" danger size="small" @click="form.properties.splice(index,1)">移除</a-button></a-space></div></a-form-item>
      </a-form>
      <template #footer><a-space style="display:flex;justify-content:flex-end"><a-button :disabled="busy" @click="close">取消</a-button><a-button type="primary" :loading="busy" :disabled="readonly || !valid || choiceLoading || !!formError && !choices.length && editorKind==='interfaces'" @click="save">保存</a-button></a-space></template>
    </a-drawer>
  </div>
</template>
<style scoped>
.interface-page {flex:1;min-height:0;min-width:0;display:flex;flex-direction:column;gap:12px;}
.page-toolbar {display:flex;align-items:center;justify-content:space-between;gap:16px;flex:none;}
.interface-layout {flex:1;min-height:0;min-width:0;display:flex;gap:12px;}
.interface-empty {padding:24px 16px;text-align:center;}
.interface-sidebar {width:280px;flex:none;}.search {padding:12px;flex:none;}.interface-directory {flex:1;}.interface-row {width:100%;min-height:64px;display:flex;flex-direction:column;align-items:flex-start;justify-content:center;gap:4px;padding:8px 16px;border:0;border-bottom:var(--border);background:var(--g1);color:var(--g10);cursor:pointer;text-align:left;font:inherit;}.interface-row:hover {background:var(--g2);}.interface-row.selected {background:var(--brand-bg);box-shadow:inset 3px 0 var(--brand);}.interface-row:focus-visible {outline:2px solid var(--brand);outline-offset:-2px;}.interface-row>span {max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.interface-detail {flex:1;}.detail-heading {padding:20px 24px 0;display:flex;justify-content:space-between;align-items:flex-start;gap:24px;flex:none;}.detail-heading h2 {margin:0 0 4px;}.description {margin:8px 0 0;max-width:75ch;white-space:pre-wrap;overflow-wrap:anywhere;max-height:66px;overflow:auto;}.detail-tabs {padding:0 24px;flex:none;}.detail-tabs :deep(.ant-tabs-nav) {margin-bottom:0;}.detail-content {padding:16px 24px;flex:1;min-height:0;min-width:0;display:flex;flex-direction:column;}.detail-loading {margin:auto;}.property-panel {flex:1;}.property-search {padding:16px;display:flex;align-items:center;gap:16px;flex:none;}.form-grid {display:grid;grid-template-columns:1fr 1fr;gap:0 20px;}.form-error {margin-bottom:16px;}.selected-property {display:flex;align-items:center;justify-content:space-between;gap:16px;padding:12px 0;border-bottom:var(--border);}.selected-property>div {display:flex;flex-direction:column;gap:4px;}.property-empty {padding:24px 0;}
@media(max-width:900px){.interface-sidebar {width:220px;}.detail-heading {padding:16px 16px 0;flex-wrap:wrap;}.detail-tabs {padding:0 16px;}.detail-content {padding:16px;}}
@media(max-width:700px){.interface-layout {flex-direction:column;}.interface-sidebar {width:100%;height:220px;}.form-grid {grid-template-columns:1fr;}.page-toolbar {flex-wrap:wrap;}}
</style>
