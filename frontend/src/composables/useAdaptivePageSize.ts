import { ref, watch, type Ref } from 'vue';

/** 全站统一的固定每页条数（规范见前端重构计划 1.6）。 */
export const DEFAULT_PAGE_SIZE = 20;
export const PAGE_SIZE_OPTIONS = [20, 50, 100] as const;

export type PageSizeMode = 'auto' | number;
export interface AdaptivePageSizeOptions {
  /** 承载列表的区域。该区域在分配到的高度内滚动，列表条数不再随高度变化。 */
  container: Readonly<Ref<HTMLElement | null | undefined>>;
  /** 以下测量参数保留给旧调用方，固定条数下不再使用。 */
  rowHeight: number;
  rowSelector?: string;
  reserve?: number | (() => number);
  min?: number;
  /** 每页上限（例如高度很大的卡片列表）。 */
  max?: number;
  initialSize?: number;
  currentSize?: () => number;
  onSizeChange?: (size: number) => void;
  observe?: () => Element[];
}

/** 保留给检查脚本和旧代码的纯计算函数。 */
export function pageSizeForHeight(height: number, rowHeight: number, reserve = 0, min = 5, max = 50, fallback = 10) {
  const count = Number.isFinite(height) && height > 0 && Number.isFinite(rowHeight) && rowHeight > 0
    ? Math.floor((height - (Number.isFinite(reserve) ? reserve : 0)) / rowHeight) : fallback;
  return Math.max(min, Math.min(max, count));
}

const VIEWPORT_CLASS = 'page-viewport';

/**
 * 固定每页条数：默认 20，可切换 20 / 50 / 100。
 * 名称沿用旧的自适应接口，调用方无需改动；区域本身改为内部滚动。
 */
export function useAdaptivePageSize(options: AdaptivePageSizeOptions) {
  const limit = (value: number) => Math.max(1, Math.min(options.max ?? Number.POSITIVE_INFINITY, value));
  const size = ref(limit(DEFAULT_PAGE_SIZE));
  const mode = ref<PageSizeMode>(DEFAULT_PAGE_SIZE);
  const ready = ref(true);
  const measure = () => {
    const next = limit(mode.value === 'auto' ? DEFAULT_PAGE_SIZE : mode.value);
    const changed = (options.currentSize?.() ?? size.value) !== next;
    size.value = next;
    if (changed) options.onSizeChange?.(next);
  };
  watch(mode, measure, { flush: 'sync' });
  watch(options.container, (element, previous) => {
    previous?.classList?.remove(VIEWPORT_CLASS);
    element?.classList?.add(VIEWPORT_CLASS);
  }, { immediate: true, flush: 'post' });
  return { size, mode, ready, measure };
}
