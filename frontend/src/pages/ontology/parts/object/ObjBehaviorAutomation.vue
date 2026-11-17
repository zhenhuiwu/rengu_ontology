<script setup lang="ts">
import InfoTip from '@/components/InfoTip.vue';
/**
 * 对象类型 · 行为 · 自动化：作用在该对象上的规则（rules.ts，按 objKind）与该对象的事件类型，
 * 下方是这些规则近 7 天的命中（与 规则与自动化 页的命中记录同源）。
 * 规则在“规则与自动化”页维护、走自己的变更单；这里只读汇总。
 * URL：?aupage= 命中列表页码，?aurule= 命中列表按规则筛选。
 */
import { computed, reactive, ref, watch, onScopeDispose } from 'vue';
import { useRoute, useRouter, RouterLink } from 'vue-router';
import ObjRef from '@/components/ObjRef.vue';
import AppPagination from '@/components/AppPagination.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { paginate } from '@/mock/paginate';
import { ACTION_TYPES, EVENT_TYPES, eventTypeById, subscribersOf } from '@/mock/actionEvent';
import { RULE_DEFS, hitsOf, stagedOf, type Hit, type RuleDef } from '@/mock/rules';
import { OBJ_TYPE_KIND, OBJ_TYPE_NAME, SINCE_7D } from '@/mock/lifecycle';
import { useDraftView, draftOf } from '../useDraftView';
import { CHANGE_REQUESTS } from '@/mock/changes';
import { currentApiContext } from '@/api/http';
import { actionContextKey } from '@/api/action';
import { fetchObjectAutomation, fetchAutomationHits, isAutomationReal, type AutomationData } from '@/api/objectAutomation';
import type { RuleDto } from '@/api/dynamic';

const props = defineProps<{ objectId: string; readonly: boolean }>();
const route = useRoute();
const router = useRouter();
const { readonly: histRo, reason } = useDraftView('object', () => props.objectId);

const real = isAutomationReal();
let mounted = true;
onScopeDispose(() => { mounted = false; });
const historyUnsupported = computed(() => real && !!currentApiContext().ver);
const remote = reactive<{ key: string; loading: boolean; error: string; data: AutomationData | null }>({ key: '', loading: false, error: '', data: null });
const loadKey = () => JSON.stringify([actionContextKey(), props.objectId]);
let seq = 0;
async function loadAutomation() {
  const n = ++seq; const key = loadKey();
  Object.assign(remote, { key, loading: false, error: '', data: null });
  if (!mounted || !props.objectId || !real || historyUnsupported.value) return;
  remote.loading = true;
  try { const data = await fetchObjectAutomation(props.objectId); if (mounted && n === seq && key === loadKey()) remote.data = data; }
  catch (e) { if (mounted && n === seq && key === loadKey()) remote.error = e instanceof Error ? e.message : String(e); }
  finally { if (mounted && n === seq && key === loadKey()) remote.loading = false; }
}
watch(loadKey, loadAutomation, { immediate: true, flush: 'sync' });
const data = computed(() => remote.key === loadKey() ? remote.data : null);
const kind = computed(() => real ? props.objectId : OBJ_TYPE_KIND[props.objectId]);
const objName = computed(() => real ? data.value?.objectName ?? props.objectId : OBJ_TYPE_NAME[props.objectId] ?? props.objectId);
const rules = computed(() => real ? data.value?.rules ?? [] : kind.value ? RULE_DEFS.filter((r) => r.objKind === kind.value) : []);
const events = computed(() => real ? data.value?.events ?? [] : EVENT_TYPES.filter((e) => e.object === objName.value));
const hits7 = (id: string) => real ? [] : hitsOf(id).filter((h) => h.at >= SINCE_7D);
const hitCount = (id: string) => real ? data.value?.hitCounts[id] ?? 0 : hits7(id).length;
const actName = (id: string) => real ? data.value?.actionNames[id] ?? id : ACTION_TYPES.find((a) => a.id === id)?.name ?? id;
const subscriberCount = (e: typeof events.value[number]) => real ? data.value?.events.find((x) => x.id === e.id)?.subscriptionCount ?? 0 : subscribersOf(e).length;
const fmt = (n: number) => n.toLocaleString('zh-CN');
/** 规则状态按所在变更单推导：审核中 → 橙色“审核中”，只有草稿 → 灰色“草稿中”，其余用规则自身状态（灰） */
function ruleStatus(r: RuleDef): { text: string; badge: 'warning' | 'default'; cr?: string } {
  if (real) { const text = (r as RuleDto).displayStatus ?? r.status; return { text, badge: text === '审核中' ? 'warning' : 'default', cr: (r as RuleDto).cr ?? undefined }; }
  const d = draftOf('rule', r.id);
  if (!d) return { text: r.status === '变更中' ? '草稿中' : r.status, badge: 'default' };
  const st = CHANGE_REQUESTS.find((c) => c.id === d.id)?.status;
  return st === '审核中' ? { text: '审核中', badge: 'warning', cr: d.id } : { text: '草稿中', badge: 'default', cr: d.id };
}
const pendingOf = (id: string) => real ? data.value?.pending[id] ?? 0 : stagedOf(id).filter((a) => a.status === '待确认').length;
const totals = computed(() => ({
  hits: rules.value.reduce((s, r) => s + hitCount(r.id), 0),
  alerts: rules.value.reduce((s, r) => s + (real ? data.value?.alertCounts[r.id] ?? 0 : hits7(r.id).filter((h) => h.alertId && h.result !== '已去重').length), 0),
  pending: rules.value.reduce((s, r) => s + pendingOf(r.id), 0),
}));

