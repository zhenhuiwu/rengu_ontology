<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { apiClient } from '@/api/http';
import { getPlanOptions, listEvalQuestions, qaRequestOptions } from '@/api/qa';
import { listAutomations } from '@/api/automations';
import { evaluateObjectSet, type ObjectSetExprPayload } from '@/api/overview';
import type { WorkshopCatalog, WorkshopProperty } from '@/api/qaPages';
import type { BaselineCase, CheckKind } from '@/api/businessBaselines';
import WorkshopFilters from '@/pages/qa/pages/WorkshopFilters.vue';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';
import { isWorkshopReference, workshopReferenceTarget } from '@/pages/qa/pages/workshopReference';
import { exploreSearch, type ExploreFacet } from '@/api/qaObjects';
import { createDefinitionCode } from '@/utils/definitionCode';
import ReconciliationOwnerSelect from '@/components/ReconciliationOwnerSelect.vue';

const emit = defineEmits<{ add:[entry:BaselineCase]; cancel:[] }>();
const kinds: Record<CheckKind,string> = {objectSet:'对象明细',metric:'指标数值',qaQuestion:'认证原题',
  writebackCdc:'写回与 CDC 收敛',timeout:'外部超时对账',sagaCompensation:'流程补偿',crossSource:'跨源计数与深分页'};
const kind=ref<CheckKind>('objectSet'), name=ref(''), limit=ref<number>(), error=ref(''), search=ref('');
const catalog=ref<WorkshopCatalog>(), options=ref<{value:string;label:string;version?:string}[]>([]);
const selection=ref<string>(), root=ref<string>(), edge=ref<string>(), column=ref<string>();
const filters=ref<Record<string,unknown>>({}), filterEditor=ref<InstanceType<typeof WorkshopFilters>>();
const total=ref<number>(), page=ref(1), size=ref(20), expected=ref<unknown[]>([]), confirmed=ref(false);
const value=ref<unknown>(), owner=ref(''), outcome=ref('compensation_incomplete');
const reading=ref(false), loading=ref(false), facets=ref<ExploreFacet[]>([]), facetError=ref('');
const needsObject=computed(()=>['objectSet','crossSource','writebackCdc','timeout'].includes(kind.value));
const isTable=computed(()=>['objectSet','crossSource'].includes(kind.value));
const objects=computed(()=>catalog.value?.objects || []);
const rootObj=computed(()=>objects.value.find(o=>o.id===root.value));
const relations=computed(()=> (catalog.value?.relations || []).flatMap(r=>[
  ...(r.from===root.value?[{value:'forward/'+r.id,label:'正向 · '+r.name,id:r.id,direction:'forward' as const,to:r.to}]:[]),
  ...(r.to===root.value?[{value:'reverse/'+r.id,label:'反向 · '+r.name,id:r.id,direction:'reverse' as const,to:r.from}]:[])]));
