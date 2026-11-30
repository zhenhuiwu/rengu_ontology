<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import * as api from '@/api/conditions';
import AppPagination from '@/components/AppPagination.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { usePolling } from '@/composables/usePolling';
import { formatDateTime } from '@/utils/dateTime';

const props = defineProps<{ conditionId?: string; disabled: boolean }>();
const status = ref<api.MaintenanceStatus>(), rows = ref<api.MaintainedFact[]>([]);
const loading = ref(false), saving = ref(false), error = ref('');
const cursors = ref<number[]>([0]), next = ref<number | null>(null), detail = ref<api.MaintainedFact>();
const viewport = ref<HTMLElement | null>(null);
const { size } = useAdaptivePageSize({ container: viewport, rowHeight: 42, rowSelector: '.fact-row', reserve: 44, min: 1, max: 50 });
const labels: Record<string, string> = { true: '已满足', false: '未满足', unknown: '无法核验', conflict: '证据冲突' };
const truthTone = (truth: string): StatusTone => (truth === 'true' ? 'normal' : truth === 'false' ? 'draft' : 'warning');
const states: Record<string, string> = { current: '有效', pending: '等待重算', stale: '已过期', paused: '维护已暂停', blocked: '需要处理', unknown: '证据不足', withdrawn: '已撤回' };
const stateTone = (state: string): StatusTone => (state === 'current' ? 'normal' : ['pending', 'withdrawn'].includes(state) ? 'draft' : 'warning');
const scope = () => JSON.stringify([currentApiContext(), props.conditionId]);
const after = computed(() => cursors.value[cursors.value.length - 1]);
let sequence = 0, alive = true;
async function load() {
  const request = ++sequence, key = scope();
  loading.value = true;
  try {
    const [config, facts] = await Promise.all([api.maintenanceStatus(), props.conditionId
      ? api.maintainedFacts(props.conditionId, after.value, size.value) : Promise.resolve(null)]);
    if (!alive || key !== scope() || request !== sequence) return;
    status.value = config; rows.value = facts?.items ?? []; next.value = facts?.nextAfter ?? null;
    if (detail.value) detail.value = rows.value.find(row => row.id === detail.value?.id);
    error.value = '';
  } catch (cause) {
    if (alive && request === sequence && key === scope()) {
      rows.value = []; next.value = null; detail.value = undefined;
      error.value = cause instanceof Error ? cause.message : '持续维护状态读取失败';
    }
  } finally { if (request === sequence) loading.value = false; }
}
async function toggle() {
  if (props.disabled || saving.value || !status.value?.available) return;
  const key = scope(), enabled = !status.value.enabled;
  saving.value = true;
  try {
    const value = await api.configureMaintenance(enabled, status.value.version);
    if (alive && key === scope()) { status.value = value; await load(); }
  } catch (cause) { if (alive && key === scope()) error.value = cause instanceof Error ? cause.message : '保存失败'; }
  finally { if (alive) saving.value = false; }
}
function previous() { if (cursors.value.length > 1) { cursors.value.pop(); void load(); } }
function following() { if (next.value !== null) { cursors.value.push(next.value); void load(); } }
watch([scope, size], () => { sequence++; cursors.value = [0]; rows.value = []; detail.value = undefined; void load(); }, { immediate: true });
usePolling(
  async () => {
    if (!loading.value && !saving.value) await load();
  },
  {
    intervalMs: 10_000,
    enabled: () => Boolean(status.value?.enabled),
    resetKey: () => `${scope()}:${after.value}:${size.value}`,
  },
);
onBeforeUnmount(() => { alive = false; sequence++; });
</script>