const ruleCols = [
  { title: '规则', key: 'name', width: 200, ellipsis: true },
  { title: '负责人', key: 'owner', width: 72 },
  { title: '状态', key: 'status', width: 84 },
  { title: '触发', key: 'trigger', width: 170, ellipsis: true },
  { title: '条件', key: 'expr', ellipsis: true },
  { title: '输出', key: 'output', width: 56 },
  { title: '自动暂存动作', key: 'stage', width: 130, ellipsis: true },
  { title: '确认人', key: 'confirmer', width: 140, ellipsis: true },
  { title: '近 7 天命中', key: 'hits', width: 96, align: 'right' as const },
];
const evCols = [
  { title: '事件类型', key: 'name', ellipsis: true },
  { title: '来源', key: 'source', width: 140 },
  { title: '订阅', key: 'subs', width: 60, align: 'right' as const },
  { title: '近 7 天', key: 'weekly', width: 90, align: 'right' as const },
];

/* 命中列表 */
const ruleFilter = computed({
  get: () => (rules.value.some((r) => r.id === route.query.aurule) ? (route.query.aurule as string) : '全部'),
  set: (v: string) => router.replace({ query: { ...route.query, aurule: v === '全部' ? undefined : v, aupage: undefined } }),
});
const pq = usePagedQuery({ defaultSize: 10, prefix: 'au', filters: [() => props.objectId] });
const hitRows = computed(() => (ruleFilter.value === '全部' ? rules.value.flatMap((r) => hits7(r.id)) : hits7(ruleFilter.value)).sort((a, b) => b.at.localeCompare(a.at)));
const hitPage = reactive({ items: [] as Hit[], total: 0, error: '' });
let hitSeq = 0, hitScope = '';
async function loadHits() {
  const n = ++hitSeq, key = loadKey();
  const scope = JSON.stringify([key, ruleFilter.value]);
  if (scope !== hitScope) { hitScope = scope; hitPage.items = []; hitPage.total = 0; }
  hitPage.error = '';
  if (!mounted || !real || !props.objectId || historyUnsupported.value) return;
  try {
    const r = await fetchAutomationHits(props.objectId, ruleFilter.value, pq.page.value, pq.size.value);
    if (!mounted || n !== hitSeq || key !== loadKey()) return;
    hitPage.items = r.items; hitPage.total = r.total;
    if (r.page && r.page !== pq.page.value) pq.page.value = r.page;
  } catch (e) { if (mounted && n === hitSeq && key === loadKey()) { hitPage.items = []; hitPage.error = e instanceof Error ? e.message : String(e); } }
}
if (real) watch([loadKey, ruleFilter, pq.page, pq.size], loadHits, { immediate: true, flush: 'sync' });
const paged = computed(() => real ? hitPage : paginate(hitRows.value, { page: pq.page.value, size: pq.size.value }));
const hitCols = [
  { title: '命中时间', key: 'at', width: 170 },
  { title: '规则', key: 'rule', width: 230 },
  { title: '对象', key: 'obj' },
  { title: '值 / 阈值', key: 'value', width: 300, ellipsis: true },
  { title: '结果', key: 'result', width: 110 },
  { title: '告警', key: 'alert', width: 170 },
];
const activeView = ref<'rules' | 'events' | 'hits'>('rules');
const rulePage = ref(1);
const ruleSize = ref(10);
const eventPage = ref(1);
const eventSize = ref(10);
watch(() => props.objectId, () => { rulePage.value = 1; eventPage.value = 1; });
const pagedRules = computed(() => rules.value.slice((rulePage.value - 1) * ruleSize.value, rulePage.value * ruleSize.value));
const pagedEvents = computed(() => events.value.slice((eventPage.value - 1) * eventSize.value, eventPage.value * eventSize.value));
const hitObjKind = (record: unknown) => (record as Hit).objKind;
const hitDims = (record: unknown) => ((record as Hit).dims ?? []).filter((x) => x.objKind !== (record as Hit).objKind);
const ruleName = (id: string) => rules.value.find((r) => r.id === id)?.name ?? id;
const resultBadge = (_s: string) => 'default' as const;
const triggerText = (r: RuleDef) => (r.trigger.kind === '事件' ? `事件 · ${(real ? data.value?.eventNames[r.trigger.eventId!] : eventTypeById(r.trigger.eventId!)?.name) ?? r.trigger.eventId}` : `定时 · ${r.trigger.text}`);
</script>

