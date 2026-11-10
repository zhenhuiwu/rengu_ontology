<script setup lang="ts">
/** 分组直接展示页面入口，避免在同一侧栏反复展开多层菜单。 */
import { computed } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NAV, PAGES, type NavArea } from '@/nav';
import { useAppStore } from '@/stores/app';
import { usePreviewStore } from '@/stores/preview';

const route = useRoute();
const router = useRouter();
const app = useAppStore();
const pv = usePreviewStore();

const currentPage = computed(() => PAGES.find((p) => p.key === route.meta.navKey));
const areaKey = computed<NavArea['key']>(() => currentPage.value?.area.key ?? (route.meta.area as NavArea['key']) ?? 'use');
const area = computed(() => NAV.find((a) => a.key === areaKey.value)!);

// 以此用户预览：只显示被预览用户有权限的页面，没有页面的模块整个隐藏
const items = computed(() =>
  area.value.modules.map((mod) => ({ ...mod, pages: mod.pages.filter((p) => pv.canPage(p.key)) })).filter((m) => m.pages.length).flatMap((m) => {
    const groups = [...new Set(m.pages.map((p) => p.group).filter(Boolean))] as string[];
    const toItem = (p: (typeof m.pages)[number]) => ({ key: p.key, label: p.title });
    return groups.length
      ? groups.map((g) => ({ type: 'group' as const, key: `${m.key}-${g}`, label: g, children: m.pages.filter((p) => p.group === g).map(toItem) }))
      : [{ type: 'group' as const, key: m.key, label: m.title, children: m.pages.map(toItem) }];
  }),
);
const selectedKeys = computed(() => (currentPage.value ? [currentPage.value.key] : []));
function navigate({ key }: { key: string | number }) {
  if (PAGES.some((page) => page.key === key && pv.canPage(page.key))) {
    void router.push({ name: String(key), query: { ontology: app.ontologyId } });
  }
}
</script>

<template>
  <aside class="sn" aria-label="业务导航">
    <a-menu
      class="sn-menu" mode="inline" :items="items"
      :selected-keys="selectedKeys" :inline-indent="16"
      @click="navigate"
    />
  </aside>
</template>

<style scoped>
.sn { width: var(--sider-w); flex: none; min-height: 0; display: flex; flex-direction: column; background: var(--g1); border-right: var(--border); }
.sn-menu { border-inline-end: 0 !important; flex: 1; min-height: 0; overflow-y: auto; padding: 8px 0 16px; overscroll-behavior: contain; }
.sn-menu :deep(.ant-menu-item-group-title) { padding: 16px 24px 6px !important; color: var(--g8); }
.sn-menu :deep(.ant-menu-item-group:first-child > .ant-menu-item-group-title) { padding-top: 8px !important; }
.sn-menu :deep(.ant-menu-item) { height: 36px; line-height: 36px; margin-block: 2px; padding-inline: 24px !important; border-radius: var(--radius); }
.sn-menu :deep(.ant-menu-item-selected) { font-weight: var(--fw-strong); }
</style>
