<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { exploreSearch, type ExploreFacet } from '@/api/qaObjects';
import type { WorkshopObject, WorkshopProperty } from '@/api/qaPages';
import WorkshopObjectSelect from './WorkshopObjectSelect.vue';
import { isWorkshopReference, workshopReferenceTarget } from './workshopReference';

const props = defineProps<{ objectType: string; objects?: WorkshopObject[]; properties: WorkshopProperty[];
  modelValue: Record<string, unknown>; disabled?: boolean }>();
const emit = defineEmits<{ 'update:modelValue': [value: Record<string, unknown>] }>();
const field = ref<string>(), op = ref('eq'), value = ref<string | number | boolean | null>(null);
const listValues = ref<string[]>([]), tagDraft = ref('');
const error = ref('');
const selected = computed(() => props.properties.find(p => p.api === field.value));
const fields = computed(() => props.properties.filter(p => p.filterable && (!p.governanceMask || p.governanceMask==='none')).map(p => ({ value: p.api, label: p.name })));
const numberField = computed(() => /^(int\d*|integer|long|bigint|float\d*|double|decimal|numeric|number|money|percent|数值|整数|小数|金额|百分比)$/i.test(selected.value?.type || ''));
const boolField = computed(() => /^(bool|boolean|布尔)$/i.test(selected.value?.type || ''));
const temporal = computed(() => /date|time|日期|时间/i.test(selected.value?.type || ''));
const enumField = computed(() => !!selected.value?.enumName || /^(enum|enumeration|枚举|码表)$/i.test(selected.value?.type || ''));
const referenceField = computed(() => isWorkshopReference(selected.value?.type || ''));
const referenceTarget = computed(() => workshopReferenceTarget(selected.value?.type || '', props.objects));
const choiceField = computed(() => boolField.value || enumField.value || referenceField.value);
const names: Record<string,string> = { eq: '等于', ne: '不等于', gt: '大于', gte: '大于等于', lt: '小于', lte: '小于等于', isNull: '为空', notNull: '非空', in: '属于', notIn: '不属于' };
const operators = computed(() => ['eq', 'ne', 'in', 'notIn', ...(numberField.value || temporal.value ? ['gt','gte','lt','lte'] : []), 'isNull', 'notNull'].map(key => ({value:key,label:names[key]})));
const noValue = computed(() => ['isNull','notNull'].includes(op.value));
const multi = computed(() => op.value === 'in' || op.value === 'notIn');
const list = computed(() => {
  const pending = choiceField.value ? [] : tagDraft.value.split(/[，,]/).map(item => item.trim()).filter(Boolean);
  return [...new Set([...listValues.value.filter(item => item.trim()), ...pending]
    .map(item => numberField.value ? Number(item) : boolField.value ? item === 'true' : item))];
});
const valid = computed(() => !!selected.value?.filterable && (noValue.value || (multi.value
  ? list.value.length > 0 && list.value.every(v => typeof v !== 'number' || Number.isFinite(v))
  : value.value != null && value.value !== '' && (typeof value.value !== 'number' || Number.isFinite(value.value)))));
const optionScope = computed(() => JSON.stringify([currentApiContext(), props.objectType]));
const facetResult = shallowRef<{ scope: string; facets: ExploreFacet[] }>();
const loadingOptions = ref(false);
const facetError = ref('');
const hasDiscreteInput = computed(() => !!selected.value && !numberField.value && !boolField.value && !temporal.value && !noValue.value && !referenceTarget.value);
const options = computed(() => {
  if (boolField.value) return [{ label: '是', value: 'true' }, { label: '否', value: 'false' }];
  const facet = facetResult.value?.scope === optionScope.value
    ? facetResult.value.facets.find(item => item.key === field.value) : undefined;
  return facet?.kind === 'enum' ? facet.values.filter(item => typeof item.value === 'string').map(({ value }) => ({ label: value, value })) : [];
});
const emptyChoices = computed(() => loadingOptions.value ? '正在读取…' : facetError.value || '没有可选值');

watch([optionScope, hasDiscreteInput, () => props.disabled], async ([scope, discrete, disabled], _, cleanup) => {
  loadingOptions.value = false;
  facetError.value = '';
  if (!discrete || disabled || facetResult.value?.scope === scope) return;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  loadingOptions.value = true;
  try {
    const result = await exploreSearch(props.objectType, { page: 1, size: 1, withFacets: true }, controller.signal);
    if (!controller.signal.aborted && optionScope.value === scope) facetResult.value = { scope, facets: result.facets };
  } catch {
    if (!controller.signal.aborted) facetError.value = '可选值读取失败';
  } finally {
    if (!controller.signal.aborted) loadingOptions.value = false;
  }
}, { immediate: true });
watch(field, () => { op.value = 'eq'; value.value = null; listValues.value = []; }, { flush: 'sync' });
watch([field, op], () => { tagDraft.value = ''; }, { flush: 'sync' });
watch([field, op, value, listValues, tagDraft], () => { error.value = ''; });

function setReference(next?: string | string[]) {
  if (multi.value) listValues.value = Array.isArray(next) ? next : [];
  else value.value = typeof next === 'string' ? next : null;
}

