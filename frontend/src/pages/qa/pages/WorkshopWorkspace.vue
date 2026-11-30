<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { Empty } from 'ant-design-vue';
import { ArrowLeftOutlined, ReloadOutlined, FilterOutlined, SettingOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import { usePolling } from '@/composables/usePolling';
import { currentApiContext, isApiError } from '@/api/http';
import * as api from '@/api/qaPages';
import { formatTableValue } from '@/utils/dateTime';
import CardPreview from './CardPreview.vue';
import MetricCardPicker from './MetricCardPicker.vue';
import WorkshopActions from './WorkshopActions.vue';
import WorkshopDetail from './WorkshopDetail.vue';
import WorkshopEditor from './WorkshopEditor.vue';
import WorkshopFilters from './WorkshopFilters.vue';

const props = defineProps<{ page: api.PageAccess; readonly: boolean }>();
const emit = defineEmits<{ close: []; settings: []; changed: [page: api.PageAccess] }>();
const config = computed(() => props.page.workshop);
const catalog = shallowRef<api.WorkshopCatalog>();
const catalogError = ref(''), catalogBusy = ref(false);
const obj = computed(() => catalog.value?.objects.find(item => item.id === config.value?.objectType));
const relations = computed(() => (catalog.value?.relations || []).filter(relation =>
  config.value?.relationIds.includes(relation.id) && (relation.from === obj.value?.id || relation.to === obj.value?.id)));
const actions = computed(() => (config.value?.actionIds || []).flatMap(id => {
  const action = catalog.value?.actions.find(item => item.id === id);
  return action && action.object === obj.value?.id ? [action] : [];
}));
const editor = ref(false), actionModal = ref<InstanceType<typeof WorkshopActions>>();
const addingMetric = ref(false);
const filterForm = ref<InstanceType<typeof WorkshopFilters>>();
const kw = ref(''), input = ref(''), filterOpen = ref(false);
const filters = ref<Record<string, unknown>>({}), filterDraft = ref<Record<string, unknown>>({});
const includePendingOverlay = ref(false);
const canShowPendingWrites = computed(() => !currentApiContext().ver);
const pageNumber = ref(1), size = ref(20), sort = ref(''), revision = ref(0);
const selected = ref<string[]>([]), activeId = ref('');
const busy = ref(false), issue = ref(''), data = shallowRef<api.WorkshopRows>();
const cards = shallowRef(props.page.cards), cardError = ref('');
let rowRequest = 0, metadataRequest = 0, cardRequest = 0, alive = true;
let rowSearch: AbortController | undefined;
const widgets = computed(() => config.value?.widgets ?? props.page.workshopWidgets ?? []);
type WorkshopLayoutRow =
  | { kind: 'split'; key: string; panels: [api.WorkshopWidget, api.WorkshopWidget]; tableFirst: boolean }
  | { kind: 'single'; key: string; widget: api.WorkshopWidget };
const layoutRows = computed<WorkshopLayoutRow[]>(() => {
  const list = widgets.value;
  const rows: WorkshopLayoutRow[] = [];
  for (let i = 0; i < list.length; i++) {
    const cur = list[i];
    const next = list[i + 1];
    if (
      (cur === 'object_table' && next === 'linked_detail')
      || (cur === 'linked_detail' && next === 'object_table')
    ) {
      rows.push({ kind: 'split', key: `${cur}+${next}`, panels: [cur, next], tableFirst: cur === 'object_table' });
      i++;
    } else {
      rows.push({ kind: 'single', key: cur, widget: cur });
    }
  }
  return rows;
});
const hasReportCards = computed(() => widgets.value.includes('report_cards'));
const hasPrimaryPanel = computed(() => widgets.value.includes('object_table') || widgets.value.includes('linked_detail'));
const viewKey = computed(() => JSON.stringify([currentApiContext(), props.page.id, config.value, widgets.value]));
const primary = computed(() => data.value?.primaryKey || obj.value?.properties.find(p => p.pk)?.api || '');
const filterFields = computed(() => data.value?.historyProperties ?? obj.value?.properties ?? []);

function idOf(row: Record<string, unknown>) {
  const id = row[primary.value];
  return id == null ? '' : String(id);
}
const pendingById = computed(() => {
  const result = data.value;
  return new Map<string, string[]>(result?.rows.map((row, index) => [idOf(row), result.rowPendingFields?.[index] ?? []]));
});
function sortable(field: string) {
  return filterFields.value.some(p => p.api === field && p.sortable && (!p.governanceMask || p.governanceMask === 'none'));
}
function columnWidth(column: { key: string; title: string; type?: string }) {
  const titleWidth = Math.ceil(column.title.length * 16 + 52);
  if (column.key === primary.value) return Math.max(140, titleWidth);
  if (['整数', '小数', '数值', '金额', '百分比', '布尔'].includes(column.type || '')) {
    return Math.max(116, titleWidth);
  }
  if (['日期', '时间', '日期时间'].includes(column.type || '')) {
    return Math.max(156, titleWidth);
  }
  return Math.max(148, Math.min(240, titleWidth + 32));
}
const columns = computed(() => {
  const fields = (data.value?.columns || []).map(column => ({
    title: column.title, dataIndex: column.key, key: column.key, type: column.type, ellipsis: true,
    width: columnWidth(column),
    sorter: !!sortable(column.key),
    sortOrder: sort.value === column.key ? 'ascend' as const : sort.value === '-' + column.key ? 'descend' as const : undefined,
  }));
  if (widgets.value.includes('action_bar') && actions.value.length) {
    return [...fields, { title: '操作', key: '__action', width: 96, action: true, fixed: 'right' as const }];
  }
  return fields;
});
function rowProps(row: Record<string, unknown>) {
  const id = idOf(row);
  return {
    class: id === activeId.value ? 'ws-current' : '',
    onClick(event: MouseEvent) {
      if (event.target instanceof Element && event.target.closest('button,input,.ant-checkbox-wrapper,.ant-dropdown-trigger')) return;
      activeId.value = id;
    },
  };
}
function checkRows(keys: (number | string)[]) {
  const next = keys.map(String);
  const added = next.find(id => !selected.value.includes(id));
  if (added) activeId.value = added;
  selected.value = next;
}
type SortChoice = { columnKey?: string | number; order?: string | null };
function changeSort(_pagination: unknown, _filters: unknown, choice: SortChoice | SortChoice[]) {
  const ordering = Array.isArray(choice) ? choice[0] : choice;
  const field = String(ordering?.columnKey ?? '');
  sort.value = ordering?.order && sortable(field) ? (ordering.order === 'descend' ? '-' : '') + field : '';
  pageNumber.value = 1;
}
function canRun(id: string) {
  const action = actions.value.find(item => item.id === id);
  return !props.readonly && !busy.value && !!action?.canExecute && action.policy?.mode !== 'suggest';
}
function runAction(actionId: string, ids: string[]) {
  if (ids.length && canRun(actionId)) actionModal.value?.open(actionId, [...ids]);
}
function search() {
  kw.value = input.value.trim();
  pageNumber.value = 1;
}
function applyFilters() {
  if (filterForm.value && !filterForm.value.commitPending()) return;
  filters.value = { ...filterDraft.value };
  pageNumber.value = 1;
  filterOpen.value = false;
}
function openFilters() {
  filterDraft.value = { ...filters.value };
  filterOpen.value = true;
}
async function loadCatalog() {
  const request = ++metadataRequest;
  catalogBusy.value = true;
  catalogError.value = '';
  try {
    const value = await api.workshopCatalog();
    if (request === metadataRequest && alive) catalog.value = value;
  } catch (error) {
    if (request === metadataRequest && alive) catalogError.value = error instanceof Error ? error.message : String(error);
  } finally {
    if (request === metadataRequest && alive) catalogBusy.value = false;
  }
}
async function loadRows(background = false) {
  const request = ++rowRequest;
  rowSearch?.abort();
  rowSearch = undefined;
  if (!background) {
    issue.value = '';
    data.value = undefined;
    busy.value = false;
  }
  if (!obj.value || !widgets.value.includes('object_table')) return;
  if (!background) busy.value = true;
  rowSearch = new AbortController();
  try {
    const result = await api.queryWorkshop(props.page.id, {
      kw: kw.value, filters: filters.value, sort: sort.value || undefined, page: pageNumber.value, size: size.value,
      ...(includePendingOverlay.value && canShowPendingWrites.value ? { includePendingOverlay: true } : {}),
    }, rowSearch.signal);
    if (request !== rowRequest || !alive) return;
    issue.value = '';
    if (result.unavailable) {
      data.value = result;
      selected.value = [];
      activeId.value = '';
      return;
    }
    const lastPage = Math.max(1, Math.ceil(result.total / size.value));
    if (pageNumber.value > lastPage) {
      pageNumber.value = lastPage;
      return;
    }
    data.value = result;
    if (activeId.value && !result.rows.some(row => idOf(row) === activeId.value)) activeId.value = '';
  } catch (error) {
    if (request !== rowRequest || !alive || (error as Error)?.name === 'AbortError') return;
    if (background && !(isApiError(error) && [401, 403, 404].includes(error.status))) return;
    data.value = undefined;
    issue.value = error instanceof Error ? error.message : String(error);
    selected.value = [];
    activeId.value = '';
  } finally {
    if (request === rowRequest && alive) { rowSearch = undefined; busy.value = false; }
  }
}
async function refresh() {
  revision.value++;
  if (!widgets.value.includes('report_cards') || !props.page.cards.length) return;
  const request = ++cardRequest;
  cardError.value = '';
  try {
    const result = await api.queryWorkshopCards(props.page.id);
    if (request === cardRequest && alive) cards.value = result.cards;
  } catch (error) {
    if (request !== cardRequest || !alive) return;
    cardError.value = error instanceof Error ? error.message : String(error);
    cards.value = [];
  }
}
function refreshAfterAction() {
  selected.value = [];
  void refresh();
}
function changed(page: api.PageAccess) {
  editor.value = false;
  emit('changed', page);
}
watch(viewKey, () => {
  rowRequest++;
  rowSearch?.abort();
  rowSearch = undefined;
  metadataRequest++;
  cardRequest++;
  selected.value = [];
  activeId.value = '';
  sort.value = '';
  kw.value = '';
  input.value = '';
  filters.value = {};
  includePendingOverlay.value = false;
  filterOpen.value = false;
  pageNumber.value = 1;
  issue.value = '';
  cardError.value = '';
  catalog.value = undefined;
  if (config.value) void loadCatalog();
}, { immediate: true, flush: 'sync' });
watch(() => props.page.cards, items => { cards.value = items; });
watch([kw, filters], () => { selected.value = []; activeId.value = ''; }, { flush: 'sync' });
watch(includePendingOverlay, () => { selected.value = []; activeId.value = ''; pageNumber.value = 1; }, { flush: 'sync' });
watch([sort, pageNumber], () => { activeId.value = ''; }, { flush: 'sync' });
watch(size, () => { pageNumber.value = 1; }, { flush: 'sync' });
watch([obj, kw, filters, sort, pageNumber, size, revision, includePendingOverlay], () => { void loadRows(); }, { immediate: true });
usePolling(
  async () => {
    if (!rowSearch && canShowPendingWrites.value && obj.value) {
      await loadRows(true);
    }
  },
  {
    intervalMs: 10_000,
    enabled: () => Boolean(includePendingOverlay.value && canShowPendingWrites.value && obj.value),
    resetKey: () => viewKey.value,
  },
);
onBeforeUnmount(() => { alive = false; rowSearch?.abort(); });
</script>
<template>
  <WorkshopEditor v-if="editor" :page="page" :readonly="readonly" @saved="changed" @close="editor = false" />
  <div v-else class="ws">
    <header class="ws-header"><div class="ws-title"><a-button type="text" aria-label="返回我的页面" @click="emit('close')"><ArrowLeftOutlined /></a-button><h2>{{ page.name }}</h2></div>
      <div class="ws-tools"><a-button :disabled="(!obj && !cards.length) || busy" @click="refresh"><ReloadOutlined />刷新</a-button>
        <a-button @click="emit('settings')"><SettingOutlined />页面设置</a-button>
        <a-button v-if="page.canEdit" type="primary" :disabled="readonly" @click="editor=true">编排</a-button></div>
    </header>
    <div class="ws-canvas">
      <WorkshopActions v-if="obj && !readonly" :key="page.id+':'+obj.id" ref="actionModal" :page-id="page.id" :object-type="obj.id" :objects="catalog?.objects"
        :object-name="obj.name" :object-api="obj.api" :primary-key="primary" :actions="widgets.includes('action_bar') ? actions : []" @refresh="refreshAfterAction" />
      <template v-for="row in layoutRows" :key="row.key">
        <div v-if="row.kind === 'split'" class="ws-split" :class="{ 'ws-split-reverse': !row.tableFirst, 'ws-with-cards': hasReportCards }">
          <section v-for="w in row.panels" :key="w" class="ws-panel ws-panel-fill" :class="{ master: w === 'object_table', detail: w === 'linked_detail' }">
            <template v-if="w==='object_table'">
              <a-alert v-if="catalogError" type="warning" :message="catalogError" show-icon><template #action><a-button size="small" @click="loadCatalog">重试</a-button></template></a-alert>
              <div v-else-if="catalogBusy" class="ws-state"><a-spin class="ws-loader" /></div>
              <div v-else-if="!obj" class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="主对象当前不可见" /></div>
              <template v-else>
                <div class="ws-toolbar"><h3>{{ obj.name }}</h3>
                  <a-input-search v-model:value="input" class="ws-search" allow-clear :disabled="!!data?.unavailable" :maxlength="100" aria-label="搜索对象" placeholder="搜索对象" @search="search" />
                  <a-button :disabled="!!data?.unavailable" @click="openFilters"><FilterOutlined />筛选{{ Object.keys(filters).length ? ' · '+Object.keys(filters).length : '' }}</a-button>
                  <a-checkbox v-if="canShowPendingWrites" v-model:checked="includePendingOverlay" :disabled="!!data?.unavailable">包含在途写回</a-checkbox>
                </div>
                <a-alert v-if="issue" type="warning" :message="issue" show-icon><template #action><a-button size="small" @click="loadRows()">重试</a-button></template></a-alert>
                <div v-else-if="data?.unavailable" class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" :description="data.unavailable" /></div>
                <div v-else class="ws-table-wrap">
                  <a-table size="small" :loading="busy" :row-key="idOf" :columns="columns" :data-source="data?.rows || []" :pagination="false"
                    :scroll="{x:'max-content'}" :custom-row="rowProps" :locale="{emptyText:data?.historyCoverage==='recorded' ? '没有符合条件的已记录对象' : '没有符合条件的对象'}"
                    :row-selection="{selectedRowKeys:selected,preserveSelectedRowKeys:true,onChange:checkRows}" @change="changeSort">
                    <template #bodyCell="{column,record}">
                      <template v-if="column.action"><a-button v-if="actions.length===1" size="small" type="link" :disabled="!canRun(actions[0].id)" @click.stop="runAction(actions[0].id,[idOf(record)])">{{actions[0].name}}</a-button>
                        <a-dropdown v-else :trigger="['click']" :disabled="!actions.some(a=>canRun(a.id))"><a-button size="small" type="link" :disabled="!actions.some(a=>canRun(a.id))" @click.stop>操作</a-button>
                          <template #overlay><a-menu @click="({key}: {key:string|number})=>runAction(String(key),[idOf(record)])"><a-menu-item v-for="a in actions" :key="a.id" :disabled="!canRun(a.id)">{{ a.name }}</a-menu-item></a-menu></template></a-dropdown>
                      </template>
                      <a-button v-else-if="column.key===primary" size="small" type="link" @click.stop="activeId=idOf(record)">{{idOf(record)}}</a-button>
                      <template v-else>{{ formatTableValue(record[column.key], column.type) ?? '—' }}</template>
                      <a-tag v-if="column.key && pendingById.get(idOf(record))?.includes(String(column.key))" color="blue" class="ws-pending-tag">在途</a-tag>
                    </template>
                  </a-table>
                </div>
                <div v-if="data && !data.unavailable" class="ws-pager">
                  <AppPagination v-model:page="pageNumber" v-model:size="size" :total="data.total" :empty="false"
                    :unit="data.historyCoverage==='recorded' ? '条已记录对象' : '行'" />
                </div>
              </template>
            </template>
            <template v-else-if="w==='linked_detail'">
              <WorkshopDetail v-if="obj" :page-id="page.id" :object="obj" :relations="relations" :active-id="activeId" :revision="revision" />
              <div v-else class="ws-detail-fallback"><h3>对象详情</h3><div class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="请选择一条对象记录" /></div></div>
            </template>
          </section>
        </div>
        <section v-else class="ws-panel" :class="{
          bar: row.widget === 'action_bar',
          'ws-panel-fill': row.widget === 'object_table' || row.widget === 'linked_detail' || (row.widget === 'report_cards' && !hasPrimaryPanel),
          'ws-with-cards': (row.widget === 'object_table' || row.widget === 'linked_detail') && hasReportCards,
        }">
          <template v-if="row.widget==='action_bar'">
            <div class="ws-toolbar ws-action-bar" :class="{ 'ws-action-active': selected.length > 0 }">
              <strong>批量操作</strong>
              <span v-if="selected.length" class="ws-selected-pill num">已选 {{ selected.length }} 项</span>
              <a-button
                v-for="a in actions"
                :key="a.id"
                size="small"
                :type="selected.length > 0 ? 'primary' : 'default'"
                :disabled="!canRun(a.id) || !selected.length"
                @click="runAction(a.id, selected)"
              >{{ a.name }}</a-button>
              <button v-if="selected.length" type="button" class="ui-text-btn t-12 ws-clear-sel" @click="selected = []">取消选择</button>
              <span v-if="!actions.length" class="c-3">未挂载可见动作</span>
            </div>
          </template>
          <template v-else-if="row.widget==='object_table'">
            <a-alert v-if="catalogError" type="warning" :message="catalogError" show-icon><template #action><a-button size="small" @click="loadCatalog">重试</a-button></template></a-alert>
            <div v-else-if="catalogBusy" class="ws-state"><a-spin class="ws-loader" /></div>
            <div v-else-if="!obj" class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="主对象当前不可见" /></div>
            <template v-else>
              <div class="ws-toolbar"><h3>{{ obj.name }}</h3>
                <a-input-search v-model:value="input" class="ws-search" allow-clear :disabled="!!data?.unavailable" :maxlength="100" aria-label="搜索对象" placeholder="搜索对象" @search="search" />
                <a-button :disabled="!!data?.unavailable" @click="openFilters"><FilterOutlined />筛选{{ Object.keys(filters).length ? ' · '+Object.keys(filters).length : '' }}</a-button>
                <a-checkbox v-if="canShowPendingWrites" v-model:checked="includePendingOverlay" :disabled="!!data?.unavailable">包含在途写回</a-checkbox>
              </div>
              <a-alert v-if="issue" type="warning" :message="issue" show-icon><template #action><a-button size="small" @click="loadRows()">重试</a-button></template></a-alert>
              <div v-else-if="data?.unavailable" class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" :description="data.unavailable" /></div>
              <div v-else class="ws-table-wrap">
                <a-table size="small" :loading="busy" :row-key="idOf" :columns="columns" :data-source="data?.rows || []" :pagination="false"
                  :scroll="{x:'max-content'}" :custom-row="rowProps" :locale="{emptyText:data?.historyCoverage==='recorded' ? '没有符合条件的已记录对象' : '没有符合条件的对象'}"
                  :row-selection="{selectedRowKeys:selected,preserveSelectedRowKeys:true,onChange:checkRows}" @change="changeSort">
                  <template #bodyCell="{column,record}">
                    <template v-if="column.action"><a-button v-if="actions.length===1" size="small" type="link" :disabled="!canRun(actions[0].id)" @click.stop="runAction(actions[0].id,[idOf(record)])">{{actions[0].name}}</a-button>
                      <a-dropdown v-else :trigger="['click']" :disabled="!actions.some(a=>canRun(a.id))"><a-button size="small" type="link" :disabled="!actions.some(a=>canRun(a.id))" @click.stop>操作</a-button>
                        <template #overlay><a-menu @click="({key}: {key:string|number})=>runAction(String(key),[idOf(record)])"><a-menu-item v-for="a in actions" :key="a.id" :disabled="!canRun(a.id)">{{ a.name }}</a-menu-item></a-menu></template></a-dropdown>
                    </template>
                    <a-button v-else-if="column.key===primary" size="small" type="link" @click.stop="activeId=idOf(record)">{{idOf(record)}}</a-button>
                    <template v-else>{{ formatTableValue(record[column.key], column.type) ?? '—' }}</template>
                    <a-tag v-if="column.key && pendingById.get(idOf(record))?.includes(String(column.key))" color="blue" class="ws-pending-tag">在途</a-tag>
                  </template>
                </a-table>
              </div>
              <div v-if="data && !data.unavailable" class="ws-pager">
                <AppPagination v-model:page="pageNumber" v-model:size="size" :total="data.total" :empty="false"
                  :unit="data.historyCoverage==='recorded' ? '条已记录对象' : '行'" />
              </div>
            </template>
          </template>
          <template v-else-if="row.widget==='linked_detail'">
            <WorkshopDetail v-if="obj" :page-id="page.id" :object="obj" :relations="relations" :active-id="activeId" :revision="revision" />
            <div v-else class="ws-detail-fallback"><h3>对象详情</h3><div class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="请选择一条对象记录" /></div></div>
          </template>
          <template v-else-if="row.widget==='report_cards'">
            <div class="ws-toolbar"><h3>报表卡片</h3>
              <a-button v-if="page.canEdit && !readonly" size="small" @click="addingMetric = true">添加指标卡</a-button>
            </div>
            <a-alert v-if="cardError" type="warning" :message="cardError" />
            <div v-else-if="cards.length" class="ws-cards"><CardPreview v-for="card in cards" :key="card.key" :card="card" :readonly="readonly" @metric-refresh="refresh" /></div>
            <div v-else class="ws-state"><a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="暂无固定的报表卡片" /></div>
          </template>
        </section>
      </template>
    </div>
    <MetricCardPicker v-if="addingMetric && !readonly" :key="page.id" :page-id="page.id"
      @saved="value => { addingMetric = false; changed(value); }" @close="addingMetric = false" />
    <a-modal v-model:open="filterOpen" title="筛选对象" ok-text="应用" cancel-text="取消" @ok="applyFilters">
      <WorkshopFilters v-if="obj && filterOpen" ref="filterForm" v-model="filterDraft" :object-type="obj.id" :properties="filterFields" :objects="catalog?.objects" />
    </a-modal>
  </div>
