<script setup lang="ts">
import { shallowRef } from 'vue';
import { QuestionCircleOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import EChart from '@/components/EChart.vue';
import ObjRef from '@/components/ObjRef.vue';
import StatusDot from '@/components/StatusDot.vue';
import { fitColumns } from '@/tableColumns';
import { fmtInt, fmtPct } from '@/mock/format';
import type { ActionRun, RunStatus } from '@/mock/actionEvent';

defineProps<{
  open: boolean;
  title: string;
  runsView: 'runs' | 'monitor' | 'trial';
  real: boolean;
  ready: boolean;
  actionStatus: string;
  canDryRun: boolean;
  runFilter: string;
  runFilters: readonly string[];
  runs: { items: ActionRun[]; total: number };
  page: number;
  size: number;
  defaultSize: number;
  stats: { total: number; rate: number; failed: number; unknown: number };
  statsLoading: boolean;
  statsError: string;
  trendLoading: boolean;
  trendError: string;
  chartOption: Record<string, any>;
  recentAbnormal: ActionRun[];
  abnormalLoading: boolean;
  abnormalError: string;
}>();

const emit = defineEmits<{
  close: [];
  'update:runsView': [value: 'runs' | 'monitor'];
  'update:runFilter': [value: string];
  'update:page': [value: number];
  'update:size': [value: number];
  dryRun: [];
  openRun: [runId: string];
}>();

const viewportEl = shallowRef<HTMLElement | null>(null);
defineExpose({ viewportEl });

const runCols = [
  { title: '时间', dataIndex: 'at', width: 172 },
  { title: '执行记录', key: 'id', width: 170 },
  { title: '目标对象', key: 'obj', width: 200, ellipsis: true },
  { title: '参数摘要', dataIndex: 'summary', ellipsis: { showTitle: true } },
  { title: '发起人', key: 'initiator', width: 120 },
  { title: '确认人', dataIndex: 'confirmer', width: 80 },
  { title: '来源', dataIndex: 'source', width: 84 },
  { title: '结果', key: 'status', width: 150 },
  { title: '耗时', key: 'ms', width: 80, align: 'right' as const },
];

const runStatusTone = (s: RunStatus) =>
  s === '失败'
    ? 'error'
    : s === '待确认' || s === '审批中' || s === '结果未知'
      ? 'warning'
      : s === '执行中'
        ? 'running'
        : 'normal';
</script>

<template>
  <a-drawer :open="open" :width="'min(880px, 100vw)'" :title="title" @close="emit('close')">
    <template #extra>
      <a-space>
        <a-button size="small" :type="runsView === 'runs' ? 'primary' : 'default'" @click="emit('update:runsView', 'runs')">执行记录</a-button>
        <a-button v-if="real" size="small" :disabled="!canDryRun" @click="emit('dryRun')">校验提交条件</a-button>
        <a-button size="small" :type="runsView === 'monitor' ? 'primary' : 'default'" @click="emit('update:runsView', 'monitor')">运行概况</a-button>
      </a-space>
    </template>
    <div class="at-runs-page">
      <template v-if="runsView === 'runs'">
        <div class="at-runs-tools">
          <a-segmented
            :value="runFilter"
            :options="runFilters.map(value => ({ value, label: value === '审批中' ? '历史待处理' : value }))"
            size="small"
            @update:value="emit('update:runFilter', String($event))"
          />
        </div>
        <div ref="viewportEl" class="paged-scroll at-table-viewport">
          <a-table
            :columns="fitColumns(runCols)"
            :data-source="runs.items"
            :pagination="false"
            size="middle"
            table-layout="fixed"
            row-key="id"
            :locale="{ emptyText: actionStatus === '草稿' ? '草稿未发布，暂无执行记录' : '没有符合条件的执行记录' }"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'id'">
                <button type="button" class="ui-text-btn num" @click="emit('openRun', record.id)">{{ record.id }}</button>
              </template>
              <template v-else-if="column.key === 'obj'">
                <span :title="record.objLabel">
                  <ObjRef v-if="record.objKind" :kind="record.objKind" :id="record.objId">{{ record.objLabel }}</ObjRef>
                  <span v-else class="num">{{ record.objLabel }}</span>
                </span>
              </template>
              <template v-else-if="column.key === 'initiator'">
                <ObjRef v-if="record.ruleId" kind="rule" :id="record.ruleId">规则 {{ record.ruleId }}</ObjRef>
                <span v-else>{{ record.initiator }}</span>
              </template>
              <template v-else-if="column.dataIndex === 'source'">
                {{ typeof record.source === 'string' ? record.source : record.source?.type ?? '—' }}
              </template>
              <template v-else-if="column.key === 'status'">
                <span v-if="record.status === '结果未知'" class="c-warning at-nw">
                  <QuestionCircleOutlined /> 结果未知 · 待对账
                </span>
                <StatusDot
                  v-else
                  :tone="runStatusTone(record.status)"
                  :text="record.status === '审批中' ? '历史待处理' : record.status"
                />
              </template>
              <template v-else-if="column.key === 'ms'">
                <span class="num">{{ typeof record.ms === 'number' && Number.isFinite(record.ms) ? `${(record.ms / 1000).toFixed(2)} 秒` : '—' }}</span>
              </template>
            </template>
          </a-table>
        </div>
        <AppPagination
          :page="page"
          :size="size"
          :total="runs.total"
          :default-size="defaultSize"
          unit="条"
          :empty="false"
          @update:page="emit('update:page', $event)"
          @update:size="emit('update:size', $event)"
        />
      </template>

      <div v-else class="at-monitor">
        <section class="at-monitor-section">
          <h3 class="at-h3">执行统计</h3>
          <a-spin v-if="real && (!ready || statsLoading)" />
          <a-alert v-else-if="statsError" type="error" :message="statsError" show-icon />
          <template v-else>
            <dl class="at-kv-grid">
              <div class="at-kv-row"><dt>执行次数</dt><dd class="num">{{ fmtInt(stats.total) }}</dd></div>
              <div class="at-kv-row"><dt>成功率</dt><dd class="num">{{ stats.total ? fmtPct(stats.rate, 1) : '—' }}</dd></div>
              <div class="at-kv-row"><dt>失败</dt><dd class="num" :class="{ 'c-error': stats.failed }">{{ stats.failed }}</dd></div>
              <div class="at-kv-row"><dt>结果未知</dt><dd class="num" :class="{ 'c-warning': stats.unknown }">{{ stats.unknown }}</dd></div>
            </dl>
            <div v-if="!statsLoading && !statsError && stats.total" class="at-chart">
              <a-spin v-if="trendLoading" />
              <a-alert v-else-if="trendError" type="error" :message="trendError" show-icon />
              <EChart v-else :option="chartOption" />
            </div>
            <a-empty v-else-if="(!real || ready) && !statsLoading && !statsError" description="暂无执行记录" />
          </template>
        </section>
        <section class="at-monitor-section">
          <h3 class="at-h3">最近异常</h3>
          <a-spin v-if="real && (!ready || abnormalLoading)" />
          <a-alert v-else-if="abnormalError" type="error" :message="abnormalError" show-icon />
          <a-empty v-else-if="!recentAbnormal.length" description="暂无异常记录" />
          <div v-for="r in recentAbnormal" :key="r.id" class="at-abn" :title="`${r.id} · ${r.at} · ${r.status}`">
            <button type="button" class="ui-text-btn num" @click="emit('openRun', r.id)">{{ r.id }}</button>
            <span class="at-ell">{{ r.at }}</span>
            <span :class="r.status === '失败' ? 'c-error' : 'c-warning'">{{ r.status }}</span>
          </div>
        </section>
      </div>
    </div>
  </a-drawer>
</template>

<style scoped>
.at-runs-page { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 16px 24px 20px; gap: 12px; }
.at-runs-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.at-table-viewport { flex: 1; min-width: 0; min-height: 0; }
.at-monitor { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 32px; }
.at-monitor-section { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.at-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.at-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.at-kv-row { display: grid; grid-template-columns: 100px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.at-kv-row dt { margin: 0; color: var(--text-3); }
.at-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-chart { height: 220px; }
.at-abn { display: grid; grid-template-columns: auto auto 1fr; column-gap: 12px; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); white-space: nowrap; }
.at-ell { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-nw { white-space: nowrap; }
@media (max-width: 900px) {
  .at-kv-grid, .at-monitor { grid-template-columns: minmax(0, 1fr); }
  .at-runs-page { padding: 12px 16px 24px; }
}
</style>
