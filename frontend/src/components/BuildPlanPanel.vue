<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useAppStore } from '@/stores/app';
import { currentApiContext, apiClient } from '@/api/http';
import { invalidateStaticAfterWrite } from '@/api/static';
import { invalidateActionSnapshot } from '@/api/action';
import { applyBuildStep, createBuildPlan, generateBuildPlan, getBuildPlan, listBuildPlans, reviewBuildStep, reviseBuildStep, type BuildPlan, type BuildPlanSummary, type BuildStep } from '@/api/autoOntologyPlans';
import Disclosure from '@/components/Disclosure.vue';

const app = useAppStore();
const plans = ref<BuildPlanSummary[]>([]);
const plan = ref<BuildPlan | null>(null);
const selected = ref('');
const request = ref('');
const imported = ref('');
const showImport = ref(false);
const busy = ref(false);
const error = ref('');
const fields = ref<Record<string, string[]>>({});
const editing = ref('');
const patchText = ref('');
const scope = computed(() => JSON.stringify([app.ontologyId, currentApiContext().demoAs || app.persona, currentApiContext().ver, currentApiContext().previewAs]));
const readonly = computed(() => !!currentApiContext().ver || !!currentApiContext().previewAs);
const status: Record<string, string> = { pending: '待审阅', reviewed: '已审阅', failed: '保存失败', applied: '已保存', completed: '已完成' };
const targetNames: Record<string,string> = {object:'对象',relation:'关系',action:'动作',metric:'指标',dimension:'维度',dictionary:'字典',knowledge:'业务知识',event:'事件',rule:'规则',function:'函数',lifecycle:'生命周期',shared_property:'共享属性',interface:'对象接口',collection:'对象集合',governance:'治理策略',connection:'数据连接',read_binding:'数据绑定'};
let generation = 0;
const display = (value: unknown) => value === undefined ? '未配置' : JSON.stringify(value, null, 2);
const ready = (step: BuildStep) => step.dependsOn.every(key => plan.value?.steps.some(item => item.key === key && item.state === 'applied'));
function accept(value: BuildPlan) {
  plan.value = value;
  selected.value = value.id;
  fields.value = Object.fromEntries(value.steps.map(step => [step.key, fields.value[step.key]?.filter(key => Object.prototype.hasOwnProperty.call(step.review?.patch ?? {}, key)) ?? []]));
}
async function run(operation: () => Promise<void>) {
  if (busy.value) return;
  const token = ++generation;
  busy.value = true;
  error.value = '';
  try { await operation(); }
  catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '计划操作失败，请刷新核对原记录'; }
  finally { if (token === generation) busy.value = false; }
}
async function refresh() {
  const token = generation;
  const response = await listBuildPlans();
  if (token !== generation) return;
  plans.value = response.items;
  const id = selected.value || response.items[0]?.id;
  if (id) {
    const value = await getBuildPlan(id);
    if (token === generation) accept(value);
  }
}
async function choose(id: string) {
  await run(async () => {
    const token = generation;
    const value = await getBuildPlan(id);
    if (token === generation) { fields.value = {}; editing.value = ''; accept(value); }
  });
}
async function create(useJson = false) {
  await run(async () => {
    const token = generation;
    const value = useJson ? await createBuildPlan(JSON.parse(imported.value)) : await generateBuildPlan(request.value.trim());
    if (token !== generation) return;
    fields.value = {}; accept(value); request.value = ''; imported.value = ''; showImport.value = false;
    await refresh();
  });
}
async function review(step: BuildStep) {
  if (!plan.value) return;
  await run(async () => {
    const token = generation;
    const value = await reviewBuildStep(plan.value!.id, step.key, plan.value!.lockVersion);
    if (token === generation) { accept(value); fields.value[step.key] = Object.keys(value.steps.find(item => item.key === step.key)?.review?.patch ?? {}); }
  });
}
async function apply(step: BuildStep) {
  if (!plan.value || !step.review) return;
  await run(async () => {
    const token = generation;
    const value = await applyBuildStep(plan.value!.id, step.key, plan.value!.lockVersion, step.review!.digest, fields.value[step.key] ?? []);
    if (token !== generation) return;
    accept(value);
    const saved = value.steps.find(item => item.key === step.key);
    if (saved?.state === 'applied' && saved.receipt?.ver) {
      invalidateStaticAfterWrite(saved.receipt.ver);
      invalidateActionSnapshot();
      const api = apiClient('static');
      await Promise.all([api.get('/meta/capabilities'), api.get('/releases/current')]);
    }
    await refresh();
  });
}
function startRevision(step: BuildStep) {
  editing.value = step.key;
  patchText.value = display(step.patch);
}
async function saveRevision(step: BuildStep) {
  if (!plan.value) return;
  await run(async () => {
    const token = generation;
    const value = await reviseBuildStep(plan.value!.id, step.key, plan.value!.lockVersion, JSON.parse(patchText.value));
    if (token !== generation) return;
    accept(value); editing.value = ''; fields.value[step.key] = [];
    const reviewed = await reviewBuildStep(value.id, step.key, value.lockVersion);
    if (token !== generation) return;
    accept(reviewed);
    fields.value[step.key] = Object.keys(reviewed.steps.find(item => item.key === step.key)?.review?.patch ?? {});
  });
}
watch(scope, () => {
  generation++; busy.value = false; plan.value = null; plans.value = []; selected.value = '';
  request.value = ''; imported.value = ''; fields.value = {}; editing.value = ''; error.value = '';
  void run(refresh);
}, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => generation++);
function onSelectPlan(value: unknown) {
  if (typeof value === 'string' && value) void choose(value);
}
</script>

