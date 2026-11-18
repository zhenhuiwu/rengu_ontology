<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import * as office from '@/api/office';
import GoalDetail from '@/pages/qa/components/GoalDetail.vue';
import { goalModeLabel, goalStatus } from '@/pages/qa/goalPresentation';
import { cancelReadTask, pauseReadTask, resumeReadTask } from '@/api/qaTasks';
import { currentApiContext, isApiError } from '@/api/http';
import { useAuthStore } from '@/stores/auth';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useAppStore } from '@/stores/app';
import Disclosure from '@/components/Disclosure.vue';

const route = useRoute(), router = useRouter(), auth = useAuthStore(), app = useAppStore();
const { readonly } = useReadonly();
const installed = ref(false), canWrite = ref(false), loading = ref(false), busy = ref(false), error = ref('');
const loadError = ref('');
const runtime = ref<office.Runtime | null>(null);
const assets = ref<office.Asset[]>([]), assetTotal = ref(0), assetPage = ref(1), keyword = ref(''), archived = ref(false);
const tickets = ref<office.Ticket[]>([]), ticketTotal = ref(0), ticketPage = ref(1);
const runs = ref<office.Run[]>([]), runTotal = ref(0), runPage = ref(1), selected = ref<office.Run | null>(null);
const activeTab = ref('tickets'), goalOpen = ref(false), goalBaseline = ref('');
const selectedTicketId = ref('');
const detailTicket = computed(() => tickets.value.find(ticket => ticket.id === selectedTicketId.value));
const goalAssetChoices = ref<office.Asset[]>([]), goalAssetsLoading = ref(false), goalAssetsQuery = ref(''), goalAssetsPage = ref(1), goalAssetsTotal = ref(0);
const people = ref<{ id: string; name: string }[]>([]), peopleTotal = ref(0), peoplePage = ref(1), peopleQuery = ref('');
const goal = reactive<office.GoalInput>({ goal: '', mode: 'plan', assetIds: [], outcome: 'closed' });
const assetOpen = ref(false), edited = ref<office.Asset | null>(null);
const assetForm = reactive<office.AssetInput>({ name: '', kind: 'printer', location: '', health: 'unknown', note: '', archived: false });
const feedbackTicket = ref<office.Ticket | null>(null), feedbackOperation = ref('report_repair'), feedbackText = ref('');
const answer = ref(''), assetBaseline = ref('');
const guard = useUnsavedGuard(computed(() => assetOpen.value && JSON.stringify(assetForm) !== assetBaseline.value
  || !!feedbackTicket.value && !!feedbackText.value
  || goalOpen.value && !pending.value && JSON.stringify(goal) !== goalBaseline.value));
type Pending = { kind: 'goal'; key: string; body: office.GoalInput } | { kind: 'asset'; key: string; body: office.AssetInput }
  | { kind: 'feedback'; key: string; ticket: office.Ticket; operation: string; report: string };
const pending = ref<Pending | null>(null), storageReady = ref(false);
let epoch = 0, alive = true, listSeq = 0, memberSeq = 0, goalAssetSeq = 0, timer: ReturnType<typeof setTimeout> | undefined;
const context = () => JSON.stringify([currentApiContext(), auth.user?.code]);
const key = () => `rg.office.pending.${context()}`;
const err = (e: unknown) => e instanceof Error ? e.message : String(e);
const labels: Record<string, string> = { printer: '打印机', laptop: '办公电脑', projector: '投影仪', meeting_panel: '会议屏',
  low: '低', normal: '普通', high: '高', open: '待指派', assigned: '已指派', in_progress: '维修中',
  awaiting_acceptance: '待人工验收', verified: '验收通过', closed: '已关闭', cancelled: '已取消',
  planning: '正在准备处理', plan_ready: '等待审批', executing: '正在执行', waiting_feedback: '等待维修与验收',
  clarifying: '等待补充信息', verifying: '正在核验结果', achieved: '目标已达成', blocked: '受阻', failed: '失败', paused: '已暂停',
  open_ticket: '建立工单', assign_ticket: '指派维修人', raise_priority: '提高优先级', close_ticket: '验收后关单',
  start_repair: '开始维修', report_repair: '提交维修结果', accept_repair: '验收通过', reject_repair: '验收未通过', cancel_ticket: '取消工单' };
const person = (id?: string) => people.value.find(p => p.id === id)?.name
  || selected.value?.officeGoal?.memberSearches?.flatMap(s => s.items).find(p => p.id === id)?.name || id || '未指派';
