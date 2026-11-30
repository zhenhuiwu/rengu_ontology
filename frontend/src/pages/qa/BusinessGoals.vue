<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, toRaw, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '@/stores/auth';
import { currentApiContext, isApiError } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import * as goals from '@/api/goals';
import type { ReadTask } from '@/api/qaTasks';
import GoalDetail from './components/GoalDetail.vue';
import { goalStatus } from './goalPresentation';
import GoalComposer from './components/GoalComposer.vue';
import GoalResourcePicker from './components/GoalResourcePicker.vue';
import GoalTriggers from './components/GoalTriggers.vue';
const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const { readonly } = useReadonly();
const state = ref<goals.Status | null>(null);
const rows = ref<ReadTask[]>([]);
const selected = ref<ReadTask | null>(null);
const total = ref(0);
const page = ref(1);
const error = ref('');
const busy = ref(false);
const tab = ref('goals');
const pending = ref<{ key: string; body: goals.GoalInput } | null>(null);
const storageReady = ref(false);
const storageKey = () => `ui-vue:goal-create:${auth.user?.code}:${JSON.stringify(currentApiContext())}`;

/** 未确认的提交只留在本标签页。同一 key 用来对账，刷新后不会另开一条事项。 */
function remember(value: typeof pending.value) {
  if (value) sessionStorage.setItem(storageKey(), JSON.stringify(value));
  else sessionStorage.removeItem(storageKey());
  pending.value = value;
}

const open = ref(false);
const editing = ref<ReadTask | null>(null);
const key = ref('');
const draft = ref<goals.GoalInput>({ goal: '', mode: 'plan', deliverable: 'business', scope: [] });
const draftBaseline = ref('');
const configVersion = ref<number>();
const configOriginal = ref('');
const config = reactive({
  domain: 'ontology',
  enabled: true,
  actions: [] as string[],
  automations: [] as string[],
  rules: [] as string[],
  writableObjects: [] as string[],
});

function hydrateConfig() {
  const profile = state.value?.profile;
  if (profile) {
    Object.assign(config, {
      domain: profile.domain,
      enabled: profile.enabled,
      actions: [...(profile.definition.actions || [])],
      automations: [...(profile.definition.automations || [])],
      rules: [...(profile.definition.rules || [])],
      writableObjects: [...(profile.definition.writableObjects || [])],
    });
    configVersion.value = profile.version;
  }
  configOriginal.value = JSON.stringify(config);
}

const configDirty = computed(() => configOriginal.value !== JSON.stringify(config));
const profileSaved = computed(() => Boolean(state.value?.profile && state.value.profile.version > 0 && state.value.profile.definition?.explicitlyConfigured !== false));
const guard = useUnsavedGuard(computed(() => configDirty.value || open.value && !pending.value && JSON.stringify(draft.value) !== draftBaseline.value));
const connectionError = ref('');
const blocked = computed(() => readonly.value || busy.value || !!connectionError.value);
const context = computed(() => JSON.stringify({ ...currentApiContext(), user: auth.user?.code }));
// epoch 在换工作空间时递增。refreshSeq 只认最后一次刷新。过期回包不能改当前选择。
let epoch = 0;
let refreshSeq = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
let alive = true;

function closeComposer() {
  const current = epoch;
  if (!busy.value) void guard(() => { if (current === epoch) open.value = false; });
}

function reloadPolicy() {
  const current = epoch;
  void guard(() => { if (current === epoch) hydrateConfig(); });
}

function fail(e: unknown) {
  return e instanceof Error ? e.message : '请求失败，请刷新核对';
}

