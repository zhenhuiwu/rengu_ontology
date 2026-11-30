<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { Empty } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import { fetchObjectBitemporalLedger, type ObjectBitemporalLedger } from '@/api/overview';
import { queryWorkshop, queryWorkshopRelation, type WorkshopObject, type WorkshopRelation, type WorkshopRows } from '@/api/qaPages';
import { formatTableValue } from '@/utils/dateTime';

const props = defineProps<{ pageId:string; object:WorkshopObject; relations:WorkshopRelation[]; activeId:string; revision:number }>();
const tab = ref<'properties'|'links'|'time'>('properties'), relationId = ref(''), page = ref(1);
const busy = ref(false), issue = ref(''), detail = ref<WorkshopRows>(), linked = ref<WorkshopRows>(), ledger=ref<ObjectBitemporalLedger>();
const relation = computed(()=>props.relations.find(item=>item.id===relationId.value));
const linkColumns = computed(() => linked.value?.columns.map(c => ({
  title: c.title,
  dataIndex: c.key,
  key: c.key,
  type: c.type,
  ellipsis: true,
  width: Math.max(116, Math.min(220, Math.ceil(c.title.length * 16 + 48))),
})) || []);
const visibleValue = (v:unknown,type?:string) => v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(formatTableValue(v,type));
watch(()=>props.relations.map(r=>r.id), ids=>{if(!ids.includes(relationId.value))relationId.value=ids[0] || ''}, {immediate:true});
watch([()=>props.activeId,relationId,tab],()=>{page.value=1},{flush:'sync'});
let seq=0;
async function load() {
  const token=++seq;
  detail.value=undefined;linked.value=undefined;ledger.value=undefined;issue.value='';busy.value=false;
  if(!props.activeId)return;
  busy.value=true;
  try {
    if(tab.value==='properties'){
      const res=await queryWorkshop(props.pageId,{objectId:props.activeId,page:1,size:1});
      if(token===seq)detail.value=res;
    }else if(tab.value==='links' && relation.value){
      const res=await queryWorkshopRelation(props.pageId,relation.value.id,{objectId:props.activeId,page:page.value,size:20});
      if(token===seq)linked.value=res;
    }else if(tab.value==='time'){
      const res=await fetchObjectBitemporalLedger(props.object.id,{objectId:props.activeId,limit:100});
      if(token===seq)ledger.value=res;
    }
  }catch(e){if(token===seq)issue.value=e instanceof Error?e.message:String(e);}
  finally{if(token===seq)busy.value=false;}
}
watch([()=>props.pageId,()=>props.object.id,()=>props.activeId,()=>props.revision,tab,relationId,page],load,{immediate:true});
onBeforeUnmount(()=>{seq++});
</script>
<template>
  <div class="ws-detail">
    <header class="detail-head"><h3>对象详情</h3><span v-if="activeId" class="num c-2">{{ activeId }}</span></header>
    <div v-if="!activeId" class="ws-detail-empty">
      <a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="请选择一条对象记录" />
    </div>
    <template v-else>
      <a-tabs v-model:active-key="tab" size="small" class="ws-detail-tabs"><a-tab-pane key="properties" tab="属性" /><a-tab-pane key="links" tab="关联对象" /><a-tab-pane key="time" tab="时间线" /></a-tabs>
      <a-select v-if="tab==='links' && relations.length" aria-label="关联关系" class="ui-full ws-rel-select" :options="relations.map(r=>({value:r.id,label:r.name}))" v-model:value="relationId" />
      <a-alert v-if="issue" type="warning" :message="issue" show-icon class="ws-detail-alert"><template #action><a-button size="small" @click="load">重新读取</a-button></template></a-alert>
      <div class="ws-detail-body">
        <a-spin :spinning="busy" class="ws-detail-spin">
          <template v-if="tab==='properties'">
            <dl v-if="detail?.rows[0]" class="ws-props"><template v-for="c in detail.columns" :key="c.key"><dt>{{ c.title }}</dt><dd>{{ visibleValue(detail.rows[0][c.key],c.type) }}</dd></template></dl>
            <div v-else-if="!issue && !busy" class="ws-detail-empty"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" :description="detail?.unavailable || '对象当前不可见'" /></div>
          </template>
          <template v-else-if="tab==='links'">
            <div v-if="linked?.unavailable" class="ws-detail-empty"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" :description="linked.unavailable" /></div>
            <template v-else-if="linked">
              <div class="ws-link-table">
                <a-table size="small" :columns="linkColumns" :data-source="linked.rows" :row-key="linked.primaryKey" :scroll="{x:'max-content'}" :pagination="false"
                  :locale="{emptyText:linked.historyCoverage==='recorded' ? '没有符合条件的已记录关联对象' : '没有关联记录'}">
                  <template #bodyCell="{column,record}">{{ visibleValue(record[column.key],column.type) }}</template>
                </a-table>
              </div>
              <div class="ws-link-pager">
                <AppPagination v-model:page="page" :size="20" variant="simple" :total="linked.total" :empty="false"
                  :unit="linked.historyCoverage==='recorded' ? '条已记录对象' : '行'" />
              </div>
            </template>
            <div v-if="!relations.length" class="ws-detail-empty"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="未配置可见的关联关系" /></div>
          </template>
          <template v-else-if="ledger">
            <div v-if="ledger.activeOverlays.length" class="ws-overlays">
              <h4>当前写回</h4><article v-for="item in ledger.activeOverlays" :key="item.objectPk">
                <strong>{{ item.opLabel }}</strong> <span class="c-3">{{ item.updatedAt }} · {{ item.actor }}</span>
                <div v-for="f in item.fields" :key="f.propertyName">{{ f.propertyName }} · <template v-if="item.op === 'create'">{{ visibleValue(f.currentValue) }}</template><template v-else>{{ visibleValue(f.beforeValue) }} → {{ visibleValue(f.currentValue) }}</template></div>
                <span v-if="item.actionRunCode" class="num c-2">{{ item.actionRunCode }}</span>
              </article>
            </div>
            <a-timeline v-if="ledger.versions.length" class="ws-timeline">
              <a-timeline-item v-for="v in ledger.versions" :key="v.versionId">
                <strong>{{ v.opLabel }}</strong> <span class="c-2">{{ v.sourceLabel }}</span>
                <div class="num c-3">{{ v.validFromDisplay }} — {{ v.validToDisplay || '当前' }}</div>
                <div v-for="change in v.changes" :key="change.propertyName">{{ change.propertyName }} · {{ visibleValue(change.before) }} → {{ visibleValue(change.after) }}</div>
                <span v-if="v.sourceRef" class="num c-2">{{ v.sourceRef }}</span>
              </a-timeline-item>
            </a-timeline>
            <div v-if="!ledger.versions.length && !ledger.activeOverlays.length" class="ws-detail-empty"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="暂无历史变更" /></div>
          </template>
        </a-spin>
      </div>
    </template>
  </div>
