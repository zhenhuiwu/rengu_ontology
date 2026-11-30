<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { deliveryTable, type BindingChoice, type Requirement, type Mapping } from '@/api/delivery';

const props = defineProps<{ requirement: Requirement; draft: Record<string, unknown>; tables: BindingChoice[];
  binding?: Mapping['objectBinding'] }>();
const emit = defineEmits<{ change: [binding: NonNullable<Mapping['objectBinding']>] }>();
const shape = ref<Awaited<ReturnType<typeof deliveryTable>>>();
const error = ref('');
const mode = computed(() => props.binding?.mode || (props.requirement.mode === 'managed' ? 'managed' : undefined));
const properties = computed(() => (Array.isArray(props.draft.properties) ? props.draft.properties : [])
  .filter((p): p is {api:string;name?:string;source?:string;sensitive?:boolean;visibility?:string} => p && typeof p.api === 'string'));
const propertyOptions = computed(() => properties.value.filter(p => !p.sensitive && p.visibility !== 'hidden' &&
  (props.requirement.mode === 'select' || props.requirement.readProperties?.includes(p.api)))
  .map(p => ({label:p.name || p.api, value:p.api})));
const columnOptions = computed(() => (shape.value?.columns || []).map(c => ({label:c.name + ' · ' + c.type,value:c.name})));
const readable = computed(() => props.binding?.readProperties || props.requirement.readProperties || []);
const writable = computed(() => props.binding?.writeProperties || props.requirement.writeProperties || []);
function amend(value: Partial<NonNullable<Mapping['objectBinding']>>) {
  if (mode.value) emit('change', {...props.binding, mode:mode.value, ...value});
}
watch(() => props.binding?.tableId, async (id, _, cleanup) => {
  let current = true; cleanup(() => {current = false;});
  shape.value = undefined; error.value = '';
  if (!id) return;
  try { const result = await deliveryTable(id); if (current) shape.value = result; }
  catch (cause) { if (current) error.value = cause instanceof Error ? cause.message : '无法读取目标表结构'; }
}, {immediate:true});
</script>
<template>
  <a-alert v-if="requirement.reuseOnly" type="warning" show-icon message="该来源需复用目标本体已配置的对象，请在处理方式中选择复用。" />
  <template v-else>
    <label>目标数据绑定
      <a-select :value="mode" :options="[{value:'managed',label:'本体托管表'},{value:'external',label:'已有数据源表'}]"
        placeholder="选择绑定方式" @change="emit('change', {mode:$event})" />
    </label>
    <template v-if="mode === 'external'">
      <label>目标数据源表
        <a-select :value="binding?.tableId" :options="tables" show-search option-filter-prop="label"
          placeholder="选择目标环境的数据表" @change="emit('change', {mode:'external',tableId:$event})" />
      </label>
      <a-alert v-if="error" type="error" show-icon :message="error" />
      <div v-if="shape" class="table-fields">
        <label v-for="p in properties" :key="p.api">{{ p.name || p.api }}{{ p.api === draft.pk ? '（主键）' : '' }}
          <a-select :value="binding?.columns?.[p.api] || p.source || p.api" :options="columnOptions"
            show-search option-filter-prop="label" @change="amend({columns:{...binding?.columns, [p.api]:$event}})" />
        </label>
        <label v-if="shape.kind === 'view'">声明唯一键
          <a-select :value="binding?.declaredUniqueKey" :options="columnOptions" placeholder="选择唯一标识对象的列"
            @change="amend({declaredUniqueKey:$event})" />
        </label>
      </div>
    </template>
    <div v-if="mode === 'managed' || shape" class="table-fields">
      <label>读取属性
        <a-select mode="multiple" :value="readable" :options="propertyOptions" placeholder="选择包含主键的读取属性"
          @change="amend({readProperties:$event,writeProperties:shape?.mode === 'external' ? [] : writable.filter(p => $event.includes(p))})" />
      </label>
      <label v-if="mode === 'managed' || shape?.mode === 'local'">写入属性
        <a-select mode="multiple" :value="writable" :options="propertyOptions.filter(p => readable.includes(p.value) && requirement.writeProperties?.includes(p.value) && p.value !== draft.pk)"
          placeholder="选择允许写入的属性" @change="amend({writeProperties:$event})" />
      </label>
    </div>
  </template>
</template>
<style scoped>
label { display:grid; gap:6px; color:var(--text-2); font-size:var(--font-caption); }
.table-fields { display:grid; gap:12px; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); }
</style>
