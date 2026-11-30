<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { qaRequestOptions } from '@/api/qa';
import { getEvalGate, listEvalExpectations, saveEvalGate, startEvalGate, type EvalGate, type EvalGateConfig } from '@/api/qaEvaluation';
import { tuningTick } from './state';

const props = defineProps<{ readonly: boolean; showConfig?: boolean }>();
const emit = defineEmits<{ started: [id: string] }>();
const state = ref<EvalGate>(), loading = ref(false), error = ref(''), expanded = ref(false);
watch(() => props.showConfig, open => { if (open) expanded.value = true; }, {immediate:true});
const options = ref<{ value: string; label: string }[]>([]);
const selectedOnly = ref(false);
const form = reactive<EvalGateConfig>({ enabled: false, questionIds: [], minPassRate: 1, maxAgeHours: 24 });
const context = () => JSON.stringify(currentApiContext());
let seq = 0;
onBeforeUnmount(() => { ++seq; });
const dirty = computed(() => state.value && JSON.stringify(form) !== JSON.stringify({ enabled: state.value.config.enabled, questionIds: state.value.config.questionIds || [], minPassRate: state.value.config.minPassRate ?? 1, maxAgeHours: state.value.config.maxAgeHours ?? 24 }));
async function load() {
  const n = ++seq, key = context();
  loading.value = true; error.value = '';
  try {
    const [gate, questions] = await Promise.all([getEvalGate(qaRequestOptions()), listEvalExpectations({ page: 1, size: 100 }, qaRequestOptions())]);
    if (n !== seq || key !== context()) return;
    state.value = gate;
    Object.assign(form, { enabled: gate.config.enabled, questionIds: [...(gate.config.questionIds || [])], minPassRate: gate.config.minPassRate ?? 1, maxAgeHours: gate.config.maxAgeHours ?? 24 });
    options.value = questions.items.map(q => ({ value: q.id, label: `${q.id} · ${q.question}` }));
  } catch (e) { if (n === seq && key === context()) error.value = (e as Error).message; }
  finally { if (n === seq) loading.value = false; }
}
watch(context, () => { state.value = undefined; options.value = []; void load(); }, { immediate: true });
watch(tuningTick, () => { if (!dirty.value && !loading.value) void load(); });
async function save() {
  if (!state.value || loading.value) return;
  const n = seq, key = context();
  loading.value = true; error.value = '';
  try {
    const result = await saveEvalGate(form, state.value.baseDigest, qaRequestOptions());
    if (n !== seq || key !== context()) return;
    state.value = result;
    Object.assign(form, { enabled: result.config.enabled, questionIds: [...result.config.questionIds], minPassRate: result.config.minPassRate, maxAgeHours: result.config.maxAgeHours });
    message.success('发布评测门槛已保存');
  } catch (e) { if (n === seq && key === context()) error.value = (e as Error).message; }
  finally { if (n === seq) loading.value = false; }
}
async function start() {
  const n = seq, key = context();
  loading.value = true; error.value = '';
  try {
    const run = await startEvalGate(qaRequestOptions(), selectedOnly.value);
    if (n !== seq || key !== context()) return;
    emit('started', run.id); tuningTick.value++;
    if (run.selectedOnly) message.info(`限定运行 ${run.id}，原队列任务 ${run.queueJobId}，请使用选定运行 CLI 执行`);
  } catch (e) { if (n === seq && key === context()) error.value = (e as Error).message; }
  finally { if (n === seq) loading.value = false; }
}
</script>

<template>
  <section class="eval-gate" aria-label="正式发布评测门槛">
    <div class="gate-head">
      <span class="t-14 fw-600 c-1 gate-title">发布质量门槛</span>
      <a-tag v-if="state" :color="state.quality.enabled ? state.quality.passed ? 'success' : 'warning' : undefined">{{ state.quality.message }}</a-tag>
      <span v-if="state?.quality.runId" class="num c-3">{{ state.quality.runId }}</span>
      <a-button size="small" @click="expanded = !expanded">{{ expanded ? '收起配置' : '配置门槛' }}</a-button>
      <a-checkbox v-model:checked="selectedOnly" :disabled="readonly || loading">限定运行</a-checkbox>
      <a-button size="small" :loading="loading" :disabled="readonly || !!dirty || !form.questionIds.length" @click="start">运行固定题集</a-button>
    </div>
    <div v-if="expanded" class="gate-config">
      <label class="gate-switch"><a-switch v-model:checked="form.enabled" :disabled="readonly || loading" />启用正式发布门槛</label>
      <label class="gate-questions">固定题目编号<a-select v-model:value="form.questionIds" mode="tags" :options="options" :disabled="readonly || loading" placeholder="选择题目或输入题目编号" /></label>
      <label>最低通过率<a-input-number v-model:value="form.minPassRate" :min="0.01" :max="1" :step="0.01" :disabled="readonly || loading" /></label>
      <label>有效期（小时）<a-input-number v-model:value="form.maxAgeHours" :min="1" :max="720" :disabled="readonly || loading" /></label>
      <a-button type="primary" :loading="loading" :disabled="readonly || !dirty" @click="save">保存门槛</a-button>
      <p class="c-3 t-12">保存时固定当前身份。正式发布核对题集、定义、模型及权限快照，缺失、过期或未达标将阻断发布。</p>
    </div>
    <p v-if="error" role="alert" class="gate-error">{{ error }} <a-button type="link" size="small" @click="load">重新读取</a-button></p>
  </section>
</template>

<style scoped>
.eval-gate { margin-bottom: 16px; padding: 12px 16px; border: var(--border); border-radius: var(--radius); background: var(--g1); }
.gate-head, .gate-config, .gate-switch { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.gate-head .gate-title { margin-right: auto; }
.gate-config { padding-top: 16px; align-items: flex-end; }
.gate-config label { display: grid; gap: 8px; font-size: var(--fs-12); }
.gate-config .gate-switch { display: flex; align-self: center; }
.gate-questions { flex: 1; min-width: 280px; }
.gate-questions :deep(.ant-select) { width: 100%; }
.gate-config p { width: 100%; margin: 0; }
.gate-error { color: var(--error); margin: 12px 0 0; }
</style>