</template>
<style scoped>
.ws-detail { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; }
.detail-head { flex: none; display: flex; align-items: baseline; gap: 10px; }
.detail-head h3, .ws-overlays h4 { margin: 0; }
.detail-head span, .ws-overlays, .ws-timeline { overflow-wrap: anywhere; }
.ws-detail-tabs { flex: none; }
.ws-rel-select, .ws-detail-alert { flex: none; margin-bottom: 8px; }
.ws-detail-body { flex: 1; min-height: 0; min-width: 0; overflow: auto; display: flex; flex-direction: column; }
.ws-detail-body > :deep(.ant-spin-nested-loading),
.ws-detail-body > :deep(.ant-spin-nested-loading > .ant-spin-container) { flex: 1; min-height: 100%; display: flex; flex-direction: column; }
.ws-detail-empty { flex: 1; min-height: 140px; display: flex; align-items: center; justify-content: center; }
.ws-link-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.ws-link-pager { flex: none; padding-top: 8px; border-top: 1px solid var(--divider-subtle); }
.ws-props { display: grid; grid-template-columns: minmax(85px, 34%) 1fr; margin: 0; }
.ws-props dt, .ws-props dd { margin: 0; padding: 6px 2px; border-bottom: var(--border); overflow-wrap: anywhere; }
.ws-props dt { color: var(--text-2); }
.ws-overlays article { padding: 6px 0; }
.ws-timeline { padding-top: 12px; }
</style>
