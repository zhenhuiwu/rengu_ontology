<script setup lang="ts">
import { computed, ref } from "vue";
defineOptions({ name: "DefinitionValueEditor" });
const props = defineProps<{
  modelValue: unknown;
  disabled?: boolean;
  depth?: number;
  defaultType?: string;
}>();
const emit = defineEmits<{ "update:modelValue": [value: unknown] }>();
const keyName = ref(""),
  newType = ref(props.defaultType || "text");
const array = computed(() => Array.isArray(props.modelValue));
const object = computed(
  () => props.modelValue !== null && typeof props.modelValue === "object",
);
const entries = computed(() =>
  Array.isArray(props.modelValue)
    ? props.modelValue
    : props.modelValue && typeof props.modelValue === "object"
      ? (props.modelValue as Record<string, unknown>)
      : {},
);
function update(key: string | number, value: unknown) {
  if (Array.isArray(props.modelValue)) {
    const next = [...props.modelValue];
    next[Number(key)] = value;
    emit("update:modelValue", next);
  } else {
    emit("update:modelValue", { ...entries.value, [key]: value });
  }
}
function remove(key: string | number) {
  if (Array.isArray(props.modelValue)) {
    const next = [...props.modelValue];
    next.splice(Number(key), 1);
    emit("update:modelValue", next);
  } else {
    const next = { ...entries.value } as Record<string, unknown>;
    delete next[key];
    emit("update:modelValue", next);
  }
}
function add() {
  const value =
    newType.value === "object"
      ? {}
      : newType.value === "array"
        ? []
        : newType.value === "number"
          ? 0
          : newType.value === "boolean"
            ? false
            : "";
  if (array.value)
    emit("update:modelValue", [...(props.modelValue as unknown[]), value]);
  else if (
    keyName.value.trim() &&
    !Object.prototype.hasOwnProperty.call(
      props.modelValue,
      keyName.value.trim(),
    )
  ) {
    update(keyName.value.trim(), value);
    keyName.value = "";
  }
}
</script>
<template>
  <div
    v-if="object"
    class="definition-values"
    :class="{ nested: (depth || 0) > 0 }"
  >
    <div v-for="(value, key) in entries" :key="String(key)" class="value-row">
      <div class="value-label">
        <code>{{ array ? Number(key) + 1 : key }}</code
        ><a-button
          v-if="!disabled"
          type="text"
          size="small"
          @click="remove(key)"
          >移除</a-button
        >
      </div>
      <DefinitionValueEditor
        :model-value="value"
        :disabled="disabled"
        :depth="(depth || 0) + 1"
        @update:model-value="update(key, $event)"
      />
    </div>
    <div v-if="!disabled" class="value-add">
      <a-input
        v-if="!array"
        v-model:value="keyName"
        placeholder="字段名"
      /><a-select
        v-model:value="newType"
        :options="[
          { value: 'text', label: '文本' },
          { value: 'number', label: '数值' },
          { value: 'boolean', label: '开关' },
          { value: 'object', label: '对象' },
          { value: 'array', label: '列表' },
        ]"
      /><a-button @click="add">添加{{ array ? "一项" : "字段" }}</a-button>
    </div>
  </div>
  <div v-else-if="disabled" class="readonly-value">
    {{
      modelValue == null
        ? "未设置"
        : typeof modelValue === "boolean"
          ? modelValue
            ? "是"
            : "否"
          : modelValue
    }}
  </div>
  <a-switch
    v-else-if="typeof modelValue === 'boolean'"
    :checked="modelValue"
    :disabled="disabled"
    @change="emit('update:modelValue', $event)"
  />
  <a-input-number
    v-else-if="typeof modelValue === 'number'"
    :value="modelValue"
    :disabled="disabled"
    style="width: 100%"
    @change="emit('update:modelValue', $event)"
  />
  <a-textarea
    v-else
    :value="modelValue == null ? '' : String(modelValue)"
    :disabled="disabled"
    :auto-size="{ minRows: 1, maxRows: 12 }"
    :placeholder="modelValue === null ? '未设置' : undefined"
    @update:value="emit('update:modelValue', $event)"
  />
</template>
<style scoped>
.definition-values {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.nested {
  padding: 12px;
  border: var(--border);
  border-radius: var(--radius);
}
.value-row {
  display: grid;
  grid-template-columns: 160px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.value-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-width: 0;
  overflow-wrap: anywhere;
}
.readonly-value {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.value-add {
  display: flex;
  gap: 8px;
  align-items: center;
}
.value-add .ant-input {
  max-width: 200px;
}
.value-add .ant-select {
  width: 100px;
}
@media (max-width: 800px) {
  .value-row {
    grid-template-columns: 1fr;
  }
}
</style>