const relation=computed(()=>relations.value.find(r=>r.value===edge.value));
const obj=computed(()=>kind.value==='crossSource'?objects.value.find(o=>o.id===relation.value?.to):rootObj.value);
const prop=computed(()=>obj.value?.properties.find(p=>p.api===column.value));
const fields=computed(()=>obj.value?.properties.filter(p=>(!p.governanceMask||p.governanceMask==='none') && (!isTable.value || p.sortable || p.pk))||[]);
const actionChoices=computed(()=>(catalog.value?.actions||[]).filter(a=>a.object===root.value).map(a=>({value:a.id,label:a.name})));
const selected=computed(()=>options.value.find(o=>o.value===selection.value));
const message=(err:unknown)=>err instanceof Error?err.message:String(err);
const numeric=(p?:WorkshopProperty)=>/^(int\d*|integer|long|bigint|float\d*|double|decimal|numeric|number|money|percent|数值|整数|小数|金额|百分比)$/i.test(p?.type || '');
const bool=computed(()=>/bool|布尔/i.test(prop.value?.type||''));
const isEnum=computed(()=>!!prop.value?.enumName || /enum|枚举|码表/i.test(prop.value?.type||''));
const reference=computed(()=>workshopReferenceTarget(prop.value?.type||'',objects.value));
const enumChoices=computed(()=>{const f=facets.value.find(f=>f.key===column.value);return f?.kind==='enum'?f.values.map(v=>({value:v.value,label:v.value})):[]});
const inputMode=computed(()=>numeric(prop.value)?'number':bool.value?'boolean':isEnum.value?'enum':isWorkshopReference(prop.value?.type||'')||prop.value?.pk?'object':'text');
const refId=computed(()=>prop.value?.pk?obj.value?.id:reference.value?.id);
const queryKey=computed(()=>JSON.stringify([kind.value,root.value,edge.value,column.value,filters.value,page.value,size.value]));
watch(queryKey,()=>{expected.value=[];confirmed.value=false;reading.value=false},{flush:'sync'});
watch(root,()=>{edge.value=undefined;column.value=undefined;selection.value=undefined;filters.value={}},{flush:'sync'});
watch(edge,()=>{column.value=undefined},{flush:'sync'});
watch(column,()=>{value.value=undefined},{flush:'sync'});
watch(kind,()=>{selection.value=undefined;root.value=undefined;column.value=undefined;search.value='';value.value=undefined;
  total.value=undefined;page.value=kind.value==='crossSource'?2:1;size.value=20;},{flush:'sync'});
