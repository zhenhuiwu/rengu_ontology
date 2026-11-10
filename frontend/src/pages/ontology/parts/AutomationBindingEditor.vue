<script setup lang="ts">
import { computed } from 'vue';
import type { AutomationBinding } from '@/api/automations';
import AutomationValueEditor from './AutomationValueEditor.vue';
const props = defineProps<{ modelValue: AutomationBinding; inputs: { value: string; label: string }[]; steps: { value: string; label: string }[]; context: { value: string; label: string }[]; disabled?: boolean; allowedSources?: AutomationBinding['source'][]; allowSubpath?: boolean }>();
const emit = defineEmits<{ 'update:modelValue': [value: AutomationBinding] }>();
const sources = computed(() => [{value:'literal',label:'固定值'},{value:'input',label:'流程输入'},{value:'step',label:'前序步骤结果'},{value:'context',label:'触发上下文'}].filter(item => !props.allowedSources || props.allowedSources.includes(item.value as AutomationBinding['source'])));
const paths = computed(() => props.modelValue.source === 'input' ? props.inputs : props.modelValue.source === 'step' ? props.steps : props.context);
const root = computed(() => props.allowSubpath ? [...paths.value].sort((a,b)=>b.value.length-a.value.length).find(item=>props.modelValue.path===item.value||props.modelValue.path?.startsWith(`${item.value}.`))?.value : undefined);
const options = computed(() => props.modelValue.path && !root.value && !paths.value.some(item => item.value === props.modelValue.path) ? [{ value: props.modelValue.path, label: `${props.modelValue.path}（原绑定，当前目录无法校验）`, disabled:true }, ...paths.value] : paths.value);
const suffix = computed(() => root.value && props.modelValue.path?.startsWith(`${root.value}.`) ? props.modelValue.path.slice(root.value.length+1) : '');
function source(value: AutomationBinding['source']) { emit('update:modelValue', value === 'literal' ? { source: value, value: '' } : { source: value, path: '' }); }
</script>
<template>
  <div class="flow-binding">
    <a-select :value="modelValue.source" :disabled="disabled" :options="sources" class="binding-source" aria-label="取值来源" @change="source" />
    <AutomationValueEditor v-if="modelValue.source === 'literal'" :model-value="modelValue.value" :disabled="disabled" @update:model-value="emit('update:modelValue', {source:'literal',value:$event})" />
    <div v-else class="binding-selection"><a-select :value="root || modelValue.path || undefined" :options="options" :disabled="disabled" show-search option-filter-prop="label" placeholder="选择明确的取值路径" class="binding-path" aria-label="取值路径" @change="emit('update:modelValue', {source:modelValue.source,path:$event})" /><a-input v-if="allowSubpath && root" :value="suffix" :disabled="disabled" placeholder="子字段路径（可选，如 result.id）" aria-label="选定值的子字段路径" :maxlength="180" @update:value="emit('update:modelValue',{source:modelValue.source,path:root+($event?'.'+$event:'')})" /><small v-if="modelValue.source==='context'">上下文由规则或事件触发时提供</small></div>
  </div>
</template>
<style scoped>
.flow-binding { display: flex; gap: 8px; min-width: 0; align-items: flex-start; }
.binding-source { flex: 0 0 142px; }
.binding-path { flex: 1; min-width: 0; }
.binding-selection { display:grid;gap:6px;flex:1;min-width:0; }.binding-selection small {color:var(--g8);font-size:var(--fs-12);}
</style>