<template>
  <div class="build-plans">
    <div class="plan-controls">
      <a-select :value="selected || undefined" placeholder="选择已保存构建计划" aria-label="构建计划" :disabled="busy" @change="onSelectPlan">
        <a-select-option v-for="item in plans" :key="item.id" :value="item.id">{{ item.title }} · {{ status[item.state] || item.state }}</a-select-option>
      </a-select>
      <a-button :loading="busy" @click="run(refresh)">刷新计划</a-button>
    </div>
    <a-alert v-if="readonly" type="info" show-icon message="当前处于历史或预览模式，计划仅供查看" />
    <div v-if="!readonly" class="plan-create">
      <a-textarea v-model:value="request" :disabled="busy" :maxlength="4000" :auto-size="{ minRows: 2, maxRows: 4 }" aria-label="跨模块构建需求" placeholder="描述完整构建需求，例如订单对象、客户关系、统计指标以及事件规则" />
      <div class="plan-buttons"><a-button type="primary" :disabled="busy || !request.trim()" @click="create()">生成并保存计划</a-button><a-button :disabled="busy" @click="showImport = !showImport">{{ showImport ? '收起JSON' : '录入计划JSON' }}</a-button></div>
      <template v-if="showImport">
        <p class="plan-help">计划格式为 title 和 steps。步骤包含 key、target、targetId、dependsOn、patch。新建 targetId 为 null，依赖中的真实保存编号可用 ${步骤key} 引用。</p>
        <a-textarea v-model:value="imported" :disabled="busy" :auto-size="{ minRows: 4, maxRows: 10 }" aria-label="构建计划JSON" />
        <a-button :disabled="busy || !imported.trim()" @click="create(true)">保存录入计划</a-button>
      </template>
    </div>
    <a-alert v-if="error" type="error" show-icon :message="error" />
    <div v-if="plan" class="plan-steps">
      <Disclosure v-if="plan.specification?.verification?.engineering?.some(item => item.readiness !== 'configured')" title="待补工程配置">
        <template v-for="item in plan.specification.verification.engineering" :key="item.objectType">
          <div v-if="item.readiness !== 'configured'"><strong>{{ item.name || item.objectType }}</strong><p v-for="gap in item.gaps" :key="gap.code">{{ gap.message }}</p></div>
        </template>
      </Disclosure>
      <Disclosure v-if="plan.coverage?.questions.length" title="需求覆盖">
        <p v-for="item in plan.coverage.questions" :key="item.id">{{ item.question }} · {{ item.state === 'saved' ? '定义已保存' : item.state === 'planned' ? '已纳入构建' : '待补齐' }}<template v-if="item.deferred"> · {{ item.deferred }}</template></p>
      </Disclosure>
      <h3>{{ plan.title }} <small>{{ status[plan.state] || plan.state }} · 修订 {{ plan.lockVersion }}</small></h3>
      <p class="plan-help">逐步审阅后保存定义。每步保存回执持久保留，刷新后可接续。定义变化需重新审阅。</p>
      <article v-for="(step, index) in plan.steps" :key="step.key" class="plan-step">
        <div class="step-title"><strong>{{ index + 1 }}. {{ targetNames[step.target] || step.target }} {{ step.targetId ? `· ${step.targetId}` : '' }}</strong><a-tag :color="step.state === 'applied' ? 'success' : step.state === 'failed' ? 'error' : 'default'">{{ status[step.state] }}</a-tag></div>
        <p v-if="step.dependsOn.length" class="plan-help">依赖 {{ step.dependsOn.join('、') }} {{ ready(step) ? '已就绪' : '待完成' }}</p>
        <a-alert v-if="step.error" type="error" :message="step.error.message" :description="step.error.code" show-icon />
        <ul v-if="step.error?.issues?.length" class="plan-issues"><li v-for="(issue, issueIndex) in step.error.issues" :key="issueIndex"><strong>{{ issue.field || issue.code || issue.reason }}</strong> {{ issue.message }}</li></ul>
        <p v-if="step.receipt" class="plan-receipt" role="status">已保存 {{ step.receipt.targetId }}</p>
        <template v-if="editing === step.key">
          <a-textarea v-model:value="patchText" :disabled="busy" :auto-size="{ minRows: 5, maxRows: 14 }" :aria-label="`${step.key}字段JSON`" />
          <div class="plan-buttons"><a-button :disabled="busy" @click="saveRevision(step)">保存字段并重新审阅</a-button><a-button :disabled="busy" @click="editing = ''">取消编辑</a-button></div>
        </template>
        <template v-else>
          <Disclosure v-if="!step.review" title="查看待审阅字段"><pre>{{ display(step.patch) }}</pre></Disclosure>
          <div v-if="step.review" class="step-review">
            <a-alert v-if="step.review.changedSincePlanning" type="warning" show-icon message="定义已变化，请核对当前原值与建议差异" />
            <a-checkbox-group v-if="step.state !== 'applied'" v-model:value="fields[step.key]" :options="Object.keys(step.review.patch)" :disabled="busy || readonly" />
            <Disclosure v-for="section in step.review.sections" :key="section.section" default-open :title="`${section.section} · ${section.rows.length} 项差异`">
              <div v-for="row in section.rows" :key="row.key" class="diff-row"><strong>{{ row.key }} {{ row.op }}</strong><div class="diff-values"><div><small>原值</small><pre>{{ display(row.before) }}</pre></div><div><small>建议值</small><pre>{{ display(row.after) }}</pre></div></div></div>
            </Disclosure>
          </div>
          <div v-if="step.state !== 'applied' && !readonly" class="plan-buttons">
            <a-button :disabled="busy || !ready(step)" @click="review(step)">{{ step.review ? '重新读取并审阅' : '读取原定义并审阅' }}</a-button>
            <a-button :disabled="busy" @click="startRevision(step)">编辑步骤字段</a-button>
            <a-popconfirm v-if="step.review" title="保存勾选的定义差异并生成工作修订？" ok-text="保存" cancel-text="取消" @confirm="apply(step)"><a-button type="primary" :disabled="busy || !ready(step) || !fields[step.key]?.length">采用所选差异并保存</a-button></a-popconfirm>
          </div>
        </template>
      </article>
    </div>
    <a-empty v-else-if="!busy" description="尚无构建计划" />
  </div>
