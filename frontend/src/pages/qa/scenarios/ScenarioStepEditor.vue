<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue';
import { fetchActionWhatIfForm, type ActionWhatIfFormSchema } from '@/api/overview';
import type { ScenarioChange, ScenarioStep } from '@/api/scenarios';
import GoalResourcePicker from '../components/GoalResourcePicker.vue';
import ScenarioActionInputs from './ScenarioActionInputs.vue';
import { scenarioActionDefaults, scenarioActionPayload } from './scenarioAction';

const props = defineProps<{ step?: ScenarioStep; hypotheses?: ScenarioChange[]; earlierSteps: { value: string; label: string }[]; disabled?: boolean }>();
const stepId = props.step?.id || crypto.randomUUID();
const action = ref(props.step ? [props.step.actionId] : []);
const objectId = ref<string | undefined>();
const params = ref<Record<string, unknown>>({});
const form = shallowRef<ActionWhatIfFormSchema>();
const loading = ref(false), error = ref('');
const independent = ref(props.step?.dependsOn?.length === 0);
const dependencies = ref([...(props.step?.dependsOn ?? [])]);
const outcome = ref<string | undefined>();

watch(() => action.value[0], async (id, _, cleanup) => {
  let current = true;
  cleanup(() => { current = false; });
  form.value = undefined;
  objectId.value = undefined;
  params.value = {};
  outcome.value = undefined;
  error.value = '';
  if (!id) { loading.value = false; return; }
  loading.value = true;
  try {
    const result = await fetchActionWhatIfForm(id);
    if (current) {
      form.value = result;
      params.value = { ...scenarioActionDefaults(result), ...(props.step?.actionId === id ? props.step.params : {}) };
      objectId.value = props.step?.actionId === id && props.step.objectId !== '__new__' ? props.step.objectId ?? undefined : undefined;
      outcome.value = props.step?.actionId === id ? props.step.outcome ?? undefined : undefined;
    }
  } catch (cause) {
    if (current) error.value = cause instanceof Error ? cause.message : '读取动作定义失败';
  } finally {
    if (current) loading.value = false;
  }
}, { immediate: true });

function draft(): ScenarioStep {
  if (!form.value || loading.value) throw new Error(error.value || '请选择业务动作');
  return {
    id: stepId,
    enabled: props.step?.enabled !== false,
    ...scenarioActionPayload(form.value, objectId.value, params.value),
    dependsOn: independent.value ? [] : dependencies.value.length ? dependencies.value : undefined,
    outcome: outcome.value,
  };
}
defineExpose({ draft });
</script>

<template>
  <div class="scenario-step-editor">
    <label class="scenario-action-label">业务动作
      <GoalResourcePicker v-model="action" kind="actions" single :disabled="disabled" placeholder="搜索已发布动作" />
    </label>
    <a-spin v-if="loading" size="small" />
    <span v-else-if="error" role="alert" class="c-error">{{ error }}</span>
    <ScenarioActionInputs v-else-if="form" :form="form" v-model:object-id="objectId" v-model:params="params"
      :disabled="disabled" :hypotheses="hypotheses" simulate v-model:outcome="outcome" />
    <label v-if="earlierSteps.length" class="scenario-action-label">依赖步骤
      <a-select v-model:value="dependencies" mode="multiple" show-search option-filter-prop="label" :options="earlierSteps" aria-label="依赖步骤"
        placeholder="默认依赖上一个启用步骤" :disabled="disabled || independent" />
    </label>
    <a-checkbox v-model:checked="independent" :disabled="disabled">独立执行</a-checkbox>
  </div>
</template>

<style scoped>
.scenario-step-editor{padding:12px;border:var(--border);border-radius:var(--radius-panel);display:grid;gap:8px}
.scenario-action-label{display:grid;gap:4px;max-width:420px}
</style>
