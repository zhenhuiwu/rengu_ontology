<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import AppPagination from '@/components/AppPagination.vue';
import { currentApiContext } from '@/api/http';
import { getEvalRun, qaRequestOptions } from '@/api/qa';
import { baselineEvidenceLink, listCaseEvidence, replayCaseQuestion, type AcceptanceReview, type BaselineCase, type EvidenceChoice } from '@/api/businessBaselines';
import { usePolling } from '@/composables/usePolling';
import { usePreviewStore } from '@/stores/preview';
import { useAppStore } from '@/stores/app';
import { formatDateTime } from '@/utils/dateTime';
import { flowStates } from '../parts/automationPlan';

const props = defineProps<{ code:string; version:number; entry:BaselineCase; disabled:boolean; review?:AcceptanceReview }>();
const emit = defineEmits<{ select:[id:string]; pending:[value:boolean] }>();
const route = useRoute(), preview = usePreviewStore(), app=useAppStore();
const selected = ref<EvidenceChoice>(), choices=ref<EvidenceChoice[]>([]), page=ref(1), total=ref(0);
const open=ref(false), reading=ref(false), starting=ref(false), error=ref(''), startKey=ref('');
let request=0, alive=true;
const question=computed(()=>props.entry.kind==='qaQuestion');
const saga=computed(()=>props.entry.kind==='sagaCompensation');
const permission=computed(()=>{
  const key=question.value?'qa-tuning':saga.value?'rules':'action-center';
  return preview.active ? preview.level(key) : app.workspace?.functionPermissions?.[key] || 'none';
});
const canRead=computed(()=>['view','manage'].includes(permission.value));
const waiting=computed(()=>question.value && ['运行中','待运行'].includes(selected.value?.status || ''));
const query=computed(()=>({ontology:currentApiContext().ontologyId || route.query.ontology,
  previewAs:route.query.previewAs,ver:route.query.ver}));
const detailLink=computed(()=>selected.value && baselineEvidenceLink(props.entry.kind,selected.value.id));
const businessLink=computed(()=>saga.value
  ? {path:'/build/ontology/rules',query:{...query.value,mode:'list',sub:'automation',automation:String(props.entry.automationId)}}
  : {path:'/use/ops/actions',query:{...query.value,launch:String(props.entry.actionId)}});
const label=(choice:EvidenceChoice)=>flowStates[choice.status] || choice.status;
const messageOf=(e:unknown)=>e instanceof Error?e.message:String(e);

function pick(choice?:EvidenceChoice){
  selected.value=choice;
  emit('select',choice?.id || '');
  open.value=false;
}
async function load(){
  const seq=++request;
  reading.value=true;error.value='';
  try{
    const data=await listCaseEvidence(props.code,props.version,props.entry.id,page.value,10,props.review);
    if(seq!==request)return;
    choices.value=data.items;total.value=data.total;page.value=data.page;
  }catch(e){if(seq===request){error.value=messageOf(e);choices.value=[];total.value=0;}}
  finally{if(seq===request)reading.value=false;}
}
function browse(){page.value=1;open.value=true;}
watch([open,page],()=>{if(open.value)void load();});
async function replay(){
  if(starting.value||waiting.value||props.disabled)return;
  starting.value=true;error.value='';
  startKey.value ||= crypto.randomUUID();
  try{
    const run=await replayCaseQuestion(props.code,props.version,props.entry.id,startKey.value,props.review);
    if(alive){pick(run);startKey.value='';}
  }catch(e){if(alive)error.value=messageOf(e);}
  finally{if(alive)starting.value=false;}
}
usePolling(async signal=>{
  const id=selected.value?.id;
  if(!id)return;
  const run=await getEvalRun(id,{page:1,size:1},qaRequestOptions(signal));
  if(!signal.aborted && selected.value?.id===id){
    selected.value={...selected.value,status:run.status};
    error.value=run.status==='失败' ? run.note || '评测中断，可查看运行记录或重新评测。' : '';
  }
},{enabled:waiting,intervalMs:3000,resetKey:()=>selected.value?.id,onError:e=>{error.value=messageOf(e);}});
watch([waiting,starting],()=>emit('pending',waiting.value||starting.value),{flush:'sync'});
onScopeDispose(()=>{alive=false;request++;});
</script>
<template>
  <div class="evidence-picker">
    <a-space wrap>
      <a-button size="small" :disabled="disabled || !canRead || starting" @click="browse">
        {{selected?'更换回执':'选择运行回执'}}
      </a-button>
      <a-button v-if="question" size="small" :loading="starting" :disabled="disabled || waiting" @click="replay">复跑原题</a-button>
      <router-link v-else-if="!disabled && permission==='manage'" :to="businessLink" target="_blank" rel="noopener">
        {{saga?'打开流程':'发起动作'}}
      </router-link>
      <template v-if="selected">
        <router-link v-if="detailLink" :to="detailLink" target="_blank" rel="noopener">{{selected.id}}</router-link>
        <span>{{label(selected)}}</span>
        <a-button size="small" type="text" :disabled="disabled || starting" @click="pick()">清除</a-button>
      </template>
    </a-space>
    <a-alert v-if="error && !open" type="error" :message="error" show-icon/>
    <a-modal v-model:open="open" :title="entry.name+' · 选择运行回执'" :footer="null">
      <a-alert v-if="error" type="error" :message="error" show-icon/>
      <a-spin :spinning="reading">
        <a-list :data-source="choices" :locale="{emptyText:'当前用途下暂无对应的运行回执'}">
          <template #renderItem="{item}">
            <a-list-item>
              <a-button type="link" :disabled="reading || disabled" @click="pick(item)">{{item.id}}</a-button>
              <span>{{label(item)}} · {{item.at?formatDateTime(item.at):'—'}}</span>
            </a-list-item>
          </template>
        </a-list>
      </a-spin>
      <AppPagination v-if="total>10" v-model:page="page" :size="10" :total="total" variant="simple" :empty="false"/>
      <a-button size="small" :loading="reading" @click="load">刷新回执</a-button>
    </a-modal>
  </div>
</template>
<style scoped>
.evidence-picker { display:grid;gap:6px;max-width:100% }
</style>
