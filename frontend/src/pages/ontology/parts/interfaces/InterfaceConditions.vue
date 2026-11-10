<script setup lang="ts">
import type { InterfaceCondition, InterfaceProperty } from '@/api/interfaces';
const props = defineProps<{ properties: InterfaceProperty[]; disabled?: boolean; rule?: boolean }>();
const rows = defineModel<InterfaceCondition[]>({ required: true });
const scalarProperties = () => props.properties.filter(p => !['json', 'array'].includes(p.type));
const property = (id: string) => props.properties.find(p => p.id === id);

function changeProperty(row: InterfaceCondition, id: string) { row.propertyId = id; row.op = '='; row.value = property(id)?.type === 'number' ? 0 : property(id)?.type === 'boolean' ? false : ''; }
const operators = (id: string) => (['number', 'date', 'datetime'].includes(property(id)?.type ?? '') ? ['=', '!=', '>', '>=', '<', '<='] : ['=', '!=']).map(value => ({ value, label: value }));
</script>
<template>
  <div class="conditions">
    <div v-for="(row, i) in rows" :key="i" class="condition-row">
      <a-select :value="row.propertyId" aria-label="共享属性" :disabled="disabled" :options="scalarProperties().map(p => ({value:p.id,label:p.name}))" placeholder="选择共享属性" @change="(v: any) => changeProperty(row,v)" />
      <a-select v-model:value="row.op" aria-label="比较方式" :disabled="disabled" :options="operators(row.propertyId)" />
      <a-input-number v-if="property(row.propertyId)?.type === 'number'" :value="typeof row.value==='number'?row.value:undefined" aria-label="条件数值" :disabled="disabled" class="ui-full" @update:value="(v:any)=>row.value=v ?? null" />
      <a-select v-else-if="property(row.propertyId)?.type === 'boolean'" :value="row.value===true?'true':'false'" aria-label="条件布尔值" :disabled="disabled" :options="[{value:'true',label:'是'},{value:'false',label:'否'}]" @change="(v:any)=>row.value=v==='true'" />
      <a-date-picker v-else-if="property(row.propertyId)?.type === 'date'" :value="typeof row.value==='string' && row.value ? row.value : undefined" aria-label="条件值" :disabled="disabled" value-format="YYYY-MM-DD" format="YYYY-MM-DD" placeholder="选择日期" class="ui-full" @update:value="(v:any)=>row.value=typeof v==='string'?v:''" /><a-date-picker v-else-if="property(row.propertyId)?.type === 'datetime'" :value="typeof row.value==='string' && row.value ? row.value : undefined" aria-label="条件值" :disabled="disabled" show-time value-format="YYYY-MM-DDTHH:mm" format="YYYY-MM-DD HH:mm" placeholder="选择日期时间" class="ui-full" @update:value="(v:any)=>row.value=typeof v==='string'?v:''" /><a-input v-else :value="typeof row.value==='string'?row.value:''" aria-label="条件值" :disabled="disabled" placeholder="输入条件值" @update:value="(v:string)=>row.value=v" />
      <a-button type="text" danger :disabled="disabled" aria-label="移除条件" @click="rows = rows.filter((_, index) => index !== i)">移除</a-button>
    </div>
    <a-button :disabled="disabled || !scalarProperties().length" @click="rows = [...rows, {propertyId:'',op:'=',value:''}]">添加条件</a-button>
  </div>
</template>
<style scoped>
.conditions { display:flex; flex-direction:column; align-items:flex-start; gap:12px; }
.condition-row { width:100%; display:grid; grid-template-columns:minmax(140px,1fr) 80px minmax(140px,1fr) 64px; gap:8px; }
@media(max-width:700px) { .condition-row { grid-template-columns:1fr 72px; } }
</style>
