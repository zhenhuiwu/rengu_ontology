<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch } from 'vue';
import { message } from 'ant-design-vue';
import * as goals from '@/api/goals';
import GoalResourcePicker from './GoalResourcePicker.vue';
import GoalScopePicker from './GoalScopePicker.vue';
import ObjectCollectionSelect from '@/components/ObjectCollectionSelect.vue';
import { goalModeLabel } from '../goalPresentation';
import Disclosure from '@/components/Disclosure.vue';

const states: Record<string, string> = {
  created: '已创建目标',
  merged: '已继续原目标',
  ignored_condition: '未达到新目标触发条件',
  ignored_fields: '关注字段未变化',
  ignored_disabled: '绑定已停用',
  ignored_loop: '已阻止循环触发',
  ignored_expired: '已超过补偿窗口',
  ignored_overlap: '上一轮仍在运行，已跳过',
  blocked: '需要处理',
  received: '已接收',
};
const schedulePresets = [
  { label: '每小时', cron: '0 * * * *' },
  { label: '每 30 分钟', cron: '*/30 * * * *' },
  { label: '每天 09:00', cron: '0 9 * * *' },
  { label: '工作日 09:00', cron: '0 9 * * 1-5' },
];
const props = defineProps<{ disabled?: boolean; office?: boolean }>();
const emit = defineEmits<{ open: [id: string] }>();
const rows = ref<goals.Trigger[]>([]);
const page = ref(1);
const total = ref(0);
const busy = ref(false);
const error = ref('');
const open = ref(false);
const editing = ref<goals.Trigger | null>(null);
const key = ref('');
const retired = ref(false);
let listRequest = 0;
const event = ref<string[]>([]);
const schema = ref<{
  object: string;
  fields: Record<string, string>;
  native: boolean;
  fieldLabels?: Record<string, string>;
  fieldOptions?: Record<string, { value: string; label: string }[]>;
} | null>(null);
const filterRows = ref<{ field: string; value: string; current: boolean }[]>([]);
const scheduleScopeMode = ref<'collection' | 'objects'>('collection');
const collectionObjectType = ref<string[]>([]);
const collectionRef = ref<{ id: string; version: number } | null>(null);
const form = reactive({
  kind: 'event' as 'event' | 'schedule',
  name: '',
  enabled: true,
  cron: '0 * * * *',
  timezone: 'Asia/Shanghai',
  catchupMinutes: 0,
  overlap: 'skip' as 'skip' | 'allow',
  deadlineMinutes: null as number | null,
  watchFields: [] as string[],
  goal: '',
  mode: 'plan' as 'plan' | 'auto',
  deliverable: 'business' as 'business' | 'report',
  outcome: 'closed' as 'assigned' | 'closed',
  scope: [] as goals.Scope[],
});
const receipts = ref<Record<string, unknown>[]>([]);
const history = ref<goals.Trigger | null>(null);
const historyPage = ref(1);
const historyTotal = ref(0);
const blocked = computed(() => props.disabled || busy.value);
const formSection = ref('event');
watch(open, (value) => { if (value) formSection.value = 'event'; });
const failure = (cause: unknown) => (cause instanceof Error ? cause.message : '请求失败，请刷新重试');

const conditionReady = computed(() => {
  if (!form.name.trim()) return false;
  if (form.kind === 'schedule') return form.cron.trim().split(/\s+/).length === 5;
  return !!schema.value && !!event.value[0];
});
const saveReady = computed(() => conditionReady.value && !!form.goal.trim());

function triggerKind(row: goals.Trigger): 'event' | 'schedule' {
  return (row.kind || row.definition.kind) === 'schedule' ? 'schedule' : 'event';
}

function formatTime(iso?: string | null) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function addCollectionScope() {
  const objectType = collectionObjectType.value[0];
  if (!objectType || !collectionRef.value) return;
  form.scope = [
    ...form.scope.filter((s) => s.objectType !== objectType),
    { objectType, collection: { ...collectionRef.value }, dynamic: true },
  ];
  collectionObjectType.value = [];
  collectionRef.value = null;
}

async function load() {
  const request = ++listRequest;
  try {
    const result = await goals.triggers(page.value, retired.value);
    if (request === listRequest) {
      rows.value = result.items;
      total.value = result.total;
    }
  } catch (cause) {
    if (request === listRequest) error.value = failure(cause);
  }
}

