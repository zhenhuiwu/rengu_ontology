<script setup lang="ts" generic="T extends object">
/**
 * 可编辑表格：所有行同时可见，行内编辑、增删行。替代「下拉框选第几行再编辑」。
 * 单元格内容由插槽 `cell-<列key>` 提供，插槽参数 { row, index }。
 * 新增行由 createRow 生成；canRemove 返回 false 的行不显示移除（例如主键）。
 */
export interface EditableColumn { key: string; title: string; width?: string; align?: 'left' | 'center' | 'right' }

const props = withDefaults(defineProps<{
  columns: EditableColumn[];
  rowKey: (row: NoInfer<T>, index: number) => string | number;
  createRow?: () => NoInfer<T>;
  canRemove?: (row: NoInfer<T>, index: number) => boolean;
  addText?: string;
  emptyText?: string;
  disabled?: boolean;
  max?: number;
}>(), { addText: '添加一行', emptyText: '暂无内容', disabled: false });
const rows = defineModel<T[]>('rows', { required: true });
const emit = defineEmits<{ add: [row: NoInfer<T>]; remove: [row: NoInfer<T>, index: number] }>();
defineSlots<{
  [key: `cell-${string}`]: (props: { row: T; index: number }) => any;
  footer?: () => any;
}>();

function add() {
  if (!props.createRow || props.disabled || (props.max !== undefined && rows.value.length >= props.max)) return;
  const row = props.createRow();
  rows.value = [...rows.value, row];
  emit('add', row);
}
function remove(index: number) {
  if (props.disabled) return;
  const row = rows.value[index];
  rows.value = rows.value.filter((_, i) => i !== index);
  emit('remove', row, index);
}
</script>

<template>
  <div class="et-wrap">
    <table class="et-table">
      <colgroup>
        <col v-for="column in columns" :key="column.key" :style="column.width ? { width: column.width } : undefined" />
        <col class="et-op-col" />
      </colgroup>
      <thead>
        <tr>
          <th v-for="column in columns" :key="column.key" :class="`et-${column.align ?? 'left'}`">{{ column.title }}</th>
          <th aria-label="操作" />
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, index) in rows" :key="rowKey(row, index)">
          <td v-for="column in columns" :key="column.key" :class="`et-${column.align ?? 'left'}`">
            <slot :name="`cell-${column.key}`" :row="row" :index="index" />
          </td>
          <td class="et-op">
            <button v-if="!disabled && (!canRemove || canRemove(row, index))" type="button" class="et-remove" @click="remove(index)">移除</button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="columns.length + 1" class="et-empty">{{ emptyText }}</td>
        </tr>
      </tbody>
    </table>
    <div v-if="createRow || $slots.footer" class="et-foot">
      <button v-if="createRow" type="button" class="et-add" :disabled="disabled || (max !== undefined && rows.length >= max)" @click="add">+ {{ addText }}</button>
      <slot name="footer" />
    </div>
  </div>
</template>

<style scoped>
.et-wrap { min-width: 0; }
.et-table { width: 100%; border-collapse: collapse; table-layout: fixed; }
.et-op-col { width: 56px; }
.et-table th { padding: 8px 6px; border-bottom: var(--border); color: var(--text-3); font-size: var(--font-secondary); font-weight: 400; text-align: left; }
.et-table td { padding: 4px 6px; border-bottom: 1px solid var(--line-subtle, var(--g4)); vertical-align: middle; }
.et-table :deep(.ant-input), .et-table :deep(.ant-select), .et-table :deep(.ant-input-number) { width: 100%; }
.et-center { text-align: center !important; }
.et-right { text-align: right !important; }
.et-op { text-align: right; }
.et-remove { padding: 0; border: 0; background: transparent; color: var(--text-3); font: inherit; font-size: var(--font-secondary); cursor: pointer; }
.et-remove:hover { color: var(--error); }
.et-empty { padding: 20px 6px !important; color: var(--text-3); text-align: center; }
.et-foot { display: flex; align-items: center; gap: 16px; padding-top: 8px; }
.et-add { padding: 0; border: 0; background: transparent; color: var(--brand); font: inherit; font-size: var(--font-secondary); cursor: pointer; }
html[data-chrome="navy"] .et-add { color: #93C5FD; }
.et-add:disabled { color: var(--text-3); cursor: not-allowed; }
.et-add:focus-visible, .et-remove:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: 2px; }
</style>
