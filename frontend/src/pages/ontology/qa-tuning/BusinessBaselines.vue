<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { qaReal } from '@/api/qa';
import { usePreviewStore } from '@/stores/preview';
import { useAppStore } from '@/stores/app';
import BaselineEvidencePicker from './BaselineEvidencePicker.vue';
import { baselines, baselineVersion, saveBaseline, runBaseline, baselineHistory, baselineReceipt, baselineEvidenceLink,
  type Baseline, type BaselineCase, type BaselineRun, type CaseResult, type CheckKind, type Outcome } from '@/api/businessBaselines';
import procurement from '@/assets/examples/procurement-acceptance.json';
import capacity from '@/assets/examples/cross-source-acceptance.json';
import BaselineCaseBuilder from './BaselineCaseBuilder.vue';
import BaselineCaseSettings from './BaselineCaseSettings.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

const props = defineProps<{ readonly: boolean }>();
const preview = usePreviewStore();
const app = useAppStore();
const route = useRoute(), router = useRouter();
const routeCode = computed(() => typeof route.query.baseline === 'string' ? route.query.baseline : '');
const routeVersion = computed(() => Number(route.query.baselineVersion) || undefined);
const backToGate = computed(() => ({path:'/build/ontology/releases', query:{ontology:route.query.ontology,
  ...(route.query.gateBranch ? {tab:'branches',gateBranch:route.query.gateBranch} : {gateFormal:'1'})}}));
const editable = computed(() => qaReal() && !props.readonly && preview.level('qa-tuning') === 'manage'
  && app.workspace?.functionPermissions?.['qa-tuning']==='manage');
const labels: Record<CheckKind,string> = {objectSet:'订单与对象明细',metric:'指标数值',qaQuestion:'问答原题',
  writebackCdc:'写回与 CDC 收敛',timeout:'超时对账',sagaCompensation:'补偿失败处置',crossSource:'跨源聚合与深分页'};
const states: Record<Outcome,string> = {passed:'通过',failed:'失败',missing:'缺少证据'};
const colors = {passed:'success',failed:'error',missing:'warning'};
const elapsedLabels: Record<string,string> = {query:'查询',combinedQueries:'聚合与分页',sagaRun:'流程执行',
  externalCall:'外部调用',writeToCdcApplied:'写回至 CDC 应用',evaluatedQuestion:'原题执行',recordedAnswerTurns:'原会话回答'};
const sources: Partial<Record<CheckKind,string>> = {qaQuestion:'评测运行编号',writebackCdc:'外部写回运行编号',
  timeout:'超时动作运行编号',sagaCompensation:'补偿流程运行编号'};
const items=ref<Baseline[]>([]), active=ref<Baseline>(), history=ref<BaselineRun[]>([]), result=ref<BaselineRun>();
const loading=ref(false), error=ref(''), editing=ref(false), input=ref<Record<string,string>>({});
const pendingQuestions=ref<Record<string,boolean>>({});
const code=ref(''), name=ref(''), cases=ref(''), baseVersion=ref(0), pendingKey=ref('');
const advanced=ref(false), buildingCase=ref(false), builder=ref<InstanceType<typeof BaselineCaseBuilder>>();
const caseList=computed<BaselineCase[]>(()=>{
  try{const list=JSON.parse(cases.value);return Array.isArray(list)?list:[]}catch{return []}
});
function addCase(entry:BaselineCase){cases.value=print([...caseList.value,entry]);buildingCase.value=false;}
function reviseCase(index:number, changes:Partial<BaselineCase>){
  cases.value=print(caseList.value.map((entry,i)=>i===index?{...entry,...changes}:entry));
}
function toggleEditor(){
  if(buildingCase.value&&!builder.value?.commit())return;
  if(advanced.value){
    try{const list=JSON.parse(cases.value);
      if(!Array.isArray(list)||list.some(c=>!c || typeof c!=='object' || !c.id || !c.kind))throw Error('请填写有效用例列表');
    }catch(e){error.value=fail(e);return}
  }
  error.value='';advanced.value=!advanced.value;
}
let epoch=0;
const historyPage=ref(1), hasMoreHistory=ref(false);
const scope=()=>JSON.stringify(currentApiContext());
const fail=(e:unknown)=>e instanceof Error?e.message:String(e);
const print=(v:unknown)=>JSON.stringify(v,null,2);
const versions=computed(()=>{const latest=items.value.find(b=>b.code===active.value?.code)?.version||0;
  return Array.from({length:latest},(_,n)=>({value:latest-n,label:'v'+(latest-n)}));});
