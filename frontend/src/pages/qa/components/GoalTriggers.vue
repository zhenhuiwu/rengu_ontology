<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch } from 'vue';
import * as goals from '@/api/goals';
import GoalResourcePicker from './GoalResourcePicker.vue';
import { goalModeLabel } from '../goalPresentation';
import Disclosure from '@/components/Disclosure.vue';
const states: Record<string, string> = {
  created: '已创建目标',
  merged: '已继续原目标',
  ignored_condition: '未达到新目标触发条件',
  ignored_fields: '关注字段未变化',
  ignored_disabled: '绑定已停用',
  ignored_loop: '已阻止循环触发',
  blocked: '需要处理',
  received: '已接收',
};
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
const form = reactive({
  name: '',
  enabled: true,
  watchFields: [] as string[],
  goal: '',
  mode: 'plan' as 'plan' | 'auto',
  deliverable: 'business' as 'business' | 'report',
  outcome: 'closed' as 'assigned' | 'closed',
});
const receipts = ref<Record<string, unknown>[]>([]);
const history = ref<goals.Trigger | null>(null);
const historyPage = ref(1);
const historyTotal = ref(0);
const blocked = computed(() => props.disabled || busy.value);
const formSection = ref('event');
watch(open, (value) => { if (value) formSection.value = 'event'; });
const failure = (cause: unknown) => (cause instanceof Error ? cause.message : '请求失败，请刷新重试');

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
    // 办公设备事件带上健康状态条件，避免新建绑定后还要手填同一套默认值。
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
  event.value = row ? [row.eventType] : [];
  schema.value = null;
  filterRows.value = [];
  Object.assign(form, {
    name: row?.name || '',
    enabled: row?.enabled ?? true,
    watchFields: row?.definition.watchFields || [],
    goal: row?.definition.template.goal || '',
    mode: row?.definition.template.mode || 'plan',
    deliverable: row?.definition.template.deliverable || 'business',
    outcome: row?.definition.template.acceptance?.outcome || 'closed',
  });
  open.value = true;
  if (!row) return;
  try {
    schema.value = await goals.eventSchema(row.eventType);
    filterRows.value = Object.entries(row.definition.filters).map(([field, value]) => ({
      field: field.replace(/^(payload|object)\./, ''),
      value: String(typeof value === 'object' && value !== null ? (value as { value: unknown }).value : value),
      current: field.startsWith('object.'),
    }));
  } catch (cause) {
    error.value = failure(cause);
  }
}

