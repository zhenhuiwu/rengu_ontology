<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { queryInterface, type InterfaceQueryOptions, type InterfaceAggregate, type InterfaceFilterGroup, type InterfaceDataRow, type InterfaceDefinition } from '@/api/interfaces';
import { staticContextKey } from '@/api/static';
import { currentApiContext } from '@/api/http';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import AppPagination from '@/components/AppPagination.vue';
import { fitColumns } from '@/tableColumns';
import InterfaceFilterTree from './InterfaceFilterTree.vue';
const props=defineProps<{definition:InterfaceDefinition}>();
const rows=ref<InterfaceDataRow[]>([]), total=ref(0), page=ref(1), busy=ref(false), error=ref(''), filterOpen=ref(false), viewport=ref<HTMLElement>();
const query=ref<InterfaceQueryOptions>({}), draft=ref<InterfaceFilterGroup>({logic:'and',items:[]});
const groupBy=ref<string[]>([]), aggregates=ref<InterfaceAggregate[]>([]), grouped=ref(false);
const resultColumns=ref<{key:string;title:string;type:string;filterable?:boolean;sortable?:boolean}[]>([]);
const adaptive=useAdaptivePageSize({container:viewport,rowHeight:37,rowSelector:'.ant-table-tbody > tr.ant-table-row',min:1,max:100,initialSize:10,onSizeChange:()=>{page.value=1;}});
const columns=computed(()=>[...(grouped.value?[]:[{key:'__objectType',title:'对象类型',dataIndex:'objectType',width:160},{key:'__objectId',title:'对象编号',dataIndex:'id',width:160}]),...resultColumns.value.map(p=>({key:p.key,title:p.title,dataIndex:['values',p.key],sorter:p.sortable!==false&&!['json','array'].includes(p.type),sortOrder:query.value.sort?.[0]?.propertyId===p.key?(query.value.sort[0].direction==='asc'?'ascend' as const:'descend' as const):null}))]);
const scalarProperties=computed(()=>props.definition.resolvedProperties.filter(p=>!['json','array'].includes(p.type)));
const filterProperties=computed(()=>scalarProperties.value.filter(p=>resultColumns.value.find(c=>c.key===p.id)?.filterable!==false));
let sequence=0;
const key=()=>`${staticContextKey()}:${currentApiContext().dataPurpose??''}:${props.definition.id}:${props.definition.lockVersion}`;
async function load(){
  const seq=++sequence,context=key();busy.value=true;error.value='';
  try{const result=await queryInterface(props.definition.id,page.value,adaptive.size.value,query.value);if(seq!==sequence||context!==key())return;rows.value=result.items;total.value=result.total;resultColumns.value=result.columns;grouped.value=result.grouped===true;}
  catch(e){if(seq===sequence&&context===key()){error.value=e instanceof Error?e.message:String(e);rows.value=[];total.value=0;}}
  finally{if(seq===sequence&&context===key())busy.value=false;}
}
watch(key,()=>{sequence++;query.value={};draft.value={logic:'and',items:[]};groupBy.value=[];aggregates.value=[];resultColumns.value=[];filterOpen.value=false;rows.value=[];total.value=0;page.value=1;},{flush:'sync'});
watch([key,page,adaptive.size],load,{immediate:true});
onBeforeUnmount(()=>sequence++);
function groupValid(group:InterfaceFilterGroup):boolean{return group.items.every(i=>'items' in i?i.items.length>0&&groupValid(i):!!i.propertyId&&i.value!=='');}
const valid=computed(()=>groupValid(draft.value)&&(!groupBy.value.length||aggregates.value.length>0)&&aggregates.value.every(a=>a.op==='count'||!!a.propertyId));
function reload(){if(page.value!==1)page.value=1;else void load();}
function apply(){if(!valid.value)return;query.value={...(draft.value.items.length?{where:JSON.parse(JSON.stringify(draft.value))}:{}),groupBy:[...groupBy.value],aggregates:aggregates.value.map((a,i)=>({...a,id:`value_${i+1}`}))};filterOpen.value=false;reload();}
function editFilters(){draft.value=JSON.parse(JSON.stringify(query.value.where??{logic:'and',items:[]}));groupBy.value=[...(query.value.groupBy??[])];aggregates.value=JSON.parse(JSON.stringify(query.value.aggregates??[]));filterOpen.value=true;}
function sortChanged(_:unknown,__:unknown,sort:{columnKey?:string;order?:string}){query.value={...query.value,sort:sort.order&&sort.columnKey?[{propertyId:sort.columnKey,direction:sort.order==='descend'?'desc':'asc'}]:[]};reload();}
function display(value:unknown){if(value===null||value===undefined)return '—';if(typeof value==='boolean')return value?'是':'否';if(typeof value==='object')return Array.isArray(value)?`${value.length} 项`:'结构化数据';return String(value);}
const operations=[{value:'count',label:'计数'},{value:'sum',label:'合计'},{value:'avg',label:'平均值'},{value:'min',label:'最小值'},{value:'max',label:'最大值'}];
function aggregateOptions(op:string){return [{value:'',label:'全部对象'},...scalarProperties.value.filter(p=>!['sum','avg'].includes(op)||p.type==='number').map(p=>({value:p.id,label:p.name}))].filter(p=>op==='count'||p.value);}
</script>
<template>
  <div class="data-body">
    <div class="data-toolbar"><span class="c-2">{{grouped?'分组统计':query.where?'已筛选实现对象':'全部实现对象'}}</span><a-space><a-button @click="editFilters">筛选与统计</a-button><a-button :loading="busy" @click="load">刷新</a-button></a-space></div>
    <a-alert v-if="error" type="error" show-icon :message="error"/>
    <div ref="viewport" class="paged-scroll"><a-table v-if="!error" size="small" :columns="fitColumns(columns)" table-layout="fixed" :data-source="rows" :loading="busy" :pagination="false" :row-key="(r:InterfaceDataRow)=>`${r.objectType}:${r.id}`" @change="sortChanged"><template #bodyCell="{column,record}"><router-link v-if="column.key==='__objectType'" :to="{name:'object-types',query:{...$route.query,type:record.objectType,tab:'properties'}}">{{definition.implementations.find(i=>i.objectType===record.objectType)?.name||record.objectType}}</router-link><span v-else-if="column.key==='__objectId'">{{record.id}}</span><span v-else class="data-value" :title="display(record.values[column.key])">{{display(record.values[column.key])}}</span></template></a-table></div>
    <AppPagination v-if="!error" v-model:page="page" v-model:size="adaptive.size.value" v-model:mode="adaptive.mode.value" :total="total" :empty="false"/>
    <a-drawer :open="filterOpen" title="筛选与统计" :width="'min(800px, 100vw)'" @close="filterOpen=false">
      <div class="query-sections"><section><h3>筛选条件</h3><InterfaceFilterTree v-model="draft" :properties="filterProperties"/></section>
        <section><h3>分组统计</h3><a-select v-model:value="groupBy" mode="multiple" aria-label="分组属性" placeholder="选择分组属性" class="ui-full" :max-tag-count="3" :options="scalarProperties.map(p=>({value:p.id,label:p.name}))"/>
          <div v-for="(item,index) in aggregates" :key="index" class="aggregate-row"><a-select v-model:value="item.op" aria-label="聚合方式" :options="operations" @change="item.propertyId=undefined"/><a-select :value="item.propertyId||''" aria-label="聚合属性" :options="aggregateOptions(item.op)" @change="(v:string)=>item.propertyId=v||undefined"/><a-button type="text" danger @click="aggregates.splice(index,1)">移除</a-button></div>
          <a-button :disabled="aggregates.length>=10" @click="aggregates.push({id:'',op:'count'})">添加统计项</a-button>
        </section></div>
      <template #footer><div class="ui-drawer-foot"><a-button @click="draft={logic:'and',items:[]};groupBy=[];aggregates=[]">清空</a-button><a-button type="primary" :disabled="!valid" @click="apply">查询</a-button></div></template>
    </a-drawer>
  </div>
</template>
<style scoped>
.data-value {display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.data-body :deep(.ant-table-cell) {white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.data-body {flex:1;min-height:0;display:flex;flex-direction:column;gap:var(--space-3);}
.data-toolbar {display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:var(--space-3);flex:none;}
.query-sections {display:grid;gap:var(--space-4);}
.query-sections section {display:grid;gap:var(--space-3);}
.query-sections h3 {margin:0;font-size:var(--font-section);line-height:22px;font-weight:var(--fw-strong);}
.aggregate-row {display:grid;grid-template-columns:140px minmax(0,1fr) 64px;gap:var(--space-2);}
</style>