const assetName = (id: string) => assets.value.find(a => a.id === id)?.name || id;
const dependencyNames = (step: office.PlanStep) => step.dependsOn.map(id => {
  const dependency = selected.value?.officeGoal?.plan?.steps.find(s => s.id === id);
  return dependency ? `${labels[dependency.operation]} · ${assetName(dependency.assetId)}` : id;
}).join('、');
const blocked = computed(() => readonly.value || busy.value || !!pending.value || !storageReady.value);
const runState = (run: office.Run) => run.goalRuntime ? goalStatus(run) : run.evidenceUnavailable ? '当前不可核验' : run.state === 'queued' ? '等待后台处理' : labels[['blocked', 'failed', 'cancelled', 'paused', 'budget_exhausted'].includes(run.state) ? run.state : run.officeGoal?.stage ?? ''] || run.state;
function remember(value: Pending | null) {
  if (value) sessionStorage.setItem(key(), JSON.stringify(value)); else sessionStorage.removeItem(key());
  pending.value = value;
}
function poll() {
  if (timer) clearTimeout(timer);
  if (!alive || !installed.value) return;
  const active = selected.value && (['queued', 'running', 'waiting_action'].includes(selected.value.state)
    || selected.value.officeGoal && selected.value.state==='waiting_input'
      && !['plan_ready','clarifying'].includes(selected.value.officeGoal.stage));
  timer = setTimeout(() => { void refresh(); }, active ? 4000 : 20000);
}
function selectRun(run: office.Run) { ++listSeq; selected.value = run; void refresh(); }
async function refresh() {
  const revision = epoch, seq = ++listSeq;
  if (readonly.value && !installed.value) return;
  loading.value = true;
  try {
    const state = await office.status();
    if (!alive || revision !== epoch || seq !== listSeq) return;
    installed.value = state.installed; canWrite.value = state.canWrite;
    runtime.value = state.runtime ?? null;
    if (!state.installed) { loadError.value = ''; return; }
    const [a, t, r, current] = await Promise.all([office.assets(keyword.value, assetPage.value, archived.value),
      office.tickets(ticketPage.value), office.goals(runPage.value), selected.value ? office.goal(selected.value.id) : Promise.resolve(null)]);
    if (!alive || revision !== epoch || seq !== listSeq) return;
    assets.value = a.items; assetTotal.value = a.total; tickets.value = t.items; ticketTotal.value = t.total;
    runs.value = r.items; runTotal.value = r.total;
    if (current) selected.value = current;
    loadError.value = '';
    if (!people.value.length) await loadPeople('');
  } catch (e) { if (alive && revision === epoch && seq === listSeq) { loadError.value = err(e); runtime.value = null; } }
  finally { if (alive && revision === epoch && seq === listSeq) { loading.value = false; poll(); } }
}
async function loadPeople(q: string, page = 1) {
  const revision = epoch, seq = ++memberSeq;
  try {
    const result = await office.members(q, page);
    if (!alive || revision !== epoch || seq !== memberSeq) return;
    people.value = page === 1 ? result.items : [...people.value, ...result.items];
    peopleTotal.value = result.total; peoplePage.value = page; peopleQuery.value = q;
  } catch (e) { if (alive && revision === epoch && seq === memberSeq) error.value = err(e); }
}
async function installApplication() {
  if (blocked.value) return;
  const revision = epoch; busy.value = true; error.value = '';
  try {
    await office.install(Number(currentApiContext().ontologyId));
    if (alive && revision === epoch) await refresh();
  } catch (e) { if (alive && revision === epoch) error.value = err(e); }
  finally { if (alive && revision === epoch) busy.value = false; }
}
async function sendPending() {
  const request = pending.value, revision = epoch;
  if (!request || busy.value || readonly.value) return;
  busy.value = true; error.value = '';
  try {
    let result: office.Run | null = null;
    if (request.kind === 'goal') result = await office.createGoal(request.body, request.key);
    else if (request.kind === 'asset') await office.addAsset(request.body, request.key);
    else {
      const receipt = await office.feedback(request.ticket, request.operation, request.report, request.key);
      const confirmed = await office.receipt(receipt.runId);
      if (confirmed.status !== 'succeeded') throw new Error('原操作尚未取得成功回执，请继续核对');
    }
    if (!alive || revision !== epoch) return;
    remember(null); assetOpen.value = false; feedbackTicket.value = null; feedbackText.value = '';
    if (result) { selected.value = result; goal.goal = ''; goalOpen.value = false; activeTab.value = 'runs'; }
    await refresh();
  } catch (e) {
    if (alive && revision === epoch) {
      error.value = err(e);
      if (isApiError(e) && [400, 401, 403, 404, 409, 422].includes(e.status)) remember(null);
    }
  } finally { if (alive && revision === epoch) busy.value = false; }
}
async function startGoal() {
  if (blocked.value || !goal.goal.trim() || !goal.assetIds.length) return;
  try { remember({ kind: 'goal', key: crypto.randomUUID(), body: { ...goal, assetIds: [...goal.assetIds], goal: goal.goal.trim() } }); await sendPending(); }
  catch (e) { error.value = err(e); }
}
function openAsset(asset?: office.Asset) {
  if (blocked.value || !canWrite.value) return;
  edited.value = asset || null;
  Object.assign(assetForm, asset ? { name: asset.name, kind: asset.kind, location: asset.location, health: asset.health, note: asset.note, archived: asset.archived }
    : { name: '', kind: 'printer', location: '', health: 'unknown', note: '', archived: false });
  assetBaseline.value = JSON.stringify(assetForm); assetOpen.value = true;
}
function openTicket(ticket: office.Ticket) { selectedTicketId.value = ticket.id; }
function openGoalComposer() {
  if (blocked.value) return;
  goalBaseline.value = JSON.stringify(goal);
  goalOpen.value = true;
  void loadGoalAssets('');
}
function closeGoalComposer() {
  const revision = epoch;
  if (!busy.value) void guard(() => {
    if (revision!==epoch) return;
    if (!pending.value) { const previous=JSON.parse(goalBaseline.value); Object.assign(goal,previous,{preferredAssignee:previous.preferredAssignee}); }
    goalOpen.value=false;
  });
}
async function loadGoalAssets(q: string, page=1) {
  const revision=epoch, seq=++goalAssetSeq;
  goalAssetsLoading.value=true;
  try {
    const result=await office.assets(q,page,false);
    if (!alive || revision!==epoch || seq!==goalAssetSeq) return;
    const retained=goalAssetChoices.value.filter(asset=>goal.assetIds.includes(asset.id));
    const rows=page===1 ? [...retained,...result.items] : [...goalAssetChoices.value,...result.items];
    goalAssetChoices.value=[...new Map(rows.map(asset=>[asset.id,asset])).values()];
    goalAssetsQuery.value=q;goalAssetsPage.value=page;goalAssetsTotal.value=result.total;
  } catch(e) { if (alive && revision===epoch && seq===goalAssetSeq) error.value=err(e); }
  finally { if (alive && revision===epoch && seq===goalAssetSeq) goalAssetsLoading.value=false; }
}
function closeAsset() { const revision = epoch; if (!busy.value) void guard(() => { if (revision === epoch) assetOpen.value = false; }); }
function closeFeedback() { const revision = epoch; if (!busy.value) void guard(() => { if (revision === epoch) { feedbackTicket.value = null; feedbackText.value = ''; } }); }
async function saveAsset() {
  if (blocked.value || !assetForm.name.trim()) return;
  if (!edited.value) {
    try { remember({ kind: 'asset', key: crypto.randomUUID(), body: { ...assetForm } }); await sendPending(); }
    catch (e) { error.value = err(e); }
    return;
  }
  const revision = epoch; busy.value = true;
  try {
    await office.editAsset(edited.value.id, { ...assetForm, lockVersion: edited.value.version });
    if (alive && revision === epoch) { assetOpen.value = false; await refresh(); }
  } catch (e) { if (alive && revision === epoch) error.value = err(e); }
  finally { if (alive && revision === epoch) busy.value = false; }
}
function openFeedback(ticket: office.Ticket, operation: string) {
  if (blocked.value || !canWrite.value) return;
  error.value = '';
  feedbackTicket.value = ticket; feedbackOperation.value = operation; feedbackText.value = '';
}
async function submitFeedback() {
  if (!feedbackTicket.value || blocked.value) return;
  if (['report_repair', 'reject_repair'].includes(feedbackOperation.value) && !feedbackText.value.trim()) { message.warning('请填写实际反馈'); return; }
  try { remember({ kind: 'feedback', key: crypto.randomUUID(), ticket: { ...feedbackTicket.value }, operation: feedbackOperation.value, report: feedbackText.value }); await sendPending(); }
  catch (e) { error.value = err(e); }
}
async function control(kind: 'approve' | 'answer' | 'replan' | 'pause' | 'resume' | 'cancel') {
  const run = selected.value, revision = epoch;
  if ((!run?.officeGoal && !run?.goalRuntime) || blocked.value) return;
  busy.value = true; error.value = '';
  try {
    if (kind === 'approve') await office.approve(run);
    else if (kind === 'answer') await office.answer(run, answer.value);
    else if (kind === 'replan') await office.replan(run);
    else await ({ pause: pauseReadTask, resume: resumeReadTask, cancel: cancelReadTask }[kind])(run.id, run.version);
    if (alive && revision === epoch) { answer.value = ''; await refresh(); }
  } catch (e) { if (alive && revision === epoch) { error.value = err(e); await refresh(); } }
  finally { if (alive && revision === epoch) busy.value = false; }
}
watch(context, () => {
  epoch++; if (timer) clearTimeout(timer); installed.value = false; selected.value = null;
  assets.value = []; tickets.value = []; runs.value = []; people.value = []; goal.assetIds = [];
  activeTab.value='tickets';goalOpen.value=false;selectedTicketId.value='';goalAssetSeq++;goalAssetChoices.value=[];goalAssetsLoading.value=false;
  goal.goal = ''; goal.preferredAssignee = undefined; assetOpen.value = false; feedbackTicket.value = null;
  goal.mode='plan';goal.outcome='closed';
  busy.value = false; error.value = ''; loadError.value = ''; storageReady.value = false; runtime.value = null;
  try { const saved = sessionStorage.getItem(key()); pending.value = saved ? JSON.parse(saved) : null; storageReady.value = true;
    if(pending.value?.kind==='asset'){edited.value=null;Object.assign(assetForm,pending.value.body);assetBaseline.value=JSON.stringify(assetForm);assetOpen.value=true;}
    if(pending.value?.kind==='goal'){Object.assign(goal,pending.value.body);goalBaseline.value=JSON.stringify(goal);goalOpen.value=true;}
    if(pending.value?.kind==='feedback'){feedbackTicket.value=pending.value.ticket;feedbackOperation.value=pending.value.operation;feedbackText.value=pending.value.report;}
  }
  catch { error.value = '无法读取原请求恢复记录，请检查浏览器存储'; }
  void refresh();
}, { immediate: true, flush: 'sync' });
watch([assetPage, ticketPage, runPage], () => { void refresh(); });
watch(archived,()=>{if(assetPage.value!==1)assetPage.value=1;else void refresh();});
watch(activeTab,value=>{if(value==='runs' && !selected.value && runs.value.length)selectRun(runs.value[0]);});
onBeforeUnmount(() => { alive = false; epoch++; if (timer) clearTimeout(timer); });
const assetRowSelection = computed(() => ({
  selectedRowKeys: goal.assetIds,
  preserveSelectedRowKeys: true,
  hideSelectAll: true,
  onChange: (ids: (string | number)[]) => { goal.assetIds = ids.map(String); },
  getCheckboxProps: (asset: office.Asset) => ({ disabled: blocked.value || asset.archived }),
}));
</script>