async function schemaChanged() {
  schema.value = null;
  form.watchFields = [];
  filterRows.value = [];
  if (!event.value[0]) return;
  try {
    schema.value = await goals.eventSchema(event.value[0]);
    if (schema.value.native && schema.value.object === 'office.asset') {
      form.watchFields = ['health'];
      filterRows.value = [{ field: 'health', value: 'fault', current: true }];
      if (!form.goal) form.goal = '分析此设备的故障情况，使用相关指标、诊断函数和已配置流程安排维修，跟进到人工验收通过并关单。';
    }
  } catch (cause) {
    error.value = failure(cause);
  }
}

async function edit(row?: goals.Trigger) {
  editing.value = row || null;
  key.value = crypto.randomUUID();
  error.value = '';
  const kind = row ? triggerKind(row) : 'schedule';
  event.value = row && kind === 'event' ? [row.eventType] : [];
  schema.value = null;
  filterRows.value = [];
  collectionObjectType.value = [];
  collectionRef.value = null;
  Object.assign(form, {
    kind,
    name: row?.name || '',
    enabled: row?.enabled ?? true,
    cron: row?.definition.cron || '0 * * * *',
    timezone: row?.definition.timezone || 'Asia/Shanghai',
    catchupMinutes: row?.definition.catchupMinutes ?? 0,
    overlap: row?.definition.overlap || 'skip',
    deadlineMinutes: row?.definition.deadlineMinutes ?? null,
    watchFields: row?.definition.watchFields || [],
    goal: row?.definition.template.goal || '',
    mode: row?.definition.template.mode || (kind === 'schedule' ? 'auto' : 'plan'),
    deliverable: row?.definition.template.deliverable || 'business',
    outcome: row?.definition.template.acceptance?.outcome || 'closed',
    scope: row ? structuredClone(toRaw(row.definition.template.scope || [])) : [],
  });
  open.value = true;
  if (!row || kind !== 'event') return;
  try {
    schema.value = await goals.eventSchema(row.eventType);
    filterRows.value = Object.entries(row.definition.filters || {}).map(([field, value]) => ({
      field: field.replace(/^(payload|object)\./, ''),
      value: String(typeof value === 'object' && value !== null ? (value as { value: unknown }).value : value),
      current: field.startsWith('object.'),
    }));
  } catch (cause) {
    error.value = failure(cause);
  }
}

async function save() {
  if (blocked.value || !saveReady.value) return;
  busy.value = true;
  error.value = '';
  try {
    if (form.kind === 'schedule') {
      const original = editing.value && triggerKind(editing.value) === 'schedule'
        ? editing.value.definition.template
        : undefined;
      const template: goals.GoalInput = {
        ...structuredClone(toRaw(original || {})),
        goal: form.goal.trim(),
        mode: form.mode,
        deliverable: form.deliverable,
        scope: form.deliverable === 'business' ? structuredClone(toRaw(form.scope)) : [],
        deadline: null,
        requiredWork: original?.goal === form.goal.trim() ? original.requiredWork : null,
        acceptance: original?.goal === form.goal.trim() ? original.acceptance : null,
      };
      await goals.saveTrigger(
        {
          kind: 'schedule',
          name: form.name.trim(),
          enabled: form.enabled,
          cron: form.cron.trim(),
          timezone: form.timezone,
          catchupMinutes: form.catchupMinutes,
          overlap: form.overlap,
          deadlineMinutes: form.deadlineMinutes,
          template,
          expectedVersion: editing.value?.version,
        },
        key.value,
        editing.value?.id,
      );
    } else {
      if (!schema.value || !event.value[0]) return;
      const filters: Record<string, unknown> = {};
      for (const row of filterRows.value) {
        if (!row.field) throw new Error('请选择条件字段');
        const type = schema.value.fields[row.field];
        const value = ['int', 'integer', 'number', 'decimal', 'float'].includes(type)
          ? Number(row.value)
          : type === 'boolean' ? row.value === 'true' : row.value;
        if (typeof value === 'number' && (!row.value.trim() || !Number.isFinite(value))) throw new Error('数值条件需要有效数字');
        filters[`${row.current ? 'object' : 'payload'}.${row.field}`] = { op: 'eq', value };
      }
      const original = editing.value?.eventType === event.value[0] ? editing.value.definition.template : undefined;
      const template: goals.GoalInput = {
        ...structuredClone(toRaw(original || {})),
        goal: form.goal,
        mode: form.mode,
        deliverable: form.deliverable,
        scope: form.deliverable === 'business'
          ? original?.scope || [{ objectType: schema.value.object, objectIds: ['${objectId}'] }]
          : [],
        requiredWork: original?.goal === form.goal ? original.requiredWork : null,
        acceptance: original?.goal === form.goal ? original.acceptance : null,
      };
      if (schema.value.native && schema.value.object === 'office.asset' && form.deliverable === 'business') {
        template.acceptance = { kind: 'office_ticket', assetIds: ['${objectId}'], outcome: form.outcome };
        template.officeRequirement = { outcome: form.outcome };
      }
      await goals.saveTrigger(
        {
          kind: 'event',
          name: form.name,
          enabled: form.enabled,
          eventType: event.value[0],
          filters,
          watchFields: form.watchFields,
          businessKey: 'objectId',
          template,
          expectedVersion: editing.value?.version,
        },
        key.value,
        editing.value?.id,
      );
    }
    open.value = false;
    await load();
  } catch (cause) {
    error.value = failure(cause);
  } finally {
    busy.value = false;
  }
}

