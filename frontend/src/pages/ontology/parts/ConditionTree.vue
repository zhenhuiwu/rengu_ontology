<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import type { BusinessCondition, ConditionNode, Property, Scalar } from '@/api/conditions';
import { currentApiContext } from '@/api/http';
import * as goals from '@/api/goals';
import GoalResourcePicker from '@/pages/qa/components/GoalResourcePicker.vue';
const model = defineModel<ConditionNode>({ required: true });
const props = withDefaults(
  defineProps<{
    fields: Property[];
    references: BusinessCondition[];
    objectType?: string;
    disabled?: boolean;
    depth?: number;
  }>(),
  { depth: 0 },
);
const prop = computed(() => props.fields.find((p) => p.api === model.value.field));
const numeric = computed(
  () =>
    model.value.kind === 'metric' ||
    (model.value.kind === 'relation' && model.value.measure !== 'exists') ||
    ['int', 'integer', 'float', 'decimal', 'number', 'double'].includes(prop.value?.type || ''),
);
const boolean = computed(() =>
  model.value.kind === 'relation'
    ? model.value.measure === 'exists'
    : ['boolean', 'bool'].includes(prop.value?.type || ''),
);
const resourceLoading = ref(false);
const resourceError = ref('');
const resourceInfo = ref<{
  name?: string;
  unit?: string;
  version?: string;
  from?: string;
  to?: string;
} | null>(null);
const metricQuerySummary = computed(() => {
  const query = model.value.query || {};
  if (query.asOf) return '已保存的历史时点口径';
  if (query.snapshot === false) return '已保存的时间窗口口径';
  if (query.filters && Object.keys(query.filters as Record<string, unknown>).length)
    return '当前快照的已保存筛选口径';
  return '当前快照的整体统计口径';
});
let resourceSequence = 0;
const resourceIds = computed<string[]>({
  get: () =>
    [model.value.kind === 'metric' ? model.value.metric : model.value.relation].filter(
      (id): id is string => !!id,
    ),
  set: (ids) => {
    model.value.resourceVersion = null;
    if (model.value.kind === 'metric') {
      model.value.metric = ids[0] || null;
      model.value.metricVersion = null;
      model.value.query = { snapshot: true, period: 'none' };
    } else {
      model.value.relation = ids[0] || null;
      model.value.match = {};
    }
  },
});
async function loadResource() {
  const kind = model.value.kind;
  const id = resourceIds.value[0];
  const sequence = ++resourceSequence;
  resourceInfo.value = null;
  resourceError.value = '';
  if (!id || !['metric', 'relation'].includes(kind)) {
    resourceLoading.value = false;
    return;
  }
  resourceLoading.value = true;
  try {
    const page = await goals.definition(kind === 'metric' ? 'metrics' : 'relations', id);
    if (sequence !== resourceSequence) return;
    const data = page.data as Record<string, unknown>;
    if (kind === 'metric') {
      const version = data.version;
      if (typeof version !== 'string' || !/^v[1-9]\d*$/.test(version))
        throw new Error('所选指标没有可固定的已发布口径版本');
      if (!model.value.metricVersion) model.value.metricVersion = version;
      resourceInfo.value = { name: String(data.name || ''), unit: String(data.unit || ''), version };
    } else {
      if (data.from !== props.objectType && data.to !== props.objectType) {
        throw new Error('所选关系与当前对象类型不相连，请选择该对象的已发布关系');
      }
      resourceInfo.value = { name: String(data.name || ''), from: String(data.from), to: String(data.to) };
    }
  } catch (error) {
    if (sequence === resourceSequence)
      resourceError.value = error instanceof Error ? error.message : '资源定义读取失败';
  } finally {
    if (sequence === resourceSequence) resourceLoading.value = false;
  }
}
const kinds = [
  { value: 'field', label: '属性条件' },
  { value: 'condition', label: '引用已发布条件' },
  { value: 'metric', label: '指标阈值' },
  { value: 'relation', label: '关联对象数量或存在性' },
  { value: 'all', label: '全部满足' },
  { value: 'any', label: '任一满足' },
  { value: 'not', label: '条件不成立' },
];
const operators = [
  ['eq', '等于'],
  ['ne', '不等于'],
  ['gt', '大于'],
  ['gte', '至少'],
  ['lt', '小于'],
  ['lte', '至多'],
  ['between', '区间内'],
  ['in', '属于列表'],
  ['notIn', '不属于列表'],
  ['isNull', '为空'],
  ['notNull', '非空'],
].map(([value, label]) => ({ value, label }));
const scalar = () => (boolean.value ? false : numeric.value ? 0 : '');
const empty = (): ConditionNode => {
  const property = props.fields[0];
  const type = property?.type || '';
  const value = ['boolean', 'bool'].includes(type)
    ? false
    : ['int', 'integer', 'float', 'decimal', 'number', 'double'].includes(type)
      ? 0
      : '';
  return { kind: 'field', field: property?.api, op: 'eq', value };
};
function kind(value: ConditionNode['kind']) {
  if (value === 'field') model.value = empty();
  else if (value === 'condition') model.value = { kind: value };
  else if (value === 'metric')
    model.value = { kind: value, op: 'gte', value: 0, query: { snapshot: true, period: 'none' } };
  else if (value === 'relation')
    model.value = { kind: value, measure: 'count', op: 'gte', value: 1, match: {} };
  else model.value = { kind: value, children: [empty()] };
}
function field(value: string) {
  model.value.field = value;
  model.value.op = 'eq';
  model.value.value = scalar();
}
function op(value: string) {
  model.value.op = value;
  model.value.value = ['isNull', 'notNull'].includes(value)
    ? null
    : value === 'between'
      ? [0, 1]
      : ['in', 'notIn'].includes(value)
        ? []
        : scalar();
}
function reference(value: string) {
  model.value.condition = value;
  model.value.version = props.references.find((r) => r.id === value)?.publishedVersion;
}
const availableOperators = computed(() =>
  operators.filter((option) => {
    if (
      model.value.kind === 'metric' ||
      (model.value.kind === 'relation' && model.value.measure !== 'exists')
    ) {
      return ['eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'between'].includes(option.value);
    }
    if (model.value.kind === 'relation') return ['eq', 'ne'].includes(option.value);
    return numeric.value || !['gt', 'gte', 'lt', 'lte', 'between'].includes(option.value);
  }),
);
function measure(value: 'count' | 'exists') {
  model.value.measure = value;
  model.value.op = value === 'exists' ? 'eq' : 'gte';
  model.value.value = value === 'exists' ? true : 1;
}
function bound(index: number, value: number | null) {
  const list = Array.isArray(model.value.value) ? [...model.value.value] : [0, 1];
  list[index] = value;
  model.value.value = list;
}
const tags = computed(() => (Array.isArray(model.value.value) ? model.value.value.map(String) : []));
function members(values: string[]) {
  model.value.value = values.map((v) =>
    numeric.value && v.trim() && Number.isFinite(Number(v))
      ? Number(v)
      : boolean.value && ['true', 'false'].includes(v)
        ? v === 'true'
        : v,
  );
}
watch(
  () => JSON.stringify([model.value.kind, resourceIds.value, props.objectType, currentApiContext()]),
  () => {
    void loadResource();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  resourceSequence++;
});
</script>
<template>
  <section class="condition-node">
    <div class="condition-line">
      <a-select
        :value="model.kind"
        :disabled="disabled"
        :options="
          kinds.map((option) => ({
            ...option,
            disabled: depth >= 6 && ['all', 'any', 'not'].includes(option.value),
          }))
        "
        aria-label="条件类型"
        @change="kind"
      />
      <template v-if="model.kind === 'field'">
        <a-select
          :value="model.field"
          show-search
          option-filter-prop="label"
          :disabled="disabled"
          :options="fields.map((p) => ({ value: p.api, label: p.name }))"
          aria-label="条件属性"
          @change="field"
        />
      </template>
      <template v-else-if="model.kind === 'metric' || model.kind === 'relation'">
        <div class="condition-resource">
          <GoalResourcePicker
            v-model="resourceIds"
            :kind="model.kind === 'metric' ? 'metrics' : 'relations'"
            single
            :disabled="disabled || resourceLoading"
            :placeholder="model.kind === 'metric' ? '搜索已发布指标' : '搜索已发布关系'"
          />
          <a-tag v-if="model.kind === 'metric' && model.metricVersion">
            固定口径 {{ model.metricVersion }}
          </a-tag>
        </div>
        <a-select
          v-if="model.kind === 'relation'"
          :value="model.measure || 'count'"
          :disabled="disabled"
          :options="[
            { value: 'count', label: '关联对象数量' },
            { value: 'exists', label: '是否存在关联对象' },
          ]"
          aria-label="关系衡量方式"
          @change="measure"
        />
      </template>
      <template v-if="['field', 'metric', 'relation'].includes(model.kind)">
        <a-select
          :value="model.op || 'eq'"
          :disabled="disabled"
          :options="availableOperators"
          aria-label="比较方式"
          @change="op"
        />
        <template v-if="!['isNull', 'notNull'].includes(model.op || '')">
          <template v-if="model.op === 'between'">
            <a-input-number
              :value="Array.isArray(model.value) ? (model.value[0] as number) : 0"
              :disabled="disabled"
              :min="model.kind === 'relation' ? 0 : undefined"
              :precision="model.kind === 'relation' ? 0 : undefined"
              aria-label="区间下界"
              @change="(v: number | null) => bound(0, v)"
            />
            <span>至</span>
            <a-input-number
              :value="Array.isArray(model.value) ? (model.value[1] as number) : 1"
              :disabled="disabled"
              :min="model.kind === 'relation' ? 0 : undefined"
              :precision="model.kind === 'relation' ? 0 : undefined"
              aria-label="区间上界"
              @change="(v: number | null) => bound(1, v)"
            />
          </template>
          <a-select
            v-else-if="['in', 'notIn'].includes(model.op || '')"
            mode="tags"
            :value="tags"
            :disabled="disabled"
            aria-label="条件值列表"
            @change="members"
          />
          <a-select
            v-else-if="boolean"
            :value="model.value as boolean"
            :options="[
              { value: true, label: '是' },
              { value: false, label: '否' },
            ]"
            :disabled="disabled"
            aria-label="布尔条件值"
            @change="(v: Scalar) => (model.value = v)"
          />
          <a-input-number
            v-else-if="numeric"
            :value="model.value as number"
            :disabled="disabled"
            :min="model.kind === 'relation' ? 0 : undefined"
            :precision="model.kind === 'relation' ? 0 : undefined"
            aria-label="数值条件"
            @change="(v: number | null) => (model.value = v)"
          />
          <a-input
            v-else
            :value="model.value as string"
            :disabled="disabled"
            placeholder="填写实际值"
            aria-label="文本条件值"
            @update:value="(v: string) => (model.value = v)"
          />
        </template>
      </template>
      <template v-else-if="model.kind === 'condition'">
        <a-select
          :value="model.condition"
          show-search
          option-filter-prop="label"
          :options="
            references
              .filter((r) => r.enabled && r.publishedVersion)
              .map((r) => ({ value: r.id, label: r.name }))
          "
          :disabled="disabled"
          placeholder="选择可复用条件"
          aria-label="引用业务条件"
          @change="reference"
        />
        <a-tag v-if="model.version">固定版本 {{ model.version }}</a-tag>
      </template>
    </div>
    <p v-if="model.kind === 'metric' && resourceInfo" class="condition-resource-note">
      {{ resourceInfo.name }} · {{ metricQuerySummary }}
      <template v-if="resourceInfo.unit">· 单位 {{ resourceInfo.unit }}</template>
    </p>
    <p
      v-if="model.kind === 'relation' && Object.keys(model.match || {}).length"
      class="condition-resource-note"
    >
      已保存 {{ Object.keys(model.match || {}).length }} 项关联对象筛选
    </p>
    <div v-if="resourceError" role="alert" class="condition-resource-error">
      <span>{{ resourceError }}</span>
      <a-button size="small" :disabled="disabled" @click="loadResource">重新读取定义</a-button>
    </div>
    <div v-for="(_, index) in model.children || []" :key="index" class="condition-child">
      <ConditionTree
        v-model="model.children![index]!"
        :fields="fields"
        :references="references"
        :object-type="objectType"
        :disabled="disabled"
        :depth="depth + 1"
      />
      <a-button
        v-if="model.kind !== 'not'"
        type="text"
        :disabled="disabled"
        @click="model.children!.splice(index, 1)"
      >
        移除此项
      </a-button>
    </div>
    <a-button
      v-if="['all', 'any'].includes(model.kind) && depth < 5 && (model.children?.length || 0) < 20"
      :disabled="disabled"
      size="small"
      @click="model.children!.push(empty())"
    >
      添加子条件
    </a-button>
  </section>
</template>
<style scoped>
.condition-node {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.condition-line {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
}
.condition-line > .ant-select {
  min-width: 128px;
  flex: 1;
}
.condition-line > .ant-input {
  min-width: 140px;
  flex: 1;
}
.condition-resource {
  flex: 2;
  min-width: 220px;
  display: grid;
  gap: 8px;
}
.condition-resource .ant-tag {
  justify-self: start;
}
.condition-resource-note {
  margin: 0;
  color: var(--text-3);
  font-size: var(--fs-12);
}
.condition-resource-error {
  display: flex;
  gap: 12px;
  align-items: center;
  color: var(--color-error, #b42318);
}
.condition-child {
  border-left: 2px solid var(--g5);
  padding: 10px 0 10px 16px;
  display: grid;
  gap: 4px;
}
.condition-child > .ant-btn {
  justify-self: end;
}
.condition-line :deep(.ant-input-number) {
  min-width: 110px;
}
</style>
