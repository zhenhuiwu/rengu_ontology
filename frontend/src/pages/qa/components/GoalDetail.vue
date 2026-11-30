<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import * as goals from '@/api/goals';
import { cancelReadTask, pauseReadTask, resumeReadTask, type ReadTask } from '@/api/qaTasks';
import GoalCriterion from './GoalCriterion.vue';
import GoalWorld from './GoalWorld.vue';
import GoalPlanValidation from './GoalPlanValidation.vue';
import { goalStatus, goalTools, goalModeLabel } from '../goalPresentation';
import { goalReadWait } from '../goalReply';
import AutomationDrawer from '@/pages/ontology/parts/AutomationDrawer.vue';
import FunctionJobs from '@/pages/functions/FunctionJobs.vue';
import Disclosure from '@/components/Disclosure.vue';
import { useRouter } from 'vue-router';
import { currentApiContext } from '@/api/http';
const props = defineProps<{ task: ReadTask; disabled?: boolean }>();
const emit = defineEmits<{ update: [task: ReadTask]; edit: [task: ReadTask] }>();
const busy = ref(false);
const error = ref('');
const reply = ref('');
const more = ref<ReadTask['steps']>([]);
const cursor = ref<number | null>();
const router = useRouter();
const flowOpen = ref(false);
const flowId = ref('');
const jobId = ref('');
const resourceDetail = ref<{ kind: string; id: string } | null>(null);

/** 同一资源只保留一条：先取等待中的引用，再补已发生步骤里的结果。 */
const resources = computed(() => {
  const refs = [
    ...(props.task.goalRuntime?.waiting?.resources || []),
    ...[...more.value, ...props.task.steps].flatMap(step => (
      step.result?.resource ? [step.result.resource as { kind: string; id: string }] : []
    )),
  ];
  return [...new Map(refs.map(item => [`${item.kind}:${item.id}`, item])).values()];
});

function openResource(item: { kind: string; id: string }) {
  if (item.kind === 'automation') {
    flowId.value = item.id;
    flowOpen.value = true;
    return;
  }
  if (item.kind === 'function') {
    jobId.value = item.id;
    return;
  }
  if (item.kind === 'action') {
    void router.push({ path: '/use/ops/actions', query: { ontology: currentApiContext().ontologyId, act: item.id } });
    return;
  }
  resourceDetail.value = item;
}

const runtime = computed(() => props.task.goalRuntime);
const status = computed(() => goalStatus(props.task));
const automaticWait = computed(() => goalReadWait(props.task));
const recentEvidence = computed(() => props.task.steps.filter(step => (
  step.state === 'completed'
  && step.operation === 'goal_tool'
  && step.goalRevision === props.task.goalRevision
  && step.result?.deferred !== true
)).slice(-4));
const mainAcceptance = computed(() => (
  runtime.value?.planVerification?.length
    ? runtime.value.lastAcceptance?.children?.[0]
    : runtime.value?.lastAcceptance
));
const title = computed(() => {
  const first = props.task.goal.split(/[：。\n]/)[0] || props.task.goal;
  return first.length >= 6 ? first.slice(0, 72) : props.task.goal.slice(0, 72);
});
const terminal = computed(() => ['completed', 'cancelled', 'budget_exhausted'].includes(props.task.state));

watch(() => props.task.id, () => {
  more.value = [];
  cursor.value = props.task.olderStepsCursor;
  reply.value = '';
  error.value = '';
}, { immediate: true });

async function control(name: string) {
  if (busy.value || props.disabled) return;
  const task = props.task;
  const id = task.id;
  busy.value = true;
  error.value = '';
  try {
    const result = name === 'approve' ? await goals.approve(task)
      : name === 'answer' ? await goals.answer(task, reply.value)
        : name === 'replan' ? await goals.replan(task)
          : await ({ pause: pauseReadTask, resume: resumeReadTask, cancel: cancelReadTask }[name]!)(id, task.version);
    // 返回时卡片可能已换成另一条事项，旧结果不能写进去。
    if (props.task.id === id) {
      reply.value = '';
      emit('update', result);
    }
  } catch (e) {
    if (props.task.id === id) error.value = e instanceof Error ? e.message : '操作失败，请核对当前任务状态';
  } finally {
    busy.value = false;
  }
}

