<script setup lang="ts">
/** 标题旁的 ⓘ：将必要的规则/边界说明放入悬停提示，不在界面平铺冗余解释 */
import { computed } from 'vue';
import { InfoCircleOutlined } from '@ant-design/icons-vue';
const props = defineProps<{ text?: string; title?: string }>();
const tip = computed(() => props.text ?? props.title ?? '');
</script>

<template>
  <a-tooltip v-if="tip" :title="tip"><InfoCircleOutlined class="info-tip t-14 c-3" :aria-label="tip" @click.stop /></a-tooltip>
</template>

<style scoped>
.info-tip { margin-left: 6px; cursor: help; vertical-align: -1px; flex: none; }
</style>
