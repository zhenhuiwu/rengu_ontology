<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { getAutomation, listAutomations, type AutomationDefinition, type AutomationSummary, type AutomationBinding, type WorkflowRuleBinding } from '@/api/automations';
import type { RuleEditorField } from '@/api/dynamic';
import AppPagination from '@/components/AppPagination.vue';
import AutomationBindingEditor from './AutomationBindingEditor.vue';
import { initialValue, literal } from './automationPlan';
const props = defineProps<{ modelValue?: WorkflowRuleBinding; editable: boolean; triggerKind: string; eventFields: RuleEditorField[] }>();
const emit = defineEmits<{ 'update:modelValue': [value: WorkflowRuleBinding] }>();
const rows = ref<AutomationSummary[]>([]), page = ref(1), total = ref(0), search = ref('');
const loading = ref(false), error = ref(''), workflow = ref<AutomationDefinition | null>(null);
let seq = 0, detailSeq = 0, alive = true;
const context = () => JSON.stringify(currentApiContext());
onBeforeUnmount(() => { alive=false;seq++;detailSeq++; });
const enabled = computed(() => props.modelValue?.enabled === true);
const contextPaths = computed(() => [
  ...[{value:'objectId',label:'触发对象编号'},{value:'objectKind',label:'触发对象类型'},{value:'ruleId',label:'当前规则编号'},{value:'alertId',label:'本次告警编号'}],
  ...(props.triggerKind==='事件' ? [{value:'eventId',label:'当前事件编号'},...props.eventFields.map(field=>({value:`payload.${field.api}`,label:`事件载荷 · ${field.name}（${field.api}）`}))] : []),
]);
const options = computed(() => {
  const items=rows.value.map(row=>({value:JSON.stringify([row.id,row.version]),label:`${row.name} · ${row.id}`,disabled:!row.enabled}));
  const saved=props.modelValue;
  if(saved?.id&&!items.some(item=>item.value===JSON.stringify([saved.id,saved.version])))items.unshift({value:JSON.stringify([saved.id,saved.version]),label:`${workflow.value?.name||saved.id}（已绑定）`,disabled:false});
  return items;
});
const inputs = computed(() => {
  const fields=(workflow.value?.definition.inputs??[]).map(input=>({...input,legacy:false}));
  return [...fields,...Object.keys(props.modelValue?.inputs??{}).filter(api=>!fields.some(input=>input.api===api)).map(api=>({api,name:api,type:'string',required:false,legacy:true}))];
});
const issues = computed(() => {
  if(!enabled.value)return [];
  const value=props.modelValue!,result:string[]=[];
  if(!value.id||!value.version)result.push('请选择已启用流程');
  if(workflow.value&&(workflow.value.version!==value.version||!workflow.value.enabled))result.push('绑定的流程已变化或停用，请重新选择流程');
  for(const input of inputs.value){
    const binding=value.inputs[input.api];
    if(input.required&&!binding)result.push(`请设置输入“${input.name}”`);
    if(binding&&binding.source!=='literal'&&binding.source!=='context')result.push(`输入“${input.name}”仅支持固定值或触发上下文`);
    if(binding?.source==='context'&&!contextPaths.value.some(path=>path.value===binding.path))result.push(`输入“${input.name}”的上下文不属于当前触发方式或事件字段`);
    if(input.legacy)result.push(`输入“${input.name}”已不在流程合同中，请移除原绑定`);
  }
  return result;
});
function update(patch:Partial<WorkflowRuleBinding>){if(!props.editable)return;emit('update:modelValue',{enabled:false,id:'',version:0,inputs:{},...props.modelValue,...patch});}
async function load(){const request=++seq,key=context();loading.value=true;error.value='';try{const result=await listAutomations({page:page.value,size:10,kw:search.value});if(alive&&request===seq&&key===context()){rows.value=result.items;total.value=result.total;page.value=result.page;}}catch(cause){if(alive&&request===seq&&key===context())error.value=(cause as Error).message;}finally{if(request===seq)loading.value=false;}}
async function detail(id:string){const request=++detailSeq,key=context();workflow.value=null;if(!id)return;try{const value=await getAutomation(id);if(alive&&request===detailSeq&&key===context()&&id===props.modelValue?.id)workflow.value=value;}catch(cause){if(alive&&request===detailSeq&&key===context())error.value=(cause as Error).message;}}
async function choose(value:string){if(!props.editable)return;const summary=rows.value.find(row=>JSON.stringify([row.id,row.version])===value);if(!summary)return;const key=context(),request=++detailSeq;loading.value=true;error.value='';try{const chosen=await getAutomation(summary.id);if(!alive||request!==detailSeq||key!==context())return;if(chosen.version!==summary.version||!chosen.enabled){error.value='流程定义已变化或停用，请刷新目录再选择';return;}workflow.value=chosen;update({id:chosen.id,version:chosen.version,inputs:Object.fromEntries(chosen.definition.inputs.map(input=>[input.api,input.api==='objectId'?{source:'context',path:'objectId'}:literal(initialValue(input.type))]))});}catch(cause){if(alive&&request===detailSeq&&key===context())error.value=(cause as Error).message;}finally{if(request===detailSeq)loading.value=false;}}
function binding(api:string,value:AutomationBinding){update({inputs:{...props.modelValue?.inputs,[api]:value}});}
function toggle(api:string,type:string,checked:boolean){const values={...props.modelValue?.inputs};if(checked)values[api]=literal(initialValue(type));else delete values[api];update({inputs:values});}
watch([page,search],()=>{void load();});
watch(search,()=>{page.value=1;});
watch(()=>props.modelValue?.id,id=>{void detail(id??'');},{immediate:true});
watch(context,()=>{seq++;detailSeq++;rows.value=[];workflow.value=null;void load();void detail(props.modelValue?.id??'');});
onMounted(()=>{void load();});
</script>
<template>
  <section class="workflow-binding">
    <header><strong>命中后启动流程</strong><a-switch :checked="enabled" :disabled="!editable" @change="update({enabled:!!$event})" /></header>
    <template v-if="enabled || modelValue?.id">
      <div class="workflow-select"><a-input-search v-model:value="search" placeholder="搜索流程" :disabled="loading" /><a-button :loading="loading" @click="load">刷新</a-button></div>
      <a-select :value="modelValue?.id?JSON.stringify([modelValue.id,modelValue.version]):undefined" :options="options" :disabled="!editable||!enabled||loading" placeholder="选择已启用的流程" show-search option-filter-prop="label" @change="choose" />
      <AppPagination v-model:page="page" :size="10" :total="total" variant="simple" unit="个流程" :empty="false" />
      <div v-for="input in inputs" :key="input.api" class="workflow-input"><label><a-checkbox :checked="!!modelValue?.inputs[input.api]" :disabled="!editable||!enabled||input.required" @change="toggle(input.api,input.type,$event.target.checked)">{{input.name}}</a-checkbox><small>{{input.api}} · {{input.type}}{{input.required?' · 必填':''}}</small></label><AutomationBindingEditor v-if="modelValue?.inputs[input.api]" :model-value="modelValue.inputs[input.api]" :inputs="[]" :steps="[]" :context="contextPaths" :allowed-sources="['literal','context']" :disabled="!editable||!enabled" @update:model-value="binding(input.api,$event)" /></div>
      <p v-if="enabled" class="workflow-note">启用此流程绑定会关闭本规则的单动作自动暂存；保存规则后生效。</p>
    </template>
    <p v-if="error" class="c-error" role="alert">{{error}}</p><ul v-if="issues.length" class="workflow-errors"><li v-for="issue in issues" :key="issue">{{issue}}</li></ul>
  </section>
</template>
<style scoped>
.workflow-binding{display:grid;gap:14px;border:var(--border);border-radius:10px;padding:16px;max-width:100%;min-width:0}.workflow-binding>header{display:flex;justify-content:space-between;align-items:center;gap:12px}.workflow-select{display:flex;gap:8px}.workflow-select>:first-child{flex:1;min-width:0}.workflow-input{display:grid;grid-template-columns:170px minmax(0,1fr);gap:12px;min-width:0}.workflow-input label{padding-top:4px}.workflow-input small{display:block;color:var(--g8);font-size:var(--fs-12);margin-top:4px}.workflow-note{margin:0;color:var(--g8);font-size:var(--fs-12)}.workflow-errors{margin:0;padding-left:18px;color:var(--error);font-size:var(--fs-12)}@media(max-width:1000px){.workflow-input{grid-template-columns:1fr}}
</style>