<template>
  <div class="office-page">
    <a-alert
      v-if="error || loadError"
      type="error"
      :message="error || loadError"
      show-icon
    />
    <a-alert
      v-if="pending && !busy"
      type="warning"
      message="原请求结果待核对，输入已保留。"
      show-icon
      ><template #action
        ><a-button @click="sendPending">核对原请求</a-button></template
      ></a-alert
    >
    <section v-if="!installed && !loading" class="office-setup">
      <h2>启用办公维修</h2>
      <a-button
        type="primary"
        :disabled="blocked"
        :loading="busy"
        @click="installApplication"
        >启用应用</a-button
      >
    </section>
    <a-alert
      v-if="installed && runtime && !runtime.online"
      type="warning"
      message="办公后台离线，已提交事项将等待恢复。"
      :description="
        runtime.lastHeartbeatAt
          ? `最后心跳 ${runtime.lastHeartbeatAt}`
          : undefined
      "
      show-icon
    />
    <a-tabs
      v-if="installed"
      v-model:active-key="activeTab"
      class="office-workspace"
    >
      <template #rightExtra
        ><div class="office-top-actions">
          <a-tooltip
            :title="
              runtime?.lastHeartbeatAt
                ? `最后心跳 ${runtime.lastHeartbeatAt}`
                : '尚未取得后台状态'
            "
            ><span class="office-runtime" :class="{ online: runtime?.ready }">{{
              runtime?.ready
                ? "后台在线"
                : runtime?.paused
                  ? "已暂停"
                  : "等待后台"
            }}</span></a-tooltip
          ><a-button :loading="loading" @click="refresh">刷新</a-button
          ><a-button
            v-if="activeTab === 'assets'"
            type="primary"
            :disabled="blocked || !canWrite"
            @click="openAsset()"
            >登记设备</a-button
          ><a-button
            v-else
            type="primary"
            :disabled="blocked"
            @click="openGoalComposer"
            >新建维修事项</a-button
          >
        </div></template
      >
      <a-tab-pane key="tickets" tab="维修工单">
        <section class="office-table-view">
          <header class="office-list-heading">
            <span>{{ ticketTotal }} 张工单</span
            ><span class="office-caption">选择工单查看反馈与办理操作</span>
          </header>
          <div class="office-table-scroll scroll-area">
            <a-table
              size="small"
              row-key="id"
              :data-source="tickets"
              :pagination="false"
              :loading="loading"
              :scroll="{ x: 780 }"
              :columns="[
                { title: '工单标题', key: 'title', width: 220, ellipsis: true },
                { title: '关联设备', dataIndex: 'assetName', key: 'assetName', width: 160, ellipsis: true },
                { title: '状态', key: 'status', width: 120 },
                { title: '维修人', key: 'assignee', width: 120 },
                { title: '优先级', key: 'priority', width: 100 },
                { title: '', key: 'open', width: 80 },
              ]"
              :locale="{ emptyText: '暂无维修工单' }"
            >
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'title'"
                  ><button
                    type="button"
                    class="office-record-link"
                    :title="record.title"
                    @click="openTicket(record)"
                  >
                    <span>{{ record.title }}</span>
                  </button></template
                >
                <span v-else-if="column.key === 'assetName'" class="c-2">{{ record.assetName || '—' }}</span>
                <span
                  v-else-if="column.key === 'status'"
                  class="office-state"
                  :class="`state-${record.status}`"
                  >{{ labels[record.status] }}</span
                >
                <span v-else-if="column.key === 'assignee'">{{
                  person(record.assignee)
                }}</span>
                <span
                  v-else-if="column.key === 'priority'"
                  class="office-priority"
                  :class="{ high: record.priority === 'high' }"
                  >{{ labels[record.priority] }}</span
                >
                <a-button
                  v-else-if="column.key === 'open'"
                  type="link"
                  size="small"
                  @click="openTicket(record)"
                  >查看</a-button
                >
              </template>
            </a-table>
          </div>
          <footer class="office-pagination">
            <a-pagination
              v-if="ticketTotal > 20"
              v-model:current="ticketPage"
              :total="ticketTotal"
              :page-size="20"
              :show-size-changer="false"
              size="small"
            />
          </footer>
        </section>
      </a-tab-pane>
      <a-tab-pane key="assets" tab="设备台账">
        <section class="office-table-view">
          <header class="office-list-heading office-asset-tools">
            <a-input-search
              v-model:value="keyword"
              placeholder="搜索设备"
              allow-clear
              @search="
                assetPage = 1;
                refresh();
              "
            /><a-checkbox v-model:checked="archived">已归档</a-checkbox
            ><span class="office-spacer" /><template v-if="goal.assetIds.length"
              ><span class="office-caption"
                >已选 {{ goal.assetIds.length }} 台</span
              ><a-button
                type="text"
                size="small"
                :disabled="blocked"
                @click="goal.assetIds = []"
                >清除</a-button
              ><a-button :disabled="blocked" @click="openGoalComposer"
                >创建维修事项</a-button
              ></template
            ><span v-else class="office-caption">{{ assetTotal }} 台设备</span>
          </header>
          <div class="office-table-scroll scroll-area">
            <a-table
              size="small"
              row-key="id"
              :data-source="assets"
              :pagination="false"
              :loading="loading"
              :scroll="{ x: 780 }"
              :row-selection="assetRowSelection"
              :columns="[
                { title: '设备名称', key: 'name', width: 260 },
                { title: '类别', key: 'kind', width: 120 },
                { title: '办公位置', key: 'location', width: 220 },
                { title: '状况', key: 'health', width: 120 },
                { title: '', key: 'edit', width: 100 },
              ]"
              :locale="{
                emptyText: archived ? '暂无归档设备' : '暂无设备，可先登记',
              }"
            >
              <template #bodyCell="{ column, record }"
                ><span
                  v-if="column.key === 'name'"
                  class="office-record-name"
                  >{{ record.name }}</span
                ><span v-else-if="column.key === 'kind'">{{
                  labels[record.kind]
                }}</span
                ><span
                  v-else-if="column.key === 'location'"
                  :class="{ 'office-caption': !record.location }"
                  >{{ record.location || "未填写" }}</span
                ><span
                  v-else-if="column.key === 'health'"
                  class="office-state"
                  :class="`health-${record.health}`"
                  >{{
                    { unknown: "尚未确认", normal: "正常", fault: "故障" }[
                      record.health as "unknown" | "normal" | "fault"
                    ]
                  }}</span
                ><a-button
                  v-else-if="column.key === 'edit'"
                  type="link"
                  size="small"
                  :disabled="blocked || !canWrite"
                  @click="openAsset(record)"
                  >编辑</a-button
                ></template
              >
            </a-table>
          </div>
          <footer class="office-pagination">
            <a-pagination
              v-if="assetTotal > 20"
              v-model:current="assetPage"
              :total="assetTotal"
              :page-size="20"
              :show-size-changer="false"
              size="small"
            />
          </footer>
        </section>
      </a-tab-pane>
      <a-tab-pane key="runs" tab="事项进展">
        <div class="office-runs-layout">
          <aside class="office-runs-list" aria-label="维修事项列表">
            <header>{{ runTotal }} 个事项</header>
            <div class="scroll-area">
              <button
                v-for="run in runs"
                :key="run.id"
                type="button"
                class="office-run-choice"
                :class="{ selected: selected?.id === run.id }"
                :aria-current="selected?.id === run.id ? 'true' : undefined"
                :disabled="busy"
                :title="`${run.goal}\n${runState(run)}`"
                @click="selectRun(run)"
              >
                <span>{{ run.goal }}</span></button
              ><a-empty v-if="!runs.length" description="暂无维修事项" />
            </div>
            <footer>
              <a-pagination
                v-if="runTotal > 10"
                v-model:current="runPage"
                simple
                :total="runTotal"
                :page-size="10"
              />
            </footer>
          </aside>
          <section class="office-run-detail scroll-area">
            <a-alert
              v-if="selected?.evidenceUnavailable"
              type="warning"
              :message="selected.evidenceUnavailable"
              show-icon
            /><GoalDetail
              v-if="selected?.goalRuntime"
              :task="selected"
              :disabled="blocked"
              @update="
                selected = { ...$event, officeGoal: null };
                refresh();
              "
              @edit="
                router.push({
                  name: 'business-goals',
                  query: { ontology: route.query.ontology, task: selected?.id },
                })
              "
            />
            <div v-if="selected && selected.officeGoal" class="office-run">
              <header>
                <h3>{{ selected.goal }}</h3>
                <a-space
                  ><a-tag>{{ goalModeLabel(selected.officeGoal.mode) }}</a-tag
                  ><a-tag>{{ runState(selected) }}</a-tag></a-space
                >
              </header>
              <a-alert
                v-if="selected.error"
                :message="selected.error.message"
                type="warning"
                show-icon
              />
              <p v-if="selected.officeGoal.plan">
                <span class="c-3">原始方案：</span
                >{{ selected.officeGoal.plan.summary }}
              </p>
              <ol v-if="selected.officeGoal.plan" class="office-plan">
                <li
                  v-for="step in selected.officeGoal.plan.steps"
                  :key="step.id"
                >
                  <strong
                    >{{ labels[step.operation] }} ·
                    {{ assetName(step.assetId) }}</strong
                  ><span v-if="step.assignee">
                    · {{ person(step.assignee) }}</span
                  ><a-tag>{{
                    selected.officeGoal.done?.[step.id]
                      ? "已有执行回执"
                      : selected.state === "completed"
                        ? "现状已满足，无需执行"
                        : "待处理"
                  }}</a-tag>
                  <p v-if="step.operation === 'close_ticket'" class="c-3">
                    须先有人工维修反馈与验收通过记录
                  </p>
                  <small class="c-3">{{
                    step.dependsOn.length
                      ? `等待：${dependencyNames(step)}`
                      : "可先执行"
                  }}</small>
                </li>
              </ol>
              <a-alert
                v-if="selected.officeGoal.stage === 'waiting_feedback'"
                type="info"
                message="等待实际维修与人工验收。反馈到达后，任务会继续核验并关单。"
                show-icon
              />
              <section
                v-if="selected.officeGoal.acceptance"
                class="office-acceptance"
              >
                <h3>目标验收</h3>
                <p
                  v-for="criterion in selected.officeGoal.acceptance.criteria"
                  :key="criterion.assetId"
                >
                  {{ assetName(criterion.assetId) }}：{{
                    criterion.requirement
                  }}
                  <a-tag
                    :color="
                      criterion.status === 'satisfied' ? 'success' : 'default'
                    "
                    >{{
                      criterion.status === "satisfied" ? "满足" : "尚未满足"
                    }}</a-tag
                  ><small v-if="criterion.expectedPriority" class="c-3">
                    · 优先级至少{{ labels[criterion.expectedPriority] }}，当前{{
                      labels[criterion.actualPriority || ""] || "尚无工单"
                    }}<template v-if="criterion.expectedAssignee">
                      · 目标维修人：{{
                        person(criterion.expectedAssignee)
                      }}，当前：{{ person(criterion.actualAssignee) }}</template
                    ><template
                      v-if="
                        criterion.assigneeEligible === false &&
                        criterion.actualAssignee
                      "
                    >
                      · 当前维修人缺少办理权限</template
                    ></small
                  >
                </p>
              </section>
              <div v-if="selected.officeGoal.stage === 'clarifying'">
                <p>{{ selected.officeGoal.question }}</p>
                <a-input
                  v-model:value="answer"
                  :maxlength="1000"
                  placeholder="补充缺少的信息"
                /><a-button
                  :disabled="blocked || !answer.trim()"
                  @click="control('answer')"
                  >补充并继续</a-button
                >
              </div>
              <a-space wrap
                ><a-button
                  v-if="
                    selected.state === 'waiting_input' &&
                    selected.officeGoal.stage === 'plan_ready'
                  "
                  type="primary"
                  :disabled="blocked || !canWrite"
                  @click="control('approve')"
                  >批准执行</a-button
                ><a-button
                  v-if="
                    ['blocked', 'failed'].includes(selected.state) ||
                    (selected.state === 'waiting_input' &&
                      selected.officeGoal.stage === 'plan_ready')
                  "
                  :disabled="blocked"
                  @click="control('replan')"
                  >重新规划</a-button
                ><a-button
                  v-if="['queued', 'running'].includes(selected.state)"
                  :disabled="blocked"
                  @click="control('pause')"
                  >暂停</a-button
                ><a-button
                  v-if="selected.state === 'paused'"
                  :disabled="blocked"
                  @click="control('resume')"
                  >继续</a-button
                ><a-button
                  v-if="!['completed', 'cancelled'].includes(selected.state)"
                  :disabled="blocked"
                  @click="control('cancel')"
                  >取消任务</a-button
                ></a-space
              >
              <Disclosure title="执行记录与回执">
                <p class="c-3">任务编号：{{ selected.id }}</p>
                <div v-for="step in selected.steps" :key="step.id">
                  <p>
                    {{ step.operation }} · {{ step.state
                    }}<template v-if="step.result?.runId">
                      · 回执 {{ step.result.runId }}</template
                    >
                  </p>
                  <p v-if="step.errorMessage" class="c-warning">
                    {{ step.errorMessage }}
                  </p>
                </div>
              </Disclosure>
            </div>
            <div v-if="!selected" class="office-empty">
              <a-empty description="选择事项查看进度与处理结果" />
            </div>
          </section>
        </div>
      </a-tab-pane>
    </a-tabs>
    <a-drawer
      :open="!!selectedTicketId"
      :title="detailTicket?.title || '工单详情'"
      :width="'min(560px, 96vw)'"
      @close="selectedTicketId = ''"
    >
      <section v-if="detailTicket" class="office-ticket-detail">
        <header>
          <span class="office-state" :class="`state-${detailTicket.status}`">{{
            labels[detailTicket.status]
          }}</span
          ><span class="office-caption"
            >{{ labels[detailTicket.priority] }}优先级</span
          >
        </header>
        <dl class="office-ticket-facts">
          <dt>设备</dt>
          <dd>{{ detailTicket.assetName }}</dd>
          <dt>维修人</dt>
          <dd>{{ person(detailTicket.assignee) }}</dd>
          <dt>工单编号</dt>
          <dd class="office-caption">{{ detailTicket.id }}</dd>
        </dl>
        <section v-if="detailTicket.repairReport" class="ticket-feedback">
          <h3>维修反馈</h3>
          <p class="preserve-text">{{ detailTicket.repairReport }}</p>
        </section>
        <section
          v-if="detailTicket.rejectionReason"
          class="ticket-feedback ticket-rejection"
        >
          <h3>上次验收未通过</h3>
          <p class="preserve-text">{{ detailTicket.rejectionReason }}</p>
        </section>
        <div class="office-ticket-actions">
          <a-button
            v-if="detailTicket.status === 'assigned'"
            :disabled="blocked || !canWrite"
            @click="openFeedback(detailTicket, 'start_repair')"
            >开始维修</a-button
          ><a-button
            v-if="['assigned', 'in_progress'].includes(detailTicket.status)"
            type="primary"
            :disabled="
              blocked ||
              !canWrite ||
              (detailTicket.assignee !== auth.user?.code &&
                app.workspace?.role !== 'owner')
            "
            :title="
              detailTicket.assignee !== auth.user?.code &&
              app.workspace?.role !== 'owner'
                ? '仅受派维修人或空间所有者可以提交反馈'
                : undefined
            "
            @click="openFeedback(detailTicket, 'report_repair')"
            >提交维修结果</a-button
          ><template v-if="detailTicket.status === 'awaiting_acceptance'"
            ><a-button
              type="primary"
              :disabled="blocked || !canWrite"
              @click="openFeedback(detailTicket, 'accept_repair')"
              >验收通过</a-button
            ><a-button
              :disabled="blocked || !canWrite"
              @click="openFeedback(detailTicket, 'reject_repair')"
              >验收未通过</a-button
            ></template
          ><a-button
            v-if="!['closed', 'cancelled'].includes(detailTicket.status)"
            type="text"
            danger
            :disabled="blocked || !canWrite"
            @click="openFeedback(detailTicket, 'cancel_ticket')"
            >取消工单</a-button
          >
        </div>
      </section>
      <a-empty v-else description="工单已移出当前页，请关闭后重新选择。" />
    </a-drawer>
    <a-modal
      :open="goalOpen"
      :z-index="1050"
      title="新建维修事项"
      :width="620"
      :ok-text="pending?.kind === 'goal' ? '恢复原提交' : '开始处理'"
      cancel-text="取消"
      :confirm-loading="busy"
      :mask-closable="false"
      :closable="!busy"
      :cancel-button-props="{ disabled: busy }"
      :ok-button-props="{
        disabled:
          blocked ||
          !goal.goal.trim() ||
          !goal.assetIds.length ||

          !!app.workspace?.workersPaused ||
          !!runtime?.paused,
      }"
      @ok="pending?.kind === 'goal' ? sendPending() : startGoal()"
      @cancel="closeGoalComposer"
    >
      <a-alert
        v-if="pending?.kind === 'goal'"
        type="warning"
        message="原提交结果待核对，将使用原请求恢复。"
        show-icon
      /><a-alert v-if="error" type="error" :message="error" show-icon />
      <a-form layout="vertical" :disabled="busy || !!pending"
        ><a-form-item label="处理设备" required
          ><a-select
            v-model:value="goal.assetIds"
            mode="multiple"
            show-search
            :filter-option="false"
            :loading="goalAssetsLoading"
            placeholder="按名称搜索设备"
            :options="
              goalAssetChoices.map((asset) => ({
                value: asset.id,
                label: asset.name,
                disabled: false,
              }))
            "
            @search="loadGoalAssets($event)"
          /><a-button
            v-if="goalAssetsPage * 20 < goalAssetsTotal"
            size="small"
            type="link"
            :loading="goalAssetsLoading"
            @click="loadGoalAssets(goalAssetsQuery, goalAssetsPage + 1)"
            >更多设备</a-button
          ></a-form-item
        >
        <a-form-item label="需要处理什么" required
          ><a-textarea
            v-model:value="goal.goal"
            :maxlength="1000"
            :rows="3"
            placeholder="例如：建立高优先级维修工单，指派维修人，验收通过后关闭。"
        /></a-form-item>
        <a-form-item label="执行方式"
          ><a-radio-group v-model:value="goal.mode"
            ><a-radio-button value="plan">审批模式</a-radio-button
            ><a-radio-button value="auto" :disabled="!canWrite"
              >自动模式</a-radio-button
            ></a-radio-group
          ></a-form-item
        >
        <div class="office-form-grid">
          <a-form-item label="完成标准"
            ><a-select
              v-model:value="goal.outcome"
              :options="[
                { value: 'assigned', label: '工单已建立并指派' },
                { value: 'closed', label: '跟进至人工验收后关闭' },
              ]" /></a-form-item
          ><a-form-item label="指定维修人（可选）"
            ><a-select
              v-model:value="goal.preferredAssignee"
              allow-clear
              show-search
              :filter-option="false"
              :options="people.map((p) => ({ value: p.id, label: p.name }))"
              placeholder="选择维修人"
              @search="loadPeople($event)"
            /><a-button
              v-if="people.length < peopleTotal"
              size="small"
              type="link"
              @click="loadPeople(peopleQuery, peoplePage + 1)"
              >更多成员</a-button
            ></a-form-item
          >
        </div>
      </a-form>
    </a-modal>
    <a-modal
      :z-index="1050"
      :open="assetOpen"
      :title="edited ? '编辑办公设备' : '登记办公设备'"
      :ok-text="pending?.kind === 'asset' ? '核对原请求' : '保存'"
      cancel-text="取消"
      :confirm-loading="busy"
      :mask-closable="false"
      :closable="!busy"
      :cancel-button-props="{ disabled: busy }"
      @ok="pending?.kind === 'asset' ? sendPending() : saveAsset()"
      @cancel="closeAsset"
      ><a-alert
        v-if="pending?.kind === 'asset'"
        type="warning"
        message="提交结果待核对，输入已保留。请使用原请求核对，避免重复登记。"
        show-icon
      /><a-alert v-if="error" type="error" :message="error" /><a-form
        layout="vertical"
        :disabled="busy || !!pending"
        ><a-form-item label="设备名称" required
          ><a-input
            v-model:value="assetForm.name"
            :maxlength="128" /></a-form-item
        ><a-form-item label="设备类别"
          ><a-select
            v-model:value="assetForm.kind"
            :options="
              ['printer', 'laptop', 'projector', 'meeting_panel'].map(
                (value) => ({ value, label: labels[value] }),
              )
            " /></a-form-item
        ><a-form-item label="办公位置"
          ><a-input
            v-model:value="assetForm.location"
            :maxlength="200" /></a-form-item
        ><a-form-item label="设备状况"
          ><a-select
            v-model:value="assetForm.health"
            :options="[
              { value: 'unknown', label: '尚未确认' },
              { value: 'normal', label: '正常' },
              { value: 'fault', label: '故障' },
            ]" /></a-form-item
        ><a-form-item label="备注"
          ><a-textarea
            v-model:value="assetForm.note"
            :maxlength="1000" /></a-form-item
        ><a-checkbox v-if="edited" v-model:checked="assetForm.archived"
          >归档此设备（取消勾选可恢复）</a-checkbox
        ></a-form
      ></a-modal
    >
    <a-modal
      :z-index="1050"
      :open="!!feedbackTicket"
      :title="labels[feedbackOperation]"
      ok-text="提交"
      cancel-text="取消"
      :confirm-loading="busy"
      :mask-closable="false"
      :closable="!busy"
      :cancel-button-props="{ disabled: busy }"
      @ok="pending?.kind === 'feedback' ? sendPending() : submitFeedback()"
      @cancel="closeFeedback"
      ><a-alert
        v-if="pending?.kind === 'feedback'"
        type="warning"
        message="反馈结果待核对，将使用原请求恢复，不重复提交业务效果。"
        show-icon /><a-alert
        v-if="error"
        type="error"
        :message="error"
        show-icon />
      <p>{{ feedbackTicket?.title }}</p>
      <p v-if="feedbackOperation === 'accept_repair'" class="preserve-text">
        请根据实际验收结果确认。已有维修反馈：{{ feedbackTicket?.repairReport }}
      </p>
      <a-textarea
        v-if="['report_repair', 'reject_repair'].includes(feedbackOperation)"
        v-model:value="feedbackText"
        :rows="4"
        :maxlength="2000"
        :disabled="busy || !!pending"
        placeholder="填写实际维修结果或验收未通过的原因"
    /></a-modal>
  </div>