async function toggle(row: goals.Trigger) {
  busy.value = true;
  error.value = '';
  try {
    await goals.saveTrigger(
      { ...row.definition, kind: triggerKind(row), enabled: !row.enabled, expectedVersion: row.version },
      crypto.randomUUID(),
      row.id,
    );
    await load();
  } catch (cause) {
    error.value = failure(cause);
  } finally {
    busy.value = false;
  }
}

async function runNow(row: goals.Trigger) {
  busy.value = true;
  error.value = '';
  try {
    const result = await goals.runTriggerNow(row.id, crypto.randomUUID());
    if (result.state === 'created' && result.taskId) {
      message.success(`已触发目标 ${result.taskId}`);
      emit('open', result.taskId);
    } else {
      message.info(result.error || states[result.state] || result.state);
    }
    await load();
  } catch (cause) {
    error.value = failure(cause);
  } finally {
    busy.value = false;
  }
}

async function remove(row: goals.Trigger) {
  busy.value = true;
  error.value = '';
  try {
    await goals.deleteTrigger(row);
    await load();
  } catch (cause) {
    error.value = failure(cause);
  } finally {
    busy.value = false;
  }
}

async function showHistory(row: goals.Trigger, historyIndex = 1) {
  history.value = row;
  historyPage.value = historyIndex;
  try {
    const result = await goals.triggerReceipts(row.id, historyIndex);
    receipts.value = result.items;
    historyTotal.value = result.total;
  } catch (cause) {
    error.value = failure(cause);
  }
}

async function retry(row: Record<string, unknown>) {
  if (!history.value) return;
  busy.value = true;
  try {
    await goals.retryTriggerReceipt(history.value.id, Number(row.id));
    await showHistory(history.value, historyPage.value);
  } catch (cause) {
    error.value = failure(cause);
  } finally {
    busy.value = false;
  }
}

