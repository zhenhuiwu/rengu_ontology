<script setup lang="ts">
import { computed, ref } from 'vue';
import type { ScenarioEvidence, ScenarioImpact, ScenarioResult } from '@/api/scenarios';

const props = defineProps<{ left: ScenarioResult; right?: ScenarioResult | null; leftName: string; rightName?: string }>();
const coverageIssues = computed(() => [...new Set([...(props.left.coverageIssues ?? []), ...(props.right?.coverageIssues ?? [])])]);
const categories = [
  { key: 'changes', label: '对象属性' }, { key: 'relations', label: '对象关系' }, { key: 'rules', label: '监控规则' },
  { key: 'conditions', label: '业务条件' }, { key: 'metrics', label: '关联指标' },
] as const;
type Category = typeof categories[number]['key'];
interface Cell {
  baseline?: unknown; value?: unknown; delta?: string | number | null; evidence?: ScenarioEvidence; note?: string;
  baselineUnknown?: boolean; valueUnknown?: boolean;
}
interface Line { key: string; label: string; target?: string; left?: Cell; right?: Cell }
const category = ref<Category>('changes');
function selectCategory(value: string | number) {
  const selected = categories.find(item => item.key === value);
  if (selected) category.value = selected.key;
}

function metricNumber(value: unknown) {
  const text = String(value);
  return /^[+-]?\d+\.\d+$/.test(text) ? text.replace(/0+$/, '').replace(/\.$/, '') : text;
}