</template>
<style scoped>
.office-page {
  display: flex;
  flex: 1;
  min-height: 0;
  min-width: 0;
  flex-direction: column;
  gap: 10px;
  font-size: var(--font-body, 13px);
  line-height: 1.65;
}
.office-page h1,
.office-page h2,
.office-page h3,
.office-page p {
  margin: 0;
}
.office-workspace {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  border: 1px solid var(--line-subtle, var(--g5));
  border-radius: var(--radius-panel, 8px);
  background: var(--surface-panel, var(--g1));
  overflow: hidden;
}
.office-workspace :deep(> .ant-tabs-nav) {
  flex: none;
  margin: 0;
  padding: 0 16px;
  min-height: 48px;
}
.office-workspace :deep(> .ant-tabs-content-holder) {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.office-workspace :deep(> .ant-tabs-content-holder > .ant-tabs-content) {
  height: 100%;
}
.office-workspace :deep(.ant-tabs-tabpane) {
  height: 100%;
  min-height: 0;
}
.office-workspace :deep(.ant-tabs-tab) {
  font-size: var(--font-body, 13px);
  padding: 13px 0;
}
.office-top-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
.office-runtime {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
  margin-right: 8px;
}
.office-runtime::before {
  content: "";
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--g7);
}
.office-runtime.online::before {
  background: var(--success);
}
.office-table-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.office-list-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex: none;
  min-height: 52px;
  padding: 10px 18px;
  font-size: var(--font-caption, 12px);
  color: var(--text-2);
}
.office-caption {
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}
.office-table-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.office-table-scroll :deep(.ant-table-thead > tr > th) {
  font-size: var(--font-caption, 12px);
  font-weight: 500;
}
.office-table-scroll :deep(.ant-table-tbody > tr > td) {
  padding-top: 11px;
  padding-bottom: 11px;
  font-size: var(--font-body, 13px);
}
.office-pagination {
  min-height: 48px;
  box-sizing: border-box;
  display: flex;
  justify-content: flex-end;
  align-items: center;
  padding: 8px 18px;
  border-top: 1px solid var(--line-subtle, var(--g5));
  flex: none;
}
.office-record-link {
  display: block;
  width: 100%;
  border: 0;
  padding: 0;
  text-align: left;
  background: transparent;
  color: var(--text-1);
  font: inherit;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.office-record-link > span {
  white-space: nowrap;
}
.office-record-link:hover > span {
  color: var(--brand);
}
.office-record-name {
  font-weight: 400;
}
.office-record-link:focus-visible,
.office-run-choice:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 3px;
}
.office-state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--font-caption, 12px);
  color: var(--text-2);
  white-space: nowrap;
}
.office-state::before {
  content: "";
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--g7);
  flex: none;
}
.state-assigned::before,
.state-in_progress::before {
  background: var(--brand);
}
.state-awaiting_acceptance::before,
.health-fault::before {
  background: var(--warning);
}
.state-verified::before,
.health-normal::before {
  background: var(--success);
}
.state-cancelled,
.state-closed {
  color: var(--text-3);
}
.office-priority {
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
}
.office-priority.high {
  color: var(--warning);
}
.office-asset-tools {
  justify-content: flex-start;
  flex-wrap: wrap;
}
.office-asset-tools :deep(.ant-input-search) {
  width: 240px;
  max-width: 100%;
}
.office-spacer {
  flex: 1;
}
.office-runs-layout {
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr);
  height: 100%;
  min-height: 0;
}
.office-runs-list {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  border-right: 1px solid var(--line-subtle, var(--g5));
  background: var(--surface-subtle, var(--g2));
}
.office-runs-list > header {
  padding: 12px 16px;
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}
.office-runs-list > .scroll-area {
  flex: 1;
  padding: 4px 8px 12px;
  overflow: auto;
}
.office-runs-list > footer {
  flex: none;
  padding: 10px;
  border-top: 1px solid var(--line-subtle, var(--g5));
  display: flex;
  justify-content: center;
}
.office-run-choice {
  display: block;
  width: 100%;
  min-width: 0;
  padding: 12px 10px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-1);
  text-align: left;
  font: inherit;
  cursor: pointer;
  margin-bottom: 3px;
}
.office-run-choice:hover {
  background: var(--g4);
}
.office-run-choice.selected {
  background: var(--brand-bg);
}
.office-run-choice > span {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--font-body, 13px);
  line-height: 1.65;
}

