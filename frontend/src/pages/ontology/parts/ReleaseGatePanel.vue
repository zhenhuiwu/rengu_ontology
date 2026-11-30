<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef, ref, watch } from 'vue';
import { currentApiContext, isApiError } from '@/api/http';
import { checkReleaseGate, fetchCurrentAfterWrite, type BranchReleaseReview, type ReleasePrecheck } from '@/api/static';
import BusinessReleaseGate from './BusinessReleaseGate.vue';

const props = defineProps<{ branch?: BranchReleaseReview; disabled?: boolean }>();
const result = shallowRef<ReleasePrecheck>();
const lockVersion = ref<number>();
const pending = ref<'inspect' | 'run'>();
const error = ref('');
const businessBusy = ref(false);
const quality = computed(() => result.value?.quality);
const evaluating = computed(() => quality.value?.code === 'QA_EVAL_GATE_RUNNING');
const selectedOnly = computed(() => quality.value?.code === 'QA_EVAL_GATE_SELECTED_ONLY');
const canRun = computed(() => quality.value?.enabled && !result.value?.impact.length && !props.disabled
  && !pending.value && !evaluating.value && !selectedOnly.value && !error.value && lockVersion.value !== undefined);
const canProceed = computed(() => result.value?.blocked === false && !businessBusy.value && !evaluating.value && !pending.value && !error.value);
const context = () => JSON.stringify([currentApiContext(), props.branch]);
const evaluationRoute = computed(() => ({
  path: '/build/ontology/qa-tuning',
  query: { ontology: currentApiContext().ontologyId ?? undefined, tab: 'eval' },
}));
let request: AbortController | undefined;
let poll: ReturnType<typeof setTimeout> | undefined;

async function refresh(run = false) {
  if (run && !canRun.value) return;
  clearTimeout(poll);
  request?.abort();
  const controller = new AbortController(), key = context();
  request = controller;
  const valid = () => !controller.signal.aborted && request === controller && key === context();
  pending.value = run ? 'run' : 'inspect';
  error.value = '';
  try {
    const version = props.branch?.lockVersion ?? (run ? lockVersion.value : (await fetchCurrentAfterWrite(controller.signal)).lockVersion);
    if (!valid() || version === undefined) return;
    const review = props.branch ?? { lockVersion: version };
    const response = await checkReleaseGate(review, run, controller.signal);
    if (!valid()) return;
    lockVersion.value = version;
    result.value = response;
    if (evaluating.value) poll = setTimeout(() => void refresh(), 3000);
  } catch (cause) {
    if (valid()) {
      error.value = cause instanceof Error ? cause.message : '检查未完成';
      if (evaluating.value && isApiError(cause) && (cause.code === 'NETWORK_ERROR' || cause.status >= 500)) {
        poll = setTimeout(() => void refresh(), 5000);
      }
    }
  } finally {
    if (valid()) pending.value = undefined;
  }
}
watch(context, () => {
  result.value = undefined;
  lockVersion.value = undefined;
  void refresh();
}, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { clearTimeout(poll); request?.abort(); });
defineExpose({ canProceed, lockVersion, refresh });

const resourceNames: Record<string, string> = {
  workshop: '操作页',
  workshopTemplate: '操作页模板',
  condition: '业务条件',
  rule: '规则',
  certifiedQuestion: '认证问答',
  evaluationQuestion: '评测题目',
};
const referenceNames: Record<string, string> = {
  object: '对象类型',
  property: '属性',
  relation: '关系',
  action: '动作',
  actionParam: '动作参数',
  metric: '指标',
  event: '事件',
  interface: '接口',
  dimension: '维度',
};
</script>

<template>
  <section class="release-gate" aria-label="发布与合并检查">
    <div class="gate-row">
      <h3 class="t-14 fw-600 c-1">变更影响</h3>
      <a-tag v-if="result" :color="result.impact.length ? 'error' : 'success'">
        {{ result.impact.length ? `${result.impact.length} 处破坏性引用` : '扫描通过' }}
      </a-tag>
      <a-button size="small" :loading="pending === 'inspect'" :disabled="disabled || pending === 'run'" @click="refresh()">
        重新检查
      </a-button>
    </div>
    <ul v-if="result?.impact.length" class="gate-findings">
      <li v-for="(item, index) in result.impact" :key="index">
        <div class="fw-600 c-1">{{ resourceNames[item.resourceKind] || item.resourceKind }} · {{ item.resourceName || item.resourceId }}</div>
        <div class="c-2">{{ referenceNames[item.referenceKind] || item.referenceKind }} <code>{{ item.referenceCode }}</code> · {{ item.reason }}</div>
        <div v-if="item.path" class="t-12 c-3 num">{{ item.path }}</div>
        <div v-if="item.remediation" class="t-12 c-2">{{ item.remediation }}</div>
      </li>
    </ul>
    <div v-if="quality" class="gate-row">
      <h3 class="t-14 fw-600 c-1">核心评测</h3>
      <a-tag :color="evaluating ? 'processing' : quality.passed ? 'success' : 'warning'" role="status">
        {{ quality.message }}
      </a-tag>
      <a-button v-if="quality.enabled" size="small" :loading="pending === 'run'"
        :disabled="!canRun" @click="refresh(true)">试跑核心评测</a-button>
      <router-link v-if="quality.runId" class="gate-link t-12 num" target="_blank" rel="noopener"
        :to="{ ...evaluationRoute, query: { ...evaluationRoute.query, run: quality.runId } }">{{ quality.runId }}</router-link>
      <router-link v-if="!quality.passed && !evaluating && !selectedOnly" class="gate-link t-12"
        target="_blank" rel="noopener" :to="evaluationRoute">配置评测门槛</router-link>
    </div>
    <BusinessReleaseGate v-if="result?.business && lockVersion!==undefined" :gate="result.business" :review="branch || {lockVersion}"
      :disabled="disabled || !!pending" @busy="v=>businessBusy=v" @refresh="refresh()"/>
    <a-alert v-if="error" type="error" show-icon :message="error" />
  </section>
</template>

<style scoped>
.release-gate { display: grid; gap: 10px; margin: 12px 0; border: 1px solid var(--divider-subtle); border-radius: var(--radius); padding: 12px; }
.gate-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.gate-row h3 { margin: 0 4px 0 0; }
.gate-row :deep(.ant-tag) { margin-inline-end: 0; white-space: normal; }
.gate-findings { list-style: none; margin: 0; max-height: 240px; overflow: auto; padding: 0; }
.gate-findings li { display: grid; gap: 4px; border-top: 1px solid var(--divider-subtle); padding: 8px 0; overflow-wrap: anywhere; }
.gate-link { color: var(--brand-text); }
</style>
