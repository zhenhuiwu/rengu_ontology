import { computed } from 'vue';
import { useRouter } from 'vue-router';
import { NAV, PAGES, type NavArea } from '@/nav';
import { useAppStore } from '@/stores/app';
import { usePreviewStore } from '@/stores/preview';

export function useAreaSwitch() {
  const router = useRouter();
  const app = useAppStore();
  const pv = usePreviewStore();

  const navList = Array.isArray(NAV) ? NAV : [];
  const pageList = Array.isArray(PAGES) ? PAGES : [];

  const currentPage = computed(() =>
    pageList.find((p) => p.key === router.currentRoute.value?.meta?.navKey),
  );

  const areaKey = computed<NavArea['key']>(
    () =>
      currentPage.value?.area.key ??
      (router.currentRoute.value?.meta?.area as NavArea['key'] | undefined) ??
      'use',
  );

  const areaOptions = computed(() =>
    navList
      .filter((a) => (pv.active ? pv.canArea(a.key) : app.can(a.key)))
      .map((a) => ({ label: a.title, value: a.key })),
  );

  function switchArea(k: string | number) {
    const a = navList.find((x) => x.key === k);
    if (!a) return;
    const first = a.modules.flatMap((m) => m.pages).find((p) => app.canPage(p.key) && pv.canPage(p.key));
    const previous = !pv.active ? app.lastRoute[a.key] : undefined;
    const previousPage = previous ? pageList.find(p => previous.split('?')[0] === p.path) : undefined;
    void router.push((previous && (!previousPage || app.canPage(previousPage.key)) ? previous : undefined) || first?.path || '/');
  }

  return { currentPage, areaKey, areaOptions, switchArea };
}