.office-run-detail {
  min-width: 0;
  min-height: 0;
  overflow: auto;
}
.office-empty {
  height: 100%;
  min-height: 180px;
  display: grid;
  place-content: center;
}
.office-setup {
  padding: 32px;
  max-width: 560px;
  margin: auto;
  display: grid;
  gap: 16px;
}
.office-setup h2 {
  font-size: var(--font-section, 14px);
  font-weight: 500;
}
.office-setup p {
  color: var(--text-3);
}
.office-setup > .ant-btn {
  justify-self: start;
}
.office-run {
  display: grid;
  gap: 16px;
  padding: 20px;
  font-size: var(--font-body, 13px);
}
.office-run > header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
}
.office-run h3 {
  font-size: var(--font-section, 14px);
  font-weight: 500;
  line-height: 1.6;
}
.office-plan {
  margin: 0;
  padding-left: 20px;
}
.office-plan li {
  padding: 8px 0;
  line-height: 1.7;
}
.office-plan strong {
  font-weight: 400;
}
.office-plan small {
  display: block;
  font-size: var(--font-caption, 12px);
}
.office-acceptance {
  display: grid;
  gap: 8px;
  padding: 14px 0;
  border-top: 1px solid var(--line-subtle, var(--g5));
}
.office-acceptance h3 {
  font-size: var(--font-body, 13px);
}
.preserve-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.75;
}
.office-ticket-detail {
  display: grid;
  gap: 22px;
  font-size: var(--font-body, 13px);
  line-height: 1.7;
}
.office-ticket-detail > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.office-ticket-facts {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  gap: 10px 16px;
  margin: 0;
}
.office-ticket-facts dt {
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}
.office-ticket-facts dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.ticket-feedback h3 {
  font-size: var(--font-body, 13px);
  font-weight: 500;
  margin: 0 0 8px;
}
.ticket-feedback p {
  margin: 0;
  color: var(--text-2);
}
.ticket-rejection {
  border-left: 2px solid var(--warning);
  padding-left: 12px;
}
.office-ticket-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 16px;
  border-top: 1px solid var(--line-subtle, var(--g5));
}
.office-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
@media (max-width: 900px) {
  .office-runs-layout {
    grid-template-columns: 230px minmax(0, 1fr);
  }
  .office-runtime {
    display: none;
  }
  .office-workspace :deep(> .ant-tabs-nav) {
    padding: 0 12px;
  }
}
@media (max-width: 640px) {
  .office-workspace :deep(.ant-tabs-nav) {
    flex-wrap: wrap;
  }
  .office-workspace :deep(.ant-tabs-extra-content) {
    width: 100%;
    padding-bottom: 8px;
  }
  .office-top-actions {
    justify-content: flex-end;
  }
  .office-runs-layout {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: 190px minmax(0, 1fr);
  }
  .office-runs-list {
    border-right: 0;
    border-bottom: 1px solid var(--line-subtle, var(--g5));
  }
  .office-runs-list > header {
    padding: 7px 12px;
  }
  .office-runs-list > footer {
    padding: 5px;
  }
  .office-run-choice {
    padding: 7px 9px;
  }
  .office-run-choice > span {
    -webkit-line-clamp: 1;
  }
  
  .office-list-heading {
    padding: 10px 12px;
  }
  .office-list-heading > .office-caption {
    max-width: 60%;
    text-align: right;
  }
  .office-form-grid {
    grid-template-columns: minmax(0, 1fr);
    gap: 0;
  }
}
</style>
