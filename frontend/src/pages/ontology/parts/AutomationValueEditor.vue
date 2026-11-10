<script setup lang="ts">
import { computed, ref } from 'vue';
const props = withDefaults(defineProps<{ modelValue: unknown; disabled?: boolean; depth?: number; fixedType?: string }>(), { depth: 0 });
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>();
const newKey = ref('');
const types = [{ value: 'string', label: '文本' }, { value: 'integer', label: '整数' }, { value: 'number', label: '数字' }, { value: 'boolean', label: '布尔' }, { value: 'object', label: '对象' }, { value: 'array', label: '数组' }, { value: 'null', label: '空值' }];
const kind = computed(() => props.fixedType || (props.modelValue === null ? 'null' : Array.isArray(props.modelValue) ? 'array' : typeof props.modelValue === 'object' ? 'object' : typeof props.modelValue === 'number' ? 'number' : typeof props.modelValue === 'boolean' ? 'boolean' : 'string'));
const objectRows = computed(() => props.modelValue && typeof props.modelValue === 'object' && !Array.isArray(props.modelValue) ? Object.entries(props.modelValue) : []);
const arrayRows = computed(() => Array.isArray(props.modelValue) ? props.modelValue : []);
function choose(type: string) { emit('update:modelValue', type === 'object' ? {} : type === 'array' ? [] : type === 'boolean' ? false : type === 'integer' || type === 'number' ? 0 : type === 'null' ? null : ''); }
function field(key: string, value: unknown) { emit('update:modelValue', { ...Object.fromEntries(objectRows.value), [key]: value }); }
function remove(key: string) { emit('update:modelValue', Object.fromEntries(objectRows.value.filter(([name]) => name !== key))); }
function add() { const key = newKey.value.trim(); if (!key || objectRows.value.some(([name]) => name === key)) return; field(key, ''); newKey.value = ''; }
function item(index: number, value: unknown) { emit('update:modelValue', arrayRows.value.map((entry, i) => i === index ? value : entry)); }
</script>
<template>
  <div class="flow-value">
    <a-select v-if="!fixedType" :value="kind" :disabled="disabled" :options="types" class="value-kind" aria-label="固定值类型" @change="choose" />
    <div v-if="kind === 'object'" class="value-collection">
      <div v-for="[key, value] in objectRows" :key="key" class="value-entry"><span class="value-key">{{ key }}</span><AutomationValueEditor v-if="depth < 8" :model-value="value" :depth="depth + 1" :disabled="disabled" @update:model-value="field(key, $event)" /><span v-else>已达到编辑深度上限</span><a-button size="small" :disabled="disabled" @click="remove(key)">移除</a-button></div>
      <div class="value-add"><a-input v-model:value="newKey" :disabled="disabled || depth >= 8" placeholder="字段名" :maxlength="80" aria-label="新增对象字段名" @press-enter="add" /><a-button size="small" :disabled="disabled || !newKey.trim() || objectRows.length >= 40 || depth >= 8" @click="add">添加字段</a-button></div>
    </div>
    <div v-else-if="kind === 'array'" class="value-collection">
      <div v-for="(value, index) in arrayRows" :key="index" class="value-entry"><span class="value-key">{{ index + 1 }}</span><AutomationValueEditor v-if="depth < 8" :model-value="value" :depth="depth + 1" :disabled="disabled" @update:model-value="item(index, $event)" /><span v-else>已达到编辑深度上限</span><a-button size="small" :disabled="disabled" @click="emit('update:modelValue', arrayRows.filter((_, i) => i !== index))">移除</a-button></div>
      <a-button size="small" :disabled="disabled || arrayRows.length >= 128 || depth >= 8" @click="emit('update:modelValue', [...arrayRows, ''])">添加一项</a-button>
    </div>
    <a-select v-else-if="kind === 'boolean'" :value="modelValue as boolean" :disabled="disabled" :options="[{value:true,label:'是'},{value:false,label:'否'}]" aria-label="固定布尔值" @change="emit('update:modelValue', $event)" />
    <a-input-number v-else-if="kind === 'integer' || kind === 'number'" :value="modelValue as number" :precision="kind === 'integer' ? 0 : undefined" :disabled="disabled" aria-label="固定数字值" @update:value="emit('update:modelValue', $event)" />
    <span v-else-if="kind === 'null'" class="c-3">空值</span>
    <a-input v-else :value="modelValue as string" :disabled="disabled" :maxlength="12000" aria-label="固定文本值" @update:value="emit('update:modelValue', $event)" />
  </div>
</template>
<style scoped>
.flow-value { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; align-items: flex-start; flex: 1; }
.flow-value > :deep(.ant-input), .flow-value > :deep(.ant-input-number) { flex: 1; min-width: 100px; }
.value-kind { width: 90px; flex: 0 0 90px; }
.value-collection { display: grid; gap: 10px; min-width: 0; flex: 1; padding-left: 10px; border-left: 2px solid var(--g3); }
.value-entry, .value-add { display: flex; gap: 8px; align-items: flex-start; min-width: 0; }
.value-add > :deep(.ant-input) { max-width: 240px; }
.value-key { max-width: 140px; overflow-wrap: anywhere; font-size: var(--fs-12); padding-top: 5px; }
</style>
