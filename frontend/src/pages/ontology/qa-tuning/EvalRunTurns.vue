<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { qaRequestOptions } from '@/api/qa';
import { cancelEvalRun, getEvalTurns, resumeEvalRun, type EvalTurns } from '@/api/qaEvaluation';

const props = defineProps<{ id: string; status: string; readonly: boolean; tick: number }>();
const emit = defineEmits<{ changed: [] }>();
const data = ref<EvalTurns>(), error = ref(''), busy = ref(false);
const context = () => JSON.stringify(currentApiContext());
let seq = 0;
onBeforeUnmount(() => { ++seq; });
watch([() => props.id, () => props.tick, context], async () => {
  const n = ++seq, key = context();
  error.value = ''; data.value = undefined;
  try { const result = await getEvalTurns(props.id, qaRequestOptions()); if (n === seq && key === context()) data.value = result; }
  catch (e) { if (n === seq && key === context()) error.value = (e as Error).message; }
}, { immediate: true });
async function change(operation: 'cancel' | 'resume') {
  const n = seq, key = context();
  busy.value = true; error.value = '';
  try { await (operation === 'cancel' ? cancelEvalRun : resumeEvalRun)(props.id, qaRequestOptions()); if (n === seq && key === context()) emit('changed'); }
  catch (e) { if (n === seq && key === context()) error.value = (e as Error).message; }
  finally { busy.value = false; }
}
const statusLabels: Record<string, string> = { pass: '通过', fail: '失败', unknown: '不可判定' };
const statusText = (value: string) => statusLabels[value] || value;
async function copyCommand() {
  try { await navigator.clipboard.writeText(data.value?.control.cliCommand || ''); message.success('限定运行命令已复制'); }
  catch { message.info('请手动选择下方命令复制'); }
}
</script>

<template>
  <section class="eval-turns" aria-label="逐轮评测结果">
    <div class="turns-head"><span class="t-14 fw-600 c-1">逐轮执行结果</span><a-button v-if="status === '运行中' || status === '待运行'" danger size="small" :disabled="readonly" :loading="busy" @click="change('cancel')">取消运行</a-button><a-button v-if="status === '失败'" size="small" :disabled="readonly" :loading="busy" @click="change('resume')">从已完成轮次恢复</a-button></div>
    <p v-if="error" role="alert" class="turns-error">{{ error }}</p>
    <template v-if="data">
      <div v-if="data.control?.selectedOnly" class="selected-control">
        <div class="turns-head"><span class="t-14 fw-600 c-1">限定运行 · 队列任务 {{ data.control.queueJobId }}</span><a-button size="small" @click="copyCommand">复制执行命令</a-button></div>
        <code>{{ data.control.cliCommand }}</code>
        <p class="c-3 t-12">在后端已配置环境中执行。本体后台须由所有者启用，命令只领取原任务。中断恢复后请复制新的任务号。</p>
      </div>
      <details><summary>固定执行快照</summary><dl><template v-for="(value, key) in data.snapshot" :key="key"><dt>{{ key }}</dt><dd class="num">{{ value || '未记录' }}</dd></template></dl></details>
      <p v-if="!data.cases.length" class="c-3 t-12">尚无已提交轮次</p>
      <div v-for="item in data.cases" :key="item.questionId" class="turn-case">
        <div class="c-2 t-12">{{ item.questionId }} · 隔离会话 {{ item.sessionId }}</div>
        <details v-for="turn in item.turns" :key="turn.turnId || turn.index">
          <summary><a-tag :color="turn.status === 'pass' ? 'success' : turn.status === 'fail' ? 'error' : 'warning'">第 {{ turn.index + 1 }} 轮 · {{ statusText(turn.status) }}</a-tag>{{ turn.message }}</summary>
          <div class="num c-3 t-12">{{ turn.turnId }} · {{ turn.code }}</div>
          <pre>{{ JSON.stringify(turn.answer, null, 2) }}</pre>
        </details>
      </div>
    </template>
  </section>
</template>

<style scoped>
.eval-turns { display: grid; gap: 12px; margin-top: 20px; }
.turns-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.turn-case { display: grid; gap: 8px; padding: 12px; border: var(--border); border-radius: var(--radius); }
summary { cursor: pointer; font-size: var(--fs-12); line-height: 24px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--fs-12); padding: 12px; background: var(--g3); max-height: 420px; overflow: auto; }
dl { font-size: var(--fs-12); } dd { margin-left: 0; overflow-wrap: anywhere; color: var(--g8); } dt { margin-top: 8px; font-weight: var(--fw-strong); }
.turns-error { color: var(--error); }
.selected-control { padding: 12px; background: var(--g3); display: grid; gap: 8px; }
.selected-control code { overflow-wrap: anywhere; font-size: var(--fs-12); }
.selected-control p { margin: 0; }
</style>