async function older() {
  const id = props.task.id;
  busy.value = true;
  try {
    const result = await goals.steps(id, cursor.value || undefined);
    if (props.task.id === id) {
      more.value = [...result.items, ...more.value];
      cursor.value = result.nextCursor;
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '历史读取失败';
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <article v-if="runtime" v-show="!flowOpen" class="goal-detail" :aria-busy="busy">
    <header class="goal-heading">
      <div class="goal-heading-copy">
        <div class="goal-context">
          <span>{{ goalModeLabel(runtime.mode, runtime.authorization) }}</span
          ><span
            class="goal-state"
            :class="{
              complete: runtime.phase === 'achieved',
              attention: ['blocked', 'unknown', 'failed'].includes(task.state),
            }"
            >{{ status }}</span
          >
        </div>
        <h3>{{ title }}</h3>
        <Disclosure v-if="task.goal !== title" class="goal-request" title="完整事项">
          <p class="goal-summary">{{ task.goal }}</p>
        </Disclosure>
      </div>
      <a-space :size="6">
        <a-button
          v-if="
            runtime.phase === 'plan_ready' && task.state === 'waiting_input'
          "
          type="primary"
          :disabled="disabled || busy"
          :loading="busy"
          @click="control('approve')"
          >批准执行</a-button
        >
        <a-button
          v-if="['queued', 'running', 'waiting_action'].includes(task.state)"
          :disabled="disabled || busy"
          @click="control('pause')"
          >暂停</a-button
        >
        <a-button
          v-if="['paused', 'blocked', 'unknown', 'failed'].includes(task.state)"
          :disabled="disabled || busy"
          @click="control('resume')"
          >{{ task.state === "unknown" ? "核对原运行" : "继续处理" }}</a-button
        >
        <a-dropdown v-if="!terminal" :trigger="['click']"
          ><a-button :disabled="disabled || busy" aria-label="更多事项操作"
            >更多</a-button
          ><template #overlay
            ><a-menu>
              <a-menu-item
                key="edit"
                :disabled="disabled || busy"
                @click="emit('edit', task)"
                >调整事项</a-menu-item
              >
              <a-menu-item
                v-if="
                  ['blocked', 'failed'].includes(task.state) ||
                  runtime.phase === 'plan_ready'
                "
                key="replan"
                :disabled="disabled || busy"
                @click="control('replan')"
                >重新规划</a-menu-item
              >
              <a-menu-item
                v-if="!runtime.cancelRequested"
                key="cancel"
                danger
                :disabled="disabled || busy"
                @click="control('cancel')"
                >取消事项</a-menu-item
              >
            </a-menu></template
          ></a-dropdown
        >
      </a-space>
    </header>
    <a-alert
      v-if="
        task.evidenceUnavailable ||
        (task.state !== 'cancelled' && task.error) ||
        error
      "
      type="warning"
      show-icon
      :message="error || task.evidenceUnavailable || task.error?.message"
    />
    <p
      v-if="!task.evidenceUnavailable && task.conclusion?.aiExplanation"
      class="goal-result"
    >
      {{ task.conclusion.aiExplanation }}
    </p>
    <section
      v-if="runtime.question && runtime.phase === 'clarifying'"
      class="goal-question"
    >
      <h4>{{ runtime.question }}</h4>
      <a-textarea
        v-model:value="reply"
        :maxlength="4000"
        :rows="2"
        placeholder="补充后继续处理"
        :disabled="disabled || busy"
      />
      <a-space
        ><a-button
          type="primary"
          :disabled="disabled || busy || !reply.trim()"
          @click="control('answer')"
          >补充并继续</a-button
        ><a-button
          v-if="runtime.questionKind === 'scope'"
          :disabled="disabled || busy"
          @click="emit('edit', task)"
          >选择处理对象</a-button
        ></a-space
      >
    </section>
    <div v-if="runtime.phase === 'waiting_data'" class="goal-wait">
      <p>{{ runtime.waitReason }}</p>
      <a-button
        type="link"
        :disabled="disabled || busy"
        @click="control('resume')"
        >立即核验</a-button
      >
    </div>
    <div v-else-if="automaticWait" class="goal-wait" role="status"><p>{{ automaticWait }}</p></div>
    <Disclosure
      v-if="runtime.plan && !task.evidenceUnavailable"
      class="goal-support goal-plan"
      :default-open="runtime.phase === 'plan_ready' || runtime.phase === 'executing'"
      title="操作方案"
    >
      <template #extra>{{ runtime.plan.steps.length }} 个步骤</template>
      <p v-if="runtime.plan.summary" class="goal-summary">
        {{ runtime.plan.summary }}
      </p>
      <ol class="goal-progress">
        <li v-for="step in runtime.plan.steps" :key="step.id">
          <span class="goal-dot" :class="{ done: runtime.done?.[step.id] }" />
          <div class="goal-step-copy">
            <div class="goal-step-heading">
              <strong>{{ step.name }}</strong
              ><small>{{
                runtime.done?.[step.id]
                  ? "已完成"
                  : task.state === "completed"
                    ? "已核验"
                    : "待处理"
              }}</small>
            </div>
            <Disclosure title="操作内容">
              <p v-if="step.dependsOn.length" class="goal-muted">
                依赖
                {{
                  step.dependsOn
                    .map(
                      (id) =>
                        runtime?.plan?.steps.find((s) => s.id === id)?.name ||
                        id,
                    )
                    .join("、")
                }}
              </p>
              <pre>{{ JSON.stringify(step.arguments, null, 2) }}</pre>
            </Disclosure>
          </div>
        </li>
      </ol>
    </Disclosure>
    <section
      v-else-if="
        recentEvidence.length && !task.evidenceUnavailable && !terminal
      "
      class="goal-activity"
    >
      <h4>最近进展</h4>
      <ul>
        <li v-for="step in recentEvidence" :key="step.id">
          <span class="goal-dot done" />{{
            goalTools[String(step.params?.tool)] || step.name
          }}
        </li>
      </ul>
    </section>
    <Disclosure
      v-if="resources.length || cursor"
      class="goal-support"
      :default-open="!!runtime.waiting"
      title="关联运行"
    >
      <template #extra>{{ resources.length }}</template>
      <div class="goal-resource-list">
        <button
          v-for="r in resources"
          :key="r.kind + r.id"
          type="button"
          class="goal-resource"
          @click="openResource(r)"
        >
          <span>{{
            {
              function: "计算详情",
              automation: "流程详情",
              action: "动作回执",
            }[r.kind] || "运行详情"
          }}</span
          ><small>{{ r.id }}</small></button
        ><a-button v-if="cursor" :loading="busy" @click="older"
          >读取更早的运行</a-button
        >
      </div>
    </Disclosure>
    <Disclosure
      v-if="!task.evidenceUnavailable"
      class="goal-support"
      :default-open="
        runtime.phase === 'unverifiable' || runtime.phase === 'effect_mismatch'
      "
      title="验收与依据"
    >
      <section v-if="runtime.deliverable === 'business' && runtime.acceptance">
        <GoalCriterion
          :criterion="runtime.acceptance"
          :result="mainAcceptance"
          :labels="runtime.acceptanceLabels"
        />
        <Disclosure v-if="runtime.planVerification?.length" title="方案承诺">
          <GoalCriterion
            v-for="(condition, index) in runtime.planVerification"
            :key="index"
            :criterion="condition"
            :result="runtime.lastAcceptance?.children?.[index + 1]"
          />
        </Disclosure>
        <p v-if="task.nextWakeAt && !automaticWait" class="goal-muted">
          {{ runtime.phase === "waiting_data" && !runtime.dataPollIntervalSeconds ? "等待截止时间" : "下次检查" }}
          {{ new Date(task.nextWakeAt).toLocaleString() }}
        </p>
      </section>
      <GoalWorld :task="task" />
      <GoalPlanValidation :task="task" :disabled="disabled || busy" />
      <section v-if="runtime.requiredWork?.length">
        <h4>必需工作</h4>
        <ul class="goal-progress">
          <li v-for="item in runtime.requiredWork" :key="item.id">
            <div>
              <strong>{{ item.name || item.resourceId }}</strong
              ><small>{{
                runtime.requiredWorkState?.find((s) => s.id === item.id)
                  ?.status === "satisfied"
                  ? "已取得成功结果"
                  : "结果待核对"
              }}</small>
              <p class="goal-muted">{{ item.requestText }}</p>
              <Disclosure title="固定版本与证据">
                <p>{{ item.resourceId }} · {{ item.version }}</p>
                <p>
                  证据
                  {{
                    runtime.requiredWorkState?.find((s) => s.id === item.id)
                      ?.evidenceStepId || "尚无成功结果"
                  }}
                </p>
              </Disclosure>
            </div>
          </li>
        </ul>
      </section>
    </Disclosure>
    <Disclosure class="goal-support goal-evidence" title="处理记录">
      <template #extra>{{ task.id }}</template>
      <a-button v-if="cursor" :loading="busy" @click="older"
        >读取更早记录</a-button
      >
      <Disclosure v-for="step in [...more, ...task.steps]" :key="step.id" :title="`${step.name || step.operation} · ${step.state}`">
        <p v-if="step.errorMessage" class="goal-error">
          {{ step.errorMessage }}
        </p>
        <pre>{{
          JSON.stringify(
            { arguments: step.params, result: step.result },
            null,
            2,
          )
        }}</pre>
      </Disclosure>
      <p class="goal-muted">
        截止 {{ new Date(runtime.deadline).toLocaleString() }} ·
        <template v-if="task.budget.windowSeconds">
          最近 {{ task.budget.windowSeconds }} 秒（读取 {{ task.budget.used }}/{{ task.budget.limit }}<template
            v-if="task.budget.modelLimit != null">、模型 {{ task.budget.modelUsed }}/{{ task.budget.modelLimit }}</template><template
            v-if="task.budget.toolLimit != null">、工具 {{ task.budget.toolUsed }}/{{ task.budget.toolLimit }}</template>）
        </template>
        <template v-else>模型 {{ task.budget.modelUsed }}/{{ task.budget.modelLimit }} · 读取 {{ task.budget.used }}/{{ task.budget.limit }}</template>
        <template v-if="task.budget.totalReads != null"> · 累计读取 {{ task.budget.totalReads }} 次</template>
      </p>
    </Disclosure>
  </article>
  <AutomationDrawer v-if="flowOpen" v-model:open="flowOpen" :run-id="flowId" />
  <FunctionJobs v-if="jobId" :job-id="jobId" @select="jobId = $event" />
  <a-modal :open="!!resourceDetail" title="运行引用" :footer="null" @cancel="resourceDetail = null">
    <pre>{{ JSON.stringify(resourceDetail, null, 2) }}</pre>
  </a-modal>
</template>
<style scoped>
.goal-detail {
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
  padding: 20px;
  background: var(--surface-panel, var(--g1));
  font-size: var(--font-body, 13px);
  line-height: 1.65;
}
.goal-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 18px;
}
.goal-heading-copy {
  min-width: 0;
  flex: 1;
}
.goal-context {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 6px;
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
}
.goal-heading h3 {
  margin: 0;
  font-size: var(--font-section, 14px);
  font-weight: 500;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.goal-state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--text-2);
}
.goal-state::before {
  content: "";
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--brand);
}
.goal-state.complete::before {
  background: var(--success);
}
.goal-state.attention::before {
  background: var(--warning);
}
.goal-request {
  margin-top: 6px;
}
.goal-result {
  margin: 0 0 20px;
  white-space: pre-wrap;
  font-size: var(--font-body, 13px);
  font-weight: 400;
  line-height: 1.75;
  overflow-wrap: anywhere;
}
.goal-summary {
  margin: 12px 0;
  color: var(--text-2);
  font-size: var(--font-body, 13px);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.goal-support {
  padding: 0;
}
.goal-support :deep(.dc-head) {
  min-height: 42px;
  font-size: var(--font-caption, 12px);
}
.goal-support section {
  padding: 12px 0;
  border-top: 1px solid var(--line-subtle, var(--g5));
}
.goal-detail h4 {
  margin: 0 0 10px;
  font-size: var(--font-body, 13px);
  font-weight: 500;
}
.goal-question {
  display: grid;
  gap: 10px;
  margin: 14px 0 20px;
  padding: 14px;
  background: var(--surface-subtle, var(--g2));
  border: 1px solid var(--line-subtle, var(--g5));
  border-radius: var(--radius-panel, 8px);
}
.goal-question h4 {
  margin: 0;
}
.goal-wait {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin: 16px 0;
  padding: 12px 0;
}
.goal-wait p {
  margin: 0;
  flex: 1;
  color: var(--text-2);
}
.goal-wait .ant-btn {
  flex: none;
}
.goal-progress {
  list-style: none;
  margin: 0 0 12px;
  padding: 0;
}
.goal-progress li {
  display: flex;
  gap: 10px;
  padding: 10px 0;
}
.goal-dot {
  width: 6px;
  height: 6px;
  border: 1px solid var(--g7);
  border-radius: 50%;
  flex: none;
  margin-top: 7px;
}
.goal-dot.done {
  background: var(--text-3);
  border-color: var(--text-3);
}
.goal-step-copy {
  flex: 1;
  min-width: 0;
}
.goal-step-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.goal-progress strong {
  font-weight: 400;
  font-size: var(--font-body, 13px);
}
.goal-progress small {
  display: block;
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}
.goal-step-heading small {
  flex: none;
}
.goal-activity {
  padding: 12px 0;
}
.goal-activity ul {
  list-style: none;
  padding: 0;
  margin: 0;
}
.goal-activity li {
  display: flex;
  gap: 10px;
  padding: 6px 0;
  color: var(--text-2);
}
.goal-resource-list {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  padding-bottom: 14px;
}
.goal-resource {
  display: grid;
  gap: 3px;
  min-width: 150px;
  max-width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--line-subtle, var(--g5));
  border-radius: 6px;
  background: var(--surface-subtle, var(--g2));
  color: var(--text-1);
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.goal-resource small {
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
  overflow-wrap: anywhere;
}
.goal-resource:hover {
  border-color: var(--brand);
}
.goal-detail :deep(.dc .dc) {
  margin-bottom: 8px;
}
.goal-resource:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}
.goal-detail pre {
  max-height: 300px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: var(--font-caption, 12px);
  padding: 12px;
  background: var(--surface-subtle, var(--g2));
  border-radius: 6px;
}
.goal-muted {
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
  margin: 8px 0;
}
.goal-error {
  color: var(--error);
}
@media (max-width: 700px) {
  .goal-detail {
    padding: 16px;
  }
  .goal-heading {
    flex-wrap: wrap;
  }
  .goal-heading-copy {
    flex-basis: 100%;
  }
  .goal-step-heading {
    display: block;
  }
  .goal-wait {
    display: block;
  }
}
</style>
