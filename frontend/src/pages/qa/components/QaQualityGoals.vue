<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import * as api from '@/api/qualityGoals';
import { currentApiContext, isApiError } from '@/api/http';
import { useAuthStore } from '@/stores/auth';
import { useConfirmStore } from '@/stores/confirm';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';

const props = defineProps<{ disabled: boolean; paused: boolean }>();
const emit = defineEmits<{ created: [] }>();
const route = useRoute(), router = useRouter(), auth = useAuthStore(), confirm = useConfirmStore();
const open = ref(false), busy = ref(false), loading = ref(false), error = ref('');
const mode = ref<'once' | 'event'>('once'), editing = ref<api.QualityTrigger | null>(null);
const form = reactive({ relationIds: [] as string[], requireClean: false, requireStreaming: false,
  timeBudgetMinutes: 30, name: '', eventType: '', enabled: true });
const baseline = ref(''), triggers = ref<api.QualityTrigger[]>([]);
const runOwner = ref<api.QualityTrigger | null>(null), runs = ref<api.QualityRun[]>([]), runTotal = ref(0), runPage = ref(1);
const choices = reactive({ relations: [] as { value: string; label: string }[], events: [] as { value: string; label: string }[] });
const queries = reactive({ relations: '', events: '' }), next = reactive({ relations: null as number | null, events: null as number | null });
const querySeq = { relations: 0, events: 0 };
type Pending = { key: string; mode: 'once' | 'event'; body: api.TriggerInput };
const pending = ref<Pending | null>(null);
let epoch = 0, alive = true, runSeq = 0;
const context = () => JSON.stringify([currentApiContext(), auth.user?.code]);
const storageKey = () => `rg.qa.quality.pending.${context()}`;
const dirty = computed(() => open.value && !pending.value && JSON.stringify(form) !== baseline.value);
const guard = useUnsavedGuard(dirty);
const errText = (e: unknown) => e instanceof Error ? e.message : String(e);
function reset() {
  editing.value = null; mode.value = 'once';
  Object.assign(form, { relationIds: [], requireClean: false, requireStreaming: false, timeBudgetMinutes: 30, name: '', eventType: '', enabled: true });
  baseline.value = JSON.stringify(form);
}
function remember(value: Pending | null) {
  if (value) sessionStorage.setItem(storageKey(), JSON.stringify(value)); else sessionStorage.removeItem(storageKey());
  pending.value = value;
}
async function search(section: 'relations' | 'events', query = queries[section], more = false) {
  const revision = epoch, seq = ++querySeq[section]; queries[section] = query;
  try {
    const result = await api.resources(section, query, more ? next[section] ?? 0 : 0, section === 'events' ? [...form.relationIds] : []);
    if (!alive || revision !== epoch || seq !== querySeq[section]) return;
    const selected = section === 'relations' ? form.relationIds : [form.eventType];
    const keep = more ? choices[section] : choices[section].filter(item => selected.includes(item.value));
    choices[section] = [...new Map([...keep, ...result.items.map(item => ({ value: item.id, label: `${item.name} · ${item.id}` }))]
      .map(item => [item.value, item])).values()];
    next[section] = result.nextOffset;
  } catch (e) { if (alive && revision === epoch && seq === querySeq[section]) error.value = errText(e); }
}
async function load() {
  const revision = epoch; loading.value = true;
  try { const result = await api.listTriggers(); if (alive && revision === epoch) triggers.value = result.items; }
  catch (e) { if (alive && revision === epoch) error.value = errText(e); }
  finally { if (alive && revision === epoch) loading.value = false; }
}
async function show() {
  if (props.disabled) return;
  reset(); error.value = ''; runOwner.value = null; open.value = true;
  try {
    const stored = sessionStorage.getItem(storageKey());
    pending.value = stored ? JSON.parse(stored) : null;
    if (pending.value) {
      if (!['once', 'event'].includes(pending.value.mode) || typeof pending.value.key !== 'string' || !pending.value.body) throw Error('原请求恢复信息无效');
      Object.assign(form, pending.value.body, { timeBudgetMinutes: pending.value.body.timeBudgetMinutes ?? 15 }); mode.value = pending.value.mode;
    }
  } catch (e) { error.value = errText(e); return; }
  await Promise.all([load(), search('relations', ''), search('events', '')]);
}
function close() {
  const revision = epoch;
  if (!busy.value) void guard(() => { if (revision === epoch) open.value = false; });
}
async function openTask(id: string) {
  open.value = false;
  await router.replace({ query: { ...route.query, task: id, session: undefined, qaMode: undefined } });
  emit('created');
}
async function submit() {
  if (busy.value || props.disabled || props.paused || !form.relationIds.length) return;
  if (!pending.value && (!Number.isInteger(form.timeBudgetMinutes) || form.timeBudgetMinutes < 1 || form.timeBudgetMinutes > 120)) { error.value = '请输入1至120分钟的运行时限'; return; }
  if (!pending.value && mode.value === 'event' && (!form.name.trim() || !form.eventType)) { error.value = '请填写触发名称并选择事件'; return; }
  const revision = epoch; busy.value = true; error.value = '';
  try {
    const body: api.TriggerInput = { relationIds: [...form.relationIds], requireClean: form.requireClean,
      requireStreaming: form.requireStreaming, timeBudgetMinutes: form.timeBudgetMinutes,
      name: form.name.trim(), eventType: form.eventType, enabled: form.enabled };
    if (editing.value) {
      await api.updateTrigger(editing.value.id, { ...body, lockVersion: editing.value.lockVersion });
      if (!alive || revision !== epoch) return;
      reset(); message.success('触发配置已保存，从新事件开始生效'); await load(); return;
    }
    if (!pending.value) remember({ key: crypto.randomUUID(), mode: mode.value, body });
    const request = pending.value!;
    if (request.mode === 'once') {
      const { relationIds, requireClean, requireStreaming, timeBudgetMinutes } = request.body;
      const task = await api.startQualityGoal({ relationIds, requireClean, requireStreaming, timeBudgetMinutes }, request.key);
      if (!alive || revision !== epoch) return;
      remember(null); reset(); await openTask(task.id);
    } else {
      await api.createTrigger(request.body, request.key);
      if (!alive || revision !== epoch) return;
      remember(null); reset(); message.success('触发已保存，收到匹配的新事件后会自动核查'); await load();
    }
  } catch (e) {
    if (alive && revision === epoch) {
      error.value = errText(e);
      if (isApiError(e) && e.status >= 400 && e.status < 500 && e.status !== 408) remember(null);
    }
  } finally { if (alive && revision === epoch) busy.value = false; }
}
async function edit(row: api.QualityTrigger) {
  if (busy.value || pending.value) return;
  const revision = epoch;
  await guard(() => {
    if (revision !== epoch) return;
    editing.value = row; mode.value = 'event';
    Object.assign(form, { relationIds: [...row.relationIds], requireClean: row.requireClean,
      requireStreaming: row.requireStreaming, timeBudgetMinutes: row.timeBudgetMinutes ?? 15,
      name: row.name, eventType: row.eventType, enabled: row.enabled });
    baseline.value = JSON.stringify(form);
    for (const id of row.relationIds) if (!choices.relations.some(item => item.value === id)) choices.relations.push({ value: id, label: id });
    if (!choices.events.some(item => item.value === row.eventType)) choices.events.push({ value: row.eventType, label: row.eventType });
  });
}
async function maintain(row: api.QualityTrigger, remove: boolean) {
  const revision = epoch;
  if (busy.value || pending.value || props.disabled) return;
  if (remove && !await confirm.ask({ title: '删除自动核查', target: row.name, danger: true,
    impact: '停止后续触发；已经生成的任务和事件记录继续保留。', okText: '删除' })) return;
  if (!alive || revision !== epoch || props.disabled) return;
  busy.value = true; error.value = '';
  try {
    if (remove) await api.deleteTrigger(row); else await api.pauseTrigger(row);
    if (alive && revision === epoch) { if (editing.value?.id === row.id) reset(); await load(); }
  } catch (e) { if (alive && revision === epoch) error.value = errText(e); }
  finally { if (alive && revision === epoch) busy.value = false; }
}
async function loadRuns(row: api.QualityTrigger, page = 1) {
  const revision = epoch, seq = ++runSeq; runOwner.value = row;
  try {
    const result = await api.triggerRuns(row.id, page);
    if (!alive || revision !== epoch || seq !== runSeq) return;
    runs.value = result.items; runTotal.value = result.total; runPage.value = page;
  } catch (e) { if (alive && revision === epoch && seq === runSeq) error.value = errText(e); }
}
watch(context, () => { epoch++; open.value = false; busy.value = false; pending.value = null; triggers.value = []; choices.relations = []; choices.events = []; reset(); }, { flush: 'sync' });
watch(() => form.relationIds.join('\0'), () => { if (open.value && !pending.value) void search('events', ''); });
onBeforeUnmount(() => { alive = false; epoch++; });
const status = (value: string) => ({ queued: '等待推进', running: '正在核查', completed: '已交付', blocked: '受阻',
  skipped: '未派发', waiting: '等待来源就绪', failed: '失败', cancelled: '已取消', paused: '已暂停', budget_exhausted: '预算已用尽' }[value] || value);
