<script setup lang="ts">
import { computed } from 'vue';
import type { RuleEditorField } from '@/api/dynamic';
import type { RuleAiGoalBinding } from '@/mock/rules';

const props = defineProps<{
  modelValue?: RuleAiGoalBinding;
  editable: boolean;
  triggerKind: string;
  eventFields: RuleEditorField[];
  hasConflict?: boolean;
}>();
const emit = defineEmits<{ 'update:modelValue': [value: RuleAiGoalBinding] }>();

const current = computed<RuleAiGoalBinding>(() => ({
  enabled: false,
  goal: '',
  mode: 'plan',
  deliverable: 'business',
  deadlineMinutes: null,
  bindHitObject: true,
  ...props.modelValue,
}));
const enabled = computed(() => current.value.enabled === true);

const placeholders = computed(() => [
  { token: '${objectId}', label: '对象编号' },
  { token: '${objectLabel}', label: '对象名称' },
  { token: '${value}', label: '命中值' },
  { token: '${alertId}', label: '告警编号' },
  ...(props.triggerKind === '事件'
    ? [
        { token: '${eventId}', label: '事件编号' },
        ...props.eventFields.slice(0, 6).map((f) => ({ token: `\${payload.${f.api}}`, label: f.name })),
      ]
    : []),
]);

function update(patch: Partial<RuleAiGoalBinding>) {
  if (!props.editable) return;
  emit('update:modelValue', { ...current.value, ...patch });
}

function insertToken(token: string) {
  if (!props.editable || !enabled.value) return;
  const text = current.value.goal || '';
  const sep = text && !text.endsWith(' ') ? ' ' : '';
  update({ goal: `${text}${sep}${token}` });
}
</script>

<template>
  <section class="goal-binding">
    <header>
      <strong>命中后启动 AI 目标</strong>
      <a-switch :checked="enabled" :disabled="!editable" @change="update({ enabled: !!$event })" />
    </header>
    <template v-if="enabled || modelValue?.goal">
      <a-alert
        v-if="enabled && hasConflict"
        type="warning"
        message="同一规则不能同时启用单动作、多步流程与 AI 目标，保存前请关闭其他联动。"
        show-icon
      />
      <a-form layout="vertical" :disabled="!editable || !enabled" class="goal-binding-form">
        <a-form-item label="AI 目标说明" required class="goal-binding-wide">
          <a-textarea
            :value="current.goal"
            :rows="3"
            :maxlength="4000"
            placeholder="例如：核查 ${objectLabel}（${objectId}）命中原因（${value}），按已授权动作处置并核验完成。"
            @update:value="update({ goal: String($event ?? '') })"
          />
          <div v-if="editable && enabled" class="goal-chips">
            <button
              v-for="item in placeholders"
              :key="item.token"
              type="button"
              class="goal-chip"
              @click="insertToken(item.token)"
            >
              + {{ item.label }}
            </button>
          </div>
        </a-form-item>
        <a-form-item label="执行方式">
          <a-radio-group
            :value="current.mode"
            @update:value="update({ mode: $event as 'plan' | 'auto' })"
          >
            <a-radio-button value="plan">审批模式</a-radio-button>
            <a-radio-button value="auto">自动模式</a-radio-button>
          </a-radio-group>
        </a-form-item>
        <a-form-item label="完成方式">
          <a-radio-group
            :value="current.deliverable"
            @update:value="update({ deliverable: $event as 'business' | 'report' })"
          >
            <a-radio value="business">核验业务目标</a-radio>
            <a-radio value="report">分析报告</a-radio>
          </a-radio-group>
        </a-form-item>
        <a-form-item label="单轮时限（分钟）">
          <a-input-number
            :value="current.deadlineMinutes ?? undefined"
            :min="5"
            :max="10080"
            :precision="0"
            placeholder="默认不限"
            class="goal-binding-number"
            @update:value="update({ deadlineMinutes: typeof $event === 'number' ? $event : null })"
          />
        </a-form-item>
        <a-form-item v-if="current.deliverable === 'business'" label="锁定命中对象为操作范围">
          <a-switch
            :checked="current.bindHitObject !== false"
            @change="update({ bindHitObject: !!$event })"
          />
        </a-form-item>
      </a-form>
    </template>
  </section>
</template>

<style scoped>
.goal-binding {
  display: grid;
  gap: 14px;
  border-top: 1px solid var(--line-subtle, var(--g4));
  padding-top: 16px;
  max-width: 720px;
  min-width: 0;
}
.goal-binding > header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.goal-binding-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 24px;
}
.goal-binding-form :deep(.ant-form-item) {
  margin-bottom: 12px;
}
.goal-binding-wide {
  grid-column: 1 / -1;
}
.goal-binding-number {
  width: 100%;
}
.goal-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.goal-chip {
  padding: 2px 8px;
  font-size: var(--fs-12, 12px);
  color: var(--brand-text);
  background: transparent;
  border: 1px solid var(--line-subtle, var(--g4));
  border-radius: 4px;
  cursor: pointer;
  line-height: 1.5;
}
.goal-chip:hover {
  border-color: var(--brand);
}
@media (max-width: 700px) {
  .goal-binding-form {
    grid-template-columns: 1fr;
  }
}
</style>