<template>
  <section class="fact-maintenance">
    <header class="fact-toolbar">
      <StatusDot :tone="status?.enabled ? 'normal' : 'draft'" :text="status?.enabled ? '持续维护已启用' : '持续维护未启用'" />
      <div class="fact-actions">
        <a-button :loading="loading" :disabled="saving" @click="load">刷新</a-button>
        <a-button v-if="status?.available" :type="status.enabled ? 'default' : 'primary'" :loading="saving" :disabled="disabled || loading" @click="toggle">{{ status.enabled ? '暂停维护' : '启用持续维护' }}</a-button>
      </div>
    </header>
    <a-alert v-if="status && !status.available" type="info" message="持续事实维护需要完成数据库升级。" show-icon />
    <a-alert v-if="error || status?.error" type="error" :message="error || status?.error" show-icon />
    <a-alert v-if="status?.permissionChanged" type="warning" message="权限已变化，原结论等待重新核验。" show-icon />
    <Disclosure title="维护范围">
      <div class="fact-scope">
        <p>维护当前账号和数据用途下可读取的全部已发布业务条件，后台分批覆盖实际对象。</p>
        <p v-if="status?.enabled">{{ status.scanComplete ? '初始对象目录已遍历，事实状态以各条记录为准。' : '正在分批覆盖条件与对象。' }}</p>
        <p v-if="status?.lastRunAt">最近处理于 {{ formatDateTime(status.lastRunAt) }}</p>
      </div>
    </Disclosure>
    <div ref="viewport" class="fact-viewport paged-scroll">
      <table v-if="rows.length" class="fact-table">
        <thead><tr><th>对象</th><th>结论</th><th>维护状态</th><th class="fact-operation">操作</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id" class="fact-row">
          <td><span class="fact-name" :title="row.objectName || row.objectId">{{ row.objectName || row.objectId }}</span></td>
          <td><StatusDot :tone="truthTone(row.truth)" :text="labels[row.truth] || row.truth" /></td>
          <td><StatusDot :tone="stateTone(row.state)" :text="states[row.state] || row.state" /></td>
          <td><button type="button" class="ui-text-btn" @click="detail = row">查看依据</button></td>
        </tr></tbody>
      </table>
      <a-empty v-else :description="conditionId ? '暂无可展示的维护事实' : '选择业务条件后可查看对应维护事实'" />
    </div>
    <AppPagination variant="cursor" :has-prev="cursors.length > 1" :has-next="next !== null" @prev="previous" @next="following" />
  </section>
  <a-modal :open="!!detail" title="事实依据" :width="'min(720px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :footer="null" @cancel="detail = undefined">
    <template v-if="detail">
      <a-descriptions :column="1" size="small">
        <a-descriptions-item label="对象">{{ detail.objectName || detail.objectId }}</a-descriptions-item>
        <a-descriptions-item label="当前结论">{{ labels[detail.truth] }}</a-descriptions-item>
        <a-descriptions-item v-if="detail.observedAt" label="观察时间">{{ formatDateTime(detail.observedAt) }}</a-descriptions-item>
        <a-descriptions-item v-if="detail.reason" label="处理原因">{{ detail.reason }}</a-descriptions-item>
      </a-descriptions>
      <Disclosure v-if="detail.result" title="推导与来源">
        <pre>{{ JSON.stringify(detail.result, null, 2) }}</pre>
      </Disclosure>
    </template>
  </a-modal>
</template>

<style scoped>
.fact-maintenance { display: flex; flex-direction: column; gap: 16px; flex: 1; min-height: 0; }
.fact-toolbar, .fact-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.fact-toolbar { justify-content: space-between; }
.fact-scope { color: var(--text-3); font-size: var(--font-body); }
.fact-scope p { margin: 4px 0 0; }
.fact-scope p:first-child { margin-top: 0; }
.fact-viewport { flex: 1; min-height: 0; }
.fact-table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: var(--font-body); }
.fact-table th, .fact-table td { text-align: left; border-bottom: 1px solid var(--line-subtle, var(--g4)); height: 42px; padding: 6px 8px; }
.fact-table th { color: var(--text-3); font-weight: 500; }
.fact-name { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fact-operation { width: 88px; }
pre { margin: 0; padding: 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--font-secondary); }
</style>
