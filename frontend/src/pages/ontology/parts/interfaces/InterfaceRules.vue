<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { deleteInterfaceRule, listInterfaceRules, saveInterfaceRule, type InterfaceCondition, type InterfaceDefinition, type InterfaceRule } from '@/api/interfaces';
import { getRulesMeta, type RuleMetaDto } from '@/api/dynamic';
import { staticContextKey } from '@/api/static';
import { useConfirmStore } from '@/stores/confirm';
import InterfaceConditions from './InterfaceConditions.vue';
const props = defineProps<{definition:InterfaceDefinition;readonly:boolean}>();
const emit=defineEmits<{saved:[]}>();
const rows=ref<InterfaceRule[]>([]),version=ref(0),loading=ref(false),error=ref(''),open=ref(false),edit=ref(false),busy=ref(false),formError=ref('');
const metadata=ref<RuleMetaDto>(),metaError=ref(''),metaLoading=ref(false);
const confirm=useConfirmStore();
const fresh=():InterfaceRule=>({id:'',name:'',description:'',logic:'且',conditions:[],trigger:{kind:'手动'},output:'告警',level:'中',enabled:false,dedupe:'',cooldown:'不重复'});
const form=ref<InterfaceRule>(fresh());
let sequence=0,editSequence=0;
const key=()=>`${staticContextKey()}:${props.definition.id}:${props.definition.lockVersion}`;
async function load(){const seq=++sequence,context=key();loading.value=true;error.value='';rows.value=[];
  try{const result=await listInterfaceRules(props.definition.id);if(seq!==sequence || context!==key())return;rows.value=result.items;version.value=result.interfaceLockVersion;}
  catch(e){if(seq===sequence && context===key())error.value=e instanceof Error?e.message:String(e);}
  finally{if(seq===sequence && context===key())loading.value=false;}
}
watch(key,()=>{editSequence++;open.value=false;busy.value=false;metadata.value=undefined;metaLoading.value=false;void load();},{immediate:true});
onBeforeUnmount(()=>{sequence++;editSequence++;});
async function editRule(row?:InterfaceRule){if(props.readonly)return;edit.value=!!row;form.value=row?JSON.parse(JSON.stringify(row)):fresh();formError.value='';metaError.value='';open.value=true;await loadMeta();}
async function loadMeta(){const seq=++editSequence,context=key();metaLoading.value=true;metaError.value='';try{const result=await getRulesMeta();if(seq===editSequence && context===key())metadata.value=result;}catch(e){if(seq===editSequence && context===key())metaError.value=e instanceof Error?e.message:String(e);}finally{if(seq===editSequence && context===key())metaLoading.value=false;}}
function trigger(kind:InterfaceRule['trigger']['kind']){const notification=form.value.trigger.notification;form.value.trigger=kind==='定时'?{kind,cron:'',timezone:'Asia/Shanghai',catchupMinutes:0,notification}:kind==='事件'?{kind,events:{},notification}:{kind,notification};if(kind==='手动')form.value.enabled=false;if(kind==='事件' && !metadata.value)void loadMeta();}
function output(value: InterfaceRule['output']) {
  form.value.output = value;
  if (value === '通知') {
    for (const binding of Object.values(form.value.bindings ?? {})) {
      if (binding.autoStage) binding.autoStage.enabled = false;
    }
  }
}
const valid=computed(()=>/^[A-Za-z0-9_-]{1,64}$/.test(form.value.id) && !!form.value.name.trim() && /^(不重复|[1-9]\d*\s*(秒|分钟|小时|天))$/.test(form.value.cooldown || '') && form.value.conditions.length>0 && form.value.conditions.every(c=>!!c.propertyId && c.value!=='' && (c.value!==null || ['date','datetime'].includes(props.definition.resolvedProperties.find(p=>p.id===c.propertyId)?.type || ''))) && (form.value.trigger.kind!=='定时' || !!form.value.trigger.cron?.trim()) && (form.value.trigger.kind!=='事件' || props.definition.implementations.length>0 && props.definition.implementations.every(i=>!!form.value.trigger.events?.[i.objectType])));
function conditionText(c:InterfaceCondition){const name=props.definition.resolvedProperties.find(p=>p.id===c.propertyId)?.name || c.propertyId;return c.value===null?`${name} ${c.op==='='?'为空':'非空'}`:`${name} ${c.op} ${typeof c.value==='boolean'?(c.value?'是':'否'):c.value}`;}
async function save(){if(props.readonly || !valid.value || busy.value)return;const context=key(),seq=editSequence;busy.value=true;formError.value='';try{const {compiledRules,...payload}=form.value;await saveInterfaceRule(props.definition.id,payload,version.value,edit.value);if(context!==key() || seq!==editSequence)return;open.value=false;message.success('通用规则已保存');emit('saved');await load();}catch(e){if(context===key() && seq===editSequence)formError.value=e instanceof Error?e.message:String(e);}finally{if(context===key() && seq===editSequence)busy.value=false;}}
async function remove(row:InterfaceRule){if(props.readonly || busy.value)return;const context=key(),seq=editSequence;const ok=await confirm.ask({title:'删除通用规则',target:row.name,impact:`同时停用对应对象规则并断开触发接线，保留运行历史。`,danger:true,okText:'删除'});if(!ok || context!==key() || seq!==editSequence || props.readonly)return;busy.value=true;try{await deleteInterfaceRule(props.definition.id,row.id,version.value);if(context!==key() || seq!==editSequence)return;message.success('通用规则已删除');emit('saved');await load();}catch(e){if(context===key() && seq===editSequence)message.error(e instanceof Error?e.message:String(e));}finally{if(context===key() && seq===editSequence)busy.value=false;}}
function close(){if(busy.value)return;editSequence++;open.value=false;metaLoading.value=false;}
const targetName=(id:string)=>props.definition.implementations.find(i=>i.objectType===id)?.name || id;
</script>
<template>
  <div class="rules-body">
    <div class="rules-toolbar"><span class="c-2">{{rows.length}} 条通用规则</span><a-space><a-button :loading="loading" @click="load">刷新</a-button><a-button type="primary" :disabled="readonly || loading || !!error || !definition.implementations.length" @click="editRule()">新建通用规则</a-button></a-space></div>
    <a-alert v-if="error" type="error" show-icon :message="error" />
    <a-spin :spinning="loading" class="rule-scroll scroll-area">
      <a-empty v-if="!loading && !rows.length && !error" :description="definition.implementations.length?'尚未创建通用规则':'添加实现对象后可创建通用规则'" />
      <section v-for="row in rows" :key="row.id" class="rule-section">
        <div class="rule-title"><div><strong>{{row.name}}</strong><span class="c-3 t-12">{{row.id}}</span><a-tag>{{row.trigger.kind}}</a-tag><a-tag :color="row.enabled?'success':'default'">{{row.enabled?'已启用':row.trigger.kind==='手动'?'手动试跑':'未启用'}}</a-tag></div><a-space><a-button size="small" :disabled="readonly || busy" @click="editRule(row)">编辑</a-button><a-button size="small" danger :disabled="readonly || busy" @click="remove(row)">删除</a-button></a-space></div>
        <p v-if="row.description" class="c-2">{{row.description}}</p>
        <div class="c-2 rule-summary">{{row.conditions.map(conditionText).join(row.logic==='且'?'，且 ':'，或 ')}} · {{row.output==='告警'?`${row.level}级告警`:'通知'}}</div>
        <a-table size="small" :pagination="false" :data-source="row.compiledRules || []" row-key="ruleId" :columns="[{title:'实现对象',key:'object'},{title:'对象规则',dataIndex:'name'},{title:'规则编号',dataIndex:'ruleId'},{title:'操作',key:'action',width:160}]"><template #bodyCell="{column,record}"><span v-if="column.key==='object'">{{targetName(record.objectType)}}<span class="c-3 t-12"> · {{record.objectType}}</span></span><router-link v-else-if="column.key==='action'" :to="{name:'rules',query:{...$route.query,rule:record.ruleId,tab:'replay',view:undefined}}">查看与试跑</router-link></template></a-table>
      </section>
    </a-spin>
    <a-drawer :open="open" :title="edit?'编辑通用规则':'新建通用规则'" :width="'min(800px, 100vw)'" :mask-closable="!busy" :closable="!busy" :keyboard="!busy" @close="close">
      <a-alert v-if="formError" type="error" show-icon :message="formError" class="form-error" />
      <a-form layout="vertical" :disabled="busy || readonly">
        <div class="form-grid"><a-form-item label="规则编号" required><a-input v-model:value="form.id" :disabled="edit" :maxlength="64" placeholder="字母、数字、下划线或连字符" /></a-form-item><a-form-item label="规则名称" required><a-input v-model:value="form.name" :maxlength="120" /></a-form-item></div>
        <a-form-item label="说明"><a-textarea v-model:value="form.description" :rows="2" :maxlength="2000" /></a-form-item>
        <a-form-item label="命中条件" required><a-radio-group v-model:value="form.logic" :options="[{label:'满足全部条件',value:'且'},{label:'满足任一条件',value:'或'}]" class="logic" /><InterfaceConditions v-model="form.conditions" :properties="definition.resolvedProperties" :disabled="busy || readonly" rule /></a-form-item>
        <a-divider />
        <a-form-item label="触发方式" required><a-radio-group :value="form.trigger.kind" :options="['手动','定时','事件']" @change="trigger($event.target.value)" /></a-form-item>
        <template v-if="form.trigger.kind==='定时'"><div class="form-grid"><a-form-item label="计划表达式" required><a-input v-model:value="form.trigger.cron" placeholder="如 0 8 * * *" /></a-form-item><a-form-item label="时区"><a-select v-model:value="form.trigger.timezone" :options="[{value:'Asia/Shanghai',label:'Asia/Shanghai（UTC+8）'},{value:'UTC',label:'UTC'}]" /></a-form-item></div><a-form-item label="重启后补偿（分钟）"><a-input-number v-model:value="form.trigger.catchupMinutes" :min="0" :max="1440" :precision="0" /></a-form-item></template>
        <template v-if="form.trigger.kind==='事件'"><a-alert v-if="metaError" type="error" show-icon :message="metaError" class="form-error" /><a-form-item v-for="member in definition.implementations" :key="member.objectType" :label="`${member.name || member.objectType} · 订阅事件`" required><a-select v-if="form.trigger.events" v-model:value="form.trigger.events[member.objectType]" :loading="metaLoading" show-search option-filter-prop="label" :options="(metadata?.events || []).filter(e=>e.objKind===member.objectType).map(e=>({value:e.id,label:`${e.name} · ${e.id}`}))" placeholder="选择该对象的已发布事件" /></a-form-item></template>
        <div class="form-grid"><a-form-item label="命中后"><a-select :value="form.output" :options="[{value:'告警',label:'生成告警'},{value:'通知',label:'通知负责人（站内通知）'}]" @change="output" /></a-form-item><a-form-item v-if="form.output==='告警'" label="告警级别"><a-select v-model:value="form.level" :options="['高','中','低'].map(value=>({value,label:value}))" /></a-form-item><a-form-item label="去重方式"><a-input v-model:value="form.dedupe" placeholder="使用默认去重" :maxlength="200" /></a-form-item><a-form-item label="冷却时间"><a-input v-model:value="form.cooldown" placeholder="如 30分钟，或不重复" :maxlength="64" /></a-form-item></div>
        <template v-if="form.output==='通知'"><a-alert v-if="metaError" type="error" :message="metaError" show-icon class="form-error"><template #action><a-button type="link" size="small" @click="loadMeta">重试</a-button></template></a-alert><a-form-item label="通知收件人" extra="投递时复核收件人的规则与对象权限。未指定时按生成规则负责人唯一匹配。"><a-select :value="form.trigger.notification?.recipientUserId" :loading="metaLoading" :options="(metadata?.notificationRecipients || []).map(p=>({value:p.id,label:`${p.name} · ${p.id}`}))" show-search option-filter-prop="label" placeholder="选择当前本体的在用成员" @change="(v: string)=>form.trigger.notification={recipientUserId:v}" /></a-form-item></template>
        <a-form-item v-if="form.trigger.kind!=='手动'" label="启用触发"><a-switch v-model:checked="form.enabled" /></a-form-item>
      </a-form>
      <template #footer><div class="ui-drawer-foot"><a-button :disabled="busy" @click="close">取消</a-button><a-button type="primary" :loading="busy" :disabled="readonly || !valid || metaLoading" @click="save">保存规则</a-button></div></template>
    </a-drawer>
  </div>
</template>
<style scoped>
.rules-body {flex:1;min-height:0;display:flex;flex-direction:column;gap:16px;}
.rules-toolbar,.rule-title {display:flex;align-items:center;justify-content:space-between;gap:12px;}
.rules-toolbar {flex:none;}.rule-scroll {flex:1;}.rule-section {padding:0 0 24px;margin-bottom:24px;border-bottom:var(--border);}.rule-title>div {display:flex;align-items:center;gap:12px;flex-wrap:wrap;}.rule-summary {padding:12px 0;}.form-grid {display:grid;grid-template-columns:1fr 1fr;gap:0 20px;}.form-error,.logic {margin-bottom:16px;}
@media(max-width:700px){.form-grid {grid-template-columns:1fr;}.rule-title {align-items:flex-start;}}
</style>
