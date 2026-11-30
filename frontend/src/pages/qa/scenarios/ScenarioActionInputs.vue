<script setup lang="ts">
import { ref, watch } from 'vue';
import type { ActionWhatIfFormSchema } from '@/api/overview';
import type { ScenarioChange } from '@/api/scenarios';
import { definition, resources } from '@/api/goals';
import WorkshopObjectSelect from '../pages/WorkshopObjectSelect.vue';
import { isWorkshopReference } from '../pages/workshopReference';
import { isEnum, isList, isNumeric } from './scenarioAction';

const props = defineProps<{ form: ActionWhatIfFormSchema; disabled?: boolean; hideTarget?: boolean; hypotheses?: ScenarioChange[]; simulate?: boolean }>();
const outcome = defineModel<string>('outcome');
const objectId = defineModel<string | undefined>('objectId');
const params = defineModel<Record<string, unknown>>('params', { required: true });
const referenceTypes = ref<Record<string, string>>({});

async function referenceType(type: string) {
  const declared = type.match(/^对象引用(?:列表)?\s*·\s*(.+)$/)?.[1]?.trim();
  if (!declared) return undefined;
  if ([props.form.targetObjectName, props.form.targetObjectType].includes(declared)) return props.form.targetObjectType;
  const matches = new Set<string>();
  const { items } = await resources('objects', declared);
  for (const item of items) {
    if (item.id === declared || item.name === declared) matches.add(item.id);
  }
  if (!matches.size) {
    const definitions = await Promise.allSettled(items.map(item => definition('objects', item.id)));
    for (const reply of definitions) {
      if (reply.status === 'fulfilled' && (reply.value.data as { api?: string } | undefined)?.api === declared
        && typeof reply.value.id === 'string') matches.add(reply.value.id);
    }
  }
  return matches.size === 1 ? [...matches][0] : undefined;
}

watch(() => props.form, async (form, _, cleanup) => {
  let current = true;
  cleanup(() => { current = false; });
  referenceTypes.value = {};
  const types = [...new Set(form.params.map(field => field.type).filter(isWorkshopReference))];
  const replies = await Promise.allSettled(types.map(referenceType));
  if (current) replies.forEach((entry, i) => {
    if (entry.status === 'fulfilled' && entry.value) referenceTypes.value[types[i]] = entry.value;
  });
}, { immediate: true });

function valueOf(api: string): string | string[] | undefined {
  const value = params.value[api];
  return typeof value === 'string' || Array.isArray(value) ? value : undefined;
}
function set(api: string, value: unknown) {
  const next = { ...params.value };
  if (value == null || value === '') delete next[api];
  else next[api] = value;
  params.value = next;
}
function choices(type: string) {
  const own = type === props.form.targetObjectType ? props.form.sampleInstances : [];
  const hypothetical = (props.hypotheses ?? []).filter(item => item.objectType === type)
    .map(item => ({ value: item.objectId, label: item.objectId + ' · 沙盘对象' }));
  return [...own, ...hypothetical];
}
</script>

<template>
  <a-form layout="vertical" class="scenario-parameters">
    <a-form-item v-if="!hideTarget && form.targetObjectType && !form.createOnly" :label="form.targetObjectName || '目标对象'" required>
      <WorkshopObjectSelect :object-type="form.targetObjectType" :value="objectId"
        :extra-options="choices(form.targetObjectType)" :disabled="disabled" aria-label="目标对象"
        @update:value="objectId = typeof $event === 'string' ? $event : undefined" />
    </a-form-item>
    <a-form-item v-for="field in form.params" :key="field.api" :label="field.name" :required="field.required">
      <WorkshopObjectSelect v-if="isWorkshopReference(field.type)" :object-type="referenceTypes[field.type]"
        :value="valueOf(field.api)" :extra-options="choices(referenceTypes[field.type])" :multiple="isList(field.type)"
        :aria-label="field.name" :disabled="disabled" @update:value="set(field.api, $event)" />
      <a-select v-else-if="field.type === '布尔'" :value="typeof params[field.api] === 'boolean' ? String(params[field.api]) : undefined"
        allow-clear :disabled="disabled" :aria-label="field.name" placeholder="请选择"
        :options="[{ value:'true', label:'是' }, { value:'false', label:'否' }]"
        @update:value="set(field.api, $event == null ? undefined : $event === 'true')" />
      <a-select v-else-if="isEnum(field)" :value="valueOf(field.api)" :mode="isList(field.type) ? 'multiple' : undefined"
        :options="field.options.map(value => ({ value, label: value }))" show-search allow-clear :disabled="disabled"
        :aria-label="field.name" placeholder="请选择" @update:value="set(field.api, $event)" />
      <a-input-number v-else-if="isNumeric(field.type)" :value="typeof params[field.api] === 'number' ? Number(params[field.api]) : undefined"
        :precision="field.type === '整数' ? 0 : undefined" :disabled="disabled" :aria-label="field.name"
        @update:value="set(field.api, $event)" />
      <a-input v-else :value="typeof params[field.api] === 'string' ? String(params[field.api]) : ''"
        :type="field.type === '日期' ? 'date' : field.type === '日期时间' ? 'datetime-local' : 'text'"
        :disabled="disabled" :aria-label="field.name" @update:value="set(field.api, $event)" />
    </a-form-item>
    <a-form-item v-if="simulate && form.simulationOutcomes?.length" label="假设结果">
      <a-select v-model:value="outcome" placeholder="合同默认成功情景" allow-clear :disabled="disabled" aria-label="假设结果"
        :options="form.simulationOutcomes.map(item => ({ value: item.name, label: item.name }))" />
    </a-form-item>
  </a-form>
</template>

<style scoped>
.scenario-parameters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 12px}
.scenario-parameters :deep(.ant-form-item){min-width:0;margin-bottom:10px}
.scenario-parameters :deep(.ant-input-number){width:100%}
@media(max-width:580px){.scenario-parameters{grid-template-columns:1fr}}
</style>