</template>
<style scoped>
.ws { flex: 1; min-height: 0; display: flex; flex-direction: column; background: var(--surface-canvas); overflow: hidden; }
.ws-header, .ws-title, .ws-tools, .ws-toolbar { display: flex; align-items: center; gap: 8px; }
.ws-header { justify-content: space-between; padding: 12px 16px; border-bottom: var(--border); background: var(--surface-panel); flex-wrap: wrap; }
.ws-title { min-width: 0; }
.ws-title h2 { margin: 0; font-size: var(--font-page); overflow-wrap: anywhere; }
.ws-toolbar, .ws-tools { flex-wrap: wrap; }
.ws h3 { margin: 0; font-size: var(--font-section); font-weight: 600; }
.ws-canvas { flex: 1; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 12px; padding: 16px; }
.ws-split { flex: 1; min-height: 0; min-width: 0; display: grid; grid-template-columns: minmax(0, 8fr) minmax(0, 4fr); align-items: stretch; gap: 12px; }
.ws-split.ws-split-reverse { grid-template-columns: minmax(0, 4fr) minmax(0, 8fr); }
.ws-split.ws-with-cards, .ws-panel.ws-with-cards { flex: 1 0 420px; min-height: 420px; }
.ws-panel, .ws-canvas :deep(.wk-receipts) { min-width: 0; border: var(--border); border-radius: var(--radius-panel); background: var(--surface-panel); padding: 14px; }
.ws-panel { display: flex; flex-direction: column; flex: none; }
.ws-panel.ws-panel-fill { flex: 1; min-height: 0; overflow: hidden; }
.ws-canvas :deep(.wk-receipts) { flex: none; max-height: 32vh; overflow: auto; }
.ws-table-wrap { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.ws-table-wrap :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; }
.ws-pager { flex: none; padding-top: 8px; border-top: 1px solid var(--divider-subtle); }
.ws-state { flex: 1; min-height: 160px; display: flex; align-items: center; justify-content: center; }
.ws-detail-fallback { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.ws-search { margin-left: auto; max-width: 210px; }
.ws-pending-tag { margin-inline: 6px 0; }
.ws-loader { padding: 32px; }
.ws-panel:not(.bar) > .ws-toolbar { flex: none; margin-bottom: 12px; }
.ws :deep(.ant-table-tbody > tr.ws-current > td),
.ws :deep(.ant-table-tbody > tr.ws-current:hover > td) { background: var(--brand-bg) !important; }
.ws :deep(.ws-current > td:first-child) { box-shadow: inset 3px 0 var(--brand); }
.ws-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr)); gap: 12px; margin-top: 10px; }
.ws-action-bar { padding: 2px 4px; border-radius: var(--radius); transition: background-color 0.15s ease; }
.ws-action-active { background: var(--brand-bg); padding: 6px 10px; }
.ws-selected-pill { padding: 1px 8px; border-radius: 999px; background: var(--surface-panel); color: var(--brand-text); font-size: var(--font-caption); font-weight: 600; }
.ws-clear-sel { margin-left: auto; }
.ws-panel .ant-empty { margin-block: 18px; }
@media (max-width: 1050px) {
  .ws-split, .ws-split.ws-split-reverse { grid-template-columns: minmax(0, 1fr); flex: 1 0 auto; min-height: auto; }
  .ws-panel.master { min-height: 360px; }
  .ws-panel.detail { min-height: 280px; }
}
@media (max-width: 650px) {
  .ws-canvas { padding: 8px; gap: 8px; }
  .ws-header { padding: 8px; }
  .ws-search { margin-left: 0; }
}
</style>