function setList(next: string[]) {
  listValues.value = next;
  tagDraft.value = '';
}

function setScalar(next: string | number | undefined | null) {
  value.value = next ?? null;
}

function matchOption(input: string, option?: { value?: unknown }) {
  return String(option?.value ?? '').toLowerCase().includes(input.toLowerCase());
}

function commitPending() {
  if (!field.value) return true;
  if (props.disabled || !valid.value || !selected.value) {
    error.value = '请补全当前筛选条件，或清除筛选字段后再应用';
    return false;
  }
  const filter = noValue.value ? { op: op.value } : { op: op.value, value: multi.value ? list.value : value.value };
  emit('update:modelValue', { ...props.modelValue, [selected.value.api]: filter });
  field.value = undefined;
  return true;
}
defineExpose({ commitPending });
function remove(key: string) {
  const copy = { ...props.modelValue }; delete copy[key]; emit('update:modelValue', copy);
}
function label(raw: unknown) {
  if (raw === null) return '为空';
  if (typeof raw === 'object' && raw && 'op' in raw) {
    const val = 'value' in raw ? raw.value : undefined;
    return [names[String(raw.op)] || raw.op, Array.isArray(val) ? val.join('、') : val].filter(v => v != null).join(' ');
  }
  if (Array.isArray(raw)) return '属于 ' + raw.join('、');
  if (typeof raw === 'object' && raw && ('min' in raw || 'max' in raw)) {
    return ['min' in raw ? '不小于 ' + raw.min : '', 'max' in raw ? '不大于 ' + raw.max : ''].filter(Boolean).join('，');
  }
  return typeof raw === 'object' ? JSON.stringify(raw) : '等于 ' + String(raw);
}
</script>
<template>
  <div class="ws-filters">
    <div v-if="Object.keys(modelValue).length" class="ws-chips">
      <a-tag v-for="(raw,key) in modelValue" :key="key" :closable="!disabled" @close.prevent="remove(key)">
        {{ properties.find(p => p.api === key)?.name || key }} {{ label(raw) }}
      </a-tag>
    </div>
    <div class="ws-controls">
      <a-select v-model:value="field" aria-label="筛选字段" placeholder="选择字段" allow-clear show-search option-filter-prop="label" :disabled="disabled" :options="fields" />
      <a-select v-if="field" v-model:value="op" aria-label="比较方式" :disabled="disabled" :options="operators" />
      <template v-if="field && !noValue">
        <WorkshopObjectSelect v-if="referenceTarget" :object-type="referenceTarget.id"
          :value="multi ? listValues : typeof value === 'string' ? value : undefined" :multiple="multi"
          :disabled="disabled" aria-label="筛选引用对象" @update:value="setReference" />
        <a-select v-else-if="multi" :value="listValues" :mode="choiceField ? 'multiple' : 'tags'"
          aria-label="多个筛选值" :placeholder="choiceField ? '选择多个值' : '选择或输入多个值'"
          :token-separators="choiceField ? undefined : [',','，']" :options="options" :loading="loadingOptions" :disabled="disabled"
          :not-found-content="emptyChoices" @search="(text: string) => tagDraft = text" @update:value="setList" />
        <a-input-number v-else-if="numberField" :value="typeof value === 'number' ? value : null" :disabled="disabled" aria-label="数值" placeholder="数值" @change="setScalar" />
        <a-select v-else-if="boolField" :value="typeof value === 'boolean' ? String(value) : undefined" :disabled="disabled" aria-label="布尔值" placeholder="选择是或否" :options="options" @change="(v: string | undefined) => value = v == null ? null : v === 'true'" />
        <a-select v-else-if="enumField || referenceField" :value="typeof value === 'string' ? value : undefined" :options="options"
          show-search option-filter-prop="label" aria-label="筛选值" placeholder="选择筛选值" :loading="loadingOptions" :disabled="disabled"
          :not-found-content="emptyChoices" @update:value="setScalar" />
        <a-auto-complete v-else-if="hasDiscreteInput" :value="typeof value === 'string' ? value : ''" :options="options"
          :filter-option="matchOption" aria-label="筛选值" placeholder="选择或输入筛选值" :disabled="disabled" @update:value="setScalar" />
        <a-input v-else :value="typeof value === 'string' ? value : ''" aria-label="筛选值" placeholder="筛选值" :disabled="disabled" @update:value="setScalar" @press-enter="commitPending" />
      </template>
      <a-button :disabled="disabled || !valid" @click="commitPending">{{ field && field in modelValue ? '更新条件' : '添加条件' }}</a-button>
    </div>
    <span v-if="error" role="alert" class="c-error t-12">{{ error }}</span>
  </div>
</template>
<style scoped>
.ws-filters,.ws-chips,.ws-controls{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.ws-filters{align-items:stretch;flex-direction:column}.ws-controls>.ant-select,.ws-controls>.ant-input,.ws-controls>.ant-input-number{min-width:105px;flex:1}.ws-chips :deep(.ant-tag){margin:0}
</style>
