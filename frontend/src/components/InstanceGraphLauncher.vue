<script setup lang="ts">
import { defineAsyncComponent, ref, watch } from 'vue';
import { ApartmentOutlined } from '@ant-design/icons-vue';
import { currentApiContext } from '@/api/http';
import { isInstanceGraphReal, type GraphInstanceRef } from '@/api/instanceGraph';

const props = withDefaults(defineProps<{
  objectType?: string;
  seeds?: GraphInstanceRef[];
  size?: 'small' | 'middle' | 'large';
  showButton?: boolean;
  zIndex?: number;
}>(), { showButton: true });

const InstanceGraphWorkspace = defineAsyncComponent(() => import('@/pages/ontology/parts/InstanceGraphWorkspace.vue'));
const open = ref(false);
const initialSeeds = ref<GraphInstanceRef[]>([]);
const initialHops = ref(1);
let remembered: { seeds: GraphInstanceRef[]; hops: number } | undefined;

function launch() {
  initialSeeds.value = (remembered?.seeds ?? props.seeds ?? []).map(seed => ({ ...seed }));
  initialHops.value = remembered?.hops ?? 1;
  open.value = true;
}

function close(seeds?: GraphInstanceRef[], hops = 1) {
  if (seeds?.length) remembered = { seeds, hops };
  else remembered = undefined;
  open.value = false;
}

watch(() => JSON.stringify([currentApiContext(), props.objectType, props.seeds]), () => close(), { flush: 'sync' });
defineExpose({ launch });
</script>

<template>
  <a-button v-if="showButton && isInstanceGraphReal()" :size="size" @click="launch">
    <template #icon><ApartmentOutlined /></template>实例图谱
  </a-button>
  <InstanceGraphWorkspace v-if="open" :open="open" :initial-object-type="objectType"
    :initial-seeds="initialSeeds" :initial-hops="initialHops" :z-index="zIndex" @close="close" />
</template>
