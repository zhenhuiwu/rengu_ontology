<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { useAppStore } from '@/stores/app';
import { baselineVersion, baselines, runBaseline, setBusinessGate, type AcceptanceReview,
  type Baseline, type BusinessGate } from '@/api/businessBaselines';
import BaselineEvidencePicker from '../qa-tuning/BaselineEvidencePicker.vue';

const props=defineProps<{ gate:BusinessGate; review:AcceptanceReview; disabled?:boolean }>();
const emit=defineEmits<{refresh:[];busy:[boolean]}>();
const app=useAppStore(), editing=ref(false), busy=ref(false), error=ref(''), options=ref<Baseline[]>([]);
const choice=ref(''), version=ref(1), record=ref<Baseline>();
const values=ref<Record<string,string>>({}), pending=ref<Record<string,boolean>>({}), key=ref('');
const canRun=computed(()=>!props.disabled && app.workspace?.functionPermissions?.['qa-tuning']==='manage');
const canConfigure=computed(()=>canRun.value && app.workspace?.functionPermissions?.releases==='manage');
const versions=computed(()=>Array.from({length:options.value.find(row=>row.code===choice.value)?.version || 0},(_,i)=>i+1).reverse());
const target=computed(()=>props.gate.config);
const details=computed(()=>({path:'/build/ontology/qa-tuning',query:{ontology:currentApiContext().ontologyId,tab:'baseline',
  baseline:target.value?.code,baselineVersion:target.value?.version,from:'releaseGate',
  ...('branchId' in props.review?{gateBranch:props.review.branchId}:{gateFormal:'1'})}}));
let epoch=0;
watch([()=>target.value?.token,()=>JSON.stringify(props.review),()=>app.workspace?.functionPermissions?.['qa-tuning']],async()=>{
  const seq=++epoch;values.value={};pending.value={};key.value='';record.value=undefined;error.value='';editing.value=false;busy.value=false;
  if(target.value && app.workspace?.functionPermissions?.['qa-tuning']==='manage'){
    try{const r=await baselineVersion(target.value.code,target.value.version);if(seq===epoch)record.value=r;}
    catch(e){if(seq===epoch)error.value=(e as Error).message;}
  }
},{immediate:true});
onScopeDispose(()=>{epoch++;emit('busy',false);});
watch([busy,editing],()=>emit('busy',busy.value||editing.value),{flush:'sync'});
async function edit(){
  const seq=epoch;busy.value=true;error.value='';
  try{const list=await baselines();if(seq!==epoch)return;
    options.value=list.items;choice.value=target.value?.code || '';version.value=target.value?.version || 1;editing.value=true;
  }catch(e){if(seq===epoch)error.value=(e as Error).message;}finally{if(seq===epoch)busy.value=false;}
}
function choose(code:string){choice.value=code;version.value=options.value.find(row=>row.code===code)?.version || 1;}
async function save(){
  const seq=epoch;busy.value=true;error.value='';
  try{await setBusinessGate(target.value?.token || null,choice.value?{code:choice.value,version:version.value}:null);
    if(seq===epoch){editing.value=false;emit('refresh');}
  }catch(e){if(seq===epoch)error.value=(e as Error).message;}finally{if(seq===epoch)busy.value=false;}
}
async function run(){
  const cfg=target.value;if(!cfg || !canRun.value || busy.value)return;
  const seq=epoch;busy.value=true;error.value='';key.value ||= crypto.randomUUID();
  const evidence=Object.fromEntries(Object.entries(values.value).filter(([,v])=>v).map(([k,v])=>[k,{runId:v}]));
  try{await runBaseline(cfg.code,cfg.version,evidence,key.value,props.review);
    if(seq===epoch){key.value='';emit('refresh');}
  }catch(e){if(seq===epoch)error.value=(e as Error).message;}finally{if(seq===epoch)busy.value=false;}
}
function select(id:string,v:string){values.value[id]=v;key.value='';}
</script>
<template>
  <section class="business-gate" aria-label="核心业务基线">
    <a-space wrap><strong>核心业务基线</strong>
      <span v-if="target">{{target.name}} · v{{target.version}}</span>
      <a-tag :color="!gate.enabled?'default':gate.passed?'success':'warning'">{{gate.message}}</a-tag>
      <a-button v-if="canConfigure && !editing" size="small" :disabled="busy" @click="edit">选择发布基线</a-button>
    </a-space>
    <a-space v-if="editing" wrap>
      <a-select aria-label="发布基线" :value="choice" :options="[{value:'',label:'不启用'},...options.map(b=>({value:b.code,label:b.name}))]" @change="(v:unknown)=>choose(String(v))"/>
      <a-select v-if="choice" aria-label="发布基线版本" v-model:value="version" :options="versions.map(v=>({value:v,label:'v'+v}))"/>
      <a-button size="small" :loading="busy" @click="save">保存门槛</a-button><a-button size="small" :disabled="busy" @click="editing=false">取消</a-button>
      <router-link target="_blank" rel="noopener" :to="details">管理业务基线</router-link>
    </a-space>
    <template v-if="target && !editing">
      <div v-for="c in record?.cases.filter(c=>['qaQuestion','writebackCdc','sagaCompensation','timeout'].includes(c.kind))" :key="c.id" class="business-case">
        <span>{{c.name}}</span><BaselineEvidencePicker :code="target.code" :version="target.version" :entry="c" :review="review"
          :disabled="busy || !canRun" @select="v=>select(c.id,v)" @pending="v=>pending[c.id]=v"/>
      </div>
      <p v-for="issue in gate.issues" :key="issue.id">{{issue.name}} · {{issue.reason}}</p>
      <a-space wrap>
        <a-button size="small" :loading="busy" :disabled="!canRun || !record || Object.values(pending).some(Boolean)" @click="run">复跑候选业务基线</a-button>
        <router-link target="_blank" rel="noopener" :to="details">查看或修订基线</router-link>
        <span v-if="gate.runId" class="num">{{gate.runId}}</span>
      </a-space>
    </template>
    <a-alert v-if="error" type="error" show-icon :message="error"/>
  </section>
</template>
<style scoped>
.business-gate{display:grid;gap:8px}.business-gate :deep(.ant-select){min-width:105px}.business-case{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.business-gate p{margin:0}
</style>