</template>

<style scoped>
.build-plans { flex: 1; min-height: 0; overflow: auto; padding: 20px; display: flex; flex-direction: column; gap: 16px; }
.plan-controls, .plan-buttons, .step-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.plan-controls :deep(.ant-select) { flex: 1; min-width: 220px; }
.plan-create, .plan-steps, .step-review { display: flex; flex-direction: column; gap: 12px; }
.plan-help, small { margin: 0; color: var(--g8); font-size: var(--fs-12); }
h3 { margin: 0; font-size: var(--fs-16); font-weight: var(--fw-strong); color: var(--g10); }
h3 small { margin-left: 8px; font-weight: var(--fw-regular); }
.plan-step { border: var(--border); border-radius: 10px; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
.step-title { justify-content: space-between; }
.plan-steps :deep(.dc) { border: var(--border); border-radius: 6px; padding: 0 10px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: 4px 0 0; font-size: var(--fs-12); max-height: 260px; overflow: auto; }
.diff-row { padding: 8px 0; border-top: var(--border); }
.diff-values { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.diff-values > div { background: var(--g2); padding: 8px; border-radius: 4px; }
.plan-receipt { margin: 0; color: var(--success); overflow-wrap: anywhere; }
.plan-issues { margin: 0; padding-left: 20px; color: var(--g9); font-size: var(--fs-12); overflow-wrap: anywhere; }
@media (max-width: 640px) { .diff-values { grid-template-columns: 1fr; } }
</style>