onMounted(load);
watch(retired, () => {
  page.value = 1;
  void load();
});
onBeforeUnmount(() => { listRequest++; });
</script>
<template>
  <section>
    <header class="trigger-header">
      <div>
        <h2>自动触发</h2>
      </div>
      <a-space>
        <a-button :disabled="busy" @click="load">刷新</a-button>
        <a-switch
          v-model:checked="retired"
          checked-children="已删除"
          un-checked-children="当前"
          aria-label="查看已删除绑定"
        />
        <a-button type="primary" :disabled="blocked" @click="edit()">新建触发</a-button>
      </a-space>
    </header>
    <a-alert v-if="error" type="warning" :message="error" show-icon />
    <a-empty v-if="!rows.length" description="尚未配置定时或事件触发" />
    <article v-for="row in rows" :key="row.id" class="trigger-row">
      <div>
        <h3>
          {{ row.name }}
          <a-tag v-if="triggerKind(row) === 'schedule'" color="blue">定时</a-tag>
          <a-tag v-else>事件</a-tag>
          <a-tag v-if="row.retired">已删除</a-tag>
        </h3>
        <p>{{ row.definition.template.goal }}</p>
        <small v-if="triggerKind(row) === 'schedule'">
          {{ row.definition.cron }}（{{ row.definition.timezone || 'Asia/Shanghai' }}）·
          {{ goalModeLabel(row.definition.template.mode) }}
          <template v-if="row.nextRunAt"> · 下次 {{ formatTime(row.nextRunAt) }}</template>
        </small>
        <small v-else>
          {{ row.eventType }} · {{ goalModeLabel(row.definition.template.mode) }}
        </small>
        <p v-if="row.lastError" role="alert">{{ row.lastError }}</p>
      </div>
      <a-space :size="6" wrap>
        <a-switch
          v-if="!row.retired"
          :checked="row.enabled"
          :disabled="blocked"
          checked-children="启用"
          un-checked-children="停用"
          :aria-label="`启用${row.name}`"
          @change="toggle(row)"
        />
        <a-button
          v-if="!row.retired && triggerKind(row) === 'schedule'"
          type="text"
          :disabled="blocked"
          @click="runNow(row)"
        >立即执行</a-button>
        <a-button
          v-if="!row.retired"
          type="text"
          :disabled="blocked"
          @click="edit(row)"
        >编辑</a-button>
        <a-button @click="showHistory(row)">触发记录</a-button>
        <a-popconfirm
          v-if="!row.retired"
          title="删除将停止未来触发，历史目标与回执保留。"
          @confirm="remove(row)"
        >
          <a-button type="text" danger :disabled="blocked">删除</a-button>
        </a-popconfirm>
      </a-space>
    </article>
    <a-pagination
      v-model:current="page"
      :total="total"
      :page-size="20"
      @change="load"
    />
    <a-modal
      v-model:open="open"
      :title="editing ? '编辑触发' : '新建触发'"
      :width="'min(720px, 94vw)'"
      :mask-closable="false"
      :keyboard="!busy"
      :cancel-button-props="{ disabled: busy }"
      ok-text="保存"
      cancel-text="取消"
      :confirm-loading="busy"
      :closable="!busy"
      :ok-button-props="{ disabled: blocked || !saveReady }"
      @ok="save"
    >
      <a-tabs v-model:active-key="formSection">
        <a-tab-pane key="event" tab="触发条件" />
        <a-tab-pane key="goal" tab="执行目标" />
      </a-tabs>
      <a-form layout="vertical" :disabled="blocked">
        <template v-if="formSection === 'event'">
          <a-form-item label="触发方式">
            <a-segmented
              v-model:value="form.kind"
              :disabled="blocked || !!editing"
              :options="[
                { value: 'schedule', label: '定时触发' },
                { value: 'event', label: '事件触发' },
              ]"
            />
          </a-form-item>
          <a-form-item label="绑定名称" required>
            <a-input v-model:value="form.name" :maxlength="128" placeholder="例如：每小时异常工单巡检" />
          </a-form-item>

          <template v-if="form.kind === 'schedule'">
            <a-form-item label="计划表达式（五段 Cron）" required>
              <div class="schedule-presets">
                <button
                  v-for="preset in schedulePresets"
                  :key="preset.cron"
                  type="button"
                  class="preset-chip"
                  :class="{ active: form.cron.trim() === preset.cron }"
                  @click="form.cron = preset.cron"
                >
                  {{ preset.label }}
                </button>
              </div>
              <a-input v-model:value="form.cron" :maxlength="100" placeholder="如：0 * * * *" />
            </a-form-item>
            <div class="schedule-grid">
              <a-form-item label="时区">
                <a-select
                  v-model:value="form.timezone"
                  :options="[
                    { value: 'Asia/Shanghai', label: 'Asia/Shanghai（UTC+8）' },
                    { value: 'UTC', label: 'UTC' },
                  ]"
                />
              </a-form-item>
              <a-form-item label="上一轮未结束时">
                <a-select
                  v-model:value="form.overlap"
                  :options="[
                    { value: 'skip', label: '跳过本轮' },
                    { value: 'allow', label: '允许并行启动' },
                  ]"
                />
              </a-form-item>
              <a-form-item label="单轮时限（分钟）">
                <a-input-number
                  :value="form.deadlineMinutes ?? undefined"
                  :min="5"
                  :max="10080"
                  :precision="0"
                  placeholder="默认不限"
                  class="full-number"
                  @update:value="form.deadlineMinutes = typeof $event === 'number' ? $event : null"
                />
              </a-form-item>
              <a-form-item label="重启补偿（分钟）">
                <a-input-number
                  v-model:value="form.catchupMinutes"
                  :min="0"
                  :max="1440"
                  :precision="0"
                  class="full-number"
                />
              </a-form-item>
            </div>
          </template>

          <template v-else>
            <a-form-item label="触发事件" required>
              <GoalResourcePicker
                v-model="event"
                kind="events"
                single
                :disabled="blocked"
                @update:model-value="schemaChanged"
              />
            </a-form-item>
            <template v-if="schema">
              <a-form-item v-if="schema.native" label="关心哪些字段变化">
                <a-select
                  v-model:value="form.watchFields"
                  mode="multiple"
                  :options="
                    Object.keys(schema.fields).map((value) => ({
                      value,
                      label: schema?.fieldLabels?.[value] || value,
                    }))
                  "
                  placeholder="不选择时接收该事件的全部变化"
                />
              </a-form-item>
              <a-form-item label="满足条件时启动">
                <div v-for="(row, index) in filterRows" :key="index" class="filter-row">
                  <a-select
                    v-model:value="row.field"
                    :options="
                      Object.keys(schema.fields).map((value) => ({
                        value,
                        label: schema?.fieldLabels?.[value] || value,
                      }))
                    "
                    placeholder="字段"
                  />
                  <span>等于</span>
                  <a-select
                    v-if="schema.fieldOptions?.[row.field]"
                    v-model:value="row.value"
                    :options="schema.fieldOptions[row.field]"
                  />
                  <a-select
                    v-else-if="schema.fields[row.field] === 'boolean'"
                    v-model:value="row.value"
                    :options="[
                      { value: 'true', label: '是' },
                      { value: 'false', label: '否' },
                    ]"
                  />
                  <a-input v-else v-model:value="row.value" placeholder="实际值" />
                  <a-checkbox v-model:checked="row.current">核对当前状态</a-checkbox>
                  <a-button type="text" @click="filterRows.splice(index, 1)">移除</a-button>
                </div>
                <a-button
                  size="small"
                  @click="filterRows.push({ field: '', value: '', current: false })"
                >添加条件</a-button>
              </a-form-item>
            </template>
          </template>
        </template>

        <template v-else>
          <a-form-item label="启动后的业务目标" required>
            <a-textarea
              v-model:value="form.goal"
              :rows="3"
              :maxlength="4000"
              :placeholder="
                form.kind === 'schedule'
                  ? '例如：检查当前未关闭工单，计算超时风险；若存在高风险工单则自动升级处理并核验状态。'
                  : '例如：为发生故障的设备计算异常指标、分析维修安排并跟进到人工验收通过。'
              "
            />
          </a-form-item>
          <a-form-item label="执行方式">
            <a-radio-group v-model:value="form.mode">
              <a-radio-button value="plan">审批模式</a-radio-button>
              <a-radio-button value="auto">自动模式</a-radio-button>
            </a-radio-group>
          </a-form-item>
          <a-form-item label="完成方式">
            <a-radio-group v-model:value="form.deliverable">
              <a-radio value="business">核验业务目标</a-radio>
              <a-radio value="report">分析报告</a-radio>
            </a-radio-group>
          </a-form-item>
          <a-form-item
            v-if="form.kind === 'schedule' && form.deliverable === 'business'"
            label="可操作对象范围（可选，修改对象或启动流程时建议绑定集合）"
          >
            <div class="scope-box">
              <a-segmented
                v-model:value="scheduleScopeMode"
                size="small"
                :options="[
                  { value: 'collection', label: '按对象集合（动态）' },
                  { value: 'objects', label: '按指定对象' },
                ]"
              />
              <template v-if="scheduleScopeMode === 'collection'">
                <div v-for="s in form.scope" :key="s.objectType" class="scope-chip-row">
                  <span>{{ s.objectType }} · {{ s.collection ? `对象集合 ${s.collection.id}` : `${s.objectIds?.length || 0} 个对象` }}</span>
                  <a-button type="link" size="small" @click="form.scope = form.scope.filter((x) => x !== s)">移除</a-button>
                </div>
                <div class="collection-add-row">
                  <GoalResourcePicker
                    v-model="collectionObjectType"
                    kind="objects"
                    single
                    :disabled="blocked"
                    placeholder="选择对象类型"
                  />
                  <ObjectCollectionSelect
                    v-if="collectionObjectType[0]"
                    v-model="collectionRef"
                    :object-type="collectionObjectType[0]"
                    :disabled="blocked"
                  />
                  <a-button
                    v-if="collectionObjectType[0]"
                    :disabled="blocked || !collectionRef"
                    @click="addCollectionScope"
                  >加入范围</a-button>
                </div>
              </template>
              <GoalScopePicker v-else v-model="form.scope" :disabled="blocked" />
            </div>
          </a-form-item>
          <a-form-item
            v-if="form.kind === 'event' && schema?.native && schema.object === 'office.asset' && form.deliverable === 'business'"
            label="维修完成标准"
          >
            <a-select
              v-model:value="form.outcome"
              :options="[
                { value: 'assigned', label: '已有有效维修指派' },
                { value: 'closed', label: '人工维修、验收通过并关单' },
              ]"
            />
          </a-form-item>
          <a-switch
            v-model:checked="form.enabled"
            checked-children="启用"
            un-checked-children="停用"
          />
        </template>
      </a-form>
      <a-alert v-if="error" type="warning" :message="error" />
      <template #footer>
        <div class="trigger-form-footer">
          <a-button :disabled="busy" @click="open = false">取消</a-button>
          <a-button v-if="formSection === 'goal'" :disabled="busy" @click="formSection = 'event'">上一步</a-button>
          <a-button
            v-if="formSection === 'event'"
            type="primary"
            :disabled="blocked || !conditionReady"
            @click="formSection = 'goal'"
          >下一步</a-button>
          <a-button
            v-else
            type="primary"
            :loading="busy"
            :disabled="blocked || !saveReady"
            @click="save"
          >保存</a-button>
        </div>
      </template>
    </a-modal>
    <a-drawer
      :open="!!history"
      title="触发记录"
      :width="'min(720px, 100vw)'"
      @close="history = null"
    >
      <article v-for="(row, index) in receipts" :key="index" class="trigger-row">
        <div>
          <strong>{{ states[String(row.state)] || row.state }}</strong>
          <p>{{ row.error || row.eventId || row.eventKey }}</p>
          <a-button
            v-if="row.taskId"
            type="link"
            @click="
              emit('open', String(row.taskId));
              history = null;
            "
          >打开关联目标</a-button>
          <a-button
            v-if="row.state === 'blocked' && !history?.retired"
            :disabled="blocked"
            @click="retry(row)"
          >重试原触发记录</a-button>
          <Disclosure title="触发与处理依据">
            <pre>{{ JSON.stringify(row, null, 2) }}</pre>
          </Disclosure>
        </div>
      </article>
      <a-pagination
        :current="historyPage"
        :total="historyTotal"
        :page-size="20"
        @change="history && showHistory(history, $event)"
      />
    </a-drawer>
  </section>
