<script setup lang="ts">
/**
 * 第 3 级子界面：承载原来的大弹窗和大抽屉（编辑定义、同步设置、试跑与记录等）。
 * 页头：返回上一级、标题、未保存提示、取消/保存。readonly 时只显示返回。
 * 离开前的未保存提示由页面用现有 useUnsavedGuard 处理。
 */
import { LeftOutlined } from '@ant-design/icons-vue';

withDefaults(defineProps<{
  title: string;
  backLabel: string;
  dirty?: boolean;
  saving?: boolean;
  canSave?: boolean;
  saveText?: string;
  readonly?: boolean;
}>(), { dirty: false, saving: false, canSave: true, saveText: '保存', readonly: false });
const emit = defineEmits<{ back: []; cancel: []; save: [] }>();
</script>

<template>
  <section class="sp">
    <header class="sp-head">
      <div class="sp-identity">
        <button type="button" class="sp-back" :disabled="saving" @click="emit('back')"><LeftOutlined aria-hidden="true" />{{ backLabel }}</button>
        <h2 class="sp-title" :title="title">{{ title }}</h2>
        <span v-if="dirty && !readonly" class="sp-dirty">有未保存的修改</span>
      </div>
      <div class="sp-actions">
        <slot name="actions" />
        <template v-if="!readonly">
          <a-button :disabled="saving" @click="emit('cancel')">取消</a-button>
          <a-button type="primary" :loading="saving" :disabled="!canSave" @click="emit('save')">{{ saveText }}</a-button>
        </template>
      </div>
    </header>
    <div class="sp-body"><slot /></div>
  </section>
</template>

<style scoped>
.sp { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; background: var(--surface-panel); border: var(--border); border-radius: var(--radius-panel); }
.sp-head { flex: none; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px 24px; padding: 12px 24px; border-bottom: var(--border); }
.sp-identity { display: flex; align-items: center; gap: 12px; min-width: 0; }
.sp-back { display: inline-flex; align-items: center; gap: 4px; flex: none; padding: 0; border: 0; background: transparent; color: var(--text-3); font: inherit; font-size: var(--font-secondary); cursor: pointer; }
.sp-back:hover:not(:disabled) { color: var(--text-1); }
.sp-back:disabled { cursor: not-allowed; opacity: 0.6; }
.sp-back:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: 2px; }
.sp-back :deep(.anticon) { font-size: 11px; }
.sp-title { margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.sp-dirty { flex: none; color: var(--warning); font-size: var(--font-secondary); }
.sp-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.sp-body { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
@media (max-width: 900px) { .sp-head { padding: 12px 16px; } }
</style>
