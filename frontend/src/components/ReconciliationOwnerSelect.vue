<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { listReconciliationOwners } from '@/api/dynamic';
import { currentApiContext } from '@/api/http';
import { useDebouncedRef } from '@/composables/useDebouncedRef';

const props = defineProps<{ value?: string; disabled?: boolean }>();
const emit = defineEmits<{ 'update:value':[id:string] }>();
const open=ref(false), search=ref(''), page=ref(1);
const keyword=useDebouncedRef(search,200);
const rows=ref<{id:string;name:string}[]>([]), total=ref(0), busy=ref(false), error=ref('');
const chosen=ref<{id:string;name:string}>();
const options=computed(()=>{
  const members = new Map(rows.value.map(member=>[member.id,member.name]));
  if(chosen.value?.id===props.value && chosen.value) members.set(chosen.value.id,chosen.value.name);
  return [...members].map(([value,name])=>({value,label:name+' · '+value}));
});
watch(keyword,()=>{page.value=1},{flush:'sync'});
watch([open,keyword,page,()=>JSON.stringify(currentApiContext())],async ([visible,kw,p],_,cleanup)=>{
  if(!visible)return;
  const controller=new AbortController();cleanup(()=>controller.abort());
  busy.value=true;error.value='';
  if(p===1)rows.value=[];
  try{
    const result=await listReconciliationOwners({kw,page:p,size:25},controller.signal);
    if(controller.signal.aborted)return;
    rows.value=p===1?result.items:[...rows.value,...result.items];
    total.value=result.total;
  }catch(e){if(!controller.signal.aborted)error.value=e instanceof Error?e.message:String(e)}
  finally{if(!controller.signal.aborted)busy.value=false}
});
function toggle(visible:boolean){open.value=visible;if(visible){search.value='';page.value=1}}
function more(event:Event){
  const el=event.target as HTMLElement;
  if(!busy.value && rows.value.length<total.value && el.scrollTop+el.clientHeight>=el.scrollHeight-10)page.value++;
}
function select(id:string){chosen.value=rows.value.find(row=>row.id===id);emit('update:value',id)}
</script>
<template>
  <a-select :value="value||undefined" aria-label="对账负责人" placeholder="选择对账负责人" show-search
    :disabled="disabled" :options="options" :loading="busy" :filter-option="false" :not-found-content="error || (busy?'正在读取…':'没有匹配的办理人')"
    @dropdown-visible-change="toggle" @search="(s:string)=>search=s" @popup-scroll="more" @change="select"/>
</template>
