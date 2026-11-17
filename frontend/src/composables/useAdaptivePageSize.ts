import { onBeforeUnmount, onMounted, onUpdated, ref, watch, type Ref } from 'vue';

export type PageSizeMode = 'auto' | number;
export interface AdaptivePageSizeOptions {
  /** Observe the allocated viewport, never a list whose height depends on its row count. */
  container: Readonly<Ref<HTMLElement | null | undefined>>;
  rowHeight: number;
  rowSelector?: string;
  reserve?: number | (() => number);
  min?: number;
  max?: number;
  initialSize?: number;
  currentSize?: () => number;
  onSizeChange?: (size: number) => void;
  observe?: () => Element[];
}

export function pageSizeForHeight(height: number, rowHeight: number, reserve = 0, min = 5, max = 50, fallback = 10) {
  const count = Number.isFinite(height) && height > 0 && Number.isFinite(rowHeight) && rowHeight > 0
    ? Math.floor((height - (Number.isFinite(reserve) ? reserve : 0)) / rowHeight) : fallback;
  return Math.max(min, Math.min(max, count));
}

/** A bounded, debounced measurement; pages still fetch exactly the selected server-side size. */
export function useAdaptivePageSize(options: AdaptivePageSizeOptions) {
  const size = ref(options.initialSize ?? 10);
  const mode = ref<PageSizeMode>('auto');
  const ready = ref(false);
  let observer: ResizeObserver | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let measuredRow = 0;
  let observed: Element[] = [];
  let disposed = false;
  const apply = (next: number) => {
    const changed = (options.currentSize?.() ?? size.value) !== next;
    size.value = next;
    if (changed) options.onSizeChange?.(next);
    ready.value = true;
  };
  const measure = () => {
    if (disposed) return;
    const container = options.container.value;
    if (!container || container.clientHeight <= 0) return;
    const query = typeof container.querySelectorAll === 'function' ? container : null;
    if (query && options.rowSelector) {
      const rows = [...query.querySelectorAll<HTMLElement>(options.rowSelector)];
      const rectangles = rows.map(row => row.getBoundingClientRect());
      for (const [index, rectangle] of rectangles.entries()) {
        const pitch = index ? rectangle.top - rectangles[index - 1].top : rectangle.height;
        // Keep a conservative height until the viewport changes to avoid pagination oscillating on a tall last row.
        measuredRow = Math.max(measuredRow, rectangle.height || 0, pitch || 0);
      }
    }
    const configured = typeof options.reserve === 'function' ? options.reserve() : options.reserve ?? 0;
    const header = query?.querySelector<HTMLElement>('.ant-table-thead')?.getBoundingClientRect().height ?? 0;
    const capacity = pageSizeForHeight(container.clientHeight, measuredRow || options.rowHeight, Math.max(configured, header), 1, options.max ?? 50);
    apply(mode.value === 'auto' ? capacity : Math.min(mode.value, capacity));
  };
  const schedule = () => {
    if (timer) clearTimeout(timer);
    if (!disposed) timer = setTimeout(measure, 120);
  };
  const connect = () => {
    if (!observer) { schedule(); return; }
    const container = options.container.value;
    const row = options.rowSelector && container?.querySelector(options.rowSelector);
    const elements = [container, row, ...(options.observe?.() ?? [])].filter((element): element is Element => !!element);
    if (elements.length !== observed.length || elements.some((element, i) => element !== observed[i])) {
      observer?.disconnect();
      observed = elements;
      for (const element of observed) observer?.observe(element);
    }
    schedule();
  };
  watch(mode, () => { if (timer) clearTimeout(timer); measure(); }, { flush: 'sync' });
  watch(options.container, () => { measuredRow = 0; connect(); measure(); }, { flush: 'post' });
  onMounted(() => { observer = new ResizeObserver(schedule); connect(); measure(); });
  onUpdated(connect);
  onBeforeUnmount(() => { disposed = true; observer?.disconnect(); if (timer) clearTimeout(timer); });
  return { size, mode, ready, measure };
}
