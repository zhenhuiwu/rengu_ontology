<script setup lang="ts">
/** 导航分组默认展开，用户收起的分组按区记住；当前页面所在分组始终展开。桌面侧栏和移动导航共享状态。 */
import { computed, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { RightOutlined } from '@ant-design/icons-vue';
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
interface NavigationItem { key: string; label: string; children?: { key: string; label: string }[] }
const items = computed<NavigationItem[]>(() =>
  area.value.modules.map((mod) => ({ ...mod, pages: mod.pages.filter((p) => app.canPage(p.key) && pv.canPage(p.key)) })).filter((m) => m.pages.length).flatMap((m) => {
    const groups = [...new Set(m.pages.map((p) => p.group).filter(Boolean))] as string[];
    const toItem = (p: (typeof m.pages)[number]) => ({ key: p.key, label: p.title });
    if (!groups.length) return [{ key: m.key, label: m.title, children: m.pages.map(toItem) }];
    const groupedItems = groups.map(group => ({
      key: `${m.key}-${group}`,
      label: group,
      children: m.pages.filter(page => page.group === group).map(toItem),
    }));
    return [...groupedItems, ...m.pages.filter(page => !page.group).map(toItem)];
  }),
);
const groupKeys = computed(() => items.value.filter(item => item.children?.length).map(item => item.key));
const selectedKeys = computed(() => (currentPage.value ? [currentPage.value.key] : []));
const closedKeys = computed(() => app.navigationClosedGroups[areaKey.value].filter(key => groupKeys.value.includes(key)));
const openKeys = computed(() => groupKeys.value.filter(key => !closedKeys.value.includes(key)));
function setClosed(keys: string[]) {
  app.setNavigationClosedGroups(areaKey.value, keys.filter(key => groupKeys.value.includes(key)));
}
function toggleGroup(key: string) {
  setClosed(closedKeys.value.includes(key) ? closedKeys.value.filter(item => item !== key) : [...closedKeys.value, key]);
}
function selectedGroup(key: string) {
  const group = items.value.find(item => item.key === key);
  return group?.children?.some(child => selectedKeys.value.includes(child.key)) ?? false;
}
// 进入某个页面时，展开它所在的分组（之后用户仍可收起）。
watch(selectedKeys, () => {
  const current = groupKeys.value.find(selectedGroup);
  if (current && closedKeys.value.includes(current)) setClosed(closedKeys.value.filter(key => key !== current));
}, { immediate: true });

interface NavigationRow { key: string; label: string; group: boolean; parent?: string }
const navigationRows = computed<NavigationRow[]>(() => items.value.flatMap(item => {
  if (!item.children) return [{ key: item.key, label: item.label, group: false }];
  const heading = { key: item.key, label: item.label, group: true };
  const children = openKeys.value.includes(item.key)
    ? item.children.map(child => ({ key: child.key, label: child.label, group: false, parent: item.label })) : [];
  return [heading, ...children];
}));
function navigate({ key }: { key: string | number }) {
  if (PAGES.some((page) => page.key === key && app.canPage(page.key) && pv.canPage(page.key))) {
    void router.push({ name: String(key), query: { ontology: app.ontologyId } });
  }
}
</script>

<template>
  <aside class="sn" aria-label="业务导航">
    <nav class="sn-menu" aria-label="页面入口">
      <button v-for="item in navigationRows" :key="item.key" type="button" class="sn-entry"
        :class="{ 'sn-group': item.group, 'sn-child': item.parent, selected: !item.group && selectedKeys.includes(item.key), 'contains-current': item.group && selectedGroup(item.key) }"
        :title="item.parent ? `${item.parent} · ${item.label}` : item.label"
        :aria-expanded="item.group ? openKeys.includes(item.key) : undefined"
        :aria-current="!item.group && selectedKeys.includes(item.key) ? 'page' : undefined"
        @click="item.group ? toggleGroup(item.key) : navigate({ key: item.key })">
        <span>{{ item.label }}</span><RightOutlined v-if="item.group" class="sn-chevron" :class="{ expanded: openKeys.includes(item.key) }" aria-hidden="true" />
      </button>
    </nav>
  </aside>
</template>

<style scoped>
.sn { width: var(--sider-w); flex: none; min-height: 0; display: flex; flex-direction: column; background: var(--surface-subtle,var(--g2)); border-right: 1px solid var(--line-subtle,var(--g5)); }
.sn-menu { display: flex; flex-direction: column; gap: 1px; flex: 1; min-height: 0; min-width: 0; padding: 8px; overflow-y: auto; background: transparent; font-size: var(--font-body); }
.sn-entry { position: relative; display: flex; flex: none; align-items: center; justify-content: space-between; gap: 8px; width: 100%; height: 32px; margin: 0; padding: 0 10px; border: 0; border-radius: var(--radius-control); background: transparent; color: var(--text-2); font: inherit; text-align: left; cursor: pointer; }
.sn-entry > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sn-entry:hover { background: var(--surface-panel); color: var(--text-1); }
.sn-entry.selected { color: var(--brand-chip-text, var(--brand)); background: var(--brand-bg); font-weight: 500; }
:global(html[data-chrome="navy"]) .sn-entry.selected { color: var(--g10); }
.sn-group { height: 28px; margin-top: 6px; color: var(--text-3); font-size: var(--font-caption); }
.sn-group:first-child { margin-top: 0; }
.sn-group.contains-current { color: var(--text-2); }
.sn-entry.selected::before { content: ''; position: absolute; inset: 8px auto 8px 0; width: 2px; border-radius: 1px; background: var(--brand-chip-text, var(--brand)); }
.sn-entry:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.sn-child { padding-left: 18px; }
.sn-chevron { flex: none; font-size: 10px; transition: transform 0.15s ease; }
.sn-chevron.expanded { transform: rotate(90deg); }
</style>
