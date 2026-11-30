<script setup lang="ts">
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import AppPagination from '@/components/AppPagination.vue';
import Disclosure from '@/components/Disclosure.vue';
import InfoTip from '@/components/InfoTip.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import type { RuleDefinitionPatch, RuleMetaDto } from '@/api/dynamic';
import type { RuleCond, RuleDef, RuleTrigger } from '@/mock/rules';
import { getFunction } from '@/api/functions';
import { definitionContext } from '@/api/definitionForms';
import WorkflowRuleBindingEditor from './WorkflowRuleBindingEditor.vue';
import RuleGoalBindingEditor from './RuleGoalBindingEditor.vue';
import ConditionReferencePicker from './ConditionReferencePicker.vue';
import ObjectCollectionSelect from '@/components/ObjectCollectionSelect.vue';

const props = defineProps<{ rule: RuleDef; meta: RuleMetaDto; editable: boolean; section: 'conditions' | 'trigger'; conditionChanged?: boolean }>();
const emit = defineEmits<{ update: [patch: RuleDefinitionPatch] }>();
const error = ref('');
const conditionPage = ref(1);
const conditionViewport = shallowRef<HTMLElement | null>(null);
const { size: conditionSize } = useAdaptivePageSize({ container: conditionViewport, rowHeight: 48, rowSelector: '.ant-table-row', min: 1, initialSize: 1 });
watch(conditionSize, () => { conditionPage.value = 1; });
const dialog = reactive({
  open: false, index: -1, source: 'object', field: '', metric: '', version: undefined as number | undefined,
  conditionName: '', functionId: '', functionVersion: '', functionArgs: [] as string[], functionPath: '', relationId: '', relationField: '',
  period: 'day' as 'day' | 'week', transform: 'value' as 'value' | 'prev' | 'wow', elapsed: 'value', op: '=', value: '',
});
const exprEditing = ref(false), exprInput = ref('');
watch(() => props.rule.id, () => { dialog.open = false; exprEditing.value = false; error.value = ''; conditionPage.value = 1; });
watch(() => props.editable, value => { if (!value) { dialog.open = false; exprEditing.value = false; } });

const objects = computed(() => props.meta.objects.map(o => ({ value: o.id, label: o.name })));
const object = computed(() => props.meta.objects.find(o => o.id === props.rule.objKind));
const events = computed(() => props.meta.events.filter(e => e.objKind === props.rule.objKind));
const event = computed(() => events.value.find(e => e.id === props.rule.trigger.eventId));
const fieldOptions = computed(() => (dialog.source === 'event' ? event.value?.fields : object.value?.fields)?.map(f => ({ value: f.expression, label: f.name })) ?? []);
const functions = computed(() => [...new Map((props.meta.functions ?? []).map(f => [f.id, { value: f.id, label: f.name }])).values()]);
const functionVersions = computed(() => (props.meta.functions ?? []).filter(f => f.id === dialog.functionId));
const selectedFunction = computed(() => functionVersions.value.find(f => f.version === dialog.functionVersion));
const functionOutputs = computed(() => selectedFunction.value?.outputPaths ?? [{ path: [], type: 'unknown', label: '返回值' }]);
const selectedOutput = computed(() => functionOutputs.value.find(output => JSON.stringify(output.path) === dialog.functionPath));
const functionValue = computed({
  get: () => {
    if (selectedOutput.value?.type !== 'string') return dialog.value;
    try { const value = JSON.parse(dialog.value); return typeof value === 'string' ? value : dialog.value; } catch { return dialog.value; }
  },
  set: (value: string) => { dialog.value = selectedOutput.value?.type === 'string' ? JSON.stringify(value) : value; },
});
const comparisonOptions = computed(() => (dialog.source === 'condition' || (dialog.source === 'function' && selectedOutput.value && !['integer', 'number', 'unknown'].includes(selectedOutput.value.type))
  ? ['=', '!='] : ['=', '!=', '<', '>', '≤', '≥']).map(value => ({ value, label: value })));
const argumentOptions = computed(() => [
  ...(object.value?.fields ?? []).map(f => ({ value: f.expression, label: `对象 · ${f.name}` })),
  ...(props.rule.trigger.kind === '事件' ? event.value?.fields ?? [] : []).map(f => ({ value: f.expression, label: `事件 · ${f.name}` })),
]);
const relations = computed(() => (props.meta.relations ?? []).filter(r => r.from === props.rule.objKind));
const selectedRelation = computed(() => relations.value.find(r => r.id === dialog.relationId));
const relationFieldOptions = computed(() => selectedRelation.value?.fields.map(f => ({ value: f.api, label: f.name })) ?? []);
const eventSelectOptions = computed(() => events.value.map(e => ({ value: e.id, label: e.name })));
const recipientOptions = computed(() => (props.meta.notificationRecipients ?? []).map(p => ({ value: p.id, label: p.name })));
const relationSelectOptions = computed(() => relations.value.map(r => ({ value: r.id, label: r.name })));
const functionOutputOptions = computed(() => functionOutputs.value.map(output => ({ value: JSON.stringify(output.path), label: `${output.label} · ${output.type}` })));

