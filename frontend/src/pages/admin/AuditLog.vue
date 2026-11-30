<script setup lang="ts">
/**
 * 审计日志（示例：cursor 分页，512 条 mock）。海量流水不显示总数，只有 上一页 / 下一页，游标在 URL ?cursor=。
 * 时间范围必选（默认近 24 小时，不能清空），可按操作人或对象搜索。
 */
import { computed, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import dayjs, { type Dayjs } from 'dayjs';
import AppPagination from '@/components/AppPagination.vue';
import { useCursorQuery } from '@/composables/usePagedQuery';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { useDebouncedRef } from '@/composables/useDebouncedRef';
import { adminApiOn, downloadAuditExport, exportAuditLogs, fetchAuditActions, mockAuditActions, queryAuditLogs, queryAuditLogsMock, type AuditQuery, type AuditRow } from '@/api/admin';
import { currentApiContext, isApiError } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';

const { readonly, reason } = useReadonly();
const exporting = ref(false);
let exportSeq = 0;
watch(() => JSON.stringify(currentApiContext()), () => { exportSeq += 1; }, { flush: 'sync' });

// mock 的“现在”= 最新一条日志的时间
const NOW = adminApiOn() ? dayjs() : dayjs('2026-10-25 16:12:41');
const presets = [
  { label: '近 1 小时', value: [NOW.subtract(1, 'hour'), NOW] },
  { label: '近 24 小时', value: [NOW.subtract(24, 'hour'), NOW] },
  { label: '近 7 天', value: [NOW.subtract(7, 'day'), NOW] },
  { label: '近 30 天', value: [NOW.subtract(30, 'day'), NOW] },
] as { label: string; value: [Dayjs, Dayjs] }[];
const range = ref<[Dayjs, Dayjs]>(presets[1].value);
const action = ref('全部');
const result = ref('全部');
const field = ref<'actor' | 'target'>('actor');
const kw = ref('');
const filtersOpen = ref(false);
const selectedRecord = ref<AuditRow | null>(null);
const activeFilterCount = computed(() => Number(action.value !== '全部') + Number(result.value !== '全部'));
watch(() => JSON.stringify(currentApiContext()), () => { selectedRecord.value = null; });
const searchKw = useDebouncedRef(kw);
const tableEl = ref<HTMLElement | null>(null);
const { size: pageSize } = useAdaptivePageSize({ container: tableEl, rowHeight: 40, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
const cq = useCursorQuery({ size: 10, filters: [range, action, result, field, searchKw, pageSize] });
// 取数在 src/api/admin.ts：mock 模式同步算（和原来一样），real 模式走 /api/admin/v1/audit-logs
const filters = computed(() => {
  const [from, to] = range.value.map((d) => d.format('YYYY-MM-DD HH:mm:ss'));
  return { from, to, action: action.value, result: result.value, field: field.value, kw: searchKw.value };
});
const query = computed<AuditQuery>(() => ({ ...filters.value, cursor: cq.cursor.value, size: pageSize.value }));
const empty = () => ({ items: [], nextCursor: null, hasMore: false });
const res = ref(adminApiOn() ? empty() : queryAuditLogsMock(query.value));
const loadError = ref(''), loading = ref(false), loadedContext = ref('');
let seq = 0;
watch([query, () => JSON.stringify(currentApiContext()), filters], async ([q, context, currentFilters], previous) => {
  const n = ++seq;
  // Cursor reset navigates asynchronously; wait for its first page before querying new filters.
  if (q.cursor && previous?.length && context === previous[1] && (currentFilters !== previous[2] || q.size !== previous[0]?.size)) return;
  if (adminApiOn() && loadedContext.value !== context) { res.value = empty(); loadedContext.value = context; }
  loading.value = true;
  loadError.value = '';
  try {
    const r = await queryAuditLogs(q);
    if (n === seq && context === JSON.stringify(currentApiContext())) res.value = r;
  } catch (e) {
    if (n === seq && context === JSON.stringify(currentApiContext())) { loadError.value = `审计日志加载失败（${isApiError(e) ? e.message || e.code : '未知错误'}）`; message.error(loadError.value); }
  } finally { if (n === seq) loading.value = false; }
}, { immediate: true });
const ACTIONS = ref(adminApiOn() ? ['全部'] : ['全部', ...mockAuditActions()]);
let actionsSeq = 0;
watch(() => JSON.stringify(currentApiContext()), async (context) => {
  const n = ++actionsSeq; ACTIONS.value = ['全部'];
  try { const actions = await fetchAuditActions(); if (n === actionsSeq && context === JSON.stringify(currentApiContext())) ACTIONS.value = ['全部', ...actions]; }
  catch (e) { if (n === actionsSeq && context === JSON.stringify(currentApiContext())) loadError.value = `操作候选加载失败：${isApiError(e) ? e.message : String(e)}`; }
}, { immediate: true });

async function onExport() {
  if (readonly.value || exporting.value) return;
  exporting.value = true;
  const n = ++exportSeq;
  const context = JSON.stringify(currentApiContext());
  const checkContext = () => {
    if (n !== exportSeq || context !== JSON.stringify(currentApiContext()) || readonly.value) {
      throw new Error('身份或查看版本已切换，请重新导出');
    }
  };
  try {
    const job = await exportAuditLogs({ ...query.value, kw: kw.value });
    checkContext();
    if (!job) { message.info('演示模式不生成审计导出文件'); return; }
    const blob = await downloadAuditExport(job, checkContext);
    checkContext();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `审计日志-${job}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    message.success('审计日志已下载');
  } catch (e) {
    message.error(isApiError(e) ? e.message : e instanceof Error ? e.message : '导出失败');
  } finally {
    exporting.value = false;
  }
}
const columns = [
  { title: '时间', dataIndex: 'time', key: 'time', width: 168 },
  { title: '操作人', dataIndex: 'actor', key: 'actor', width: 136, ellipsis: true },
  { title: '动作', dataIndex: 'action', key: 'action', width: 200, ellipsis: true },
  { title: '对象', dataIndex: 'target', key: 'target', ellipsis: true },
  { title: '来源 IP', dataIndex: 'ip', key: 'ip', width: 136 },
  { title: '结果', key: 'result', width: 84 },
  { title: '', key: 'detail', width: 76, fixed: 'right' as const },
];
</script>

<template>
  <div class="panel admin-workspace al">
    <header class="admin-toolbar al-toolbar">
        <a-input-group compact class="al-search">
          <a-select v-model:value="field" class="al-w96" aria-label="搜索字段" :options="[{ value: 'actor', label: '操作人' }, { value: 'target', label: '对象' }]" />
          <a-input-search v-model:value="kw" allow-clear class="al-w200" aria-label="搜索审计记录" :placeholder="field === 'actor' ? '姓名 / 用户 ID' : '对象名称 / 编号'" />
        </a-input-group>
      <div class="al-toolbar-actions">
        <a-range-picker v-model:value="range" show-time :allow-clear="false" :presets="presets" aria-label="日志时间范围" format="YYYY-MM-DD HH:mm" class="al-range" />
        <a-button :aria-expanded="filtersOpen" aria-controls="audit-filter-panel" @click="filtersOpen = !filtersOpen">筛选{{ activeFilterCount ? ` (${activeFilterCount})` : '' }}</a-button>
        <a-tooltip :title="reason"><a-button :disabled="readonly" :loading="exporting" @click="onExport">导出</a-button></a-tooltip>
      </div>
    </header>
    <div v-if="filtersOpen" id="audit-filter-panel" class="al-filter-panel">
      <label class="al-filter"><span>操作类型</span><a-select v-model:value="action" class="al-w160" aria-label="日志动作" :options="ACTIONS.map((v) => ({ value: v, label: v === '全部' ? '全部动作' : v }))" /></label>
      <label class="al-filter"><span>操作结果</span><a-select v-model:value="result" class="al-w120" aria-label="操作结果" :options="['全部', '成功', '失败', '拒绝'].map((v) => ({ value: v, label: v === '全部' ? '全部结果' : v }))" /></label>
      <a-button v-if="activeFilterCount" type="text" @click="action = '全部'; result = '全部'">重置筛选</a-button>
    </div>
    <a-alert v-if="loadError" type="error" show-icon :message="loadError" />
    <div ref="tableEl" class="al-table paged-scroll">
      <a-table size="small" row-key="id" table-layout="fixed" :scroll="{ x: 960 }" :columns="columns" :loading="loading" :data-source="res.items" :pagination="false">
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'result'" :class="record.result === '成功' ? 'c-2' : 'c-error'">{{ record.result }}</span>
          <span v-else-if="column.key === 'time' || column.key === 'ip'" class="num">{{ record[column.dataIndex as 'time'] }}</span>
          <a-button v-else-if="column.key === 'detail'" type="link" size="small" class="al-detail-btn" :aria-label="`查看${record.actor}的${record.action}记录`" @click="selectedRecord = record">查看</a-button>
        </template>
      </a-table>
    </div>
    <AppPagination class="al-pager" variant="cursor" :has-prev="!loading && cq.hasPrev.value" :has-next="!loading && !!res.nextCursor" @prev="cq.prev()" @next="cq.next(res.nextCursor)">
      <template #extra><span class="t-12 c-3">{{ range[0].format('MM-DD HH:mm') }} 至 {{ range[1].format('MM-DD HH:mm') }}</span></template>
    </AppPagination>
  </div>
  <a-drawer :open="!!selectedRecord" title="操作记录" :width="'min(560px, 100vw)'" @close="selectedRecord = null">
    <template v-if="selectedRecord">
      <div class="al-record-heading"><strong>{{ selectedRecord.action }}</strong><a-tag :color="selectedRecord.result === '成功' ? 'default' : 'error'">{{ selectedRecord.result }}</a-tag></div>
      <dl class="al-record-fields">
        <div><dt>操作时间</dt><dd>{{ selectedRecord.time }}</dd></div>
        <div><dt>操作人</dt><dd>{{ selectedRecord.actor }}</dd></div>
        <div><dt>对象</dt><dd>{{ selectedRecord.target }}</dd></div>
        <div><dt>来源 IP</dt><dd class="num">{{ selectedRecord.ip }}</dd></div>
        <div><dt>记录编号</dt><dd class="num">{{ selectedRecord.id }}</dd></div>
      </dl>
    </template>
  </a-drawer>
</template>

<style scoped>
.al { flex: 1; min-height: 0; min-width: 0; }
.al-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--space-3); padding: var(--detail-header-padding); flex: none; border-bottom: var(--border); }
.al-toolbar-actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.al-filter-panel { display: flex; align-items: flex-end; flex-wrap: wrap; gap: var(--space-3); padding: var(--space-3) var(--detail-inline-padding); border-bottom: var(--border); background: var(--surface-subtle); }
.al-filter { display:flex; flex-direction:column; gap:6px; min-width:0; }
.al-filter > span { color: var(--text-3); font-size: var(--font-caption); }
.al-table { flex: 1; min-height: 0; }
.al-detail-btn { padding-inline: 4px; white-space: nowrap; }
.al-pager { min-height: 44px; padding: var(--space-2) var(--space-5); border-top: var(--border); flex-wrap: wrap; }
.al-w120 { width: 120px; }
.al-w96 { width: 96px; }
.al-w200 { width: 220px; }
.al-range { width: 338px; }
.al-search { display: flex; width: 316px; flex: none; }
.al-w160 { width: 160px; }
.al-record-heading { display: flex; gap: var(--space-3); align-items: flex-start; justify-content: space-between; margin-bottom: var(--space-4); }
.al-record-heading strong { font-size: var(--font-section); overflow-wrap: anywhere; }
.al-record-fields { margin: 0; }
.al-record-fields > div { display: grid; grid-template-columns: 88px minmax(0, 1fr); gap: var(--space-4); padding: var(--space-3) 0; border-bottom: var(--border); }
.al-record-fields dt { color: var(--text-3); }.al-record-fields dd { margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
@media (max-width: 900px) {
  .al-toolbar { padding: 16px; }
  .al-toolbar-actions { flex: 1 1 100%; }
  .al-pager { padding: 8px 16px; }
  .al-search { max-width: 100%; }
  .al-range { max-width: 100%; }
}
</style>