async function save() {
  if (blocked.value || !form.name.trim() || !form.goal.trim() || !schema.value || !event.value[0]) return;
  busy.value = true;
  error.value = '';
  try {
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
    await goals.saveTrigger({
      name: form.name,
      enabled: form.enabled,
      eventType: event.value[0],
      filters,
      watchFields: form.watchFields,
      businessKey: 'objectId',
      template,
      expectedVersion: editing.value?.version,
    }, key.value, editing.value?.id);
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
    await goals.saveTrigger({ ...row.definition, enabled: !row.enabled, expectedVersion: row.version }, crypto.randomUUID(), row.id);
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
// 卸载后让进行中的列表请求失效，避免回包写到已销毁的页面。
onBeforeUnmount(() => { listRequest++; });
</script>
<template>
  <section>
    <header class="trigger-header">
      <div>
        <h2>触发绑定</h2>
        <p>按事件条件创建事项，或继续同一对象的原事项。</p>
      </div>
      <a-space
        ><a-button :disabled="busy" @click="load">刷新绑定</a-button
        ><a-switch
          v-model:checked="retired"
          checked-children="已删除绑定"
          un-checked-children="当前绑定"
          aria-label="查看已删除绑定"
        /><a-button type="primary" :disabled="blocked" @click="edit()"
          >新建触发绑定</a-button
        ></a-space
      >
    </header>
    <a-alert v-if="error" type="warning" :message="error" show-icon /><a-empty
      v-if="!rows.length"
      description="尚未配置事件触发"
    />
    <article v-for="row in rows" :key="row.id" class="trigger-row">
      <div>
        <h3>{{ row.name }} <a-tag v-if="row.retired">已删除</a-tag></h3>
        <p>{{ row.definition.template.goal }}</p>
        <small
          >{{ row.eventType }} ·
          {{ goalModeLabel(row.definition.template.mode) }}</small
        >
        <p v-if="row.lastError" role="alert">{{ row.lastError }}</p>
      </div>
      <a-space :size="6" wrap
        ><a-switch
          v-if="!row.retired"
          :checked="row.enabled"
          :disabled="blocked"
          checked-children="启用"
          un-checked-children="停用"
          :aria-label="`启用${row.name}`"
          @change="toggle(row)"
        /><a-button
          v-if="!row.retired"
          type="text"
          :disabled="blocked"
          @click="edit(row)"
          >编辑</a-button
        ><a-button @click="showHistory(row)">触发记录</a-button
        ><a-popconfirm
          v-if="!row.retired"
          title="删除将停止未来触发，历史目标与回执保留。"
          @confirm="remove(row)"
          ><a-button type="text" danger :disabled="blocked"
            >删除</a-button
          ></a-popconfirm
        ></a-space
      >
    </article>
    <a-pagination
      v-model:current="page"
      :total="total"
      :page-size="20"
      @change="load"
    />
    <a-modal
      v-model:open="open"
      :title="editing ? '编辑触发绑定' : '新建触发绑定'"
      :width="'min(720px, 94vw)'"
      :mask-closable="false"
      :keyboard="!busy"
      :cancel-button-props="{ disabled: busy }"
      ok-text="保存"
      cancel-text="取消"
      :confirm-loading="busy"
      :closable="!busy"
      :ok-button-props="{
        disabled: blocked || !form.name.trim() || !form.goal.trim() || !schema,
      }"
      @ok="save"
      ><a-tabs v-model:active-key="formSection"><a-tab-pane key="event" tab="触发条件" /><a-tab-pane key="goal" tab="执行目标" /></a-tabs>
      <a-form layout="vertical" :disabled="blocked"
        ><template v-if="formSection === 'event'"><a-form-item label="绑定名称" required
          ><a-input v-model:value="form.name" :maxlength="128" /></a-form-item
        ><a-form-item label="触发事件" required
          ><GoalResourcePicker
            v-model="event"
            kind="events"
            single
            :disabled="blocked"
            @update:model-value="schemaChanged" /></a-form-item
        ><template v-if="schema"
          ><a-form-item v-if="schema.native" label="关心哪些字段变化"
            ><a-select
              v-model:value="form.watchFields"
              mode="multiple"
              :options="
                Object.keys(schema.fields).map((value) => ({
                  value,
                  label: schema?.fieldLabels?.[value] || value,
                }))
              "
              placeholder="不选择时接收该事件的全部变化" /></a-form-item
          ><a-form-item label="满足条件时启动"
            ><div
              v-for="(row, index) in filterRows"
              :key="index"
              class="filter-row"
            >
              <a-select
                v-model:value="row.field"
                :options="
                  Object.keys(schema.fields).map((value) => ({
                    value,
                    label: schema?.fieldLabels?.[value] || value,
                  }))
                "
                placeholder="字段"
              /><span>等于</span
              ><a-select
                v-if="schema.fieldOptions?.[row.field]"
                v-model:value="row.value"
                :options="schema.fieldOptions[row.field]"
              /><a-select
                v-else-if="schema.fields[row.field] === 'boolean'"
                v-model:value="row.value"
                :options="[
                  { value: 'true', label: '是' },
                  { value: 'false', label: '否' },
                ]"
              /><a-input
                v-else
                v-model:value="row.value"
                placeholder="实际值"
              /><a-checkbox v-model:checked="row.current"
                >核对当前状态</a-checkbox
              ><a-button type="text" @click="filterRows.splice(index, 1)"
                >移除</a-button
              >
            </div>
            <a-button
              size="small"
              @click="filterRows.push({ field: '', value: '', current: false })"
              >添加条件</a-button
            ></a-form-item
          ></template
        ></template><template v-else><a-form-item label="启动后的业务目标" required
          ><a-textarea
            v-model:value="form.goal"
            :rows="3"
            :maxlength="4000"
            placeholder="例如：为发生故障的设备计算异常指标、分析维修安排并跟进到人工验收通过。" /></a-form-item
        ><a-form-item label="执行方式"
          ><a-radio-group v-model:value="form.mode"
            ><a-radio-button value="plan">审批模式</a-radio-button
            ><a-radio-button value="auto"
              >自动模式</a-radio-button
            ></a-radio-group
          >
          <p class="mode-help">
            {{
              form.mode === "plan"
                ? "查询和计算直接处理，修改业务数据前请你审批。"
                : "按已授权范围自动处理，等待人员或外部结果后继续。"
            }}
          </p></a-form-item
        ><a-form-item label="完成方式"
          ><a-radio-group v-model:value="form.deliverable"
            ><a-radio value="business">核验业务目标</a-radio
            ><a-radio value="report">分析报告</a-radio></a-radio-group
          ></a-form-item
        ><a-form-item
          v-if="
            schema?.native && schema.object === 'office.asset' && form.deliverable === 'business'
          "
          label="维修完成标准"
          ><a-select
            v-model:value="form.outcome"
            :options="[
              { value: 'assigned', label: '已有有效维修指派' },
              { value: 'closed', label: '人工维修、验收通过并关单' },
            ]"
        /></a-form-item>
        <p>
          执行身份为当前账号。业务目标固定在事件指向的对象内；事件内容不能改变权限或工具策略。
        </p>
        <a-switch
          v-model:checked="form.enabled"
          checked-children="启用"
          un-checked-children="停用" /></template></a-form
      ><a-alert v-if="error" type="warning" :message="error"
    />
      <template #footer>
        <div class="trigger-form-footer">
          <a-button :disabled="busy" @click="open = false">取消</a-button>
          <a-button v-if="formSection === 'goal'" :disabled="busy" @click="formSection = 'event'">上一步</a-button>
          <a-button v-if="formSection === 'event'" type="primary" :disabled="blocked || !form.name.trim() || !schema" @click="formSection = 'goal'">下一步</a-button>
          <a-button v-else type="primary" :loading="busy" :disabled="blocked || !form.name.trim() || !form.goal.trim() || !schema" @click="save">保存</a-button>
        </div>
      </template>
    </a-modal>
    <a-drawer
      :open="!!history"
      title="触发记录"
      :width="'min(720px, 100vw)'"
      @close="history = null"
      ><article
        v-for="(row, index) in receipts"
        :key="index"
        class="trigger-row"
      >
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
            >打开关联目标</a-button
          ><a-button
            v-if="row.state === 'blocked' && !history?.retired"
            :disabled="blocked"
            @click="retry(row)"
            >重试原触发记录</a-button
          >
          <Disclosure title="事件与处理依据">
            <pre>{{ JSON.stringify(row, null, 2) }}</pre>
          </Disclosure>
        </div>
      </article>
      <a-pagination
        :current="historyPage"
        :total="historyTotal"
        :page-size="20"
        @change="history && showHistory(history, $event)"
    /></a-drawer>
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
.trigger-header p {
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
  margin: 0;
  line-height: 1.6;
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
.mode-help {
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
  line-height: 1.7;
}
.trigger-form-footer { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; }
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