</template>
<style scoped>
.trigger-header,
.trigger-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 20px;
}
.trigger-header {
  margin-bottom: 20px;
}
.trigger-header h2 {
  font-size: var(--font-section, 14px);
  font-weight: 500;
  margin: 0 0 5px;
}
.trigger-row {
  padding: 17px 0;
  border-bottom: 1px solid var(--line-subtle, var(--g5));
  font-size: var(--font-body, 13px);
}
.trigger-row > div:first-child {
  flex: 1;
  min-width: 0;
}
.trigger-row h3 {
  font-size: var(--font-body, 13px);
  font-weight: 500;
  margin: 0 0 6px;
  line-height: 1.6;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.trigger-row p {
  margin: 4px 0;
  color: var(--text-2);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.65;
}
.trigger-row small {
  display: block;
  margin-top: 6px;
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}
.trigger-row > .ant-space {
  flex: none;
  align-self: center;
}
.schedule-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.preset-chip {
  padding: 3px 10px;
  font-size: var(--font-caption, 12px);
  color: var(--text-2);
  background: transparent;
  border: 1px solid var(--line-subtle, var(--g4));
  border-radius: 4px;
  cursor: pointer;
}
.preset-chip.active,
.preset-chip:hover {
  color: var(--brand-text);
  border-color: var(--brand);
}
.schedule-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 16px;
}
.full-number {
  width: 100%;
}
.scope-box {
  display: grid;
  gap: 10px;
}
.scope-chip-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.collection-add-row {
  display: grid;
  gap: 8px;
}
.filter-row {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.filter-row .ant-select {
  min-width: 130px;
}
.filter-row .ant-input {
  width: 140px;
}
.trigger-form-footer {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
}
pre {
  max-height: 320px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: var(--font-caption, 12px);
  background: var(--surface-subtle, var(--g2));
  padding: 12px;
  border-radius: 6px;
}
@media (max-width: 900px) {
  .trigger-header,
  .trigger-row {
    flex-wrap: wrap;
  }
  .schedule-grid {
    grid-template-columns: 1fr;
  }
  .trigger-row > .ant-space {
    width: 100%;
    margin-top: 2px;
  }
  .trigger-header > .ant-space {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