async function refresh() {
  const current = epoch;
  const request = ++refreshSeq;
  const valid = () => alive && current === epoch && request === refreshSeq;
  clearTimeout(timer);
  try {
    const status = await goals.status();
    if (!valid()) return;
    state.value = status;
    if (status.ready) {
      const result = await goals.list(page.value);
      if (!valid()) return;
      rows.value = result.items;
      total.value = result.total;
      const id = selected.value?.id || (typeof route.query.task === 'string' ? route.query.task : '');
      if (id) {
        const value = await goals.detail(id);
        if (!valid()) return;
        selected.value = value;
      }
    }
    connectionError.value = '';
  } catch (e) {
    if (valid()) connectionError.value = fail(e);
  } finally {
    // 未结束事项 5 秒后再读，否则 20 秒。离开或换空间后不再预约。
    if (valid()) {
      const watching = selected.value && !['completed', 'cancelled'].includes(selected.value.state);
      timer = setTimeout(refresh, watching ? 5000 : 20000);
    }
  }
}

function selectGoal(task: ReadTask) {
  if (busy.value) return;
  selected.value = task;
  void refresh();
}

function begin(task?: ReadTask) {
  editing.value = task || null;
  key.value = crypto.randomUUID();
  draft.value = task?.goalRuntime
    ? {
        goal: task.goal,
        mode: task.goalRuntime.authorization === 'approved_plan' ? 'plan' : task.goalRuntime.mode,
        deliverable: task.goalRuntime.deliverable as 'business' | 'report',
        scope: structuredClone(toRaw(task.goalRuntime.scope)),
        acceptance: structuredClone(toRaw(task.goalRuntime.acceptance)),
        deadline: task.goalRuntime.deadline,
        officeRequirement: structuredClone(toRaw(task.goalRuntime.officeRequirement)),
      }
    : { goal: '', mode: 'plan', deliverable: 'business', scope: [] };
  draftBaseline.value = JSON.stringify(draft.value);
  open.value = true;
}

async function submit() {
  if (pending.value || !storageReady.value) return;
  const current = epoch;
  busy.value = true;
  error.value = '';
  try {
    if (!editing.value) remember({ key: key.value, body: JSON.parse(JSON.stringify(draft.value)) });
    const result = editing.value
      ? await goals.revise(editing.value, draft.value)
      : await goals.create(pending.value!.body, pending.value!.key);
    if (current === epoch) {
      remember(null);
      selected.value = result;
      open.value = false;
      await refresh();
    }
  } catch (e) {
    if (current === epoch) {
      error.value = fail(e);
      // 明确被拒绝的请求不再保留，避免反复重放同一次失败提交。
      if (isApiError(e) && [400, 401, 403, 404, 422].includes(e.status)) remember(null);
    }
  } finally {
    if (current === epoch) busy.value = false;
  }
}

async function recoverSubmission() {
  const request = pending.value;
  const current = epoch;
  if (!request) return;
  busy.value = true;
  error.value = '';
  try {
    const result = await goals.submitted(request.key);
    if (current !== epoch) return;
    const task = result.task || await goals.create(request.body, request.key);
    if (current === epoch) {
      remember(null);
      selected.value = task;
      open.value = false;
      await refresh();
    }
  } catch (e) {
    if (current === epoch) error.value = fail(e);
  } finally {
    if (current === epoch) busy.value = false;
  }
}

async function openGoal(id: string) {
  const current = epoch;
  const request = ++refreshSeq;
  clearTimeout(timer);
  try {
    const value = await goals.detail(id);
    if (alive && current === epoch && request === refreshSeq) {
      selected.value = value;
      tab.value = 'goals';
      void refresh();
    }
  } catch (e) {
    if (alive && current === epoch && request === refreshSeq) error.value = fail(e);
  } finally {
    if (alive && current === epoch && request === refreshSeq) timer = setTimeout(refresh, 20000);
  }
}

async function saveProfile() {
  busy.value = true;
  error.value = '';
  const current = epoch;
  try {
    await goals.configure({
      ...config,
      expectedVersion: configVersion.value && configVersion.value > 0 ? configVersion.value : undefined,
    });
    if (current === epoch) {
      await refresh();
      hydrateConfig();
    }
  } catch (e) {
    if (current === epoch) error.value = fail(e);
  } finally {
    if (current === epoch) busy.value = false;
  }
}

