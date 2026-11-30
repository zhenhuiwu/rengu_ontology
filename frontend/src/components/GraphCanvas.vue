<script setup lang="ts">
/**
 * AntV X6 画布容器：网格背景、拖动平移、鼠标滚轮直接缩放（以指针为中心）；尺寸跟随父容器，不出现滚动条。
 * 本体总览 / 数据血缘 / 生命周期图谱共用此组件，通过 @ready 拿到 graph 实例。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { Graph } from '@antv/x6';
import { chrome, GRAY } from '@/theme';
import { fitGraphContent, positionGraphLabels } from './graphEdges';

const emit = defineEmits<{ ready: [graph: Graph] }>();
const props = defineProps<{ relationship?: boolean }>();
const el = ref<HTMLDivElement>();
let graph: Graph | null = null;

onMounted(() => {
  if (!el.value) return;
  graph = new Graph({
    container: el.value,
    autoResize: true,
    background: { color: GRAY.g2 },
    grid: props.relationship ? false : { visible: true, size: 16, type: 'dot', args: { color: GRAY.g6, thickness: 1 } },
    panning: true,
    mousewheel: {
      enabled: true,
      modifiers: null,
      factor: 1.1,
      minScale: 0.2,
      maxScale: 4,
      zoomAtMousePosition: true,
    },
  });
  const current = graph;
  current.on('render:done', () => positionGraphLabels(current));
  emit('ready', current);
});
watch(chrome, () => {
  graph?.drawBackground({ color: GRAY.g2 });
  if (!props.relationship) graph?.drawGrid({ type: 'dot', args: { color: GRAY.g6, thickness: 1 } });
});
onBeforeUnmount(() => { graph?.dispose(); graph = null; });

const zoom = (d: number) => graph?.zoom(d, { minScale: 0.2, maxScale: 4 });
const fit = () => { if (graph) fitGraphContent(graph); };
</script>

<template>
  <div class="gc">
    <div ref="el" class="gc-canvas" />
    <div class="gc-tools">
      <a-button size="small" aria-label="放大画布" title="放大画布" @click="zoom(0.1)"><PlusOutlined /></a-button>
      <a-button size="small" aria-label="缩小画布" title="缩小画布" @click="zoom(-0.1)"><MinusOutlined /></a-button>
      <a-button size="small" aria-label="适配画布" title="适配画布" @click="fit"><ExpandOutlined /></a-button>
    </div>
    <div class="gc-empty t-14 c-3"><slot name="empty" /></div>
  </div>
</template>

<style scoped>
.gc { position: relative; width: 100%; height: 100%; overflow: hidden; }
.gc-canvas { position: absolute; inset: 0; }
.gc-tools { position: absolute; right: 12px; bottom: 12px; display: flex; gap: 4px; }
.gc-empty { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); pointer-events: none; }
</style>