function parseBoundExpression(expression: string) {
  try { const data = JSON.parse(expression); if (data?.v === 2 && data.condition?.id) return { source: 'condition' }; } catch { /* Other expression contracts stay unchanged. */ }
  const fn = /^rule_fn\(("[^"\\]*"),\s*("[^"\\]*")(?:,\s*(.*))?\)((?:\["(?:[^"\\]|\\.)*"\])*)$/.exec(expression);
  const relation = /^related\(("[^"\\]*"),\s*("[^"\\]*")\)$/.exec(expression);
  try {
    if (fn) return { source: 'function', functionId: JSON.parse(fn[1]), functionVersion: JSON.parse(fn[2]), functionArgs: fn[3] ? fn[3].split(',').map(v => v.trim()) : [], functionPath: JSON.stringify([...fn[4].matchAll(/\[("(?:[^"\\]|\\.)*")\]/g)].map(match => JSON.parse(match[1]))) };
    if (relation) return { source: 'relation', relationId: JSON.parse(relation[1]), relationField: JSON.parse(relation[2]) };
  } catch { /* Unrecognised legacy expression stays editable in the expression box. */ }
  return null;
}

const functionLoading = ref(false);
let functionSeq = 0;
async function setFunction(id: string) {
  const request = ++functionSeq, ctx = definitionContext();
  dialog.functionId = id; dialog.functionVersion = ''; dialog.functionArgs = []; dialog.functionPath = '';
  functionLoading.value = true; error.value = '';
  try {
    const current = await getFunction(id, ctx.options);
    if (request !== functionSeq || !dialog.open || dialog.functionId !== id || ctx.key !== definitionContext().key) return;
    if (current.status !== '已发布' || !current.version || !functionVersions.value.some(f => f.version === current.version)) throw new Error('当前函数定义不可用，请刷新目录后重新选择');
    dialog.functionVersion = current.version;
    dialog.functionPath = functionOutputs.value.length === 1 ? JSON.stringify(functionOutputs.value[0].path) : '';
    dialog.value = selectedOutput.value?.type === 'null' ? 'null' : ''; dialog.op = '=';
  } catch (cause) { if (request === functionSeq) error.value = cause instanceof Error ? cause.message : String(cause); }
  finally { if (request === functionSeq) functionLoading.value = false; }
}
function setFunctionPath(value: string) { dialog.functionPath = value; dialog.value = selectedOutput.value?.type === 'null' ? 'null' : ''; dialog.op = '='; }

const metrics = computed(() => props.meta.metrics.map(m => ({ value: m.id, label: m.name })));
const metric = computed(() => props.meta.metrics.find(m => m.id === dialog.metric));
const versions = computed(() => (metric.value?.versions ?? []).flatMap(v => {
  const match = /^v([1-9]\d*)$/.exec(v); return match ? [{ value: Number(match[1]), label: `口径 ${v}` }] : [];
}));
const cols = computed(() => [
  { title: '指标 / 字段', key: 'field' },
  { title: '取值方式', key: 'binding', width: 220 },
  { title: '比较', dataIndex: 'op', width: 64 },
  { title: '阈值', dataIndex: 'value', width: 140 },
  ...(props.editable ? [{ title: '操作', key: 'edit', width: 110 }] : []),
]);
const conditionRows = computed(() => props.rule.conds.map((condition, index) => ({ ...condition, _index: index })));
const visibleConditions = computed(() => conditionRows.value.slice((conditionPage.value - 1) * conditionSize.value, conditionPage.value * conditionSize.value));
const periods: Record<string, string> = { day: '日', week: '周' };
const transforms: Record<string, string> = { value: '当前值', prev: '上期值', wow: '周环比' };
const formatMetricBinding = (record: RuleCond) =>
  `${record.period ? (periods[record.period] ?? '原表达式时间桶') : '原表达式时间桶'} · ${record.transform ? (transforms[record.transform] ?? '原表达式取值') : '原表达式取值'}`;
function parseConditionRef(raw?: string): { id: string; version: number } | null {
  if (!raw) return null;
  try {
    const data = JSON.parse(raw);
    if (data?.v === 2 && typeof data.condition?.id === 'string' && Number.isInteger(data.condition?.version)) {
      return { id: data.condition.id, version: data.condition.version };
    }
  } catch { /* Non-JSON expression */ }
  return null;
}
function formatConditionBinding(record: RuleCond): string {
  const ref = parseConditionRef(record.expression);
  if (ref) return `已发布业务条件 · ${ref.id} v${ref.version}`;
  return record.expression ?? '按原始表达式';
}
const readableExpr = computed(() => {
  const raw = props.rule.expr || '';
  if (!raw) return '';
  const direct = parseConditionRef(raw.trim());
  if (direct) {
    const matched = props.rule.conds.find((c) => {
      const r = parseConditionRef(c.expression);
      return r && r.id === direct.id && r.version === direct.version;
    });
    const label = matched?.field ? `${matched.field}（${direct.id} v${direct.version}）` : `${direct.id} v${direct.version}`;
    return `业务条件[${label}]`;
  }
  return raw.replace(/\{\s*"v"\s*:\s*2\s*,\s*"condition"\s*:\s*\{\s*"id"\s*:\s*"([^"]+)"\s*,\s*"version"\s*:\s*(\d+)\s*\}\s*\}/g, (_m, id: string, ver: string) => {
    const matched = props.rule.conds.find((c) => {
      const r = parseConditionRef(c.expression);
      return r && r.id === id && String(r.version) === ver;
    });
    return matched?.field ? `业务条件[${matched.field} · ${id} v${ver}]` : `业务条件[${id} v${ver}]`;
  });
});

function openCondition(index = -1) {
  if (!props.editable) return;
  functionSeq++; functionLoading.value = false;
  const condition = props.rule.conds[index];
  const expression = condition?.expression ?? '';
  const elapsed = /^(hours_since|minutes_since)\((.+)\)$/.exec(expression);
  const field = elapsed?.[2] ?? expression;
  const bound = parseBoundExpression(expression);
  Object.assign(dialog, {
    open: true, index, functionId: '', functionVersion: '', functionArgs: [], functionPath: '', relationId: '', relationField: '',
    field, conditionName: condition?.field || '', metric: condition?.metric ?? '', version: condition?.metricVer, period: condition?.period ?? 'day',
    transform: condition?.transform ?? 'value', elapsed: elapsed?.[1] ?? 'value', op: condition?.op ?? '=', value: condition?.value ?? '', ...(bound ?? {}),
    source: condition?.metric ? 'metric' : bound?.source ?? (field.startsWith('event.') ? 'event' : 'object'),
  });
  error.value = '';
}
function selectMetric(id: string) {
  dialog.metric = id;
  const current = /^v([1-9]\d*)$/.exec(metric.value?.version ?? '');
  dialog.version = current ? Number(current[1]) : undefined;
}
function saveCondition() {
  if (!props.editable || functionLoading.value) return;
  const field = fieldOptions.value.find(f => f.value === dialog.field);
  if (!dialog.value.trim()) { error.value = '请填写明确的比较值'; return; }
  if (!['=', '!=', '<', '>', '≤', '≥'].includes(dialog.op)) { error.value = '请选择支持的比较方式'; return; }
  let condition: RuleCond;
  if (dialog.source === 'condition') {
    try { const data = JSON.parse(dialog.field); if (data?.v !== 2 || !data.condition?.id || !Number.isInteger(data.condition?.version)) throw new Error(); }
    catch { error.value = '请选择已发布业务条件'; return; }
    if (!['=', '!='].includes(dialog.op) || !['true', 'false'].includes(dialog.value)) { error.value = '业务条件只支持真假比较'; return; }
    condition = { field: dialog.conditionName || '业务条件', expression: dialog.field, op: dialog.op, value: dialog.value };
  } else if (dialog.source === 'metric') {
    if (!metric.value || !versions.value.some(v => v.value === dialog.version)) { error.value = '指标定义不可用，请刷新目录后重新选择'; return; }
    condition = { metric: dialog.metric, metricVer: dialog.version, field: metric.value.name, op: dialog.op, value: dialog.value.trim(), period: dialog.period, transform: dialog.transform };
  } else if (dialog.source === 'function') {
    const fn = selectedFunction.value;
    if (!fn || fn.inputs.length !== dialog.functionArgs.length || fn.inputs.some((_, i) => !argumentOptions.value.some(option => option.value === dialog.functionArgs[i]))) { error.value = '请选择可用函数并为每个入参选择字段'; return; }
    const output = selectedOutput.value;
    if (!output) { error.value = '请选择函数合同中的标量返回字段；数组索引不能自动推测'; return; }
    if (!comparisonOptions.value.some(option => option.value === dialog.op)) { error.value = '返回字段类型不支持此比较方式'; return; }
    if (['number', 'integer'].includes(output.type) && !/^[+-]?\d+(?:\.\d+)?\s*(?:%|小时|分钟|天|元)?$/.test(dialog.value.trim())) { error.value = '该返回字段为数值，请填写明确数值阈值'; return; }
    if (output.type === 'boolean' && !['true', 'false'].includes(dialog.value)) { error.value = '请选择是或否'; return; }
    const path = output.path.map(key => `[${JSON.stringify(key)}]`).join('');
    condition = { field: `${fn.name}${output.path.length ? ` · ${output.label}` : ''}`, op: dialog.op, value: dialog.value.trim(), expression: `rule_fn(${[JSON.stringify(fn.id), JSON.stringify(fn.version), ...dialog.functionArgs].join(', ')})${path}` };
  } else if (dialog.source === 'relation') {
    const relation = selectedRelation.value;
    const prop = relation?.fields.find(f => f.api === dialog.relationField);
    if (!relation || !prop) { error.value = '请选择已发布关系和目标属性'; return; }
    condition = { field: `${relation.name} · ${prop.name}`, op: dialog.op, value: dialog.value.trim(), expression: `related(${JSON.stringify(relation.id)}, ${JSON.stringify(prop.api)})` };
  } else {
    if (!field) { error.value = '请选择真实字段，显示名称不能代替字段绑定'; return; }
    condition = { field: field.label.split(' · ')[0], op: dialog.op, value: dialog.value.trim(), expression: dialog.elapsed === 'value' ? dialog.field : `${dialog.elapsed}(${dialog.field})` };
  }
  const conds = props.rule.conds.map(c => ({ ...c }));
  if (dialog.index < 0) conds.push(condition); else conds[dialog.index] = condition;
  emit('update', { conds });
  conditionPage.value = Math.floor(Math.max(0, dialog.index < 0 ? conds.length - 1 : dialog.index) / conditionSize.value) + 1;
  dialog.open = false; error.value = '';
}
function removeCondition(index: number) { if (props.editable) emit('update', { conds: props.rule.conds.filter((_, i) => i !== index) }); }
function updateTrigger(patch: Partial<RuleTrigger>) { if (props.editable) emit('update', { trigger: { ...props.rule.trigger, ...patch } }); }
function changeKind(kind: RuleTrigger['kind']) {
  if (!props.editable) return;
  updateTrigger({ kind, enabled: false, text: '', ...(kind === '定时' ? { cron: '', timezone: 'Asia/Shanghai', catchupMinutes: 0 } : { eventId: '', filter: '全部' }) });
}
function applyExpression() {
  if (!props.editable) return;
  if (!exprInput.value.trim()) { error.value = '表达式不能为空'; return; }
  emit('update', { expr: exprInput.value.trim() }); exprEditing.value = false; error.value = '';
}
const triggerEnabled = computed(() => (props.rule.trigger.kind === '事件' ? props.rule.trigger.enabled !== false : props.rule.trigger.enabled === true));
const dedupeSummary = computed(() => [props.rule.dedupe, props.rule.cooldown].filter(Boolean).join(' · ') || '默认');
const triggerAdvSummary = computed(() => {
  const parts: string[] = [];
  if (props.rule.trigger.collection?.id) parts.push('已限集合');
  if (props.rule.trigger.kind === '定时' && props.rule.trigger.catchupMinutes) parts.push(`补偿 ${props.rule.trigger.catchupMinutes}m`);
  if (props.rule.trigger.kind === '事件' && props.rule.trigger.filter && props.rule.trigger.filter !== '全部') parts.push('已配置过滤');
  return parts.join(' · ') || '默认';
});
const workflowSummary = computed(() => {
  const parts: string[] = [];
  if (props.rule.trigger.automation?.enabled) parts.push('自动化流程');
  if (props.rule.trigger.aiGoal?.enabled) parts.push('持续分析目标');
  return parts.length ? `已启用：${parts.join('、')}` : '未配置';
});
const workflowOpenDefault = computed(() => Boolean(props.rule.trigger.automation?.enabled || props.rule.trigger.aiGoal?.enabled));
const dedupeOpen = ref(false);
const exprOpen = ref(false);
const triggerAdvOpen = ref(false);
const workflowOpen = ref(workflowOpenDefault.value);
watch(() => props.rule.id, () => {
  dedupeOpen.value = false;
  exprOpen.value = false;
  triggerAdvOpen.value = false;
  workflowOpen.value = workflowOpenDefault.value;
});
watch(workflowOpenDefault, (v) => {
  if (v) workflowOpen.value = true;
});

/* 模板事件处理（保持模板内纯 JS） */
const onDescInput = (v: unknown) => emit('update', { desc: String(v ?? '') });
const onLevelChange = (v: unknown) => emit('update', { level: v as RuleDef['level'] });
const onLogicChange = (v: unknown) => emit('update', { logic: v as RuleDef['logic'] });
const onOutputChange = (v: unknown) => emit('update', { output: v as RuleDef['output'] });
const onRecipientChange = (v: unknown) => updateTrigger({ notification: { recipientUserId: String(v ?? '') } });
const onObjKindChange = (v: unknown) => emit('update', { objKind: v as RuleDef['objKind'], trigger: { ...props.rule.trigger, collection: null } });
const onDedupeInput = (v: unknown) => emit('update', { dedupe: String(v ?? '') });
const onCooldownInput = (v: unknown) => emit('update', { cooldown: String(v ?? '') });
const onTriggerKindChange = (v: unknown) => changeKind(v as RuleTrigger['kind']);
const onTriggerEnabledChange = (v: unknown) => updateTrigger({ enabled: !!v });
const onCronInput = (v: unknown) => updateTrigger({ cron: String(v ?? '') });
const onTimezoneChange = (v: unknown) => updateTrigger({ timezone: String(v ?? '') });
const onCatchupInput = (v: unknown) => updateTrigger({ catchupMinutes: typeof v === 'number' ? v : 0 });
const onEventIdChange = (v: unknown) => updateTrigger({ eventId: String(v ?? '') });
const onFilterInput = (v: unknown) => updateTrigger({ filter: String(v ?? '') });
const onTriggerTextInput = (v: unknown) => updateTrigger({ text: String(v ?? '') });
const onRelationChange = (v: unknown) => { dialog.relationId = String(v ?? ''); dialog.relationField = ''; };
const onRelationFieldChange = (v: unknown) => { dialog.relationField = String(v ?? ''); };
const onMetricChange = (v: unknown) => selectMetric(String(v ?? ''));
const onFunctionChange = (v: unknown) => void setFunction(String(v ?? ''));
const onFunctionPathChange = (v: unknown) => setFunctionPath(String(v ?? ''));
</script>

<template>
  <div v-if="section === 'conditions'" class="rule-editor">
    <section v-if="editable" class="rule-section">
      <h3 class="rule-h3">基础与通知设置</h3>
      <a-form layout="vertical" class="rule-basics">
        <a-form-item label="适用对象类型">
          <a-select :value="rule.objKind" :options="objects" show-search option-filter-prop="label" @change="onObjKindChange" />
        </a-form-item>
        <a-form-item label="告警级别">
          <a-select :value="rule.level" :options="['高', '中', '低'].map(value => ({ value, label: value }))" @change="onLevelChange" />
        </a-form-item>
        <a-form-item label="命中后">
          <a-select :value="rule.output" :options="[{ value: '告警', label: '生成告警' }, { value: '通知', label: '通知负责人（站内通知）' }]" @change="onOutputChange" />
        </a-form-item>
        <a-form-item v-if="rule.output === '通知'">
          <template #label>通知收件人 <InfoTip text="仅选择当前本体在用成员；投递时复核规则与对象权限，送达后可在站内通知查看。" /></template>
          <a-select :value="rule.trigger.notification?.recipientUserId" :options="recipientOptions" show-search option-filter-prop="label"
            :placeholder="`未指定时按负责人 ${rule.owner} 唯一匹配`" @change="onRecipientChange" />
        </a-form-item>
      </a-form>
      <Disclosure v-model:open="dedupeOpen" title="去重、冷却与规则说明" keep-mounted>
        <template #extra>{{ dedupeSummary }}</template>
        <a-form layout="vertical" class="rule-basics">
          <a-form-item>
            <template #label>去重键 <InfoTip text="去重按保存的规则定义隔离；循环业务需将轮次字段纳入去重键并为每次入站事件使用独立 eventId。" /></template>
            <a-input :value="rule.dedupe" :maxlength="200" placeholder="如：规则 + 订单" @update:value="onDedupeInput" />
          </a-form-item>
          <a-form-item label="冷却时间">
            <a-input :value="rule.cooldown" :maxlength="64" placeholder="如：24 小时 或 不重复" @update:value="onCooldownInput" />
          </a-form-item>
          <a-form-item label="规则说明" class="rule-wide">
            <a-textarea :value="rule.desc" :rows="2" :maxlength="8192" @update:value="onDescInput" />
          </a-form-item>
        </a-form>
      </Disclosure>
    </section>

    <section class="rule-section">
      <div class="rule-editor-tools">
        <h3 class="rule-h3">命中条件</h3>
        <a-select v-if="editable" :value="rule.logic" :options="[{ value: '且', label: '全部满足' }, { value: '或', label: '任一满足' }]" class="logic-select" aria-label="条件组合" @change="onLogicChange" />
        <span v-else class="rule-logic-text">{{ rule.logic === '或' ? '满足任一条件' : '满足全部条件' }}</span>
        <span class="rule-editor-spacer" />
        <a-button v-if="editable" :disabled="rule.conds.length >= 40" @click="openCondition()">+ 添加条件</a-button>
      </div>
      <div ref="conditionViewport" class="rule-condition-viewport paged-scroll">
        <a-table :columns="fitColumns(cols)" :data-source="visibleConditions" :pagination="false" size="middle" table-layout="fixed" row-key="_index" :locale="{ emptyText: '暂无条件' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'field'"><span class="rule-editor-ellipsis" :title="record.field">{{ record.field }}</span></template>
            <template v-else-if="column.key === 'binding'">
              <span v-if="record.metric" class="t-12">{{ formatMetricBinding(record) }}</span>
              <span v-else class="t-12 num rule-editor-ellipsis" :title="formatConditionBinding(record)">{{ formatConditionBinding(record) }}</span>
            </template>
            <template v-else-if="column.key === 'edit'">
              <a-space>
                <button type="button" class="ui-text-btn" @click="openCondition(record._index)">编辑</button>
                <button type="button" class="ui-text-btn c-error" @click="removeCondition(record._index)">删除</button>
              </a-space>
            </template>
          </template>
        </a-table>
      </div>
      <AppPagination v-model:page="conditionPage" v-model:size="conditionSize" :total="conditionRows.length" unit="条" :empty="false" />
    </section>

    <a-alert v-if="error && !dialog.open" type="error" :message="error" show-icon />

    <Disclosure v-model:open="exprOpen" :title="conditionChanged ? '原始表达式（保存后更新）' : '原始表达式'">
      <template v-if="editable && !exprEditing" #extra>
        <button type="button" class="ui-text-btn" @click.stop="exprInput = rule.expr; exprEditing = true; exprOpen = true">编辑表达式</button>
      </template>
      <template v-if="exprEditing">
        <p class="rule-note">函数调用须与保存的合同一致；一跳关系可用 related("关系编号", "目标属性API")，历史事件缺少对象快照时不可读取关联对象。</p>
        <a-textarea v-model:value="exprInput" :rows="4" :maxlength="4096" placeholder="填写明确字段或指标表达式" />
        <div class="rule-expr-actions">
          <a-button @click="exprEditing = false">取消</a-button>
          <a-button type="primary" @click="applyExpression">采用表达式</a-button>
        </div>
      </template>
      <pre v-else class="rule-expression num" :title="rule.expr">{{ readableExpr || '尚未生成表达式' }}</pre>
    </Disclosure>
  </div>

  <div v-else class="rule-editor">
    <a-form layout="vertical" class="trigger-form">
      <a-form-item label="触发方式"><a-segmented :value="rule.trigger.kind" :disabled="!editable" :options="['定时', '事件']" @change="onTriggerKindChange" /></a-form-item>
      <a-form-item label="保存后启用"><a-switch :checked="triggerEnabled" :disabled="!editable" @change="onTriggerEnabledChange" /></a-form-item>
      <a-form-item v-if="rule.trigger.kind === '定时'" label="计划表达式" required><a-input :value="rule.trigger.cron" :disabled="!editable" placeholder="五段计划，如：0 8 * * *" :maxlength="100" @update:value="onCronInput" /></a-form-item>
      <a-form-item v-else label="订阅事件" required><a-select :value="rule.trigger.eventId" :disabled="!editable" :options="eventSelectOptions" show-search option-filter-prop="label" placeholder="选择与对象绑定的已发布事件" @change="onEventIdChange" /></a-form-item>
      <a-form-item label="计划说明"><a-input :value="rule.trigger.text" :disabled="!editable" :maxlength="200" placeholder="填写便于阅读的触发说明" @update:value="onTriggerTextInput" /></a-form-item>
    </a-form>

    <Disclosure v-model:open="triggerAdvOpen" title="高级触发设置" keep-mounted>
      <template #extra>{{ triggerAdvSummary }}</template>
      <a-form layout="vertical" class="trigger-form">
        <a-form-item label="目标集合"><ObjectCollectionSelect :model-value="rule.trigger.collection" :object-type="rule.objKind" :disabled="!editable" @update:model-value="updateTrigger({ collection: $event })" /></a-form-item>
        <template v-if="rule.trigger.kind === '定时'">
          <a-form-item label="时区" required><a-select :value="rule.trigger.timezone ?? 'Asia/Shanghai'" :disabled="!editable" :options="[{ value: 'Asia/Shanghai', label: 'Asia/Shanghai（UTC+8）' }, { value: 'UTC', label: 'UTC' }]" @change="onTimezoneChange" /></a-form-item>
          <a-form-item label="重启后补偿（分钟）"><a-input-number :value="rule.trigger.catchupMinutes ?? 0" :disabled="!editable" :min="0" :max="1440" :precision="0" class="trigger-number" @update:value="onCatchupInput" /></a-form-item>
        </template>
        <a-form-item v-else label="事件过滤"><a-input :value="rule.trigger.filter ?? '全部'" :disabled="!editable" :maxlength="1000" placeholder="全部，或明确载荷字段过滤条件" @update:value="onFilterInput" /></a-form-item>
        <a-form-item label="运行身份"><span class="num">{{ rule.trigger.runAsUserId ?? (editable ? meta.runAsUserId : '尚未绑定') }}</span></a-form-item>
      </a-form>
    </Disclosure>

    <Disclosure v-if="rule.output === '告警'" v-model:open="workflowOpen" title="流程与持续目标联动" keep-mounted>
      <template #extra>{{ workflowSummary }}</template>
      <div class="rule-binding-stack">
        <WorkflowRuleBindingEditor :model-value="rule.trigger.automation" :editable="editable" :trigger-kind="rule.trigger.kind" :event-fields="event?.fields ?? []" @update:model-value="updateTrigger({ automation: $event })" />
        <RuleGoalBindingEditor :model-value="rule.trigger.aiGoal" :editable="editable" :trigger-kind="rule.trigger.kind" :event-fields="event?.fields ?? []" :has-conflict="Boolean(rule.autoStage?.enabled || rule.trigger.automation?.enabled)" @update:model-value="updateTrigger({ aiGoal: $event })" />
      </div>
    </Disclosure>
  </div>

  <a-modal v-model:open="dialog.open" centered :title="dialog.index < 0 ? '添加条件' : '编辑条件'" ok-text="采用条件" cancel-text="取消" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :closable="!functionLoading" :mask-closable="false" :keyboard="!functionLoading" :ok-button-props="{ disabled: functionLoading }" @ok="saveCondition">
    <a-alert v-if="error" type="error" :message="error" show-icon class="condition-error" />
    <a-form layout="vertical">
      <a-form-item>
        <template #label>取值来源 <InfoTip text="对象及关联字段在执行时读取当前值；事件载荷保留入站事实，不还原历史对象值。" /></template>
        <a-select v-model:value="dialog.source" :options="[{ value: 'object', label: '对象当前属性' }, { value: 'event', label: '事件入站载荷', disabled: rule.trigger.kind !== '事件' }, { value: 'metric', label: '指标口径' }, { value: 'function', label: '已发布函数' }, { value: 'relation', label: '关联对象当前属性' }, { value: 'condition', label: '已发布业务条件' }]" @change="dialog.field = ''; dialog.metric = ''; dialog.version = undefined" />
      </a-form-item>
      <template v-if="dialog.source === 'condition'">
        <a-form-item label="业务条件" required><ConditionReferencePicker v-model:value="dialog.field" :object-type="rule.objKind" :disabled="!editable" @selected="row => { dialog.conditionName = row.name; dialog.op = '='; dialog.value = 'true'; }" /></a-form-item>
        <p class="rule-note">本规则将使用统一类型比较；证据缺失或类型不符时无法核验，不当作未命中。</p>
      </template>
      <template v-else-if="dialog.source === 'metric'">
        <a-form-item label="指标" required><a-select :value="dialog.metric || undefined" :options="metrics" show-search option-filter-prop="label" placeholder="选择已发布指标" @change="onMetricChange" /></a-form-item>
        <div class="condition-pair">
          <a-form-item label="时间桶"><a-select v-model:value="dialog.period" :options="[{ value: 'day', label: '日' }, { value: 'week', label: '周' }]" /></a-form-item>
          <a-form-item label="取值方式"><a-select v-model:value="dialog.transform" :options="[{ value: 'value', label: '当前值' }, { value: 'prev', label: '上期值' }, { value: 'wow', label: '周环比' }]" /></a-form-item>
        </div>
      </template>
      <template v-else-if="dialog.source === 'function'">
        <a-form-item label="已发布函数" required><a-select :value="dialog.functionId || undefined" :options="functions" :loading="functionLoading" :disabled="functionLoading" show-search option-filter-prop="label" placeholder="选择函数" @change="onFunctionChange" /></a-form-item>
        <a-form-item v-for="(input, i) in selectedFunction?.inputs ?? []" :key="input" :label="`入参 · ${input}`" required><a-select v-model:value="dialog.functionArgs[i]" :options="argumentOptions" show-search option-filter-prop="label" placeholder="选择字段" /></a-form-item>
        <a-form-item label="返回字段" required><a-select :value="dialog.functionPath || undefined" :disabled="!selectedFunction" :options="functionOutputOptions" placeholder="选择固定合同中的标量返回字段" @change="onFunctionPathChange" /></a-form-item>
        <a-alert v-if="selectedFunction && !functionOutputs.length" type="warning" message="该函数没有可选的标量返回字段；对象须有明确属性，数组不推测固定下标。" show-icon />
        <p class="rule-note">历史事件回放只能使用保存的事件字段；对象字段使用实时对象。</p>
      </template>
      <template v-else-if="dialog.source === 'relation'">
        <a-form-item label="已发布一跳关系" required><a-select :value="dialog.relationId || undefined" :options="relationSelectOptions" show-search option-filter-prop="label" placeholder="选择关系" @change="onRelationChange" /></a-form-item>
        <a-form-item label="目标属性" required><a-select :value="dialog.relationField || undefined" :options="relationFieldOptions" show-search option-filter-prop="label" placeholder="选择目标属性" @change="onRelationFieldChange" /></a-form-item>
        <p class="rule-note">仅显示权限可见、已发布且有受控外键的关系；缺少历史对象快照时无法回放。</p>
      </template>
      <template v-else>
        <a-form-item label="明确字段" required><a-select v-model:value="dialog.field" :options="fieldOptions" show-search option-filter-prop="label" placeholder="选择真实字段" /></a-form-item>
        <a-form-item label="取值方式"><a-select v-model:value="dialog.elapsed" :options="[{ value: 'value', label: '字段值' }, { value: 'hours_since', label: '距该时间的小时数' }, { value: 'minutes_since', label: '距该时间的分钟数' }]" /></a-form-item>
      </template>
      <div class="condition-pair">
        <a-form-item label="比较" required><a-select v-model:value="dialog.op" :options="comparisonOptions" /></a-form-item>
        <a-form-item label="比较值" required>
          <a-select v-if="dialog.source === 'condition' || (dialog.source === 'function' && selectedOutput?.type === 'boolean')" v-model:value="dialog.value" :options="[{ value: 'true', label: '是' }, { value: 'false', label: '否' }]" />
          <a-input v-else-if="dialog.source === 'function' && selectedOutput?.type === 'null'" value="空值" disabled />
          <a-input v-else-if="dialog.source === 'function'" v-model:value="functionValue" :maxlength="500" :placeholder="selectedOutput?.type === 'string' ? '填写文本' : '填写数值或百分比'" />
          <a-input v-else v-model:value="dialog.value" :maxlength="500" placeholder="数值、百分比或状态值" />
        </a-form-item>
      </div>
    </a-form>
  </a-modal>
</template>

<style scoped>
.rule-editor { display: flex; flex-direction: column; gap: 16px; flex: 1; min-width: 0; min-height: 0; }
.rule-section { display: flex; flex-direction: column; gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.rule-section:last-of-type { border-bottom: 0; padding-bottom: 0; }
.rule-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.rule-basics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0 20px; }
.rule-basics :deep(.ant-form-item) { margin-bottom: 12px; }
.rule-wide { grid-column: 1 / -1; }
.rule-condition-viewport { flex: 1; min-width: 0; min-height: 0; }
.rule-condition-viewport :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rule-editor-ellipsis { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rule-editor-tools { display: flex; align-items: center; gap: 12px; }
.rule-logic-text { color: var(--text-3); font-size: var(--font-secondary); }
.rule-editor-spacer { flex: 1; }
.logic-select { width: 130px; }
.rule-expression { margin: 0; padding: 12px; border: var(--border); border-radius: var(--radius); background: var(--g2); font-size: var(--font-secondary); white-space: pre-wrap; overflow-wrap: anywhere; }
.rule-expr-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 8px; }
.rule-note { margin: 0 0 8px; color: var(--text-3); font-size: var(--font-secondary); }
.trigger-form { max-width: 720px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.trigger-number { width: 100%; }
.rule-binding-stack { display: flex; flex-direction: column; gap: 16px; }
.condition-error { margin-bottom: 16px; }
.condition-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
@media (max-width: 1000px) { .rule-basics, .trigger-form { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 700px) { .rule-basics, .trigger-form, .condition-pair { grid-template-columns: 1fr; } }
</style>
