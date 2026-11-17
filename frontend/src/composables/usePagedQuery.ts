import { computed, ref, watch, type WatchSource } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize, type AdaptivePageSizeOptions, type PageSizeMode } from './useAdaptivePageSize';

/**
 * 分页状态同步到 URL：?page=&size=（第 1 页、默认条数时不写进 URL）。
 * - 默认每页 20 条，可切换 20 / 50 / 100；defaultSize 保留给旧调用方判断是否需要内部滚动。
 * - filters：筛选条件变化时自动回到第 1 页。
 * - adaptive：旧的自适应参数，现在只负责让列表区域内部滚动，条数固定。
 * - prefix：同一页面有多个分页列表时区分参数，例如 prefix: 'u' → ?upage=&usize=。
 * - overflow：当前条数多于 defaultSize 时为 true，此时把表格容器加上 .paged-scroll，
 *   让表格主体在容器内滚动（表头吸顶）。
 *
 *   const pq = usePagedQuery({ defaultSize: 15, filters: [status, kw] });
 *   const res = computed(() => paginate(rows.value, { page: pq.page.value, size: pq.size.value }));
 *   <AppPagination variant="full" v-model:page="pq.page.value" v-model:size="pq.size.value" :total="res.total" :default-size="pq.defaultSize" />
 */
/**
 * 自适应条数会 router.replace 当前页的 query。
 * 本体列表正在 router.push 到概览时，这次 replace 会取消导航（失败类型 8）。
 * 暂停放在模块上：组件里的 allowQuerySync 闭包在离开前仍可能放行一次 replace。
 * 恢复要晚于已排队的微任务，调用方用 setTimeout(resumeQuerySync, 0)。
 */
let querySyncPaused = false;

export function pauseQuerySync() {
  querySyncPaused = true;
}

export function resumeQuerySync() {
  querySyncPaused = false;
}

export function usePagedQuery(opts: { defaultSize: number; filters?: WatchSource | WatchSource[]; prefix?: string; adaptive?: AdaptivePageSizeOptions; allowQuerySync?: () => boolean }) {
  const route = useRoute();
  const router = useRouter();
  const pk = `${opts.prefix ?? ''}page`;
  const sk = `${opts.prefix ?? ''}size`;
  const num = (v: unknown, d: number) => {
    const n = parseInt(String(Array.isArray(v) ? v[0] : v ?? ''), 10);
    return Number.isFinite(n) && n > 0 ? n : d;
  };
  const setQuery = (patch: Record<string, number | null>) => {
    if (querySyncPaused || (opts.allowQuerySync && !opts.allowQuerySync())) return;
    const q: LocationQueryRaw = { ...route.query };
    for (const [key, value] of Object.entries(patch)) {
      if (value == null) delete q[key];
      else q[key] = String(value);
    }
    // 只替换 query。若此时已有跨路由的 push，这次 replace 会把那次导航取消。
    router.replace({ query: q });
  };

  const page = computed<number>({
    get: () => num(route.query[pk], 1),
    set: (v) => setQuery({ [pk]: v > 1 ? v : null }),
  });
  let adaptive: ReturnType<typeof useAdaptivePageSize> | undefined;
  const replaceSize = (v: number) => setQuery({ [sk]: v === DEFAULT_PAGE_SIZE ? null : v, [pk]: null });
  const size = computed<number>({
    get: () => num(route.query[sk], DEFAULT_PAGE_SIZE),
    // 改条数时一并回到第 1 页（同一次 replace，避免两次导航互相覆盖）
    set: (v) => {
      if (adaptive) adaptive.mode.value = v;
      else replaceSize(v);
    },
  });
  if (opts.adaptive) {
    adaptive = useAdaptivePageSize({ ...opts.adaptive, currentSize: () => size.value, onSizeChange: replaceSize });
    // 地址里已有的条数（例如返回列表时的 50 条/页）作为初始选择。
    adaptive.mode.value = size.value;
  }
  const mode = adaptive?.mode ?? ref<PageSizeMode | undefined>();
  if (adaptive) {
    watch(size, (value) => {
      if (mode.value !== 'auto') mode.value = value;
    });
  }
  const overflow = computed(() => size.value > opts.defaultSize);
  const reset = () => {
    if (page.value !== 1) page.value = 1;
  };
  if (opts.filters) watch(opts.filters as WatchSource[], reset, { deep: true });

  return { page, size, overflow, reset, defaultSize: opts.defaultSize, mode };
}

/**
 * 游标分页（cursor 变体：审计日志、事件流等海量数据，不显示总数）。
 * 当前游标写在 URL ?cursor=；“下一页”用 push（浏览器后退 = 上一页），“上一页”优先后退。
 */
export function useCursorQuery(opts: { size: number; filters?: WatchSource | WatchSource[] }) {
  const route = useRoute();
  const router = useRouter();
  const stack = ref<(string | null)[]>([]);
  const cursor = computed(() => (typeof route.query.cursor === 'string' ? route.query.cursor : null));
  const hasPrev = computed(() => !!cursor.value);
  const next = (c: string | null) => {
    if (!c) return;
    stack.value.push(cursor.value);
    router.push({ query: { ...route.query, cursor: c } });
  };
  const prev = () => {
    if (stack.value.length) {
      stack.value.pop();
      router.back();
      return;
    }
    const q = { ...route.query };
    delete q.cursor;
    router.replace({ query: q });
  };
  const reset = () => {
    stack.value = [];
    if (!cursor.value) return;
    const q = { ...route.query };
    delete q.cursor;
    router.replace({ query: q });
  };
  if (opts.filters) watch(opts.filters as WatchSource[], reset, { deep: true });
  return { cursor, size: opts.size, hasPrev, next, prev, reset };
}
