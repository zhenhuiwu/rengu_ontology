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
import { useDebouncedRef } from '@/composables/useDebouncedRef';
import { adminApiOn, downloadAuditExport, exportAuditLogs, fetchAuditActions, mockAuditActions, queryAuditLogs, queryAuditLogsMock, type AuditQuery } from '@/api/admin';
import { currentApiContext, isApiError } from '@/api/http';
import { fitColumns } from '@/tableColumns';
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
const searchKw = useDebouncedRef(kw);
const cq = useCursorQuery({ size: 10, filters: [range, action, result, field, searchKw] });
// 取数在 src/api/admin.ts：mock 模式同步算（和原来一样），real 模式走 /api/admin/v1/audit-logs
const filters = computed(() => {
  const [from, to] = range.value.map((d) => d.format('YYYY-MM-DD HH:mm:ss'));
  return { from, to, action: action.value, result: result.value, field: field.value, kw: searchKw.value };
});
const query = computed<AuditQuery>(() => ({ ...filters.value, cursor: cq.cursor.value, size: cq.size }));
const empty = () => ({ items: [], nextCursor: null, hasMore: false });
const res = ref(adminApiOn() ? empty() : queryAuditLogsMock(query.value));
const loadError = ref(''), loading = ref(false), loadedContext = ref('');
let seq = 0;
watch([query, () => JSON.stringify(currentApiContext()), filters], async ([q, context, currentFilters], previous) => {
  const n = ++seq;
  // Cursor reset navigates asynchronously; wait for its first page before querying new filters.
  if (q.cursor && previous?.length && context === previous[1] && currentFilters !== previous[2]) return;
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
const columns = fitColumns([
  { title: '时间', dataIndex: 'time', key: 'time', width: 176 },
  { title: '操作人', dataIndex: 'actor', key: 'actor', width: 144, ellipsis: true },
  { title: '动作', dataIndex: 'action', key: 'action', width: 220, ellipsis: true },
  { title: '对象', dataIndex: 'target', key: 'target', width: 360, ellipsis: true },
  { title: '来源 IP', dataIndex: 'ip', key: 'ip', width: 144 },
  { title: '结果', key: 'result', width: 88 },
]);
</script>

<template>
  <div class="panel al">
    <div class="al-heading"><h2 class="t-20 fw-600 c-1">操作记录</h2><a-tooltip :title="reason"><a-button :disabled="readonly" :loading="exporting" @click="onExport">导出日志</a-button></a-tooltip></div>
    <div class="al-toolbar">
      <div class="al-filters">
        <div class="al-filter"><span class="t-12 c-3">时间范围</span>
        <a-range-picker
          v-model:value="range" show-time :allow-clear="false" :presets="presets" aria-label="日志时间范围"
          format="YYYY-MM-DD HH:mm" class="al-range"
        />
        </div>
        <div class="al-filter"><span class="t-12 c-3">操作类型</span>
        <a-select v-model:value="action" class="al-w160" aria-label="日志动作" :options="ACTIONS.map((v) => ({ value: v, label: v === '全部' ? '全部动作' : v }))" />
        </div>
        <div class="al-filter"><span class="t-12 c-3">操作结果</span>
        <a-select v-model:value="result" class="al-w120" aria-label="操作结果" :options="['全部', '成功', '失败', '拒绝'].map((v) => ({ value: v, label: v === '全部' ? '全部结果' : v }))" />
        </div>
        <div class="al-filter"><span class="t-12 c-3">搜索记录</span>
        <a-input-group compact class="al-search">
          <a-select v-model:value="field" class="al-w96" aria-label="搜索字段" :options="[{ value: 'actor', label: '操作人' }, { value: 'target', label: '对象' }]" />
          <a-input-search v-model:value="kw" allow-clear class="al-w200" :placeholder="field === 'actor' ? '姓名 / 用户 ID' : '对象名称 / 编号'" />
        </a-input-group>
        </div>
      </div>
    </div>
    <a-alert v-if="loadError" type="error" show-icon :message="loadError" />
    <div class="al-table paged-scroll">
      <a-table size="middle" row-key="id" :columns="columns" :loading="loading" :data-source="res.items" :pagination="false" :scroll="{ x: 1080 }">
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'result'" :class="record.result === '成功' ? 'c-2' : 'c-error'">{{ record.result }}</span>
          <span v-else-if="column.key === 'time' || column.key === 'ip'" class="num">{{ record[column.dataIndex as 'time'] }}</span>
        </template>
      </a-table>
    </div>
    <AppPagination class="al-pager" variant="cursor" :has-prev="!loading && cq.hasPrev.value" :has-next="!loading && !!res.nextCursor" @prev="cq.prev()" @next="cq.next(res.nextCursor)">
      <template #extra><span class="t-12 c-3">{{ range[0].format('MM-DD HH:mm') }} 至 {{ range[1].format('MM-DD HH:mm') }} · 按时间倒序 · 每页 {{ cq.size }} 条</span></template>
    </AppPagination>
  </div>
</template>

<style scoped>
.al { flex: 1; min-height: 0; min-width: 0; }
.al-heading { display:flex; align-items:center; justify-content:space-between; gap:16px; padding:24px; border-bottom:var(--border); }.al-heading h2 { margin:0; }
.al-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 16px; padding: 20px 24px 24px; flex: none; }
.al-filters { display: flex; align-items: flex-end; flex-wrap: wrap; gap: 20px; flex: 1; min-width: 0; }
.al-filter { display:flex; flex-direction:column; gap:8px; min-width:0; }
.al-table { flex: 1; min-height: 0; padding: 0 24px; }
.al-pager { min-height: 56px; padding: 8px 24px; border-top: var(--border); flex-wrap: wrap; }
.al-w120 { width: 120px; }
.al-w96 { width: 96px; }
.al-w200 { width: 220px; }
.al-range { width: 380px; }
.al-search { display: flex; width: 316px; flex: none; }
.al-w160 { width: 160px; }
@media (max-width: 900px) {
  .al-toolbar { padding: 16px; }
  .al-filters { flex: 1 1 100%; }
  .al-table { padding: 0 16px; }
  .al-pager { padding: 8px 16px; }
  .al-search { max-width: 100%; }
  .al-range { max-width: 100%; }
}
</style>
