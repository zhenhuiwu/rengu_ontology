<script setup lang="ts">
import { computed } from 'vue';
import type { BaselineCase } from '@/api/businessBaselines';
import ReconciliationOwnerSelect from '@/components/ReconciliationOwnerSelect.vue';

const props = defineProps<{ entry: BaselineCase }>();
const emit = defineEmits<{ change: [patch: Partial<BaselineCase>] }>();
type Result = { rows: Record<string, unknown>[]; [key: string]: unknown };
// Preserve the original query, numeric tolerances, column types and row order.
const results = computed(() => ['expected','aggregateExpected','pageExpected'].flatMap(key => {
  const result = props.entry[key] as Result | undefined;
  return result && Array.isArray(result.rows) ? [{key,result}] : [];
}));
function editNumber(key: string, result: Result, index: number, field: string, value: number | null) {
  const rows = result.rows.map((row,i) => i === index ? {...row, [field]:value} : row);
  emit('change', { [key]:{...result,rows} });
}
</script>
<template>
  <div class="conditions">
    <label>用例名称<a-input :value="entry.name" :maxlength="120" @update:value="(name:string)=>emit('change',{name})"/></label>
    <label>耗时上限（毫秒）<a-input-number :value="entry.maxLatencyMs" :min="1" :max="86400000" :precision="0"
      @update:value="(n:number|null)=>emit('change',{maxLatencyMs:n??undefined})"/></label>
    <label v-if="entry.kind==='objectSet'||entry.kind==='crossSource'">期望总数<a-input-number :value="entry.expectedTotal as number"
      :min="entry.kind==='crossSource'?1:0" :precision="0" @update:value="(n:number|null)=>emit('change',{expectedTotal:n??undefined})"/></label>
    <label v-if="entry.kind==='timeout'">对账负责人<ReconciliationOwnerSelect :value="entry.reconciliationOwner as string" @update:value="s=>emit('change',{reconciliationOwner:s})"/></label>
    <label v-if="entry.kind==='sagaCompensation'">期望终态<a-select :value="entry.expectedOutcome||'compensated'"
      :options="[{value:'compensated',label:'已补偿'},{value:'compensation_incomplete',label:'补偿未完成'}]" @change="(v:string)=>emit('change',{expectedOutcome:v})"/></label>
    <template v-for="{key,result} in results" :key="key">
      <template v-for="(row,i) in result.rows" :key="i">
        <template v-for="(value,field) in row" :key="field">
          <label v-if="typeof value==='number' || value===null">第 {{i+1}} 行 · {{field}}
            <a-input-number :value="value as number|null" @update:value="(v:number|null)=>editNumber(key,result,i,field,v)"/>
          </label>
        </template>
      </template>
    </template>
  </div>
</template>
<style scoped>
.conditions {display:grid;grid-template-columns: repeat(auto-fit,minmax(170px,1fr));gap:8px;padding:8px 0}
.conditions label {display:grid;gap:4px}.conditions :deep(.ant-input-number){width:100%}
</style>
