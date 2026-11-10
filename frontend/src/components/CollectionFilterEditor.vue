<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  getObjectTypeMeta,
  type ExplorerPropMeta,
  type FacetFilterValue,
} from "@/api/static";
import { currentApiContext } from "@/api/http";
import DefinitionValueEditor from "@/components/DefinitionValueEditor.vue";

const props = defineProps<{
  objectType: string;
  modelValue: Record<string, FacetFilterValue>;
}>();
const emit = defineEmits<{
  "update:modelValue": [value: Record<string, FacetFilterValue>];
}>();
const properties = ref<ExplorerPropMeta[]>([]);
const field = ref<string>();
const error = ref("");
let request = 0;

watch(
  [() => props.objectType, () => JSON.stringify(currentApiContext())],
  async ([id]) => {
    const current = ++request;
    properties.value = [];
    field.value = undefined;
    error.value = "";
    if (!id) return;
    try {
      const meta = await getObjectTypeMeta(id);
      if (current === request)
        properties.value = meta.properties.filter((item) => item.filterable);
    } catch (e) {
      if (current === request)
        error.value = e instanceof Error ? e.message : String(e);
    }
  },
  { immediate: true },
);

const available = computed(() =>
  properties.value
    .filter((item) => !(item.key in props.modelValue))
    .map((item) => ({ value: item.key, label: `${item.name} · ${item.key}` })),
);
function property(key: string) {
  return properties.value.find((item) => item.key === key);
}
function update(key: string, value: FacetFilterValue) {
  emit("update:modelValue", { ...props.modelValue, [key]: value });
}
function remove(key: string) {
  const next = { ...props.modelValue };
  delete next[key];
  emit("update:modelValue", next);
}
function add() {
  if (!field.value) return;
  const prop = property(field.value);
  update(field.value, prop?.facetKind === "range" ? {} : []);
  field.value = undefined;
}
function range(
  key: string,
  side: "min" | "max",
  value: string | number | null,
) {
  const previous = props.modelValue[key];
  const next = Array.isArray(previous) ? {} : { ...previous };
  if (value === null || value === "") delete next[side];
  else next[side] = value;
  update(key, next);
}
function numeric(prop?: ExplorerPropMeta) {
  return /int|number|decimal|float|double|numeric|数值|整数|小数/i.test(
    prop?.dataType || "",
  );
}
function boolean(prop?: ExplorerPropMeta) {
  return /bool|布尔/i.test(prop?.dataType || "");
}
</script>

<template>
  <div class="filters">
    <a-alert
      v-if="error"
      type="warning"
      show-icon
      :message="`无法加载对象属性：${error}`"
    />
    <p v-if="!objectType" class="hint t-14">请先选择对象类型</p>
    <div v-for="(value, key) in modelValue" :key="key" class="filter-row">
      <div class="filter-name t-14">
        {{ property(key)?.name || key }}
        <span class="filter-key t-12 c-3">{{ key }}</span>
      </div>
      <template v-if="property(key) && !Array.isArray(value)">
        <template v-if="numeric(property(key))">
          <a-input-number
            :value="value.min as number"
            placeholder="最小值"
            class="ui-full"
            @change="range(key, 'min', $event)"
          />
          <a-input-number
            :value="value.max as number"
            placeholder="最大值"
            class="ui-full"
            @change="range(key, 'max', $event)"
          />
        </template>
        <template v-else>
          <a-input
            :value="value.min as string"
            placeholder="起始值"
            @update:value="range(key, 'min', $event)"
          />
          <a-input
            :value="value.max as string"
            placeholder="结束值"
            @update:value="range(key, 'max', $event)"
          />
        </template>
      </template>
      <a-select
        v-else-if="
          property(key) && Array.isArray(value) && boolean(property(key))
        "
        class="filter-values"
        mode="multiple"
        :value="value"
        :options="[
          { value: true, label: '是' },
          { value: false, label: '否' },
        ]"
        placeholder="选择值"
        @change="update(key, $event)"
      />
      <a-select
        v-else-if="
          property(key) && Array.isArray(value) && !numeric(property(key))
        "
        class="filter-values"
        mode="tags"
        :value="value"
        placeholder="输入值并按回车，可输入多个"
        @change="update(key, $event)"
      />
      <DefinitionValueEditor
        v-else
        class="filter-values"
        :model-value="value"
        :default-type="numeric(property(key)) ? 'number' : 'text'"
        @update:model-value="update(key, $event as FacetFilterValue)"
      />
      <a-button type="text" @click="remove(key)">移除</a-button>
    </div>
    <div v-if="objectType" class="filter-add">
      <a-select
        v-model:value="field"
        class="filter-add-select"
        show-search
        option-filter-prop="label"
        :options="available"
        placeholder="选择可筛选属性"
      />
      <a-button :disabled="!field" @click="add">添加条件</a-button>
    </div>
    <p
      v-if="
        Object.values(modelValue).some(
          (value) => !Array.isArray(value) && !Object.keys(value).length,
        )
      "
      class="hint t-12"
    >
      区间条件至少填写一个边界，或移除该条件。
    </p>
    <p v-if="objectType && !error && !properties.length" class="hint t-12">
      该对象没有可筛选属性。
    </p>
  </div>
</template>

<style scoped>
.filters {
  display: grid;
  gap: 12px;
}
.filter-row {
  display: grid;
  grid-template-columns: minmax(140px, 1fr) minmax(120px, 1fr) minmax(
      120px,
      1fr
    ) auto;
  gap: 8px;
  align-items: start;
}
.filter-name {
  padding-top: 5px;
  overflow-wrap: anywhere;
}
.filter-key {
  display: block;
}
.filter-values {
  grid-column: span 2;
}
.filter-add {
  display: flex;
  gap: 8px;
}
.filter-add-select {
  flex: 1;
}
.hint {
  margin: 0;
  color: var(--g8);
}
</style>
