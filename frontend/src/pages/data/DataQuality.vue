<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useConfirmStore } from '@/stores/confirm';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { fitColumns } from '@/tableColumns';
import AppPagination from '@/components/AppPagination.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import StatusDot from '@/components/StatusDot.vue';
import { fetchCurrentAfterWrite } from '@/api/static';
import InfoTip from '@/components/InfoTip.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { useDrawer } from '@/composables/useDrawer';
import { useReadonly } from '@/composables/useReadonly';
import { paginate } from '@/mock';
import { DATA_CUTOFF, QUALITY_CHECKS, Q_OBJECT_TYPES, type CheckKind } from '@/mock/quality';
import { currentApiContext } from '@/api/http';
import { isQualityReal, fetchQualityMeta, fetchQualityChecks, fetchQualityRuns, createQualityCheck, updateQualityCheck, retireQualityCheck, runQualityCheck, runAllQualityChecks, type QualityCheck, type QualityRun, type QualityObject, type QualitySummary } from '@/api/quality';

const route = useRoute();
const router = useRouter();
const q = (k: string) => typeof route.query[k] === 'string' ? route.query[k] as string : '';
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const drawer = useDrawer();
const { readonly, reason } = useReadonly();
const real = isQualityReal();
const contextKey = () => JSON.stringify(currentApiContext());
const KINDS: CheckKind[] = ['新鲜度', '记录时效', '空值率', '唯一性', '引用完整性', '格式'];
const typeF = computed({ get: () => q('type') || undefined, set: (v?: string) => setQuery({ type: v || undefined }) });
const kindF = computed({ get: () => q('kind') || undefined, set: (v?: string) => setQuery({ kind: v || undefined }) });
const resultF = computed({ get: () => q('result') || '全部', set: (v: string) => setQuery({ result: v === '全部' ? undefined : v }) });
const tableEl = ref<HTMLElement | null>(null), historyEl = ref<HTMLElement | null>(null);
const pq = usePagedQuery({ defaultSize: 10, filters: [typeF, kindF, resultF], adaptive: { container: tableEl, rowHeight: 64, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 } });
const state = reactive<{ key: string; items: QualityCheck[]; objects: QualityObject[]; total: number; cutoff: string; summary: QualitySummary; error: string; loading: boolean }>({ key: '', items: [], objects: [], total: 0, cutoff: '', summary: { total: 0, passed: 0, failed: 0, unrun: 0, lastRun: '' }, error: '', loading: false });
const metaContext = ref('');
const automaticScheduling = ref(false), schedulingTimezone = ref('');
const checks = computed<QualityCheck[]>(() => real ? state.key === listKey() ? state.items : [] : QUALITY_CHECKS);
const objects = computed<QualityObject[]>(() => real ? metaContext.value === contextKey() ? state.objects : [] : Q_OBJECT_TYPES.map((t) => ({ ...t, kinds: KINDS })));
const dataCutoff = computed(() => real ? state.key === listKey() ? state.cutoff || '—' : '—' : DATA_CUTOFF);
const rows = computed(() => checks.value.filter((c) => (!typeF.value || c.typeKey === typeF.value) && (!kindF.value || c.kind === kindF.value) && (resultF.value === '全部' || c.result === resultF.value)).sort((a, b) => a.result === b.result ? 0 : a.result === '失败' ? -1 : 1));
const paged = computed(() => real ? { items: checks.value, total: state.total } : paginate(rows.value, { page: pq.page.value, size: pq.size.value }));
const failed = computed(() => checks.value.filter((c) => c.result === '失败'));
const failedTypes = computed(() => new Set(failed.value.map((c) => c.typeKey)));
const totalCount = computed(() => real ? state.key === listKey() ? state.summary.total : 0 : checks.value.length);
const passedCount = computed(() => real ? state.key === listKey() ? state.summary.passed : 0 : checks.value.length - failed.value.length);
const failedCount = computed(() => real ? state.key === listKey() ? state.summary.failed : 0 : failed.value.length);
const passRate = computed(() => totalCount.value ? (passedCount.value / totalCount.value * 100).toFixed(1) : '—');
const lastRun = computed(() => real ? state.key === listKey() ? state.summary.lastRun : '' : checks.value.reduce((m, c) => c.lastRun > m ? c.lastRun : m, ''));
const listKey = () => JSON.stringify([contextKey(), typeF.value, kindF.value, resultF.value, pq.page.value, pq.size.value]);
let listSeq = 0;
const errorText = (e: unknown) => e instanceof Error ? e.message : String(e);
async function loadList() {
  const seq = ++listSeq; const key = listKey(); const context = contextKey();
  if (!real) return;
  if (metaContext.value !== context) Object.assign(state, { total: 0, cutoff: '', summary: { total: 0, passed: 0, failed: 0, unrun: 0, lastRun: '' } });
  Object.assign(state, { key, items: [], error: '', loading: true });
  try {
    const [meta, result] = await Promise.all([fetchQualityMeta(), fetchQualityChecks({ typeKey: typeF.value, kind: kindF.value, result: resultF.value, page: pq.page.value, size: pq.size.value })]);
    if (seq !== listSeq || key !== listKey() || context !== contextKey()) return;
    metaContext.value = context;
    automaticScheduling.value = meta.automaticScheduling; schedulingTimezone.value = meta.schedulingTimezone;
    Object.assign(state, { objects: meta.objects, items: result.items, total: result.total, cutoff: result.dataCutoff, summary: result.summary });
  } catch (e) { if (seq === listSeq && key === listKey()) state.error = errorText(e); }
  finally { if (seq === listSeq && key === listKey()) state.loading = false; }
}
const cols = fitColumns([
  { title: '编号', dataIndex: 'id', key: 'id', width: 116 }, { title: '对象类型', key: 'type', width: 118 },
  { title: '检查', dataIndex: 'kind', key: 'kind', width: 86 }, { title: '规则', dataIndex: 'rule', key: 'rule', width: 156, ellipsis: true },
  { title: '阈值', dataIndex: 'threshold', key: 'threshold', width: 96 }, { title: '最近结果', key: 'actual', width: 196, ellipsis: true },
  { title: '结果', key: 'result', width: 82 },
  ...(real ? [{ title: '调度', key: 'schedule', width: 118 }, { title: '下次运行', key: 'nextRun', width: 132 }, { title: '定义状态', key: 'definition', width: 110 }] : []),
  { title: '最近运行', key: 'lastRun', width: 112 },
  ...(real ? [{ title: '操作', key: 'edit', width: 108 }] : []),
]).map(column => ({ ...column, ellipsis: true }));
const selected = computed(() => q('check') ? checks.value.find((c) => c.id === q('check')) : rows.value[0]);
const hpage = ref(1);
const { size: historySize } = useAdaptivePageSize({ container: historyEl, rowHeight: 36, rowSelector: '.dq-hrow', reserve: 0, min: 1, max: 50, onSizeChange: () => { hpage.value = 1; } });
const history = reactive<{ key: string; items: QualityRun[]; total: number; error: string }>({ key: '', items: [], total: 0, error: '' });
const historyKey = () => JSON.stringify([contextKey(), selected.value?.id, hpage.value, historySize.value]);
const hist = computed(() => real ? history.key === historyKey() ? history : { items: [], total: 0 } : paginate(selected.value?.history ?? [], { page: hpage.value, size: historySize.value }));
const histFails = computed(() => hist.value.items.filter((r) => r.result === '失败').length);
let histSeq = 0; const historyScope = ref('');
async function loadHistory() {
  const seq = ++histSeq; const key = historyKey(); const id = selected.value?.id;
  if (!real) return;
  const scope = JSON.stringify([contextKey(), id]);
  Object.assign(history, { key, items: [], total: historyScope.value === scope ? history.total : 0, error: '' });
  historyScope.value = scope;
  if (!id || selected.value?.hasPublished === false) return;
  try { const r = await fetchQualityRuns(id, hpage.value, historySize.value); if (seq === histSeq && key === historyKey()) Object.assign(history, r); }
  catch (e) { if (seq === histSeq && key === historyKey()) history.error = errorText(e); }
}
watch(() => selected.value?.id, () => { hpage.value = 1; });
watch(listKey, loadList, { immediate: true });
watch(historyKey, loadHistory, { immediate: true });
const tl = (r: string) => r === '失败' ? 'tl-failed' : 'tl-normal';
const openType = (key: string) => drawer.open('object-type', key);
const rowProps = (c: QualityCheck) => ({ class: c.id === selected.value?.id ? 'dq-row-on' : '', onClick: () => setQuery({ check: c.id }) });
const busy = ref(false);
let mutationSeq = 0;
async function runNow(all = false) {
  if (readonly.value || busy.value) return;
  if (!real) { message.success('演示：已提交检查'); return; }
  if (!all && (!selected.value || selected.value.retired || selected.value.hasPublished === false)) return;
  const context = contextKey(), mutation = ++mutationSeq; const current = () => mutation === mutationSeq && context === contextKey(); busy.value = true;
  try {
    const result = all ? await runAllQualityChecks() : await runQualityCheck(selected.value!.id);
    if (!current()) return;
    if (!result.completed) throw new Error('运行尚未完成');
    message.success('检查已完成'); await loadList(); await loadHistory();
  } catch (e) { if (current()) message.error(errorText(e)); }
  finally { if (current()) busy.value = false; }
}
const dqConfirm = useConfirmStore(); const ncOpen = ref(false);
const editingCheck = ref<QualityCheck>();
const retiring = ref(false);
const ncBlank = () => ({ name: '', obj: objects.value.find((o) => o.kinds.length)?.key ?? '', kind: '新鲜度' as CheckKind, field: '', formatRule: '非空白', threshold: '', schedule: real ? '手动' : '每天 23:30' });
const nc = reactive(ncBlank()); const ncBase = ref('');
const availableKinds = computed(() => objects.value.find((o) => o.key === nc.obj)?.kinds ?? []);
const availableFields = computed(() => { const obj = objects.value.find((o) => o.key === nc.obj); return obj?.fieldsByKind?.[nc.kind] ?? obj?.fields ?? []; });
watch(() => nc.obj, () => { nc.field = ''; if (!availableKinds.value.includes(nc.kind)) nc.kind = availableKinds.value[0] ?? '新鲜度'; });
watch(contextKey, () => { ncOpen.value = false; editingCheck.value = undefined; ++mutationSeq; busy.value = false; Object.assign(nc, ncBlank()); ncBase.value = JSON.stringify(nc); });
const ncDirty = computed(() => ncOpen.value && JSON.stringify(nc) !== ncBase.value); useUnsavedGuard(ncDirty);
function openNew() { if (readonly.value) return; editingCheck.value = undefined; retiring.value = false; Object.assign(nc, ncBlank()); if (!availableKinds.value.includes(nc.kind)) nc.kind = availableKinds.value[0] ?? '新鲜度'; ncBase.value = JSON.stringify(nc); ncOpen.value = true; }
async function closeNew() { if (busy.value) return; if (ncDirty.value && !(await confirmDiscard())) return; ncOpen.value = false; }
const ncOk = computed(() => !!nc.name.trim() && !!nc.obj && !!nc.threshold.trim() && availableKinds.value.includes(nc.kind) && (!availableFields.value.length || availableFields.value.includes(nc.field)));
function openEdit(check: QualityCheck) {
  if (readonly.value || busy.value || check.retired || check.pending && check.pending.status !== '草稿') return;
  editingCheck.value = check; retiring.value = false;
  const value = check.pending?.definition ?? check;
  Object.assign(nc, { name: value.name ?? '', obj: value.typeKey, kind: value.kind, field: value.field ?? '', formatRule: value.formatRule ?? '非空白', threshold: value.threshold, schedule: value.schedule ?? '手动' });
  ncBase.value = JSON.stringify(nc); ncOpen.value = true;
}
watch(() => [q('form'), selected.value?.id, selected.value?.pending?.lockVersion], () => {
  if (real && q('form') === 'edit' && selected.value?.id === q('check') && !ncOpen.value) { openEdit(selected.value); void setQuery({ form: undefined }); }
});
async function saveNew() {
  if (readonly.value || !ncOk.value || busy.value) return;
  const context = contextKey(), mutation = mutationSeq;
  const ok = await dqConfirm.ask({ title: editingCheck.value ? '保存检查定义' : '新建检查', target: nc.name.trim(), okText: '保存', fields: [{ label: '对象', value: objects.value.find((t) => t.key === nc.obj)?.name ?? nc.obj }, { label: '规则类型', value: nc.kind }, { label: '阈值', value: nc.threshold }, { label: '调度', value: nc.schedule }], impact: real ? '保存后检查定义立即生效，历史运行记录保留。' : '演示新建质量检查' });
  if (!ok || readonly.value || context !== contextKey() || mutation !== mutationSeq) return;
  if (!real) { ncBase.value = JSON.stringify(nc); ncOpen.value = false; message.success('已保存检查定义'); return; }
  retiring.value = false;
  await saveDefinition();
}
async function deleteCheck(check: QualityCheck) {
  if (!real || readonly.value || busy.value || check.retired || check.hasPublished === false || check.pending && check.pending.status !== '草稿') return;
  const context = contextKey(), mutation = mutationSeq;
  const ok = await dqConfirm.ask({ title: '删除质量检查', target: check.name ?? check.id, okText: '删除', impact: '检查立即退休，已保存的运行历史保留。' });
  if (!ok || readonly.value || context !== contextKey() || mutation !== mutationSeq) return;
  editingCheck.value = check; retiring.value = true;
  Object.assign(nc, { name: check.name ?? '', obj: check.typeKey, kind: check.kind, threshold: check.threshold, schedule: check.schedule ?? '手动' });
  await saveDefinition();
}
async function saveDefinition() {
  if (!real || readonly.value || busy.value || (!retiring.value && !ncOk.value)) return;
  const context = contextKey(), selectedCheck = editingCheck.value, mutation = ++mutationSeq;
  const current = () => mutation === mutationSeq && context === contextKey();
  busy.value = true;
  try {
    const { lockVersion } = await fetchCurrentAfterWrite();
    if (!current() || readonly.value) return;
    const options = { lockVersion };
    const value = { name: nc.name.trim(), typeKey: nc.obj, kind: nc.kind, field: nc.field || null, formatRule: nc.kind === '格式' ? nc.formatRule : null, threshold: nc.threshold, schedule: nc.schedule, ...options };
    await (retiring.value ? retireQualityCheck(selectedCheck!.id, options) : selectedCheck ? updateQualityCheck(selectedCheck.id, value) : createQualityCheck(value));
    if (!current()) return;
    ncOpen.value = false; editingCheck.value = undefined;
    ncBase.value = JSON.stringify(nc); message.success('检查定义已保存并生效'); await loadList();
  } catch (e) { if (current()) message.error(errorText(e)); }
    finally { if (current()) busy.value = false; }
}
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-space wrap>
      <a-tooltip :title="reason"><a-button :disabled="readonly || busy" @click="openNew">新建检查</a-button></a-tooltip>
      <a-tooltip :title="reason"><a-button type="primary" :disabled="readonly || busy || (real && !totalCount)" @click="runNow(true)">全部运行</a-button></a-tooltip>
    </a-space>
  </Teleport>
  <a-drawer :open="ncOpen && !readonly" :width="'min(480px, 100vw)'" :title="editingCheck ? '编辑检查' : '新建检查'" :closable="!busy" :mask-closable="!busy" :keyboard="!busy" @close="closeNew">
    <a-form layout="vertical" :model="nc">
      <a-form-item label="名称" required><a-input v-model:value="nc.name" placeholder="如：订单 · 新鲜度" /></a-form-item>
      <a-form-item label="对象" required><a-select v-model:value="nc.obj" :options="objects.map((t) => ({ value: t.key, label: `${t.name}${t.kinds.length ? '' : '（不可用）'}`, disabled: !t.kinds.length }))" /></a-form-item>
      <a-form-item label="规则类型"><a-radio-group v-model:value="nc.kind" :options="KINDS.map((v) => ({ value: v, label: v, disabled: !availableKinds.includes(v) }))" /></a-form-item>
      <div v-if="nc.kind === '记录时效'" class="t-12 c-3">逐行统计超过时限及时间为空的记录；任一存在则失败。</div>
      <a-form-item v-if="availableFields.length" label="受控字段" required><a-select v-model:value="nc.field" :options="availableFields.map(value => ({ value, label: value }))" /></a-form-item>
      <a-form-item v-if="nc.kind === '格式'" label="格式规则" extra="空值不计入不合格；邮箱仅检查基本结构"><a-select v-model:value="nc.formatRule" :options="[{ value: '非空白', label: '非空白' }, { value: '整数', label: '非负整数字符串' }, { value: '邮箱', label: '邮箱基本结构' }]" /></a-form-item>
      <a-form-item label="阈值" required extra="格式：≤ 2 小时、≤ 1%、重复 0 条、找不到 0 条、不合格 0 条"><a-input v-model:value="nc.threshold" /></a-form-item>
      <a-form-item label="调度" :extra="real ? `保存后启用（${schedulingTimezone || '业务时区'}）；错过的时段只合并检查当前数据，不补造历史结果。` : undefined"><a-select :disabled="busy || (real && !automaticScheduling)" v-model:value="nc.schedule" :options="['手动', '每 2 小时', '每天 23:30', '每周一 06:00'].map((v) => ({ value: v, label: v }))" /></a-form-item>
    </a-form>
    <template #footer>
      <div class="ui-drawer-foot">
        <a-button :disabled="busy" @click="closeNew">取消</a-button>
        <a-button type="primary" :disabled="!ncOk || busy" @click="saveNew">{{ real ? '保存并生效' : '新建' }}</a-button>
      </div>
    </template>
  </a-drawer>

  <CatalogPage title="数据质量">
    <template #filters>
      <a-select v-model:value="typeF" allow-clear placeholder="对象类型" class="dq-sel" :options="objects.map((t) => ({ value: t.key, label: `${t.name}${t.kinds.length ? '' : '（不可用）'}`, disabled: !t.kinds.length }))" />
      <a-select v-model:value="kindF" allow-clear placeholder="检查类型" class="dq-sel" :options="KINDS.map((k) => ({ value: k, label: k }))" />
      <a-radio-group v-model:value="resultF" button-style="solid">
        <a-radio-button v-for="k in ['全部', '通过', '失败']" :key="k" :value="k">{{ k }}</a-radio-button>
      </a-radio-group>
    </template>

    <div class="dq-cat-body">
      <div v-if="state.error" class="dq-alert" role="alert">加载失败：{{ state.error }} <button type="button" class="ui-text-btn" @click="loadList">重试</button></div>
      <div class="dq-summary-bar">
        <span class="dq-stat">{{ real ? '生效检查项' : '检查项' }} <strong class="num">{{ totalCount }}</strong><InfoTip v-if="!real" :text="`覆盖 ${objects.length} 个对象类型`" /></span>
        <span class="dq-stat">通过 <strong class="num">{{ passedCount }}</strong><span class="c-3 num">（{{ passRate }}{{ totalCount ? '%' : '' }}）</span></span>
        <span class="dq-stat">失败 <strong class="num tl-failed">{{ failedCount }}</strong><InfoTip :text="`${real ? '本页' : ''}涉及 ${failedTypes.size} 个对象类型`" /></span>
        <span class="dq-stat dq-stat-meta">检测数据快照 {{ dataCutoff }} · 最近运行 {{ lastRun || '—' }}</span>
      </div>
      <div ref="tableEl" class="dq-table" :class="{ 'paged-scroll': pq.overflow.value }">
        <a-table size="small" row-key="id" :loading="state.loading" :columns="cols" :data-source="paged.items" :pagination="false" :custom-row="rowProps" table-layout="fixed">
          <template #bodyCell="{ column, record }">
            <span v-if="real && column.key === 'schedule'" class="dq-ellip" :title="`${record.schedule} · ${record.scheduleStatus}`">{{ record.schedule }} · {{ record.scheduleStatus }}</span>
            <template v-else-if="real && column.key === 'nextRun'">
              <span v-if="record.scheduleError" class="t-12 tl-attention dq-ellip" :title="record.scheduleError">{{ record.scheduleError }}</span>
              <span v-else class="t-12 c-3 num dq-ellip" :title="record.nextRun || undefined">{{ record.nextRun || '—' }}</span>
            </template>
            <template v-else-if="real && column.key === 'definition'">
              <span v-if="record.retired" class="c-3">已退休</span>
              <router-link v-else-if="record.pending" :to="`/build/ontology/releases?cr=${record.pending.crId}`" @click.stop>{{ record.pending.retire ? '删除草稿' : record.pending.status }} · {{ record.pending.crId }}</router-link>
              <span v-else>已发布</span>
            </template>
            <a-space v-else-if="real && column.key === 'edit'" @click.stop>
              <a-button type="link" size="small" :disabled="readonly || busy || record.retired || !!record.pending && record.pending.status !== '草稿'" @click="openEdit(record)">编辑</a-button>
              <a-button type="link" size="small" :disabled="readonly || busy || record.retired || record.hasPublished === false || !!record.pending && record.pending.status !== '草稿'" @click="deleteCheck(record)">删除</a-button>
            </a-space>
            <span v-else-if="column.key === 'type'">
              <button v-if="record.result === '失败'" type="button" class="ui-text-btn dq-ellip" :title="record.typeName" @click.stop="openType(record.typeKey)">{{ record.typeName }}</button>
              <span v-else class="c-1 dq-ellip" :title="record.typeName">{{ record.typeName }}</span>
            </span>
            <a-tooltip v-else-if="column.key === 'actual'" :title="record.actual"><span :class="record.result === '失败' ? 'tl-failed' : 'c-2'">{{ record.actual }}</span></a-tooltip>
            <StatusDot v-else-if="column.key === 'result'" :tone="record.result === '失败' ? 'error' : 'normal'" :text="record.result" />
            <span v-else-if="column.key === 'lastRun'" class="num c-2">{{ record.lastRun.slice(5) }}</span>
          </template>
        </a-table>
      </div>
    </div>

    <template #footer>
      <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" variant="full" :total="paged.total" :default-size="pq.defaultSize" :empty="false" unit="项" />
    </template>
  </CatalogPage>

  <a-drawer :open="!!q('check')" title="检查运行记录" :width="'min(560px, 100vw)'" :body-style="{ display: 'flex', flexDirection: 'column', minHeight: 0, padding: 0 }" @close="setQuery({ check: undefined })">
    <div v-if="selected" class="dq-right">
      <div class="panel-head">
        <span class="t-16 fw-600">运行历史</span>
        <a-tooltip :title="reason"><a-button size="small" :disabled="readonly || busy || selected.retired || selected.hasPublished === false" @click="runNow(false)">立即运行</a-button></a-tooltip>
      </div>
      <div class="dq-hhead">
        <div class="dq-htitle">
          <span class="num c-3 t-12">{{ selected.id }}</span>
          <button v-if="selected.result === '失败'" type="button" class="ui-text-btn t-14 fw-600" @click="openType(selected.typeKey)">{{ selected.typeName }}</button>
          <span v-else class="t-14 fw-600 c-1">{{ selected.typeName }}</span>
          <span class="t-14 fw-600 c-1">· {{ selected.kind }}</span>
          <StatusDot :tone="selected.result === '失败' ? 'error' : 'normal'" :text="selected.result" />
          <InfoTip :text="`规则：${selected.rule} · 阈值 ${selected.threshold}${selected.note ? '。说明：' + selected.note : ''}。当前页运行记录失败 ${histFails} 次${selected.failSince ? '，自 ' + selected.failSince + ' 起持续失败' : ''}`" />
          <span class="t-14 c-2 dq-hfail">本页失败 <span class="num">{{ histFails }}</span> 次</span>
        </div>
      </div>
      <div v-if="history.error" role="alert">历史加载失败：{{ history.error }}</div>
      <div ref="historyEl" class="dq-hist">
        <div v-for="r in hist.items" :key="r.id ?? r.time" class="dq-hrow">
          <span class="num c-2 dq-htime">{{ r.time }}</span>
          <a-tooltip v-if="r.trigger === 'scheduled'" :title="`计划时点：${r.scheduledAt ?? '—'}`"><span class="t-12 c-3">定时</span></a-tooltip>
          <StatusDot class="dq-hres" :tone="r.result === '失败' ? 'error' : 'normal'" :text="r.result" />
          <a-tooltip :title="r.actual"><span class="dq-ellip" :class="r.result === '失败' ? 'tl-failed' : 'c-2'">{{ r.actual }}</span></a-tooltip>
          <span class="num c-3 dq-hms">{{ (r.ms / 1000).toFixed(1) }} 秒</span>
        </div>
      </div>
      <AppPagination v-model:page="hpage" variant="simple" :total="hist.total" :size="historySize" :empty="false" unit="次运行" class="dq-pager" />
    </div>
    <a-empty v-else description="该检查不在当前页，请重新选择" />
  </a-drawer>
