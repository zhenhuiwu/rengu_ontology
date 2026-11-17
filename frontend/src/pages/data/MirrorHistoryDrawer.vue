<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import dayjs, { type Dayjs } from 'dayjs';
import { apiClient, currentApiContext } from '@/api/http';
import { formatDateTime } from '@/utils/dateTime';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import OverlayShell from '@/components/layout/OverlayShell.vue';

const props = defineProps<{ open: boolean; objectCode: string; readonly: boolean; inline?: boolean }>();
const emit = defineEmits<{ 'update:open': [boolean] }>();
const api = apiClient('data'), qa = apiClient('qa');
const context = () => JSON.stringify(currentApiContext());
const points = ref<{ id: number; observedAt: string; asOf: string }[]>([]), pointTotal = ref(0), pointPage = ref(1);
const asOf = ref<Dayjs>(), exactAsOf = ref(''), page = ref(1), total = ref(0), busy = ref(false), capturing = ref(false), error = ref(''), tab = ref('data');
const dataViewport = ref<HTMLElement | null>(null), pointsViewport = ref<HTMLElement | null>(null), fieldPage = ref(1);
const fieldPageSize = 6;
const { size } = useAdaptivePageSize({ container: dataViewport, rowHeight: 40, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
const { size: pointSize } = useAdaptivePageSize({ container: pointsViewport, rowHeight: 40, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { pointPage.value = 1; } });
const rows = ref<{ id: string; values: Record<string, unknown> }[]>([]), fields = ref<string[]>([]), sourceTime = ref('');
const columns = computed(() => fitColumns(fields.value.slice((fieldPage.value - 1) * fieldPageSize, fieldPage.value * fieldPageSize).map(key => ({title:key, key, dataIndex:['values',key], ellipsis:true, width:180}))));
let epoch = 0, pointsEpoch = 0;
const scope = () => [props.open, props.objectCode, context()].join('|');
async function loadPoints() {
  const key = scope(), n = ++pointsEpoch;
  try {
    const result = await api.get<{ items: typeof points.value; total:number }>(`/external-read-bindings/${encodeURIComponent(props.objectCode)}/history`, {query:{page:pointPage.value,size:pointSize.value}});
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
watch([pointPage, pointSize], () => { if(props.open) void loadPoints(); });
watch(fields, (next, previous) => { if (JSON.stringify(next) !== JSON.stringify(previous)) fieldPage.value = 1; });
watch(page, query);
watch(size, () => {if(page.value!==1)page.value=1;else void query();});
function runQuery(){ tab.value='data'; if(page.value!==1) page.value=1; else void query(); }
function selectPoint(value:string){exactAsOf.value=value;asOf.value=dayjs(value);}
</script>

<template>
  <OverlayShell
    :inline="inline"
    kind="drawer"
    :open="open"
    title="历史数据"
    :z-index="1050"
    width="min(840px, 100vw)"
    :body-style="{ display: 'flex', flexDirection: 'column', minHeight: '0' }"
    @close="emit('update:open', false)"
  >
    <div class="history-toolbar">
      <a-date-picker v-model:value="asOf" show-time format="YYYY-MM-DD HH:mm:ss" placeholder="选择历史时点" aria-label="历史查询时点" @change="exactAsOf=''" />
      <a-button type="primary" :loading="busy" :disabled="!asOf" @click="runQuery">查询</a-button>
      <a-button :disabled="readonly" :loading="capturing" @click="capture">建立当前基线</a-button>
    </div>
    <a-alert v-if="error" type="error" :message="error" show-icon class="history-error" />
    <a-tabs v-model:active-key="tab" class="history-tabs">
      <a-tab-pane key="data" tab="查询结果">
        <p v-if="sourceTime" class="history-source">平台发布于 {{ formatDateTime(sourceTime) }}</p>
        <div ref="dataViewport" class="history-viewport"><a-table :loading="busy" :data-source="rows" :columns="columns" row-key="id" :pagination="false" table-layout="fixed" size="small" /></div>
        <AppPagination v-if="fields.length > fieldPageSize" v-model:page="fieldPage" :size="fieldPageSize" :total="fields.length" variant="simple" unit="个字段" :empty="false" />
        <AppPagination v-model:page="page" :size="size" :total="total" variant="simple" :empty="false" />
      </a-tab-pane>
      <a-tab-pane key="points" tab="捕获记录">
        <div ref="pointsViewport" class="history-viewport"><a-table size="small" table-layout="fixed" :data-source="points" :columns="[{title:'平台发布时间',dataIndex:'observedAt',ellipsis:true},{title:'操作',key:'action',width:100}]" row-key="id" :pagination="false">
          <template #bodyCell="{column,record}"><a-button v-if="column.key==='action'" type="link" @click="selectPoint(record.asOf);runQuery()">读取</a-button></template>
        </a-table></div>
        <AppPagination v-model:page="pointPage" :total="pointTotal" :size="pointSize" variant="simple" :empty="false" />
      </a-tab-pane>
    </a-tabs>
  </OverlayShell>
</template>
<style scoped>
.history-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:20px}.history-toolbar>:last-child{margin-left:auto}.history-error{margin-bottom:16px}.history-source{color:var(--g8);margin:0 0 16px}
.history-tabs { display:flex; flex-direction:column; flex:1; min-height:0; }
.history-tabs :deep(.ant-tabs-content-holder), .history-tabs :deep(.ant-tabs-content), .history-tabs :deep(.ant-tabs-tabpane) { flex:1; height:100%; min-height:0; }
.history-tabs :deep(.ant-tabs-tabpane-active) { display:flex; flex-direction:column; }
.history-viewport { flex:1; min-height:0; min-width:0; }
</style>
