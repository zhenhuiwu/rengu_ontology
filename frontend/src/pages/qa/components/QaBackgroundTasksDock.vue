<script setup lang="ts">
import { computed, ref } from 'vue';
import {
  CheckCircleFilled,
  CloseOutlined,
  DownOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  RightOutlined,
  SyncOutlined,
  UpOutlined,
} from '@ant-design/icons-vue';
import type { WorkbenchLinkedTask } from '@/api/workbench';
import { goalPhases } from '../goalPresentation';

const props = defineProps<{
  tasks: WorkbenchLinkedTask[];
  foregroundTaskId?: string | null;
  recentCompletedIds?: string[];
  busyId?: string;
  disabled?: boolean;
  paused?: boolean;
}>();

const emit = defineEmits<{
  inspect: [taskId: string];
  control: [item: WorkbenchLinkedTask, operation: 'pause' | 'resume' | 'cancel'];
  dismiss: [taskId: string];
}>();

const ACTIVE_STATES = new Set(['queued', 'running', 'waiting_action', 'waiting_input', 'waiting_confirmation', 'paused']);
const BACKGROUND_STATES = new Set(['waiting_action', 'paused']);
const CHECKABLE_PHASES = new Set(['waiting_data', 'monitoring', 'waiting_effect_observation']);
const expanded = ref(true);

const visibleTasks = computed(() => {
  const recent = new Set(props.recentCompletedIds ?? []);
  return props.tasks.filter(item => {
    if (recent.has(item.id)) return true;
    if (!ACTIVE_STATES.has(item.state)) return false;
    if (BACKGROUND_STATES.has(item.state) || item.waiting) return true;
    // Keep foreground-only queued/running/waiting_input single-turn tasks in the chat stream without duplicating them.
    return item.id !== props.foregroundTaskId;
  });
});

const runningCount = computed(() =>
  visibleTasks.value.filter(item => ['queued', 'running', 'waiting_action'].includes(item.state)).length,
);

const attentionCount = computed(() =>
  visibleTasks.value.filter(item => ['waiting_input', 'waiting_confirmation'].includes(item.state)).length,
);

function phaseLabel(item: WorkbenchLinkedTask): string {
  if (item.cancelRequested && item.state !== 'cancelled') return '正在取消';
  if (item.state === 'completed') return '已完成';
  if (item.state === 'paused') return '已暂停';
  if (item.state === 'failed') return '处理失败';
  if (item.state === 'blocked') return '受阻';
  if (item.state === 'waiting_input' && item.phase === 'plan_ready') return '待审批';
  if (item.state === 'waiting_input') return '待补充';
  if (item.state === 'waiting_confirmation') return '待审批';
  return goalPhases[item.phase || item.state] || '后台运行中';
}

function toneOf(item: WorkbenchLinkedTask): 'live' | 'attention' | 'done' | 'paused' | 'error' {
  if (item.state === 'completed') return 'done';
  if (item.state === 'paused') return 'paused';
  if (['failed', 'blocked', 'unknown'].includes(item.state)) return 'error';
  if (['waiting_input', 'waiting_confirmation'].includes(item.state)) return 'attention';
  return 'live';
}

function canCheckNow(item: WorkbenchLinkedTask): boolean {
  return !item.cancelRequested
    && item.state === 'waiting_action'
    && CHECKABLE_PHASES.has(item.phase || '');
}

function canPause(item: WorkbenchLinkedTask): boolean {
  return !item.cancelRequested && ['queued', 'running', 'waiting_action', 'waiting_confirmation'].includes(item.state);
}

function canResume(item: WorkbenchLinkedTask): boolean {
  return !item.cancelRequested && item.state === 'paused';
}

function canCancel(item: WorkbenchLinkedTask): boolean {
  return !item.cancelRequested && !['completed', 'cancelled', 'budget_exhausted'].includes(item.state);
}

function controlBlocked(item: WorkbenchLinkedTask): boolean {
  return Boolean(props.disabled || props.paused || props.busyId === item.id);
}
</script>

