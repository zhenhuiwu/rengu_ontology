<script setup lang="ts">
import { ref } from 'vue';
import { isGeneratedCode } from '@/utils/definitionCode';

withDefaults(defineProps<{ disabled?: boolean; maxlength?: number }>(), { maxlength: 64 });
const value = defineModel<string>('value', { required: true });
const custom = ref(false);
</script>

<template>
  <span v-if="disabled" class="definition-code-fixed" :title="value">{{ value || '—' }}</span>
  <a-input v-else-if="custom || !isGeneratedCode(value)" v-model:value="value" :maxlength="maxlength" aria-label="系统编码" autocomplete="off" spellcheck="false" />
  <div v-else class="definition-code-auto">
    <span>自动生成</span>
    <a-button type="link" size="small" @click="custom = true">自定义</a-button>
  </div>
</template>

<style scoped>
.definition-code-auto { min-height: 32px; display: flex; align-items: center; gap: 12px; color: var(--text-3); }
.definition-code-fixed { display: block; min-width: 0; padding: 5px 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
