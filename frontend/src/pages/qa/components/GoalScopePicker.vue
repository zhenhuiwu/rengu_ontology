<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import * as goals from '@/api/goals';
import { assets as legacyAssets } from '@/api/office';
import GoalResourcePicker from './GoalResourcePicker.vue';
const model = defineModel<goals.Scope[]>({ required:true });
const props = defineProps<{ disabled?: boolean; office?: boolean; compact?: boolean }>();
const officeSelection = computed({
  get: () => model.value.find(item => item.objectType === 'office.asset')?.objectIds || [],
  set: (ids: string[]) => { model.value = [...model.value.filter(item => item.objectType !== 'office.asset'), ...(ids.length ? [{ objectType:'office.asset', objectIds:ids }] : [])]; },
});
const type = ref<string[]>([]), chosen = ref<string[]>([]), rows = ref<{ id:string; name:string }[]>([]), query = ref(''), page = ref(1), next = ref<number|null>(null), busy = ref(false), error = ref('');
let seq=0;
async function load(more=false) {
  const id=type.value[0]; if(!id) return;
  const current=++seq; busy.value=true; error.value='';
  try {
    const requestedPage = more ? next.value || 1 : 1;
    let result: { items: { id: string; name: string }[]; nextPage: number | null };
    if (props.office && id === 'office.asset') {
      const legacy = await legacyAssets(query.value, requestedPage);
      result = { items: legacy.items, nextPage: requestedPage * legacy.size < legacy.total ? requestedPage + 1 : null };
    } else {
      result = await goals.scopeOptions(id, query.value, requestedPage);
    }
    if (current === seq) {
      rows.value = more ? [...rows.value, ...result.items] : result.items;
      next.value = result.nextPage;
    }
  }
  catch(e){ if(current===seq) error.value=e instanceof Error ? e.message : '对象读取失败'; } finally { if(current===seq) busy.value=false; }
}
watch(type,()=>{ chosen.value=[]; rows.value=[]; page.value=1; next.value=null; void load(); });
watch(() => props.compact && props.office, value => { if(value) type.value=['office.asset']; }, {immediate:true});
function add() {
  if(!type.value[0] || !chosen.value.length) return;
  const previous=model.value.find(s=>s.objectType===type.value[0]);
  model.value=[...model.value.filter(s=>s.objectType!==type.value[0]),{ objectType:type.value[0], objectIds:[...new Set([...(previous?.objectIds || []),...chosen.value])] }];
  chosen.value=[];
}
</script>
<template>
  <div class="scope-picker">
    <p v-if="!compact" class="muted">选择本目标可修改的对象。查询可按权限进行，新增对象不会自动加入写入范围。</p>
    <div v-for="s in model.filter(item=>!compact || !office || item.objectType!=='office.asset')" :key="s.objectType" class="scope-row">
      <span v-if="compact">
        {{ s.collection ? '已选择对象集合' : `已选择 ${s.objectIds?.length || 0} 个对象` }}
        <small v-if="s.objectType===type[0] && rows.some(r=>s.objectIds?.includes(r.id))">{{ rows.filter(r=>s.objectIds?.includes(r.id)).map(r=>r.name).join('、') }}</small>
      </span>
      <span v-else>{{ s.objectType }} · {{ s.collection ? '固定版本对象集合' : `${s.objectIds?.length || 0} 个已选对象` }}</span>
      <a-button type="link" size="small" :disabled="disabled" @click="model=model.filter(v=>v!==s)">{{ compact ? '移除' : '移除范围' }}</a-button>
    </div>
    <GoalResourcePicker v-if="!compact || !office" v-model="type" kind="objects" single :disabled="disabled" placeholder="搜索对象类型" :extras="office ? [{ id:'office.asset',name:'办公设备' }] : []" />
    <div v-if="type.length" class="scope-candidates">
      <a-input-search v-model:value="query" placeholder="搜索设备或对象名称" :maxlength="100" :disabled="disabled" @search="load()" />
      <a-select v-if="compact && office" v-model:value="officeSelection" mode="multiple" :disabled="disabled" :loading="busy" placeholder="选择要处理的设备" :options="rows.map(r=>({ value:r.id,label:r.name }))" style="width:100%" />
      <a-select v-else v-model:value="chosen" mode="multiple" :disabled="disabled" :loading="busy" :placeholder="compact ? '选择要处理的对象' : '选择实际对象'" :options="rows.map(r=>({ value:r.id,label:r.name }))" style="width:100%" />
      <a-space v-if="next || !compact || !office">
        <a-button v-if="next" :disabled="disabled || busy" @click="load(true)">加载更多对象</a-button>
        <a-button v-if="!compact || !office" :disabled="disabled || !chosen.length" @click="add">{{ compact ? '添加所选对象' : '加入目标范围' }}</a-button>
      </a-space>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
<style scoped>.scope-picker{display:grid;gap:12px}.scope-row{display:flex;justify-content:space-between;align-items:center;gap:12px}.scope-row small{display:block;color:var(--text-3);font-size:var(--fs-12);overflow-wrap:anywhere}.scope-candidates{display:grid;gap:10px}.muted{color:var(--text-3);font-size:var(--fs-12);margin:0}</style>
