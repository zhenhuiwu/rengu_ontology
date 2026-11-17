import { computed } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';

/**
 * 三级页面跳转：目录（无选中参数）→ 详情（?<param>=id）→ 子界面（?<param>=id&sub=xxx）。
 * 子界面参数用 sub：view 已被草稿 / 已发布视图（view=draft|published）占用。
 * 沿用页面原有的选中参数，旧书签与助手跳转链接继续有效。层级之间用 push，浏览器后退回到上一级。
 * detailKeys：进入其他实体详情或返回目录时需要清除的详情级参数（例如页签、子表分页）。
 */
export function useDrillDown(param: string, options: { detailKeys?: string[] } = {}) {
  const route = useRoute();
  const router = useRouter();
  const read = (key: string) => (typeof route.query[key] === 'string' ? route.query[key] as string : '');
  const selected = computed(() => read(param));
  const sub = computed(() => (selected.value ? read('sub') : ''));
  const level = computed<1 | 2 | 3>(() => (!selected.value ? 1 : sub.value ? 3 : 2));

  const go = (patch: Record<string, string | undefined>) => {
    const query: LocationQueryRaw = { ...route.query };
    for (const [key, value] of Object.entries(patch)) {
      if (value === undefined || value === '') delete query[key];
      else query[key] = value;
    }
    return router.push({ query });
  };
  const clearDetail = () => Object.fromEntries([...(options.detailKeys ?? []), 'sub'].map(key => [key, undefined]));

  return {
    selected,
    sub,
    level,
    /** 进入某个实体的详情页（清除上一个实体的页签与子表状态）。 */
    openDetail: (id: string, extra: Record<string, string | undefined> = {}) => go({ ...clearDetail(), [param]: id, ...extra }),
    /** 进入当前实体的子界面。 */
    openView: (name: string, extra: Record<string, string | undefined> = {}) => go({ sub: name, ...extra }),
    /** 从子界面回到详情，或从详情回到目录。 */
    back: () => (sub.value ? go({ sub: undefined }) : go({ ...clearDetail(), [param]: undefined })),
    /** 直接回到目录。 */
    toCatalog: () => go({ ...clearDetail(), [param]: undefined }),
  };
}