watch([isEnum,()=>obj.value?.id],async ([needed,id],_,cleanup)=>{
  facets.value=[];facetError.value='';if(!needed || typeof id!=='string')return;
  const controller=new AbortController();cleanup(()=>controller.abort());
  try{const r=await exploreSearch(id,{page:1,size:1,withFacets:true},controller.signal);if(!controller.signal.aborted)facets.value=r.facets}
  catch(e){if(!controller.signal.aborted)facetError.value=message(e)}
});
watch([kind,search],async ([k,kw],_,cleanup)=>{
  let current=true;cleanup(()=>{current=false});loading.value=true;error.value='';options.value=[];
  try {
    if(needsObject.value){
      if(!catalog.value){const c=await apiClient('qa').get<WorkshopCatalog>('/tuning/eval/baselines/authoring/catalog',qaRequestOptions());if(current)catalog.value=c}
    }else if(k==='metric'){
      const r=await getPlanOptions(qaRequestOptions());if(current)options.value=r.metrics.map(m=>({value:m.code,label:m.name,version:m.version}));
    }else if(k==='qaQuestion'){
      const r=await listEvalQuestions({page:1,size:50,kw},qaRequestOptions());if(current)options.value=r.items.map(q=>({value:q.id,label:q.question}));
    }else{
      const r=await listAutomations({page:1,size:50,kw});if(current)options.value=r.items.map(a=>({value:a.id,label:a.name}));
    }
  }catch(e){if(current)error.value=message(e)}finally{if(current)loading.value=false}
},{immediate:true});
function expression():ObjectSetExprPayload{
  if(!root.value)throw Error('请选择对象类型');
  let expr:ObjectSetExprPayload={kind:'base',objectType:root.value};
  if(Object.keys(filters.value).length)expr={kind:'filter',source:expr,filters:filters.value};
  if(kind.value==='crossSource'){
    if(!relation.value)throw Error('请选择跨源关系');
    expr={kind:'traverse',source:expr,relationId:relation.value.id,direction:relation.value.direction};
  }
  return expr;
}
function tableQuery(){
  if(filterEditor.value && !filterEditor.value.commitPending())throw Error('请补全筛选条件');
  if(!column.value)throw Error('请选择核对字段');
  return {expression:expression(),fields:[column.value],sort:column.value,page:page.value,size:size.value};
}
async function sample(){
  error.value='';let key='';
  try{
    const q=tableQuery();key=queryKey.value;reading.value=true;
    const r=await evaluateObjectSet(q);
    if(key!==queryKey.value)return;
    if(r.totalExact!==true)throw Error('来源尚未完成，无法取得精确总数');
    total.value=r.total;expected.value=r.rows.map(row=>row[q.fields[0]]);confirmed.value=false;
  }catch(e){if(!key || key===queryKey.value)error.value=message(e)}finally{if(!key||key===queryKey.value)reading.value=false}
}
function commit(){
  error.value='';
  try{
    if(loading.value||reading.value)throw Error('请等待读取完成');
    const c:BaselineCase={id:createDefinitionCode('case'),kind:kind.value,name:name.value.trim()||kinds[kind.value]};
    if(limit.value!=null)c.maxLatencyMs=limit.value;
    if(isTable.value){
      const q=tableQuery();
      if(total.value==null||!confirmed.value||expected.value.some(v=>v===undefined))throw Error('请填写期望总数并确认本页期望值');
      const rows=expected.value.map(v=>({[q.fields[0]]:v}));
      c.expectedTotal=total.value;
      if(kind.value==='objectSet')Object.assign(c,{query:q,expected:{rows}});
      else{
        if(q.page<2 || !rows.length || total.value<1)throw Error('跨源深分页需要第 2 页或之后的已知结果');
        Object.assign(c,{pageQuery:q,pageExpected:{rows},aggregateQuery:{expression:q.expression,aggregates:[{op:'count',name:'row_count'}]},aggregateExpected:{rows:[{row_count:total.value}]}});
      }
    }else if(!selection.value)throw Error('请选择要验收的资源');
    else if(kind.value==='metric'){
      if(typeof value.value!=='number')throw Error('请填写期望指标值');
      Object.assign(c,{metricId:selection.value,query:{snapshot:true,...(selected.value?.version?{metricVersion:selected.value.version}:{})},expected:{rows:[{value:value.value}]}});
    }else if(kind.value==='qaQuestion')c.questionId=selection.value;
    else if(kind.value==='sagaCompensation')Object.assign(c,{automationId:selection.value,expectedOutcome:outcome.value});
    else if(kind.value==='timeout'){
      if(!owner.value.trim())throw Error('请填写对账负责人');
      Object.assign(c,{actionId:selection.value,reconciliationOwner:owner.value.trim()});
    }else{
      if(!root.value || !column.value || value.value==null)throw Error('请选择字段并填写期望写回值');
      Object.assign(c,{actionId:selection.value,objectType:root.value,expectedFields:{[column.value]:value.value}});
    }
    emit('add',c);return true;
  }catch(e){error.value=message(e);return false}
}
defineExpose({commit});
</script>
<template>
  <section class="case-builder" aria-label="配置验收用例">
    <label>用例类型<a-select v-model:value="kind" :options="Object.entries(kinds).map(([value,label])=>({value,label}))" aria-label="用例类型"/></label>
    <label>用例名称<a-input v-model:value="name" :placeholder="kinds[kind]" :maxlength="120" aria-label="用例名称"/></label>
    <label v-if="needsObject">对象类型<a-select v-model:value="root" show-search option-filter-prop="label" :loading="loading"
      :options="objects.map(o=>({value:o.id,label:o.name}))" aria-label="对象类型"/></label>
    <label v-if="kind==='crossSource'">关联关系<a-select v-model:value="edge" :options="relations" aria-label="关联关系"/></label>
    <WorkshopFilters v-if="isTable && rootObj" :key="rootObj.id" ref="filterEditor" v-model="filters" :object-type="rootObj.id" :properties="rootObj.properties" :objects="objects" class="full"/>
    <label v-if="!isTable">{{kind==='metric'?'指标':kind==='qaQuestion'?'评测原题':kind==='sagaCompensation'?'流程':'动作'}}
      <a-select v-model:value="selection" :loading="loading" show-search :filter-option="kind==='qaQuestion'||kind==='sagaCompensation'?false:undefined"
        option-filter-prop="label" :options="needsObject?actionChoices:options" @search="(q:string)=>{if(kind==='qaQuestion'||kind==='sagaCompensation')search=q}"
        aria-label="验收资源"/></label>
    <label v-if="isTable || kind==='writebackCdc'">核对字段<a-select v-model:value="column" show-search option-filter-prop="label" :options="fields.map(p=>({value:p.api,label:p.name}))" aria-label="核对字段"/></label>
    <label v-if="kind==='metric'">期望指标值<a-input-number :value="value as number" aria-label="期望指标值" @update:value="value=$event"/></label>
    <label v-if="kind==='timeout'">对账负责人<ReconciliationOwnerSelect v-model:value="owner"/></label>
    <label v-if="kind==='sagaCompensation'">期望终态<a-select v-model:value="outcome" :options="[{value:'compensated',label:'已补偿'},{value:'compensation_incomplete',label:'补偿未完成'}]"/></label>
    <label v-if="kind==='writebackCdc' && column">期望写回值
      <a-input-number v-if="inputMode==='number'" :value="value as number" @update:value="value=$event"/>
      <a-select v-else-if="bool" :value="value" :options="[{value:true,label:'是'},{value:false,label:'否'}]" @change="value=$event"/>
      <a-select v-else-if="isEnum" :value="value" :options="enumChoices" :not-found-content="facetError||'没有可选值'" @change="value=$event"/>
      <WorkshopObjectSelect v-else-if="inputMode==='object'" :value="value as string" :object-type="refId" @update:value="value=$event"/>
      <a-input v-else :value="value as string" @update:value="value=$event"/>
    </label>
    <label>耗时上限（毫秒）<a-input-number v-model:value="limit" :min="1" :max="86400000" :precision="0" placeholder="可选"/></label>
    <template v-if="isTable">
      <label>页码<a-input-number v-model:value="page" :min="kind==='crossSource'?2:1" :precision="0"/></label>
      <label>每页条数<a-input-number v-model:value="size" :min="1" :max="200" :precision="0"/></label>
      <label>期望总数<a-input-number v-model:value="total" :min="0" :precision="0" @change="confirmed=false"/></label>
      <a-button :loading="reading" :disabled="!column" @click="sample">读取当前页供核对</a-button>
      <div class="full values"><div v-for="(_,i) in expected" :key="i">
        <span>{{i+1}}</span>
        <a-input-number v-if="inputMode==='number'" v-model:value="expected[i]" @change="confirmed=false"/>
        <a-select v-else-if="bool" v-model:value="expected[i]" :options="[{value:true,label:'是'},{value:false,label:'否'}]" @change="confirmed=false"/>
        <a-select v-else-if="isEnum" v-model:value="expected[i]" :options="enumChoices" :not-found-content="facetError||'没有可选值'" @change="confirmed=false"/>
        <WorkshopObjectSelect v-else-if="inputMode==='object'" :value="String(expected[i]??'')" :object-type="refId" @update:value="(v)=>{expected[i]=v;confirmed=false}"/>
        <a-input v-else v-model:value="expected[i]" @change="confirmed=false"/>
        <a-button size="small" @click="expected.splice(i,1);confirmed=false">移除</a-button>
      </div></div>
      <a-button :disabled="!column||expected.length>=size" @click="expected.push(undefined);confirmed=false">添加期望行</a-button>
      <a-checkbox v-model:checked="confirmed">确认期望结果（{{expected.length}} 行）</a-checkbox>
    </template>
    <a-alert v-if="error" class="full" type="error" :message="error"/>
    <a-space class="full"><a-button @click="commit">加入基线</a-button><a-button @click="emit('cancel')">取消此用例</a-button></a-space>
  </section>
</template>
<style scoped>
.case-builder{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;align-items:end}
.case-builder label{display:grid;gap:4px}.full{grid-column:1/-1}.values{max-height:220px;overflow:auto}
.values>div{display:grid;grid-template-columns:34px minmax(100px,1fr) auto;align-items:center;gap:8px;margin-bottom:4px}
</style>