<template>
  <div class="bu">
    <div v-if="historyUnsupported" class="bu-empty">暂无历史记录</div>
    <div v-else-if="remote.loading" class="bu-empty">加载中…</div>
    <div v-else-if="remote.error" class="bu-empty" role="alert">自动化汇总加载失败：{{ remote.error }} <button type="button" class="ui-text-btn" @click="loadAutomation">重试</button></div>
    <template v-else-if="rules.length || events.length">
      <div class="bu-bar">
        <div class="bu-subtabs" role="tablist" aria-label="自动化视图">
          <button type="button" role="tab" class="bu-subtab" :class="{ active: activeView === 'rules' }" :aria-selected="activeView === 'rules'" @click="activeView = 'rules'">
            <span>自动化规则</span>
            <span class="bu-badge num">{{ rules.length }}</span>
          </button>
          <button type="button" role="tab" class="bu-subtab" :class="{ active: activeView === 'events' }" :aria-selected="activeView === 'events'" @click="activeView = 'events'">
            <span>关联事件类型</span>
            <span class="bu-badge num">{{ events.length }}</span>
          </button>
          <button type="button" role="tab" class="bu-subtab" :class="{ active: activeView === 'hits' }" :aria-selected="activeView === 'hits'" @click="activeView = 'hits'">
            <span>近 7 天命中</span>
            <span v-if="totals.hits" class="bu-badge num">{{ fmt(totals.hits) }}</span>
          </button>
        </div>
        <span class="bu-sp" />
        <template v-if="activeView === 'hits'">
          <InfoTip text="被去重的命中不产生告警" />
          <a-select v-model:value="ruleFilter" size="small" class="bu-sel" :options="[{ value: '全部', label: '全部规则' }, ...rules.map((r) => ({ value: r.id, label: `${r.id} ${r.name}` }))]" />
        </template>
        <template v-else>
          <span class="t-12 c-3">近 7 天命中 <strong class="num">{{ fmt(totals.hits) }}</strong> · 告警 <strong class="num">{{ fmt(totals.alerts) }}</strong> · 待确认 <strong class="num" :class="totals.pending ? 'tl-attention' : ''">{{ totals.pending }}</strong></span>
          <InfoTip :text="`在“规则与自动化”页维护规则${histRo ? `（${reason}）` : ''}`" />
          <RouterLink class="t-13" to="/build/ontology/rules">去规则与自动化</RouterLink>
        </template>
      </div>

      <template v-if="activeView === 'rules'">
        <div class="bu-table-wrap">
          <a-table size="middle" :columns="ruleCols" :data-source="pagedRules" row-key="id" :pagination="false" :locale="{ emptyText: `还没有作用在${objName}上的规则` }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <RouterLink :to="{ path: '/build/ontology/rules', query: { rule: record.id } }" :title="`${record.id} ${record.name} · ${record.level}级`">{{ record.name }}</RouterLink>
              </template>
              <template v-else-if="column.key === 'owner'">{{ record.owner }}</template>
              <template v-else-if="column.key === 'status'"><a-tooltip :title="ruleStatus(record).cr ? `所在变更单 ${ruleStatus(record).cr}` : undefined"><a-badge :status="ruleStatus(record).badge" :text="ruleStatus(record).text" /></a-tooltip></template>
              <template v-else-if="column.key === 'trigger'">
                <RouterLink v-if="record.trigger.kind === '事件'" :to="{ path: '/build/ontology/event-types', query: { event: record.trigger.eventId } }">{{ triggerText(record) }}</RouterLink>
                <span v-else class="c-2">{{ triggerText(record) }}</span>
              </template>
              <template v-else-if="column.key === 'expr'"><span class="c-2 bu-expr" :title="record.expr">{{ record.expr }}</span></template>
              <template v-else-if="column.key === 'output'">{{ record.output }}</template>
              <template v-else-if="column.key === 'stage'">
                <RouterLink v-if="record.autoStage.enabled" :to="{ path: '/build/ontology/action-types', query: { action: record.autoStage.actionTypeId } }">{{ actName(record.autoStage.actionTypeId) }}</RouterLink>
                <span v-else class="c-3">不暂存</span>
              </template>
              <template v-else-if="column.key === 'confirmer'">
                <span v-if="record.autoStage.enabled" class="bu-nowrap">{{ record.autoStage.confirmer }}<template v-if="pendingOf(record.id)"> · <RouterLink :to="{ path: '/use/ops/actions', query: { tab: 'pending' } }"><span class="tl-attention">待确认 {{ pendingOf(record.id) }}</span></RouterLink></template></span>
                <span v-else class="c-3">--</span>
              </template>
              <template v-else-if="column.key === 'hits'"><span class="num">{{ fmt(hitCount(record.id)) }}</span></template>
            </template>
          </a-table>
        </div>
        <div class="bu-foot-pager">
          <AppPagination v-model:page="rulePage" v-model:size="ruleSize" variant="full" :total="rules.length" :default-size="10" unit="条" :empty="false" />
        </div>
      </template>

      <template v-else-if="activeView === 'events'">
        <div class="bu-table-wrap">
          <a-table size="middle" :columns="evCols" :data-source="pagedEvents" row-key="id" :pagination="false" :locale="{ emptyText: `还没有${objName}的事件类型` }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <RouterLink :to="{ path: '/build/ontology/event-types', query: { event: record.id } }" :title="record.api">{{ record.name }}</RouterLink>
              </template>
              <template v-else-if="column.key === 'source'"><span class="c-2">{{ record.source }}{{ record.ruleId ? ` · ${record.ruleId}` : '' }}</span></template>
              <template v-else-if="column.key === 'subs'"><span class="num">{{ subscriberCount(record) }}</span></template>
              <template v-else-if="column.key === 'weekly'"><span class="num">{{ fmt(record.weekly) }}</span></template>
            </template>
          </a-table>
        </div>
        <div class="bu-foot-pager">
          <AppPagination v-model:page="eventPage" v-model:size="eventSize" variant="full" :total="events.length" :default-size="10" unit="个" :empty="false" />
        </div>
      </template>

      <template v-else>
        <div class="bu-table-wrap">
          <a-alert v-if="hitPage.error" type="error" :message="hitPage.error" show-icon class="bu-hit-alert"><template #action><a-button size="small" @click="loadHits">重试</a-button></template></a-alert>
          <a-table size="middle" :columns="hitCols" :data-source="paged.items" row-key="id" :pagination="false" :locale="{ emptyText: rules.length ? '近 7 天没有命中' : `没有作用在${objName}上的规则，不会产生命中` }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'at'"><span class="num">{{ record.at }}</span></template>
              <template v-else-if="column.key === 'rule'"><RouterLink :to="{ path: '/build/ontology/rules', query: { rule: record.ruleId } }">{{ ruleName(record.ruleId) }}</RouterLink></template>
              <template v-else-if="column.key === 'obj'">
                <ObjRef :kind="hitObjKind(record)" :id="record.objId">{{ record.objLabel }}</ObjRef>
                <template v-for="dm in hitDims(record)" :key="`${dm.objKind}:${dm.id}`"><span class="c-3"> · {{ dm.label ?? dm.id }}</span></template>
              </template>
              <template v-else-if="column.key === 'value'"><span :title="`${record.value} / ${record.threshold}`"><span class="num">{{ record.value }}</span><span class="c-3"> / {{ record.threshold }}</span></span></template>
              <template v-else-if="column.key === 'result'"><a-badge :status="resultBadge(record.result)" :text="record.result" /></template>
              <template v-else-if="column.key === 'alert'">
                <RouterLink v-if="record.alertId && record.result !== '已去重'" class="num" :to="{ path: '/use/ops/alerts', query: { alert: record.alertId } }">{{ record.alertId }}</RouterLink>
                <span v-else class="c-3">—</span>
              </template>
            </template>
          </a-table>
        </div>
        <div class="bu-foot-pager">
          <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" variant="full" :total="paged.total" :default-size="pq.defaultSize" :empty="false" />
        </div>
      </template>
    </template>
    <div v-else class="bu-empty">
      <div class="t-14 c-2">还没有作用在{{ objName }}上的规则或事件类型。</div>
      <div class="t-12 c-3">在“规则与自动化”页新建规则、对象选“{{ objName }}”后会出现在这里。</div>
      <RouterLink class="t-14" to="/build/ontology/rules">去规则与自动化</RouterLink>
    </div>
  </div>
</template>

<style scoped>
.bu { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; }
.bu-bar {
  flex: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 20px;
  border-bottom: 1px solid var(--divider-subtle);
}
.bu-subtabs { display: inline-flex; align-items: center; gap: 4px; }
.bu-subtab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 11px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.bu-subtab:hover { background: var(--soft-chip-bg); color: var(--text-1); }
.bu-subtab.active { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.bu-badge {
  display: inline-flex;
  align-items: center;
  height: 16px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--soft-chip-bg);
  color: var(--text-3);
  font-size: 11px;
}
.bu-subtab.active .bu-badge { background: rgba(255, 255, 255, 0.18); color: currentColor; }
.bu-sp { flex: 1; }
.bu-expr { display: -webkit-box; -webkit-line-clamp: 1; -webkit-box-orient: vertical; overflow: hidden; }
.bu-sel { width: 240px; }
.bu-table-wrap { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.bu-hit-alert { margin: 10px 14px 0; }
.bu-foot-pager { flex: none; padding: 4px 20px; border-top: 1px solid var(--divider-subtle); }
.bu-empty { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 40px 20px; }
.bu-nowrap { white-space: nowrap; }
</style>