<template>
  <section v-if="visibleTasks.length" class="bg-tasks-dock" aria-label="后台任务">
    <div class="bg-dock-card">
      <div v-if="visibleTasks.length > 1" class="bg-dock-head">
        <button type="button" class="bg-dock-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
          <span class="bg-dot" :class="runningCount ? 'tone-live' : attentionCount ? 'tone-attention' : 'tone-done'" aria-hidden="true" />
          <span class="bg-dock-title">后台任务</span>
          <span class="bg-dock-count">{{ runningCount ? `${runningCount} 运行中` : `${visibleTasks.length} 项` }}</span>
          <span v-if="attentionCount" class="bg-dock-badge tone-attention">{{ attentionCount }} 待确认</span>
          <UpOutlined v-if="expanded" class="bg-chevron" />
          <DownOutlined v-else class="bg-chevron" />
        </button>
      </div>

      <div v-if="visibleTasks.length === 1 || expanded" class="bg-dock-list">
        <div
          v-for="item in visibleTasks"
          :key="item.id"
          class="bg-task-row"
          :class="`row-${toneOf(item)}`"
        >
          <button
            type="button"
            class="bg-task-main"
            :title="item.summary ? `${item.goal}\n${item.summary}` : item.goal"
            @click="emit('inspect', item.id)"
          >
            <CheckCircleFilled v-if="toneOf(item) === 'done'" class="bg-done-icon" aria-hidden="true" />
            <span v-else class="bg-dot" :class="`tone-${toneOf(item)}`" aria-hidden="true" />
            <span class="bg-task-goal">{{ item.goal }}</span>
            <span class="bg-task-phase" :class="`phase-${toneOf(item)}`">{{ phaseLabel(item) }}</span>
          </button>

          <div class="bg-task-actions">
            <a-tooltip v-if="canCheckNow(item)" title="立即检查">
              <a-button
                type="text"
                size="small"
                class="bg-icon-btn"
                aria-label="立即检查"
                :loading="busyId === item.id"
                :disabled="controlBlocked(item)"
                @click="emit('control', item, 'resume')"
              >
                <template #icon><SyncOutlined /></template>
              </a-button>
            </a-tooltip>
            <a-tooltip v-if="canPause(item)" title="暂停后台任务">
              <a-button
                type="text"
                size="small"
                class="bg-icon-btn"
                aria-label="暂停后台任务"
                :disabled="controlBlocked(item)"
                @click="emit('control', item, 'pause')"
              >
                <template #icon><PauseCircleOutlined /></template>
              </a-button>
            </a-tooltip>
            <a-tooltip v-else-if="canResume(item)" title="继续后台任务">
              <a-button
                type="text"
                size="small"
                class="bg-icon-btn"
                aria-label="继续后台任务"
                :disabled="controlBlocked(item)"
                @click="emit('control', item, 'resume')"
              >
                <template #icon><PlayCircleOutlined /></template>
              </a-button>
            </a-tooltip>
            <a-tooltip title="查看详情">
              <a-button
                type="text"
                size="small"
                class="bg-icon-btn"
                aria-label="查看任务详情"
                @click="emit('inspect', item.id)"
              >
                <template #icon><RightOutlined /></template>
              </a-button>
            </a-tooltip>
            <a-tooltip v-if="canCancel(item)" title="取消后台任务">
              <a-button
                type="text"
                size="small"
                class="bg-icon-btn bg-icon-danger"
                aria-label="取消后台任务"
                :disabled="controlBlocked(item)"
                @click="emit('control', item, 'cancel')"
              >
                <template #icon><CloseOutlined /></template>
              </a-button>
            </a-tooltip>
            <a-tooltip v-else title="关闭提示">
              <a-button
                type="text"
                size="small"
                class="bg-icon-btn"
                aria-label="关闭已完成提示"
                @click="emit('dismiss', item.id)"
              >
                <template #icon><CloseOutlined /></template>
              </a-button>
            </a-tooltip>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.bg-tasks-dock {
  flex: none;
  padding: 0 max(28px, calc((100% - 760px) / 2)) 8px;
  min-width: 0;
}