function resetSelection(){active.value=undefined;history.value=[];historyPage.value=1;hasMoreHistory.value=false;result.value=undefined;input.value={};pendingQuestions.value={};pendingKey.value='';}
function navigate(code:string,version?:number){
  return router.replace({query:{...route.query,baseline:code,baselineVersion:version?String(version):undefined}});
}
async function select(code:string,version?:number){
  const n=++epoch; loading.value=true;error.value='';resetSelection();
  try{
    const latest=items.value.find(b=>b.code===code);
    if(!latest)throw Error('当前本体中找不到链接指定的业务基线');
    const v=version??latest.version;
    const [entry,runs]=await Promise.all([v!==latest.version?baselineVersion(code,v):Promise.resolve(latest),baselineHistory(code,v)]);
    if(n!==epoch)return;
    active.value=entry;history.value=runs.items;hasMoreHistory.value=runs.hasMore;result.value=runs.items[0];
  }catch(e){if(n===epoch)error.value=fail(e)}finally{if(n===epoch)loading.value=false}
}
async function moreHistory(){
  if(!active.value||loading.value||!hasMoreHistory.value)return;
  const n=epoch;loading.value=true;
  try{const next=await baselineHistory(active.value.code,active.value.version,historyPage.value+1);
    if(n===epoch){historyPage.value++;hasMoreHistory.value=next.hasMore;
      const prior=new Set(history.value.map(r=>r.id));history.value.push(...next.items.filter(r=>!prior.has(r.id)));}}
  catch(e){if(n===epoch)error.value=fail(e)}finally{if(n===epoch)loading.value=false}
}
async function load(){
  const n=++epoch;loading.value=true;error.value='';resetSelection();
  try{const listing=await baselines();if(n!==epoch)return;items.value=listing.items;
    const code=routeCode.value||listing.items[0]?.code;
    if(code)await select(code,routeVersion.value);
  }catch(e){if(n===epoch)error.value=fail(e)}finally{if(n===epoch)loading.value=false}
}
watch([scope,routeCode,routeVersion],()=>{epoch++;items.value=[];resetSelection();editing.value=false;error.value='';loading.value=false;
  if(qaReal())void load();},{immediate:true});