</script>

<template>
  <a-button size="small" :disabled="disabled" @click="show">数据质量目标</a-button>
  <a-modal :open="open" centered title="数据质量目标" :width="'min(680px, 94vw)'" :body-style="{ maxHeight: '74vh', overflowY: 'auto' }" :footer="null" :closable="!busy" :mask-closable="false" @cancel="close">
    <div class="quality-goals">
      <a-alert v-if="error" type="error" :message="error" show-icon />
      <a-alert v-if="pending && !busy" type="info" message="原请求等待核对，重试会使用同一请求标识。" show-icon />
      <a-form layout="vertical" :disabled="busy || !!pending || disabled">
        <a-radio-group v-model:value="mode" :disabled="!!editing"><a-radio-button value="once">立即核查</a-radio-button><a-radio-button value="event">数据变化后核查</a-radio-button></a-radio-group>
        <a-form-item label="检查关系（最多12条）" required class="quality-scope">
          <a-select v-model:value="form.relationIds" mode="multiple" show-search :filter-option="false" :options="choices.relations" placeholder="搜索关系或对象名称" @search="search('relations', $event)" />
          <a-button v-if="next.relations !== null" type="link" size="small" @click="search('relations', queries.relations, true)">加载更多关系</a-button>
        </a-form-item>
        <a-form-item label="验收条件"><div class="quality-criteria">
          <span>全部关系检查完成，且每项都有实际来源证据。</span>
          <a-checkbox v-model:checked="form.requireClean">要求没有错误级数据质量问题</a-checkbox>
          <a-checkbox v-model:checked="form.requireStreaming">要求镜像同步运行正常（不代表零延迟）</a-checkbox>
        </div></a-form-item>
        <a-form-item label="运行时限"><a-input-number v-model:value="form.timeBudgetMinutes" aria-label="运行时限（分钟）" :min="1" :max="120" :precision="0" /> 分钟<span class="t-12 c-3">（1–120 分钟，暂停或重启不会重置已用额度）</span></a-form-item>
        <template v-if="mode === 'event'">
          <a-form-item label="触发名称" required><a-input v-model:value="form.name" :maxlength="128" placeholder="例如：设备字典变更后检查关联" /></a-form-item>
          <a-form-item label="数据变化事件" required><a-select v-model:value="form.eventType" show-search :filter-option="false" :options="choices.events" placeholder="选择关系两端对象的数据同步或外部事件" @search="search('events', $event)" /><a-button v-if="next.events !== null" type="link" size="small" @click="search('events', queries.events, true)">加载更多事件</a-button></a-form-item>
          <p v-if="!choices.events.length" class="t-12 c-3">当前检索没有适用事件。可换名称搜索，或先为检查对象发布数据同步或外部事件。</p>
          <a-checkbox v-model:checked="form.enabled">启用自动核查</a-checkbox>
          <p class="t-12 c-3">保存后只处理匹配的新事件。已有任务保留自己的检查范围；修改配置不重放历史事件。</p>
        </template>
      </a-form>
      <a-space><a-button type="primary" :loading="busy" :disabled="disabled || paused || !form.relationIds.length || form.relationIds.length > 12" @click="submit">{{ busy ? '正在提交' : pending ? '核对原请求' : editing ? '保存配置' : mode === 'once' ? '开始核查' : '创建自动核查' }}</a-button><a-button v-if="editing" :disabled="busy" @click="guard(reset)">取消编辑</a-button></a-space>
      <section class="quality-triggers"><header><h3>我的自动核查</h3><a-button size="small" :loading="loading" @click="load">刷新</a-button></header>
        <a-empty v-if="!loading && !triggers.length" description="尚未配置自动核查" />
        <article v-for="row in triggers" :key="row.id"><div><strong>{{ row.name }}</strong><a-tag>{{ row.error ? '需处理' : row.enabled ? '已启用' : '已暂停' }}</a-tag></div><p class="t-12 c-3">{{ row.eventType }} → {{ row.relationIds.join('、') }}</p><p v-if="row.error" role="alert" class="c-warning">{{ row.error }}</p><a-space wrap><a-button size="small" :disabled="busy || !!pending" @click="edit(row)">编辑</a-button><a-button v-if="row.enabled" size="small" :disabled="busy" @click="maintain(row, false)">暂停</a-button><a-button size="small" @click="loadRuns(row)">触发记录</a-button><a-button size="small" danger :disabled="busy" @click="maintain(row, true)">删除</a-button></a-space></article>
      </section>
      <section v-if="runOwner" class="quality-runs"><header><h3>{{ runOwner.name }} · 触发记录</h3><a-button size="small" @click="loadRuns(runOwner, runPage)">刷新</a-button></header><p v-if="!runs.length" class="c-3">暂无新事件触发记录</p><article v-for="run in runs" :key="run.eventId"><span>{{ run.eventId }} · {{ status(run.state) }}</span><a-button v-if="run.taskId" type="link" size="small" @click="guard(() => openTask(run.taskId!))">查看任务与验收</a-button><p v-if="run.error" class="c-warning">{{ run.error }}</p></article><a-pagination v-if="runTotal > 10" :current="runPage" :total="runTotal" :page-size="10" :show-size-changer="false" size="small" @change="loadRuns(runOwner, $event)" /></section>
    </div>
  </a-modal>
</template>
<style scoped>
.quality-goals { display: grid; gap: 20px; }
.quality-goals p, .quality-goals h3 { margin: 0; }
.quality-scope { margin-top: 24px; }
.quality-criteria { display: grid; gap: 12px; }
.quality-criteria :deep(.ant-checkbox-wrapper) { margin-inline-start: 0; }
.quality-triggers, .quality-runs { border-top: var(--border); padding-top: 20px; }
.quality-goals header { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.quality-goals article { padding: 16px 0; border-bottom: var(--border); display: grid; gap: 10px; overflow-wrap: anywhere; }
.quality-goals article strong { margin-right: 12px; }
</style>