.bg-dock-card {
  border-radius: 12px;
  background: var(--surface-subtle, var(--g2));
  border: 1px solid var(--brand-border-soft, var(--divider-subtle, var(--g5)));
  overflow: hidden;
}

.bg-dock-head {
  display: flex;
  align-items: center;
  border-bottom: 1px solid var(--divider-subtle, var(--g5));
}

.bg-dock-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 12px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--font-caption, 12px);
  font-weight: 500;
  cursor: pointer;
  text-align: left;
}

.bg-dock-toggle:hover {
  color: var(--text-1);
  background: var(--soft-chip-bg);
}

.bg-dock-title {
  color: var(--text-1);
  font-weight: 500;
}

.bg-dock-count {
  display: inline-flex;
  align-items: center;
  height: 18px;
  padding: 0 7px;
  border-radius: 999px;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
  font-size: 11px;
  font-weight: 500;
}

.bg-dock-badge {
  display: inline-flex;
  align-items: center;
  height: 18px;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
}

.bg-dock-badge.tone-attention {
  background: color-mix(in srgb, var(--warning, #d97706) 14%, transparent);
  color: var(--warning, #d97706);
}

.bg-chevron {
  margin-left: auto;
  font-size: 11px;
  color: var(--text-3);
}

.bg-dock-list {
  display: flex;
  flex-direction: column;
  max-height: 168px;
  overflow-y: auto;
}

.bg-task-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 6px 8px 6px 12px;
}

.bg-task-row + .bg-task-row {
  border-top: 1px solid var(--divider-subtle, var(--g5));
}

.bg-task-main {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 0;
  padding: 2px 4px 2px 0;
  border: 0;
  background: transparent;
  color: var(--text-1);
  font-size: var(--font-caption, 12px);
  text-align: left;
  cursor: pointer;
}

.bg-task-main:hover .bg-task-goal {
  color: var(--brand-chip-text, var(--brand));
}

.bg-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}

.bg-dot.tone-live {
  background: var(--brand, #1f5fd1);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--brand, #1f5fd1) 24%, transparent);
  animation: bg-pulse 1.8s ease-in-out infinite;
}

.bg-dot.tone-attention {
  background: var(--warning, #d97706);
}

.bg-dot.tone-paused {
  background: var(--text-3);
}

.bg-dot.tone-error {
  background: var(--error, #dc2626);
}

.bg-done-icon {
  flex: none;
  font-size: 13px;
  color: var(--success, #16a34a);
}

@keyframes bg-pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.55; transform: scale(0.86); }
}

.bg-task-goal {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition: color 0.15s ease;
}

.bg-task-phase {
  flex: none;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
  white-space: nowrap;
}

.bg-task-phase.phase-live {
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
}

.bg-task-phase.phase-attention {
  background: color-mix(in srgb, var(--warning, #d97706) 14%, transparent);
  color: var(--warning, #d97706);
}

.bg-task-phase.phase-done {
  background: color-mix(in srgb, var(--success, #16a34a) 14%, transparent);
  color: var(--success, #16a34a);
}

.bg-task-phase.phase-paused {
  background: var(--soft-chip-bg);
  color: var(--text-3);
}

.bg-task-phase.phase-error {
  background: color-mix(in srgb, var(--error, #dc2626) 14%, transparent);
  color: var(--error, #dc2626);
}

.bg-task-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: none;
}

.bg-icon-btn {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border-radius: 6px;
  color: var(--text-3);
}

.bg-icon-btn:hover:not(:disabled) {
  color: var(--text-1);
  background: var(--soft-chip-bg);
}

.bg-icon-danger:hover:not(:disabled) {
  color: var(--error, #dc2626);
}

@media (max-width: 700px) {
  .bg-tasks-dock {
    padding: 0 16px 8px;
  }
}
</style>
