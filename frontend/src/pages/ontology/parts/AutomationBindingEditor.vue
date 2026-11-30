<script setup lang="ts">
import { computed } from 'vue';
import type { AutomationBinding } from '@/api/automations';
import AutomationValueEditor from './AutomationValueEditor.vue';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';
import { initialValue } from './automationPlan';
const props = defineProps<{
  modelValue: AutomationBinding;
  inputs: { value: string; label: string }[];
  steps: { value: string; label: string }[];
  context: { value: string; label: string }[];
  disabled?: boolean;
  allowedSources?: AutomationBinding['source'][];
  allowSubpath?: boolean;
  literalType?: string;
  literalChoices?: unknown[];
  multiple?: boolean;
  objectRef?: { type?: string };
}>();
const emit = defineEmits<{ 'update:modelValue': [value: AutomationBinding] }>();
const sources = computed(() => [{value:'literal',label:'固定值'},{value:'input',label:'流程输入'},{value:'step',label:'前序步骤结果'},{value:'context',label:'触发上下文'}].filter(item => !props.allowedSources || props.allowedSources.includes(item.value as AutomationBinding['source'])));
const paths = computed(() => props.modelValue.source === 'input' ? props.inputs : props.modelValue.source === 'step' ? props.steps : props.context);
const root = computed(() => props.allowSubpath ? [...paths.value].sort((a,b)=>b.value.length-a.value.length).find(item=>props.modelValue.path===item.value||props.modelValue.path?.startsWith(`${item.value}.`))?.value : undefined);
const options = computed(() => props.modelValue.path && !root.value && !paths.value.some(item => item.value === props.modelValue.path) ? [{ value: props.modelValue.path, label: `${props.modelValue.path}（原绑定，当前目录无法校验）`, disabled:true }, ...paths.value] : paths.value);
const suffix = computed(() => root.value && props.modelValue.path?.startsWith(`${root.value}.`) ? props.modelValue.path.slice(root.value.length+1) : '');
const choices = computed(() => (props.literalChoices ?? []).flatMap(value => {
  if (value === undefined || (value !== null && !['string', 'boolean', 'number'].includes(typeof value))) return [];
  return [{ value: JSON.stringify(value), label: typeof value === 'boolean' ? (value ? '是' : '否') : value == null ? '空值' : String(value) }];
}));
const choiceValue = computed(() => {
  const value = props.modelValue.value;
  if (props.multiple) return Array.isArray(value) ? value.map(item => JSON.stringify(item)) : [];
  return value === undefined ? undefined : JSON.stringify(value);
});
const objectValue = computed(() => {
  const value = props.modelValue.value;
  if (Array.isArray(value)) return value.filter(item => typeof item === 'string');
  return typeof value === 'string' ? value || undefined : undefined;
});
function fixed(value: unknown) { emit('update:modelValue', { source: 'literal', value }); }
function choose(value: string | string[] | undefined) {
  fixed(Array.isArray(value) ? value.map(item => JSON.parse(item)) : value === undefined ? undefined : JSON.parse(value));
}
function source(value: AutomationBinding['source']) {
  if (value !== 'literal') { emit('update:modelValue', { source: value, path: '' }); return; }
  if (props.multiple) fixed([]);
  else fixed(props.literalChoices?.length || props.objectRef ? undefined : initialValue(props.literalType ?? 'string'));
}
</script>
<template>
  <div class="flow-binding">
    <a-select :value="modelValue.source" :disabled="disabled" :options="sources" class="binding-source" aria-label="取值来源" @change="source" />
    <template v-if="modelValue.source === 'literal'">
      <WorkshopObjectSelect v-if="objectRef" :object-type="objectRef.type" :value="objectValue" :multiple="multiple"
        :disabled="disabled" class="binding-path" @update:value="fixed" />
      <a-select v-else-if="choices.length" :value="choiceValue" :mode="multiple ? 'multiple' : undefined" :options="choices"
        :disabled="disabled" class="binding-path" placeholder="选择固定值" aria-label="固定枚举值" @change="choose" />
      <AutomationValueEditor v-else :model-value="modelValue.value" :fixed-type="literalType" :disabled="disabled" @update:model-value="fixed" />
    </template>
    <div v-else class="binding-selection"><a-select :value="root || modelValue.path || undefined" :options="options" :disabled="disabled" show-search option-filter-prop="label" placeholder="选择明确的取值路径" class="binding-path" aria-label="取值路径" @change="emit('update:modelValue', {source:modelValue.source,path:$event})" /><a-input v-if="allowSubpath && root" :value="suffix" :disabled="disabled" placeholder="子字段路径（可选，如 result.id）" aria-label="选定值的子字段路径" :maxlength="180" @update:value="emit('update:modelValue',{source:modelValue.source,path:root+($event?'.'+$event:'')})" /><small v-if="modelValue.source==='context'">上下文由规则或事件触发时提供</small></div>
  </div>
</template>
<style scoped>
.flow-binding { display: flex; gap: 8px; min-width: 0; align-items: flex-start; }
.binding-source { flex: 0 0 142px; }
.binding-path { flex: 1; min-width: 0; }
.binding-selection { display:grid;gap:6px;flex:1;min-width:0; }.binding-selection small {color:var(--g8);font-size:var(--fs-12);}
</style>
