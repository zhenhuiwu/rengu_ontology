<script setup lang="ts">
/** 对象引用：悬停出悬停卡，点击在当前页打开详情抽屉（不跳转）。 */
import HoverCard from './HoverCard.vue';
import { useDrawer } from '@/composables/useDrawer';
import { checkObject } from './objectRegistry';

const props = defineProps<{ kind: string; id: string }>();
const { open } = useDrawer();
if (import.meta.env.DEV) checkObject(props.kind, props.id, 'ObjRef');
</script>

<template>
  <HoverCard :kind="props.kind" :id="props.id" :underline="false" :focusable="false">
    <button type="button" class="ui-text-btn obj-ref" @click="open(props.kind, props.id)"><slot /></button>
  </HoverCard>
</template>

<style scoped>
.obj-ref { display: inline; vertical-align: baseline; }
</style>
