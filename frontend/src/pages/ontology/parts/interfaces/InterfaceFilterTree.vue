<script setup lang="ts">
import { computed } from 'vue';
import type { InterfaceCondition, InterfaceFilterGroup, InterfaceProperty } from '@/api/interfaces';
import InterfaceConditions from './InterfaceConditions.vue';
const props=withDefaults(defineProps<{properties:InterfaceProperty[];depth?:number}>(),{depth:0});
const group=defineModel<InterfaceFilterGroup>({required:true});
const conditions=computed({get:()=>group.value.items.filter((i):i is InterfaceCondition=>!('items' in i)),set:(items:InterfaceCondition[])=>{group.value.items=[...items,...group.value.items.filter(i=>'items' in i)];}});
const groups=computed(()=>group.value.items.map((item,index)=>({item,index})).filter((i):i is {item:InterfaceFilterGroup;index:number}=>'items' in i.item));
</script>
<template><section class="filter-group"><header><a-radio-group v-model:value="group.logic" size="small"><a-radio-button value="and">全部满足</a-radio-button><a-radio-button value="or">任一满足</a-radio-button></a-radio-group><a-button v-if="depth<5" size="small" @click="group.items.push({logic:'and',items:[]})">添加条件组</a-button></header><InterfaceConditions v-model="conditions" :properties="properties"/><div v-for="child in groups" :key="child.index" class="nested"><InterfaceFilterTree v-model="group.items[child.index] as InterfaceFilterGroup" :properties="properties" :depth="depth+1"/><a-button type="text" danger size="small" @click="group.items.splice(child.index,1)">移除此组</a-button></div></section></template>
<style scoped>
.filter-group {display:grid;gap:var(--space-3);}
.filter-group>header {display:flex;justify-content:space-between;flex-wrap:wrap;gap:var(--space-3);}
.nested {padding:var(--space-3);border:var(--border);border-radius:var(--radius);background:var(--g2);}
.nested>.ant-btn {margin-top:var(--space-2);}
</style>