onBeforeUnmount(()=>{epoch++});
function startEditor(entry?:Baseline){
  advanced.value=false;buildingCase.value=false;
  code.value=entry?.code||createDefinitionCode('baseline');name.value=entry?.name||'';baseVersion.value=entry?.version||0;
  cases.value=print(entry?.cases||[]);editing.value=true;error.value='';
}
function useExample(template:typeof procurement|typeof capacity){
  buildingCase.value=false;
  code.value=template.code;name.value=template.name;cases.value=print(template.cases);
}
async function save(){
  if(!editable.value||loading.value)return;
  if(buildingCase.value&&!builder.value?.commit())return;
  let parsed:BaselineCase[];
  try{parsed=JSON.parse(cases.value);if(!Array.isArray(parsed)||!parsed.length)throw Error('至少需要一项验收用例');}
  catch(e){error.value=fail(e);return}
  const n=epoch;loading.value=true;error.value='';
  try{const saved=await saveBaseline(code.value.trim(),name.value.trim(),baseVersion.value,parsed);
    if(n!==epoch)return;editing.value=false;message.success('已保存基线 v'+saved.version);await navigate(saved.code,saved.version);
  }catch(e){if(n===epoch)error.value=fail(e)}finally{if(n===epoch)loading.value=false}
}
function changeEvidence(id:string,value:string){input.value={...input.value,[id]:value};pendingKey.value='';}
function evidenceRun(c:CaseResult) {
  if(c.actual && typeof c.actual==='object' && 'runId' in c.actual && typeof c.actual.runId==='string') return c.actual.runId;
  return '';
}
async function run(){
  if(!active.value||loading.value||!editable.value||Object.values(pendingQuestions.value).some(Boolean))return;
  const n=epoch, definition=active.value;
  const evidence=Object.fromEntries(Object.entries(input.value).filter(([,v])=>v.trim()).map(([k,v])=>[k,{runId:v.trim()}]));
  pendingKey.value ||= crypto.randomUUID();loading.value=true;error.value='';
  try{const saved=await runBaseline(definition.code,definition.version,evidence,pendingKey.value);
    if(n!==epoch)return;result.value=saved;history.value=[saved,...history.value.filter(r=>r.id!==saved.id)];pendingKey.value='';
  }catch(e){if(n===epoch)error.value=fail(e)}finally{if(n===epoch)loading.value=false}
}
async function showRun(id:string){
  const selected=active.value;if(!selected||loading.value)return;
  const n=epoch;loading.value=true;error.value='';
  try{const entry=await baselineReceipt(selected.code,id);if(n===epoch)result.value=entry;}
  catch(e){if(n===epoch)error.value=fail(e)}finally{if(n===epoch)loading.value=false}
}
</script>
<template>
  <section class="baselines" aria-label="业务验收基线">
    <a-alert v-if="error && !editing" type="error" show-icon :message="error" />
    <div class="baseline-bar">
      <a-select aria-label="选择业务基线" placeholder="选择业务基线" :value="active?.code" :disabled="loading || !items.length"
        :options="items.map(b=>({value:b.code,label:b.name}))" @change="(value:unknown)=>navigate(String(value))"/>
      <a-select v-if="active" aria-label="基线版本" :value="active.version" :options="versions" :disabled="loading"
        @change="(value:unknown)=>active && navigate(active.code,Number(value))"/>
      <router-link v-if="route.query.from==='releaseGate'" :to="backToGate">返回发布检查</router-link>
      <a-button :disabled="loading || !editable" @click="startEditor()">新建基线</a-button>
      <a-button v-if="active" :disabled="loading || !editable || active.version!==versions[0]?.value" @click="startEditor(active)">修订基线</a-button>
    </div>
    <a-empty v-if="!active && !loading" :description="qaReal()?'尚无业务验收基线':'业务验收需要连接真实后端'"/>
    <template v-if="active">
      <div v-for="c in active.cases" :key="c.id" class="baseline-case">
        <div><strong>{{c.name}}</strong><div class="c-3">{{labels[c.kind]}}<span v-if="c.maxLatencyMs"> · 上限 {{c.maxLatencyMs}} ms</span>
          <span v-if="c.kind==='timeout'"> · 对账负责人 {{c.reconciliationOwner}}</span></div></div>
        <BaselineEvidencePicker v-if="sources[c.kind]" :key="active.code+'-'+active.version+'-'+c.id" :code="active.code"
          :version="active.version" :entry="c" :disabled="loading || !editable" @select="val=>changeEvidence(c.id,val)"
          @pending="val=>pendingQuestions[c.id]=val"/>
        <details><summary>验收条件</summary><pre>{{print(c)}}</pre></details>
      </div>
      <div class="baseline-bar"><a-button type="primary" :disabled="!editable || Object.values(pendingQuestions).some(Boolean)" :loading="loading" @click="run">运行此版本</a-button>
        <a-select v-if="history.length" aria-label="历史验收回执" placeholder="历史验收回执" :value="result?.id" :disabled="loading"
          :options="history.map(r=>({value:r.id,label:'v'+r.version+' · '+r.createdAt+' · '+states[r.status]}))" @change="(val:unknown)=>showRun(String(val))"/>
        <a-button v-if="hasMoreHistory" :disabled="loading" @click="moreHistory">加载更早回执</a-button>
      </div>
      <section v-if="result" class="baseline-result" aria-label="业务验收回执">
        <h3>验收回执 <a-tag :color="colors[result.status]">{{states[result.status]}}</a-tag></h3>
        <p class="c-3">{{ result.id }} · 基线 v{{result.version}} · 本体 {{ result.releaseVersion || '无正式版本' }} · {{ result.createdAt }}</p>
        <div v-for="c in result.cases" :key="c.id" class="case-result">
          <a-tag :color="colors[c.status]">{{states[c.status]}}</a-tag><strong>{{c.name}}</strong>
          <span>{{c.reason}}</span><span v-if="c.elapsedMs!=null">{{elapsedLabels[c.elapsedBasis || ''] || '执行'}} {{c.elapsedMs}} ms</span>
          <router-link v-if="evidenceRun(c)" :to="baselineEvidenceLink(c.kind,evidenceRun(c))" target="_blank" rel="noopener">原运行记录</router-link>
          <details><summary>核对依据</summary><pre>{{print({期望:c.expected,实测:c.actual})}}</pre></details>
        </div>
      </section>
    </template>
    <a-modal v-model:open="editing" :title="baseVersion?'修订业务基线':'新建业务基线'" :width="'min(760px,94vw)'" ok-text="保存版本"
      :confirm-loading="loading" :ok-button-props="{disabled:!editable || !code.trim() || !name.trim()}" :destroy-on-close="true" @ok="save">
      <a-form layout="vertical">
        <a-alert v-if="error" type="error" show-icon :message="error"/>
        <a-space v-if="!baseVersion"><a-button size="small" @click="useExample(procurement)">载入采购样例</a-button>
          <a-button size="small" @click="useExample(capacity)">载入跨源容量样例</a-button></a-space>
        <a-form-item label="基线名称" required><a-input v-model:value="name" aria-label="基线名称" :maxlength="120"/></a-form-item>
        <a-form-item label="稳定编号" required><a-input v-model:value="code" aria-label="稳定编号" :disabled="!!baseVersion" :maxlength="64"/></a-form-item>
        <a-form-item label="验收用例" required>
          <a-textarea v-if="advanced" v-model:value="cases" aria-label="验收用例 JSON" :auto-size="{minRows:8,maxRows:18}" class="num"/>
          <template v-else>
            <div v-for="(entry,index) in caseList" :key="entry.id" class="baseline-case">
              <div><strong>{{entry.name}}</strong><small class="c-3"> · {{labels[entry.kind]}}</small></div>
              <a-button size="small" :disabled="buildingCase" @click="cases=print(caseList.filter((_,i)=>i!==index))">移除用例</a-button>
              <details><summary>修改验收条件</summary>
                <BaselineCaseSettings :entry="entry" @change="reviseCase(index,$event)"/>
              </details>
            </div>
            <BaselineCaseBuilder v-if="buildingCase" ref="builder" @add="addCase" @cancel="buildingCase=false"/>
            <a-button v-else @click="buildingCase=true">添加验收用例</a-button>
          </template>
          <a-button type="link" size="small" @click="toggleEditor">{{advanced?'返回用例列表':'高级 JSON'}}</a-button>
        </a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>
<style scoped>
.baselines { padding:16px; display:grid; gap:14px }
.baseline-bar,.case-result { display:flex; align-items:center; gap:10px; flex-wrap:wrap }
.baseline-bar :deep(.ant-select) { min-width:105px;max-width:100% }
.baseline-bar :deep(.ant-select:first-child) { min-width:190px }
.baseline-case { display:flex; align-items:center; gap:12px; flex-wrap:wrap; border-bottom:1px solid var(--line);padding:8px 0 }
.baseline-case>div:first-child { flex:1;min-width:160px }
.baseline-case :deep(.ant-input) { width:245px; max-width:100% }
.case-result { padding:8px 0;border-bottom:1px solid var(--line) }
.case-result>span:not(.ant-tag) { color:var(--text-2) }
summary { cursor:pointer;color:var(--text-2) }
details[open] { flex-basis:100%;min-width:0 }
pre { overflow:auto;max-height:260px;white-space:pre-wrap;overflow-wrap:anywhere }
.baseline-result h3 { display:flex;gap:8px;align-items:center }
</style>