watch(tab, () => {
  if (tab.value === 'settings' && configVersion.value === undefined && !configDirty.value) hydrateConfig();
});
watch(context, (value, previous) => {
  if (previous && JSON.parse(value).ontologyId !== JSON.parse(previous).ontologyId) {
    void router.replace({ query: { ...route.query, task: undefined } });
  }
  Object.assign(config, { domain: 'ontology', enabled: true, actions: [], automations: [], rules: [], writableObjects: [] });
  tab.value = 'goals';
  configVersion.value = undefined;
  configOriginal.value = JSON.stringify(config);
  epoch++;
  clearTimeout(timer);
  connectionError.value = '';
  error.value = '';
  state.value = null;
  selected.value = null;
  rows.value = [];
  page.value = 1;
  open.value = false;
  busy.value = false;
  pending.value = null;
  storageReady.value = false;
  try {
    const saved = sessionStorage.getItem(storageKey());
    pending.value = saved ? JSON.parse(saved) : null;
    storageReady.value = true;
  } catch {
    error.value = '无法读取原提交恢复记录，本次不发起新目标';
  }
  void refresh();
}, { immediate: true });
watch(() => selected.value?.id, (id) => {
  if (id && route.query.task !== id) void router.replace({ query: { ...route.query, task: id } });
});
watch(() => route.query.task, (id) => {
  if (typeof id === 'string' && id !== selected.value?.id && !busy.value) void openGoal(id);
});
onBeforeUnmount(() => {
  alive = false;
  epoch++;
  clearTimeout(timer);
});
</script>
<template>
  <div class="business-goals">
    <a-alert
      v-if="pending"
      type="info"
      message="有一次提交尚待核对，内容已保留。"
      show-icon
      ><template #action
        ><a-button
          :loading="busy"
          :disabled="readonly"
          @click="recoverSubmission"
          >恢复原提交</a-button
        ></template
      ></a-alert
    >
    <a-alert
      v-if="error || connectionError"
      type="warning"
      :message="
        connectionError ? `连接暂不可用，输入已保留。${connectionError}` : error
      "
      show-icon
    />
    <a-alert
      v-if="!connectionError && state?.enabled && !state.runtime?.ready && !state.runtime?.paused"
      type="warning"
      message="目标消费者离线，新事项将等待处理。"
      show-icon
    />
    <a-tabs :key="context" v-model:active-key="tab" class="goal-workspace-tabs">
      <template #rightExtra
        ><a-space :size="6"
          ><a-button :disabled="busy" @click="refresh">刷新</a-button
          ><a-button
            v-if="tab === 'goals'"
            type="primary"
            :disabled="blocked || !state?.enabled || !!pending || !storageReady"
            @click="begin()"
            >新建事项</a-button
          ></a-space
        ></template
      >
      <a-tab-pane key="goals" tab="事项进展">
        <div
          v-if="state?.ready && (state.profile || rows.length)"
          class="goals-layout"
        >
          <aside class="goals-list" aria-label="事项列表">
            <header>
              <span>{{ total }} 个事项</span>
            </header>
            <div class="goals-list-items scroll-area">
              <button
                v-for="row in rows"
                :key="row.id"
                type="button"
                class="goal-list-item"
                :class="{ selected: row.id === selected?.id }"
                :aria-current="row.id === selected?.id ? 'true' : undefined"
                :disabled="busy"
                :title="`${row.goal}\n${goalStatus(row)}`"
                @click="selectGoal(row)"
              >
                <span class="goal-list-title">{{ row.goal }}</span></button
              ><a-empty
                v-if="!rows.length"
                description="暂无事项"
                :image="undefined"
              />
            </div>
            <footer>
              <a-pagination
                v-model:current="page"
                simple
                :total="total"
                :page-size="10"
                @change="refresh"
              />
            </footer>
          </aside>
          <section class="goals-detail scroll-area" aria-label="事项详情">
            <GoalDetail
              v-if="selected"
              :task="selected"
              :disabled="blocked"
              @update="
                selected = $event;
                refresh();
              "
              @edit="begin"
            />
            <div v-else class="goals-empty">
              <a-empty description="未选择事项" />
            </div>
          </section>
        </div>
        <div v-else class="goals-empty">
          <a-empty
            description="当前工作空间尚未启用事项处理。所有者可在执行策略中配置。"
          />
        </div>
      </a-tab-pane>
      <a-tab-pane v-if="state?.enabled" key="triggers" tab="自动触发"
        ><div class="goals-section-scroll scroll-area">
          <GoalTriggers
            :disabled="blocked"
            @open="openGoal"
          /></div
      ></a-tab-pane>
      <a-tab-pane v-if="state?.canConfigure" key="settings" tab="执行策略">
        <div class="goals-section-scroll scroll-area">
          <section :key="state?.profile?.version" class="settings">
            <header class="settings-heading">
              <div>
                <h2>本空间的执行范围</h2>
              </div>
              <a-button :disabled="blocked" @click="reloadPolicy"
                >重新读取</a-button
              >
            </header>
            <a-form layout="vertical" :disabled="blocked">
              <div class="settings-fields">
                <a-form-item label="工作状态"
                  ><a-switch
                    v-model:checked="config.enabled"
                    checked-children="启用"
                    un-checked-children="停用"
                /></a-form-item>
              </div>
              <a-form-item label="可执行动作"
                ><GoalResourcePicker
                  v-model="config.actions"
                  kind="actions"
                  :disabled="blocked"
              /></a-form-item>
              <a-form-item label="可启动流程"
                ><GoalResourcePicker
                  v-model="config.automations"
                  kind="automations"
                  :disabled="blocked"
              /></a-form-item>
              <a-form-item label="可执行规则效果"
                ><GoalResourcePicker
                  v-model="config.rules"
                  kind="rules"
                  :disabled="blocked"
              /></a-form-item>
              <a-form-item label="可修改对象类型"
                ><GoalResourcePicker
                  v-model="config.writableObjects"
                  kind="objects"
                  :disabled="blocked"
              /></a-form-item>
              <footer class="settings-footer">
                <span class="muted">{{
                  configDirty
                    ? "有未保存的更改"
                    : profileSaved
                      ? "已保存"
                      : "默认配置 · 未保存"
                }}</span
                ><a-button
                  type="primary"
                  :loading="busy"
                  :disabled="blocked || (profileSaved && !configDirty)"
                  @click="saveProfile"
                  >保存策略</a-button
                >
              </footer>
            </a-form>
          </section>
        </div>
      </a-tab-pane>
    </a-tabs>
    <a-modal
      :open="open"
      :title="editing ? '调整当前事项' : '新建事项'"
      :width="720"
      :mask-closable="false"
      :confirm-loading="busy"
      :ok-button-props="{
        disabled: blocked || !!pending || !storageReady || !draft.goal.trim(),
      }"
      :cancel-button-props="{ disabled: busy }"
      :closable="!busy"
      ok-text="保存并继续"
      cancel-text="取消"
      @ok="submit"
      @cancel="closeComposer"
      ><a-alert
        v-if="pending"
        type="warning"
        message="原提交结果尚未确认，已保留原内容。"
        show-icon
        ><template #action
          ><a-button
            :disabled="blocked"
            :loading="busy"
            @click="recoverSubmission"
            >恢复原提交</a-button
          ></template
        ></a-alert
      ><GoalComposer
        :key="`${editing?.id ?? 'new'}:${key}`"
        v-model="draft"
        :disabled="blocked || !!pending"
        :office="!!draft.officeRequirement"
        /><a-alert
        v-if="error"
        type="warning"
        :message="error"
    /></a-modal>
  </div>
