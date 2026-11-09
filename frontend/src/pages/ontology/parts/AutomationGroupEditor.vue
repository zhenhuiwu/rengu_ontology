<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { getAutomation, listAutomations, type AutomationDefinition, type AutomationStep, type AutomationWorkflowCall } from '@/api/automations';
import ObjectCollectionSelect from '@/components/ObjectCollectionSelect.vue';
import AutomationBindingEditor from './AutomationBindingEditor.vue';
import { literal, initialValue } from './automationPlan';

const step = defineModel<AutomationStep>({ required: true });
const props = defineProps<{ owner: string; inputs: {value:string;label:string}[]; steps: {value:string;label:string}[]; context: {value:string;label:string}[]; disabled: boolean }>();
const choices = ref<{id:string;name:string;version:number}[]>([]), details = ref<Record<string,AutomationDefinition>>({});
const loading = ref(false), error = ref(''), page = ref(1), total = ref(0), query = ref('');
let sequence = 0, timer: ReturnType<typeof setTimeout> | undefined;
const contextKey = () => JSON.stringify(currentApiContext());
const options = computed(() => [...new Map([...Object.values(details.value),...choices.value].filter(row=>row.id!==props.owner).map(row=>[row.id,{value:row.id,label:row.name}])).values()]);
const paths = computed(() => [...props.context, {value:'item',label:'当前项（集合对象编号 / 数组元素）'}, {value:'itemIndex',label:'当前项序号（从0开始）'}]);
async function load(next = 1) {
  const request = ++sequence, key = contextKey(); loading.value = true; error.value = '';
  try {
    const result = await listAutomations({page:next,size:20,kw:query.value});
    if (request!==sequence||key!==contextKey()) return;
    choices.value = next===1 ? result.items : [...choices.value,...result.items]; page.value=next; total.value=result.total;
  } catch(cause) { if(request===sequence)error.value=(cause as Error).message; }
  finally { if(request===sequence)loading.value=false; }
}
function search(text:string) { query.value=text;clearTimeout(timer);timer=setTimeout(()=>load(),250); }
async function choose(call:AutomationWorkflowCall,id:string) {
  const key=contextKey(); error.value='';
  try {
    const value=await getAutomation(id);
    if(key!==contextKey()||!step.value.calls?.includes(call))return;
    if(!value.enabled)throw new Error('请先启用子流程');
    details.value={...details.value,[id]:value};
    call.target=id;call.version=value.version;call.inputs={};
    for(const input of value.definition.inputs) if(input.required) call.inputs[input.api]=input.api==='objectId'&&step.value.kind==='foreach'
      ? {source:'context',path:'item'} : props.inputs.some(field=>field.value===input.api) ? {source:'input',path:input.api} : literal(initialValue(input.type));
  }catch(cause){if(key===contextKey())error.value=(cause as Error).message;}
}
function fields(call:AutomationWorkflowCall) {
  const declared=details.value[call.target]?.definition.inputs??[];
  return [...declared,...Object.keys(call.inputs).filter(key=>!declared.some(field=>field.api===key)).map(api=>({api,name:api,type:'string',required:false}))];
}
watch(()=>[contextKey(),...(step.value.calls?.map(call=>call.target)??[])].join('|'),async()=>{
  const key=contextKey(), request=++sequence; details.value={}; choices.value=[];error.value='';
  for(const call of step.value.calls??[])if(call.target)try{
    const value=await getAutomation(call.target);
    if(key!==contextKey()||request!==sequence)return;
    details.value={...details.value,[value.id]:value};
    if(value.version!==call.version)error.value='子流程已修改，请重新选择';
  }catch(cause){if(request===sequence)error.value=(cause as Error).message;}
},{immediate:true});
onBeforeUnmount(()=>{++sequence;clearTimeout(timer);});
</script>

<template>
  <section class="group-editor">
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <div class="group-settings">
      <label v-if="step.kind==='foreach'">逐项来源<a-radio-group :value="step.collection?'collection':'array'" :disabled="disabled" @change="step.collection=$event.target.value==='collection'?{id:'',version:1}:null;step.items=$event.target.value==='array'?literal([]):null"><a-radio value="array">数组</a-radio><a-radio value="collection">对象集合</a-radio></a-radio-group></label>
      <label v-if="step.kind==='repeat'">循环次数<a-input-number v-model:value="step.repeatCount" :min="1" :max="1000" :precision="0" :disabled="disabled" /></label>
      <label>并发数<a-input-number v-model:value="step.concurrency" :min="1" :max="8" :precision="0" :disabled="disabled" /></label>
    </div>
    <ObjectCollectionSelect v-if="step.kind==='foreach'&&step.collection" :model-value="step.collection" :disabled="disabled" @update:model-value="step.collection=$event??{id:'',version:1}" />
    <AutomationBindingEditor v-if="step.kind==='foreach'&&step.items" v-model="step.items" :inputs="inputs" :steps="steps" :context="context" :disabled="disabled" allow-subpath />
    <article v-for="(call,index) in step.calls??[]" :key="index" class="group-call">
      <header><span>{{step.kind==='parallel'?'并行分支 '+(index+1):'执行子流程'}}</span><a-button v-if="step.kind==='parallel'&&(step.calls?.length??0)>1" size="small" :disabled="disabled" @click="step.calls?.splice(index,1)">移除分支</a-button></header>
      <a-select :value="call.target||undefined" :options="options" :disabled="disabled" show-search :filter-option="false" :loading="loading" placeholder="选择已保存的流程" @dropdown-visible-change="(open:boolean)=>open&&load()" @search="search" @change="choose(call,$event)"
        @popup-scroll="(event:Event)=>{const el=event.target as HTMLElement;if(!loading&&choices.length<total&&el.scrollTop+el.clientHeight>=el.scrollHeight-24)load(page+1);}" />
      <div v-for="field in fields(call)" :key="field.api" class="group-input">
        <label><a-checkbox :checked="!!call.inputs[field.api]" :disabled="disabled||field.required" @change="$event.target.checked?call.inputs[field.api]=literal(initialValue(field.type)):delete call.inputs[field.api]">{{field.name}}</a-checkbox></label>
        <AutomationBindingEditor v-if="call.inputs[field.api]" v-model="call.inputs[field.api]" :inputs="inputs" :steps="steps" :context="paths" :disabled="disabled" allow-subpath />
      </div>
    </article>
    <a-button v-if="step.kind==='parallel'" :disabled="disabled||(step.calls?.length??0)>=16" @click="step.calls?.push({target:'',version:1,inputs:{}})">添加并行分支</a-button>
  </section>
</template>

<style scoped>
.group-editor,.group-call { display:grid;gap:16px;min-width:0; }
.group-call { padding:16px;border:var(--border);border-radius:var(--radius); }
.group-call header,.group-settings { display:flex;align-items:center;justify-content:space-between;gap:24px; }
.group-settings { justify-content:flex-start; }
.group-settings label { display:grid;gap:8px; }
.group-input { display:grid;grid-template-columns:160px minmax(0,1fr);gap:16px;align-items:start; }
</style>