function shown(value: unknown, unknown = false) {
  if (value === undefined || (value === null && unknown)) return '未核验';
  if (value === null) return '空';
  if (category.value === 'metrics') return metricNumber(value);
  if (category.value === 'rules' || category.value === 'conditions') {
    const truth = typeof value === 'boolean' || typeof value === 'string' ? String(value) : '';
    if (truth === 'true') return category.value === 'rules' ? '命中' : '满足';
    if (truth === 'false') return category.value === 'rules' ? '未命中' : '未满足';
    if (truth === 'unknown') return '未知';
    if (truth === 'conflict') return '证据冲突';
  }
  if (typeof value === 'boolean') return value ? '是' : '否';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function impact(item: ScenarioImpact, key: Category): [Line, Cell] {
  const unknown = (value: unknown, status: ScenarioImpact['beforeStatus']) => status === 'unknown'
    || (key === 'metrics' ? status == null && value == null : value === 'unknown' || value === 'conflict');
  return [{ key: JSON.stringify([item.id, item.objectType, item.objectId]), label: item.name,
    target: [item.objectId, item.output, item.unit].filter(Boolean).join(' · ') },
    { baseline: item.before, value: item.after, delta: item.delta, evidence: item.evidenceKind, note: item.message,
      baselineUnknown: unknown(item.before, item.beforeStatus), valueUnknown: unknown(item.after, item.afterStatus) }];
}

function rows(result: ScenarioResult, key: Category): [Line, Cell][] {
  if (key === 'changes') return result.changes.flatMap<[Line, Cell]>(change => {
    const identity = [change.objectType, change.objectId];
    const target = [change.objectName || change.objectType, change.objectId].join(' · ');
    const fields = change.fields.map<[Line, Cell]>(field => [
      { key: JSON.stringify([...identity, field.field]), label: field.name || field.field, target },
      { baseline: field.before, value: field.after, evidence: change.evidenceKind },
    ]);
    if (change.operation === 'create' || change.operation === 'delete') {
      fields.unshift([{ key: JSON.stringify(identity), label: '对象存在性', target },
        { baseline: change.operation === 'create' ? '不存在' : '存在', value: change.operation === 'delete' ? '不存在' : '存在', evidence: change.evidenceKind }]);
    }
    return fields;
  });
  if (key === 'relations') return (result.relations || []).map<[Line, Cell]>(item => [
    { key: JSON.stringify([item.relationId, item.fromType, item.fromObjectId, item.toType, item.toObjectId]),
      label: item.name || item.relationId, target: `${item.fromObjectId} → ${item.toObjectId}` },
    { baseline: item.operation === 'link' ? '无关联' : '已关联', value: item.operation === 'link' ? '已关联' : '无关联', evidence: item.evidenceKind },
  ]);
  return result[key].map(item => impact(item, key));
}

function observedCells(result: ScenarioResult, key: Category) {
  const cells = new Map<string, Cell>();
  if (key === 'changes') for (const item of result.comparisonEvidence?.objects ?? []) {
    const identity = [item.objectType, item.objectId];
    cells.set(JSON.stringify(identity), { value: item.exists ? '存在' : '不存在', evidence: item.evidenceKind });
    for (const [field, value] of Object.entries(item.values)) {
      cells.set(JSON.stringify([...identity, field]), { value, evidence: item.evidenceKind });
    }
  }
  if (key === 'relations') for (const item of result.comparisonEvidence?.relations ?? []) {
    const identity = [item.relationId, item.fromType, item.fromObjectId, item.toType, item.toObjectId];
    cells.set(JSON.stringify(identity), { value: item.exists ? '已关联' : '无关联', evidence: item.evidenceKind });
  }
  return cells;
}

function categoryLines(key: Category) {
  const result = new Map<string, Line>();
  for (const [line, cell] of rows(props.left, key)) result.set(line.key, { ...line, left: cell });
  if (props.right) {
    for (const [line, cell] of rows(props.right, key)) {
      result.set(line.key, { ...(result.get(line.key) || line), right: cell });
    }
    const leftObserved = observedCells(props.left, key), rightObserved = observedCells(props.right, key);
    for (const line of result.values()) {
      line.left ??= leftObserved.get(line.key);
      line.right ??= rightObserved.get(line.key);
    }
  }
  return [...result.values()];
}
const results = computed(() => Object.fromEntries(categories.map(item => [item.key, categoryLines(item.key)])) as Record<Category, Line[]>);
const lines = computed(() => results.value[category.value]);
const same = (before: unknown, after: unknown) => JSON.stringify(before) === JSON.stringify(after);
const known = (cell?: Cell) => cell != null && cell.baseline !== undefined && !cell.baselineUnknown;
function showBaseline(line: Line) {
  if (known(line.left) && known(line.right) && !same(line.left?.baseline, line.right?.baseline)) return '基线有差异';
  const cell = known(line.left) ? line.left : known(line.right) ? line.right : line.left ?? line.right;
  return shown(cell?.baseline, cell?.baselineUnknown);
}
function changed(cell?: Cell) {
  if (!cell || !known(cell) || cell.valueUnknown || cell.value === undefined) return false;
  return cell.delta != null ? !/^[+-]?0+(?:\.0*)?(?:e[+-]?\d+)?$/i.test(String(cell.delta)) : !same(cell.baseline, cell.value);
}
const sides = computed<('left' | 'right')[]>(() => props.right ? ['left', 'right'] : ['left']);
</script>

<template>
  <div class="scenario-results">
    <p v-for="issue in coverageIssues" :key="issue" class="t-12 c-2" role="status">{{ issue }}</p>
    <a-tabs :active-key="category" size="small" @update:active-key="selectCategory">
      <a-tab-pane v-for="item in categories" :key="item.key" :tab="`${item.label} ${results[item.key].length}`" />
    </a-tabs>
    <div v-if="lines.length" class="scenario-result-scroll">
      <table class="scenario-result-table">
        <thead><tr><th scope="col">项目</th><th scope="col">真实基线</th><th scope="col">{{ right ? `A · ${leftName}` : leftName }}</th><th v-if="right" scope="col">B · {{ rightName }}</th></tr></thead>
        <tbody>
          <tr v-for="line in lines" :key="line.key">
            <th scope="row">{{ line.label }}<small v-if="line.target">{{ line.target }}</small></th>
            <td>{{ showBaseline(line) }}</td>
            <td v-for="side in sides" :key="side" :class="{ 'scenario-changed': changed(line[side]), 'scenario-unverified': !line[side] || line[side]?.valueUnknown }">
              <span>{{ shown(line[side]?.value, line[side]?.valueUnknown) }}</span>
              <small v-if="line[side]?.delta != null">Δ {{ metricNumber(line[side]?.delta) }}</small>
              <small v-if="line[side]?.note">{{ line[side]?.note }}</small>
              <a-tag v-if="line[side]?.evidence === 'contract_predicted'" color="orange">合同预测</a-tag>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <a-empty v-else :description="category === 'metrics' ? '没有可展示的关联指标' : ['rules','conditions'].includes(category)
      ? '当前核验范围内没有可展示的结果' : '当前核验范围内没有可展示的变化'" />
  </div>
</template>

<style scoped>
.scenario-results{min-width:0}
.scenario-result-scroll{max-height:48vh;overflow:auto}
.scenario-result-table{border-collapse:collapse;width:100%;text-align:left}
.scenario-result-table th,.scenario-result-table td{min-width:104px;padding:9px 8px;vertical-align:top;border-bottom:var(--border);overflow-wrap:anywhere}
.scenario-result-table th{font-weight:600}
.scenario-result-table thead th{position:sticky;top:0;color:var(--text-2);background:var(--surface-canvas)}
.scenario-result-table small{display:block;color:var(--text-3);font-size:var(--font-caption)}
.scenario-result-table :deep(.ant-tag){display:table;margin-top:4px}
.scenario-changed{background:var(--brand-chip-bg)}
.scenario-unverified{color:var(--text-3)}
</style>
