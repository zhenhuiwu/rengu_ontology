<script setup lang="ts">
import { computed, ref } from 'vue';
import type { BindingChoice, Requirement } from '@/api/delivery';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';

interface SeriesInput {
  source: string;
  pathOrTable?: string;
  measurements?: string[];
  objectId?: string;
  tagFilters?: Record<string, string | number | boolean>;
}
type TagType = 'string' | 'number' | 'boolean';
interface Tag { id: number; key: string; type: TagType; value: string }

const props = defineProps<{ inputId: string; requirement: Requirement; options: BindingChoice[]; value?: unknown }>();
const emit = defineEmits<{ change: [value: SeriesInput | undefined, invalid: boolean] }>();
const initial = (props.value || {}) as Partial<SeriesInput>;
const source = ref(initial.source), objectId = ref(initial.objectId), path = ref(initial.pathOrTable || '');
const measures = ref(initial.measurements?.join(', ') || '');
let nextId = 0;
function newTag(key = '', value: string | number | boolean = ''): Tag {
  return {id: nextId++, key, type: typeof value as TagType, value: String(value)};
}
const tags = ref(Object.entries(initial.tagFilters || {}).map(([key, value]) => newTag(key, value)));
const sources = computed(() => props.options.filter(o => !props.requirement.requiresTags || o.model === 'table'));
const selected = computed(() => sources.value.find(o => o.value === source.value));
const measureList = computed(() => [...new Set(measures.value.split(/[,，\s]+/u).map(s => s.trim()).filter(Boolean))]);
const error = ref('');
const types = [{value:'string', label:'文本'}, {value:'number', label:'数值'}, {value:'boolean', label:'布尔值'}];
const booleans = [{value:'true', label:'是'}, {value:'false', label:'否'}];

function publish() {
  error.value = '';
  if (!source.value) { emit('change', undefined, false); return; }
  const value: SeriesInput = {source: source.value};
  if (objectId.value) value.objectId = objectId.value;
  if (path.value.trim()) value.pathOrTable = path.value.trim();
  if (measureList.value.length) value.measurements = measureList.value;
  const filters: NonNullable<SeriesInput['tagFilters']> = Object.create(null);
  for (const row of tags.value) {
    const key = row.key.trim();
    if (!key && row.value === '') continue;
    if (!key || row.type !== 'string' && row.value === '' || key in filters) {
      error.value = '请补全标签名称、值和类型，每个名称只使用一次。'; break;
    }
    const literal = row.type === 'number' ? Number(row.value) : row.type === 'boolean' ? row.value === 'true' : row.value;
    if (typeof literal === 'number' && !Number.isFinite(literal)) { error.value = '标签数值须为有限数字。'; break; }
    filters[key] = literal;
  }
  if (Object.keys(filters).length) value.tagFilters = filters;
  const missing = (selected.value?.kind === 'datasource' && !value.pathOrTable)
    || (selected.value?.needsObject && !value.objectId)
    || (props.requirement.requiresMeasurements && !selected.value?.measurements?.length && !value.measurements?.length);
  emit('change', value, !!error.value || !!missing);
}
function changeSource(key?: string) {
  source.value = key;
  objectId.value = undefined; path.value = ''; tags.value = [];
  measures.value = selected.value?.measurements?.join(', ') || '';
  publish();
}
function tagType(row: Tag, type: TagType) { row.type = type; row.value = type === 'boolean' ? 'true' : ''; publish(); }
</script>

<template>
  <div class="series-fields">
    <a-select :id="inputId" show-search allow-clear option-filter-prop="label" :options="sources" :value="source"
      placeholder="选择目标连接、时序属性或指针关系" @change="changeSource" />
    <template v-if="selected">
      <label v-if="selected.needsObject && selected.objectType">目标对象
        <WorkshopObjectSelect :object-type="selected.objectType" :value="objectId"
          @update:value="v => { objectId = typeof v === 'string' ? v : undefined; publish(); }" />
      </label>
      <label v-if="selected.kind === 'datasource' || selected.kind === 'relation'">{{ selected.model === 'table' ? '目标表' : '设备路径' }}
        <a-auto-complete v-model:value="path" :options="(selected.paths || []).map(value => ({value}))"
          :placeholder="selected.kind === 'relation' ? '多个指针时选择具体目标' : '填写现场路径或表名'"
          @update:value="publish" />
      </label>
      <label>测点
        <a-select v-if="selected.measurements?.length" mode="multiple" :options="selected.measurements.map(value => ({value}))"
          :value="measureList" @update:value="(v: string[]) => { measures = v.join(', '); publish(); }" />
        <a-input v-else v-model:value="measures" placeholder="多个测点以逗号分隔" @update:value="publish" />
      </label>
      <template v-if="selected.model === 'table'">
        <div v-for="(row, index) in tags" :key="row.id" class="tag-row">
          <a-input v-model:value="row.key" aria-label="标签字段" placeholder="标签字段" @update:value="publish" />
          <a-select :value="row.type" :options="types" aria-label="标签值类型" @update:value="(t: TagType) => tagType(row, t)" />
          <a-select v-if="row.type === 'boolean'" v-model:value="row.value" :options="booleans" aria-label="标签值" @update:value="publish" />
          <a-input v-else v-model:value="row.value" :type="row.type === 'number' ? 'number' : 'text'"
            aria-label="标签值" placeholder="标签值" @update:value="publish" />
          <button type="button" class="ui-text-btn" aria-label="删除标签" @click="tags.splice(index, 1); publish()">移除</button>
        </div>
        <button type="button" class="ui-text-btn" @click="tags.push(newTag())">添加标签条件</button>
      </template>
      <span v-if="error" role="alert" class="series-error">{{ error }}</span>
    </template>
  </div>
</template>

<style scoped>
.series-fields, .series-fields label { display: grid; gap: 6px; min-width: 0; }
.series-fields { gap: 10px; }
.series-fields label { color: var(--text-2); font-size: var(--font-caption); }
.series-fields > button { justify-self: start; }
.tag-row { display: grid; grid-template-columns: minmax(65px, 1fr) 80px minmax(65px, 1fr) auto; gap: 4px; }
.series-error { color: var(--danger, #b42318); }
@media (max-width: 640px) { .tag-row { grid-template-columns: 1fr 1fr; } }
</style>