</template>
<style scoped>
.business-goals {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  min-height: 0;
  gap: 10px;
  font-size: var(--font-body, 13px);
}
.goal-workspace-tabs {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  background: var(--surface-panel, var(--g1));
  border: 1px solid var(--line-subtle, var(--g5));
  border-radius: var(--radius-panel, 8px);
  overflow: hidden;
}
.goal-workspace-tabs :deep(> .ant-tabs-nav) {
  flex: none;
  margin: 0;
  padding: 0 16px;
  min-height: 48px;
}
.goal-workspace-tabs :deep(> .ant-tabs-content-holder) {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.goal-workspace-tabs :deep(> .ant-tabs-content-holder > .ant-tabs-content) {
  height: 100%;
}
.goal-workspace-tabs :deep(.ant-tabs-tabpane) {
  height: 100%;
  min-height: 0;
}
.goal-workspace-tabs :deep(.ant-tabs-tab) {
  font-size: var(--font-body, 13px);
  padding: 13px 0;
}
.goals-layout {
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr);
  height: 100%;
  min-height: 0;
}
.goals-list {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  border-right: 1px solid var(--line-subtle, var(--g5));
  background: var(--surface-subtle, var(--g2));
}
.goals-list > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 14px;
  min-height: 42px;
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}
.goals-list-items {
  flex: 1;
  padding: 4px 8px 12px;
  overflow: auto;
}
.goals-list > footer {
  flex: none;
  display: flex;
  justify-content: center;
  padding: 10px 12px;
  border-top: 1px solid var(--line-subtle, var(--g5));
}
.goal-list-item {
  display: block;
  width: 100%;
  border: 0;
  text-align: left;
  color: inherit;
  background: transparent;
  padding: 12px 10px;
  border-radius: 6px;
  cursor: pointer;
  margin-bottom: 3px;
  font: inherit;
}
.goal-list-item:hover {
  background: var(--g4);
}
.goal-list-item.selected {
  background: var(--brand-bg);
  color: var(--text-1);
}
.goal-list-item:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: -2px;
}
.goal-list-item:disabled {
  opacity: 0.6;
  cursor: default;
}
.goal-list-title {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.65;
  font-size: var(--font-body, 13px);
  font-weight: 400;
}


