<script setup lang="ts">
/**
 * 数据类型微胶囊：12px 线性几何图标 + 中文类型名称。
 * 统一全站表格（属性、参数、载荷、条件、质量、规则等）的中文类型表达。
 */
import { computed } from 'vue';
import { typeLabel } from '@/utils/typeLabels';

const props = defineProps<{
  type?: string | null;
  text?: string | null;
  extra?: string | null;
}>();

const label = computed(() => props.text || typeLabel(props.type));
const kind = computed<'text' | 'number' | 'date' | 'bool' | 'enum' | 'ref' | 'other'>(() => {
  const t = String(props.type || props.text || '').trim().toLowerCase();
  if (['string', 'long_text', 'text', 'varchar', '文本', '长文本'].includes(t)) return 'text';
  if (['int', 'integer', 'long', 'bigint', 'decimal', 'number', 'numeric', 'float', 'double', 'money', '整数', '小数', '金额', '百分比', '数值'].includes(t)) return 'number';
  if (['date', 'datetime', 'timestamp', 'time', '日期', '日期时间', '时间'].includes(t)) return 'date';
  if (['boolean', 'bool', '是/否', '布尔'].includes(t)) return 'bool';
  if (['enum', 'dictionary', '枚举', '枚举选项', '枚举列表'].includes(t)) return 'enum';
  if (t.startsWith('对象引用') || t === 'reference' || t === 'ref' || t === 'object') return 'ref';
  return 'other';
});
</script>

<template>
  <span class="tb-cell">
    <span class="tb-chip">
      <svg v-if="kind === 'text'" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M3 12l2.6-7h.8L9 12M3.8 9.8h4.4M11.5 7.5v4.5M11.5 9.5a1.5 1.5 0 1 1 2 1.4" />
      </svg>
      <svg v-else-if="kind === 'number'" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
        <path d="M6.5 3.5L5 12.5M11 3.5l-1.5 9M3.5 6.5h9.5M3 10h9.5" />
      </svg>
      <svg v-else-if="kind === 'date'" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="2.5" y="3.5" width="11" height="10" rx="2" />
        <path d="M5.5 2v2.5M10.5 2v2.5M2.5 6.8h11" />
      </svg>
      <svg v-else-if="kind === 'bool'" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="2" y="4.5" width="12" height="7" rx="3.5" />
        <circle cx="10.5" cy="8" r="1.8" />
      </svg>
      <svg v-else-if="kind === 'enum'" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M5.5 4.5h8M5.5 8h8M5.5 11.5h8M2.8 4.5h.4M2.8 8h.4M2.8 11.5h.4" />
      </svg>
      <svg v-else-if="kind === 'ref'" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="5" cy="8" r="2.2" />
        <circle cx="11.5" cy="8" r="2.2" />
        <path d="M7.2 8h2.1" />
      </svg>
      <svg v-else viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
        <circle cx="8" cy="8" r="4.5" />
      </svg>
      {{ label }}
    </span>
    <span v-if="extra" class="tb-extra" :title="extra">{{ extra }}</span>
  </span>
</template>

<style scoped>
.tb-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
}
.tb-chip {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 8px;
  border-radius: 6px;
  background: var(--soft-chip-bg);
  color: var(--text-2);
  font-size: 12px;
  line-height: 1;
}
.tb-chip svg {
  width: 12px;
  height: 12px;
  color: var(--text-3);
  flex: none;
}
.tb-extra {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--text-3);
}
</style>
