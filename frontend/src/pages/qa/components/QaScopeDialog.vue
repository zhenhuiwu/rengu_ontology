<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, toRaw, watch } from 'vue';
import { currentApiContext, isApiError } from '@/api/http';
import * as goals from '@/api/goals';
import type { ReadTask } from '@/api/qaTasks';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import GoalScopePicker from './GoalScopePicker.vue';

const open = defineModel<boolean>('open', { required: true });
const props = defineProps<{ task: ReadTask; disabled?: boolean }>();
const emit = defineEmits<{ update: [task: ReadTask] }>();
const app = useAppStore(), auth = useAuthStore();
const scope = ref<goals.Scope[]>([]), busy = ref(false), error = ref(''), needsRefresh = ref(false);
const original = shallowRef<ReadTask | null>(null);
let epoch = 0, alive = true;
const context = () => JSON.stringify([currentApiContext(), auth.user?.code, app.workspaceEpoch, props.task.id, props.task.goalRevision]);
const stale = computed(() => !!original.value && props.task.version !== original.value.version);
const hasObjects = computed(() => scope.value.some(item => item.collection || item.objectIds?.length));
const blocked = computed(() => props.disabled || busy.value || stale.value || needsRefresh.value || !hasObjects.value);
const message = computed(() => error.value || (stale.value ? '处理进度已变化，请读取最新进度后重新选择对象。' : ''));
function initialScope(runtime: goals.Runtime | null | undefined): goals.Scope[] {
  const current = structuredClone(toRaw(runtime?.scope || []));
  if (runtime?.phase !== 'clarifying' || runtime.questionKind !== 'scope' || !runtime.suggestedScope?.length) return current;
  for (const suggested of toRaw(runtime.suggestedScope)) {
    if (!suggested.objectType || !suggested.objectIds?.length) continue;
    const existing = current.find(item => item.objectType === suggested.objectType && !item.collection);
    if (existing) {
      existing.objectIds = [...new Set([...(existing.objectIds || []), ...suggested.objectIds])];
    } else {
      current.push({ objectType: suggested.objectType, objectIds: [...new Set(suggested.objectIds)] });
    }
  }
  return current;
}
watch(() => [open.value, context()] as const, ([visible, key], previous) => {
  epoch++;
  if (visible && previous?.[0] && key !== previous[1]) { open.value = false; return; }
  busy.value = false;
  error.value = '';
  needsRefresh.value = false;
  if (!visible) { original.value = null; return; }
  original.value = { ...props.task, goalRuntime: structuredClone(toRaw(props.task.goalRuntime)) };
  scope.value = initialScope(props.task.goalRuntime);
}, { immediate: true });
onBeforeUnmount(() => { alive = false; epoch++; });
async function save() {
  const task = original.value, runtime = task?.goalRuntime;
  if (blocked.value || !task || !runtime || !open.value) return;
  const current = epoch, key = context();
  const body: goals.GoalInput = {
    goal: task.goal,
    mode: runtime.authorization === 'approved_plan' ? 'plan' : runtime.mode,
    deliverable: runtime.deliverable === 'report' ? 'report' : 'business',
    scope: structuredClone(toRaw(scope.value)),
    acceptance: structuredClone(toRaw(runtime.acceptance || null)),
    officeRequirement: structuredClone(toRaw(runtime.officeRequirement || null)),
    deadline: runtime.deadline,
  };
  busy.value = true;
  error.value = '';
  try {
    const result = await goals.revise(task, body);
    if (alive && current === epoch && key === context() && open.value) {
      emit('update', result);
      open.value = false;
    }
  } catch (cause) {
    if (alive && current === epoch && key === context()) {
      error.value = cause instanceof Error ? cause.message : '对象选择未保存，请核对当前进度。';
      needsRefresh.value = !isApiError(cause) || ![400, 401, 403, 404, 422].includes(cause.status);
    }
  } finally {
    if (alive && current === epoch && key === context()) busy.value = false;
  }
}
async function refresh() {
  const task = original.value;
  if (!task || busy.value || !open.value) return;
  const current = epoch, key = context();
  busy.value = true;
  try {
    const result = await goals.detail(task.id);
    if (alive && current === epoch && key === context() && open.value) {
      emit('update', result);
      open.value = false;
    }
  } catch (cause) {
    if (alive && current === epoch && key === context()) error.value = cause instanceof Error ? cause.message : '暂时无法读取当前进度。';
  } finally {
    if (alive && current === epoch && key === context()) busy.value = false;
  }
}
</script>

<template>
  <a-modal v-model:open="open" title="选择要处理的对象" :width="'min(560px, 94vw)'" :destroy-on-close="true" :mask-closable="!busy" :closable="!busy" :keyboard="!busy" :confirm-loading="busy" :ok-button-props="{ disabled: blocked || !task.goalRuntime }" :cancel-button-props="{ disabled: busy }" ok-text="确定对象并继续" cancel-text="取消" @ok="save">
    <GoalScopePicker v-if="open && task.goalRuntime" :key="epoch" v-model="scope" compact allow-collections :office="!!task.goalRuntime.officeRequirement" :suggested-labels="task.goalRuntime.suggestedScopeLabels" :disabled="disabled || busy || stale || needsRefresh" />
    <a-alert v-if="message" class="scope-dialog-error" type="warning" :message="message" show-icon><template v-if="needsRefresh || stale" #action><a-button size="small" :disabled="busy" @click="refresh">读取最新进度</a-button></template></a-alert>
  </a-modal>
</template>

<style scoped>
.scope-dialog-error { margin-top: 18px; }
</style>