</template>

<style scoped>
.dq-cat-body { height: 100%; flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.dq-alert { padding: 8px 24px 0; flex: none; }
.dq-summary-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 20px; padding: 10px 24px; border-bottom: 1px solid var(--divider-subtle); font-size: var(--font-secondary); color: var(--text-2); flex: none; }
.dq-stat { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.dq-stat strong { color: var(--text-1); font-weight: 600; }
.dq-stat strong.tl-failed { color: var(--error); }
.dq-stat-meta { margin-left: auto; color: var(--text-3); }
.dq-hfail { margin-left: auto; }
.dq-right { display: flex; flex-direction: column; width: 100%; flex: 1; min-width: 0; min-height: 0; }
.dq-sel { width: 160px; }
.dq-table { flex: 1; min-width: 0; min-height: 0; max-width: 100%; overflow: auto; padding: 8px 16px 0; }
.dq-table :deep(.ant-table-row) { cursor: pointer; }
.dq-table :deep(.ant-table-cell) { white-space: nowrap; }
.dq-table :deep(.dq-row-on > td) { background: var(--brand-bg) !important; }
.dq-pager { padding: 6px 16px 8px; }
.dq-hhead { padding: 0 16px 10px; border-bottom: var(--border); display: flex; flex-direction: column; gap: 4px; flex: none; }
.dq-htitle { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.dq-hist { flex: 1; min-height: 0; overflow: auto; }
.dq-hrow { display: flex; align-items: center; gap: 12px; padding: 0 16px; height: 36px; border-bottom: var(--border); }
.dq-htime { flex: none; width: 128px; }
.dq-hres { flex: none; width: 52px; }
.dq-hms { flex: none; margin-left: auto; }
.dq-ellip { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
@media (max-width: 1100px) {
  .dq-stat-meta { margin-left: 0; }
  .dq-sel { width: min(160px, 100%); }
}
</style>