.goals-detail {
  min-width: 0;
  min-height: 0;
  overflow: auto;
  background: var(--surface-panel, var(--g1));
}
.goals-empty {
  height: 100%;
  min-height: 200px;
  display: grid;
  place-content: center;
  padding: 24px;
  box-sizing: border-box;
}
.goals-section-scroll {
  height: 100%;
  box-sizing: border-box;
  overflow: auto;
  padding: 20px 24px;
}
.settings {
  max-width: 760px;
  margin: 0 auto;
}
.settings-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 20px;
}
.settings h2 {
  font-size: var(--font-section, 14px);
  font-weight: 500;
  margin: 0 0 4px;
}
.muted {
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
  line-height: 1.7;
  margin: 0;
}
.settings-fields {
  max-width: 240px;
}
.settings-footer {
  position: sticky;
  bottom: -20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 0;
  background: var(--surface-panel, var(--g1));
  border-top: 1px solid var(--line-subtle, var(--g5));
  margin-top: 20px;
}
@media (max-width: 900px) {
  .goals-layout {
    grid-template-columns: 230px minmax(0, 1fr);
  }
  .goals-section-scroll {
    padding: 16px;
  }
  .goal-workspace-tabs :deep(> .ant-tabs-nav) {
    padding: 0 12px;
  }
}
@media (max-width: 640px) {
  .goals-layout {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: 190px minmax(0, 1fr);
  }
  .goals-list {
    border-right: 0;
    border-bottom: 1px solid var(--line-subtle, var(--g5));
  }
  .goals-list > header {
    min-height: 32px;
    padding: 4px 12px;
  }
  .goals-list > footer {
    padding: 5px;
  }
  .goal-list-item {
    padding: 7px 9px;
  }
  .goal-list-title {
    -webkit-line-clamp: 1;
  }
  
  .settings-fields {
    grid-template-columns: minmax(0, 1fr);
  }
  .goal-workspace-tabs :deep(.ant-tabs-nav-operations) {
    margin-left: 4px;
  }
}
</style>
