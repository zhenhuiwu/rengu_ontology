<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import dayjs, { type Dayjs } from 'dayjs';
import { apiClient, currentApiContext } from '@/api/http';
import { formatDateTime } from '@/utils/dateTime';
import AppPagination from '@/components/AppPagination.vue';

const props = defineProps<{ open: boolean; objectCode: string; readonly: boolean }>();
const emit = defineEmits<{ 'update:open': [boolean] }>();
const api = apiClient('data'), qa = apiClient('qa');
const context = () => JSON.stringify(currentApiContext());
const points = ref<{ id: number; observedAt: string; asOf: string }[]>([]), pointTotal = ref(0), pointPage = ref(1);
const asOf = ref<Dayjs>(), exactAsOf = ref(''), page = ref(1), total = ref(0), size = ref(10), busy = ref(false), capturing = ref(false), error = ref(''), tab = ref('data');
const rows = ref<{ id: string; values: Record<string, unknown> }[]>([]), fields = ref<string[]>([]), sourceTime = ref('');
const columns = computed(() => fields.value.map(key => ({title:key, key, dataIndex:['values',key], ellipsis:true, width:180})));
let epoch = 0, pointsEpoch = 0;
const scope = () => [props.open, props.objectCode, context()].join('|');
async function loadPoints() {
  const key = scope(), n = ++pointsEpoch;
  try {
    const result = await api.get<{ items: typeof points.value; total:number }>(`/external-read-bindings/${encodeURIComponent(props.objectCode)}/history`, {query:{page:pointPage.value,size:10}});
    if (key !== scope() || n !== pointsEpoch) return;
    points.value = result.items; pointTotal.value = result.total;
    if (!asOf.value && result.items[0]) selectPoint(result.items[0].asOf);
  } catch (e) { if (key === scope() && n === pointsEpoch) error.value = e instanceof Error ? e.message : '历史记录加载失败'; }
}
async function query() {
  if (!asOf.value || !props.open) return;
  const n = ++epoch, key = scope(); busy.value = true; error.value = ''; rows.value = []; total.value = 0; sourceTime.value='';
  try {
    const result = await qa.post<{items:typeof rows.value;total:number;boundProps:string[];dataSource?:{historyObservedAt?:string}}>(`/object-types/${encodeURIComponent(props.objectCode)}/search`, {asOf:exactAsOf.value || asOf.value.toISOString(),page:page.value,size:size.value,withFacets:false});
    if (n !== epoch || key !== scope()) return;
    rows.value=result.items; total.value=result.total; fields.value=result.boundProps;
    sourceTime.value = result.dataSource?.historyObservedAt || '';
  } catch (e) { if (n===epoch && key===scope()) error.value=e instanceof Error?e.message:'历史查询失败'; }
  finally { if (n===epoch && key===scope()) busy.value=false; }
}
async function capture() {
  if (props.readonly || capturing.value) return;
  const key=scope(); capturing.value=true; error.value='';
  try { await api.post(`/external-read-bindings/${encodeURIComponent(props.objectCode)}/history:capture`, {}); if(key===scope()) await loadPoints(); }
  catch(e) { if(key===scope()) error.value=e instanceof Error?e.message:'建立历史基线失败'; }
  finally { if(key===scope()) capturing.value=false; }
}
watch(scope, () => { ++epoch; ++pointsEpoch; busy.value=false; capturing.value=false; points.value=[]; rows.value=[]; fields.value=[]; total.value=0; pointTotal.value=0; pointPage.value=1; page.value=1; asOf.value=undefined; exactAsOf.value=''; error.value=''; sourceTime.value=''; if(props.open && props.objectCode) void loadPoints(); });
watch(pointPage, () => { if(props.open) void loadPoints(); });
watch(page, query);
watch(size, () => {if(page.value!==1)page.value=1;else void query();});
function runQuery(){ tab.value='data'; if(page.value!==1) page.value=1; else void query(); }
function selectPoint(value:string){exactAsOf.value=value;asOf.value=dayjs(value);}
</script>

<template>
  <a-drawer :open="open" title="历史数据" :z-index="1050" :width="'min(1100px, 100vw)'" @close="emit('update:open', false)">
    <div class="history-toolbar">
      <a-date-picker v-model:value="asOf" show-time format="YYYY-MM-DD HH:mm:ss" placeholder="选择历史时点" aria-label="历史查询时点" @change="exactAsOf=''" />
      <a-button type="primary" :loading="busy" :disabled="!asOf" @click="runQuery">查询</a-button>
      <a-button :disabled="readonly" :loading="capturing" @click="capture">建立当前基线</a-button>
    </div>
    <a-alert v-if="error" type="error" :message="error" show-icon class="history-error" />
    <a-tabs v-model:active-key="tab">
      <a-tab-pane key="data" tab="查询结果">
        <p v-if="sourceTime" class="history-source">平台发布于 {{ formatDateTime(sourceTime) }}</p>
        <a-table :loading="busy" :data-source="rows" :columns="columns" row-key="id" :pagination="false" :scroll="{x:'max-content',y:'calc(100vh - 330px)'}" size="middle" />
        <AppPagination v-model:page="page" v-model:size="size" :total="total" :empty="false" />
      </a-tab-pane>
      <a-tab-pane key="points" tab="捕获记录">
        <a-table :data-source="points" :columns="[{title:'平台发布时间',dataIndex:'observedAt'},{title:'操作',key:'action',width:100}]" row-key="id" :pagination="false">
          <template #bodyCell="{column,record}"><a-button v-if="column.key==='action'" type="link" @click="selectPoint(record.asOf);runQuery()">读取</a-button></template>
        </a-table>
        <AppPagination v-model:page="pointPage" :total="pointTotal" :size="10" variant="simple" :empty="false" />
      </a-tab-pane>
    </a-tabs>
  </a-drawer>
</template>
<style scoped>
.history-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:20px}.history-toolbar>:last-child{margin-left:auto}.history-error{margin-bottom:16px}.history-source{color:var(--g8);margin:0 0 16px}
</style>
