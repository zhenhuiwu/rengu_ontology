<script setup lang="ts">
/**
 * 左侧业务导航：
 * - 完整态（220px）：模块分组折叠 + 页面入口 + 底部收起按钮
 * - 图标导轨态（56px）：持久化至 localStorage，悬浮显示 Tooltip，保留完整权限校验与激活高亮
 */
import { computed, onBeforeUnmount, onMounted, shallowRef, watch, type Component } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import {
  AlertOutlined,
  ApartmentOutlined,
  ApiOutlined,
  AppstoreOutlined,
  AuditOutlined,
  BellOutlined,
  BookOutlined,
  BranchesOutlined,
  CloudUploadOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  FileSearchOutlined,
  FunctionOutlined,
  KeyOutlined,
  LayoutOutlined,
  LineChartOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  MessageOutlined,
  NodeIndexOutlined,
  PlayCircleOutlined,
  RightOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  ShareAltOutlined,
  SlidersOutlined,
  TagsOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  UserOutlined,
} from '@ant-design/icons-vue';
import { NAV, PAGES, type NavArea } from '@/nav';
import { useAppStore } from '@/stores/app';
import { usePreviewStore } from '@/stores/preview';

const props = withDefaults(defineProps<{ overlay?: boolean }>(), { overlay: false });

const COLLAPSE_KEY = 'ui-vue:sider-collapsed';

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === '1';
  } catch {
    return false;
  }
}

const collapsed = shallowRef(props.overlay ? false : readCollapsed());
const isCollapsed = computed(() => !props.overlay && collapsed.value);

function setCollapsed(next: boolean) {
  collapsed.value = next;
  try {
    localStorage.setItem(COLLAPSE_KEY, next ? '1' : '0');
  } catch {
    /* 隐私模式 */
  }
}

function toggleCollapsed() {
  setCollapsed(!collapsed.value);
}

const onToggleEvent = () => {
  if (!props.overlay) toggleCollapsed();
};
onMounted(() => window.addEventListener('toggle-sider-collapse', onToggleEvent));
onBeforeUnmount(() => window.removeEventListener('toggle-sider-collapse', onToggleEvent));

const PAGE_ICONS: Record<string, Component> = {
  'qa-workbench': MessageOutlined,
  'qa-pages': LayoutOutlined,
  alerts: AlertOutlined,
  'action-center': ThunderboltOutlined,
  'automation-runs': PlayCircleOutlined,
  connections: DatabaseOutlined,
  'external-systems': ApiOutlined,
  'data-quality': SafetyCertificateOutlined,
  'ontology-overview': ApartmentOutlined,
  'ontology-lineage': ShareAltOutlined,
  'object-types': AppstoreOutlined,
  'object-interfaces': SlidersOutlined,
  'object-collections': FileSearchOutlined,
  'link-types': NodeIndexOutlined,
  'action-types': ThunderboltOutlined,
  functions: FunctionOutlined,
  metrics: LineChartOutlined,
  dimensions: TagsOutlined,
  glossary: BookOutlined,
  'event-types': BellOutlined,
  rules: BranchesOutlined,
  'qa-tuning': SlidersOutlined,
  releases: CloudUploadOutlined,
  delivery: CloudUploadOutlined,
  users: UserOutlined,
  roles: TeamOutlined,
  governance: SafetyCertificateOutlined,
  settings: SettingOutlined,
  'api-keys': KeyOutlined,
  operations: DashboardOutlined,
  audit: AuditOutlined,
};

function iconFor(key: string): Component {
  return PAGE_ICONS[key] ?? AppstoreOutlined;
}

const route = useRoute();
const router = useRouter();
const app = useAppStore();
const pv = usePreviewStore();

const currentPage = computed(() => PAGES.find((p) => p.key === route.meta.navKey));
const areaKey = computed<NavArea['key']>(() => currentPage.value?.area.key ?? (route.meta.area as NavArea['key']) ?? 'use');
const area = computed(() => NAV.find((a) => a.key === areaKey.value)!);

interface NavigationItem {
  key: string;
  label: string;
  children?: { key: string; label: string }[];
}

const items = computed<NavigationItem[]>(() =>
  area.value.modules
    .map((mod) => ({ ...mod, pages: mod.pages.filter((p) => app.canPage(p.key) && pv.canPage(p.key)) }))
    .filter((m) => m.pages.length)
    .flatMap((m) => {
      const groups = [...new Set(m.pages.map((p) => p.group).filter(Boolean))] as string[];
      const toItem = (p: (typeof m.pages)[number]) => ({ key: p.key, label: p.title });
      if (!groups.length) return [{ key: m.key, label: m.title, children: m.pages.map(toItem) }];
      const groupedItems = groups.map((group) => ({
        key: `${m.key}-${group}`,
        label: group,
        children: m.pages.filter((page) => page.group === group).map(toItem),
      }));
      return [...groupedItems, ...m.pages.filter((page) => !page.group).map(toItem)];
    }),
);

const groupKeys = computed(() => items.value.filter((item) => item.children?.length).map((item) => item.key));
const selectedKeys = computed(() => (currentPage.value ? [currentPage.value.key] : []));
const closedKeys = computed(() => app.navigationClosedGroups[areaKey.value].filter((key) => groupKeys.value.includes(key)));
const openKeys = computed(() => groupKeys.value.filter((key) => !closedKeys.value.includes(key)));

function setClosed(keys: string[]) {
  app.setNavigationClosedGroups(
    areaKey.value,
    keys.filter((key) => groupKeys.value.includes(key)),
  );
}

function toggleGroup(key: string) {
  setClosed(closedKeys.value.includes(key) ? closedKeys.value.filter((item) => item !== key) : [...closedKeys.value, key]);
}

function selectedGroup(key: string) {
  const group = items.value.find((item) => item.key === key);
  return group?.children?.some((child) => selectedKeys.value.includes(child.key)) ?? false;
}

watch(
  selectedKeys,
  () => {
    const current = groupKeys.value.find(selectedGroup);
    if (current && closedKeys.value.includes(current)) {
      setClosed(closedKeys.value.filter((key) => key !== current));
    }
  },
  { immediate: true },
);

interface NavigationRow {
  key: string;
  label: string;
  group: boolean;
  parent?: string;
}

const navigationRows = computed<NavigationRow[]>(() =>
  items.value.flatMap((item) => {
    if (!item.children) return [{ key: item.key, label: item.label, group: false }];
    const heading = { key: item.key, label: item.label, group: true };
    const children = openKeys.value.includes(item.key)
      ? item.children.map((child) => ({ key: child.key, label: child.label, group: false, parent: item.label }))
      : [];
    return [heading, ...children];
  }),
);

/** 图标导轨模式：按分组展示全部有权限的页面入口，组间细线分隔 */
const collapsedSections = computed(() =>
  items.value.map((item) => ({
    key: item.key,
    label: item.label,
    pages: item.children ? item.children : [{ key: item.key, label: item.label }],
  })),
);

function navigate(key: string) {
  if (PAGES.some((page) => page.key === key && app.canPage(page.key) && pv.canPage(page.key))) {
    void router.push({ name: key, query: { ontology: app.ontologyId } });
  }
}
</script>

<template>
  <aside class="sn" :class="{ 'sn-collapsed': isCollapsed }" aria-label="业务导航">
    <nav v-if="!isCollapsed" class="sn-menu" aria-label="页面入口">
      <button
        v-for="item in navigationRows"
        :key="item.key"
        type="button"
        class="sn-entry"
        :class="{
          'sn-group': item.group,
          'sn-child': item.parent,
          selected: !item.group && selectedKeys.includes(item.key),
          'contains-current': item.group && selectedGroup(item.key),
        }"
        :title="item.parent ? `${item.parent} · ${item.label}` : item.label"
        :aria-expanded="item.group ? openKeys.includes(item.key) : undefined"
        :aria-current="!item.group && selectedKeys.includes(item.key) ? 'page' : undefined"
        @click="item.group ? toggleGroup(item.key) : navigate(item.key)"
      >
        <span class="sn-entry-body">
          <component :is="iconFor(item.key)" v-if="!item.group" class="sn-item-icon" aria-hidden="true" />
          <span class="sn-entry-text">{{ item.label }}</span>
        </span>
        <RightOutlined v-if="item.group" class="sn-chevron" :class="{ expanded: openKeys.includes(item.key) }" aria-hidden="true" />
      </button>
    </nav>

    <nav v-else class="sn-rail" aria-label="页面入口（图标模式）">
      <template v-for="(sec, sIdx) in collapsedSections" :key="sec.key">
        <div v-if="sIdx > 0" class="sn-rail-sep" aria-hidden="true" />
        <a-tooltip v-for="p in sec.pages" :key="p.key" placement="right" :title="p.label">
          <button
            type="button"
            class="sn-rail-btn"
            :class="{ selected: selectedKeys.includes(p.key) }"
            :aria-label="p.label"
            :aria-current="selectedKeys.includes(p.key) ? 'page' : undefined"
            @click="navigate(p.key)"
          >
            <component :is="iconFor(p.key)" aria-hidden="true" />
          </button>
        </a-tooltip>
      </template>
    </nav>

    <div v-if="!overlay" class="sn-foot">
      <a-tooltip placement="right" :title="isCollapsed ? '展开侧栏' : '收起侧栏'">
        <button
          type="button"
          class="sn-collapse-btn"
          :aria-label="isCollapsed ? '展开左侧导航' : '收起左侧导航'"
          :aria-expanded="!isCollapsed"
          @click="toggleCollapsed"
        >
          <MenuUnfoldOutlined v-if="isCollapsed" aria-hidden="true" />
          <template v-else>
            <MenuFoldOutlined aria-hidden="true" />
            <span class="t-12">收起侧栏</span>
          </template>
        </button>
      </a-tooltip>
    </div>
  </aside>
</template>

<style scoped>
.sn {
  width: 220px;
  flex: none;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--surface-subtle, var(--g2));
  border-right: 1px solid var(--line-subtle, var(--g5));
  transition: width 0.16s ease;
}
.sn-collapsed {
  width: 56px;
}
.sn-menu {
  display: flex;
  flex-direction: column;
  gap: 1px;
  flex: 1;
  min-height: 0;
  min-width: 0;
  padding: 8px;
  overflow-y: auto;
  background: transparent;
  font-size: var(--font-body);
}
.sn-entry {
  position: relative;
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  height: 32px;
  margin: 0;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-control);
  background: transparent;
  color: var(--text-2);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.sn-entry-body {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}
.sn-item-icon {
  flex: none;
  font-size: 14px;
  color: var(--text-3);
}
.sn-entry-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sn-entry:hover {
  background: var(--surface-panel);
  color: var(--text-1);
}
.sn-entry:hover .sn-item-icon {
  color: var(--text-1);
}
.sn-entry.selected {
  color: var(--brand-chip-text, var(--brand));
  background: var(--brand-bg);
  font-weight: 500;
}
.sn-entry.selected .sn-item-icon {
  color: var(--brand-chip-text, var(--brand));
}
:global(html[data-chrome="navy"]) .sn-entry.selected,
:global(html[data-chrome="navy"]) .sn-entry.selected .sn-item-icon,
:global(html[data-chrome="navy"]) .sn-rail-btn.selected {
  color: var(--g10);
}
.sn-group {
  height: 28px;
  margin-top: 6px;
  color: var(--text-3);
  font-size: var(--font-caption);
}
.sn-group:first-child {
  margin-top: 0;
}
.sn-group.contains-current {
  color: var(--text-2);
}
.sn-entry.selected::before {
  content: '';
  position: absolute;
  inset: 8px auto 8px 0;
  width: 2px;
  border-radius: 1px;
  background: var(--brand-chip-text, var(--brand));
}
.sn-entry:focus-visible,
.sn-rail-btn:focus-visible,
.sn-collapse-btn:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: -2px;
}
.sn-child {
  padding-left: 16px;
}
.sn-chevron {
  flex: none;
  font-size: 12px;
  transition: transform 0.15s ease;
}
.sn-chevron.expanded {
  transform: rotate(90deg);
}
.sn-rail {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 8px 6px;
  overflow-y: auto;
}
.sn-rail-sep {
  width: 24px;
  height: 1px;
  margin: 4px 0;
  background: var(--divider-subtle);
  flex: none;
}
.sn-rail-btn {
  position: relative;
  width: 38px;
  height: 36px;
  flex: none;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--radius-control);
  background: transparent;
  color: var(--text-2);
  font-size: 16px;
  cursor: pointer;
}
.sn-rail-btn:hover {
  background: var(--surface-panel);
  color: var(--text-1);
}
.sn-rail-btn.selected {
  background: var(--brand-bg);
  color: var(--brand-chip-text, var(--brand));
}
.sn-rail-btn.selected::before {
  content: '';
  position: absolute;
  inset: 8px auto 8px 0;
  width: 2.5px;
  border-radius: 1px;
  background: var(--brand-chip-text, var(--brand));
}
.sn-foot {
  flex: none;
  padding: 8px;
  border-top: 1px solid var(--divider-subtle);
  display: flex;
  justify-content: center;
}
.sn-collapse-btn {
  width: 100%;
  height: 32px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 0;
  border-radius: var(--radius-control);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}
.sn-collapse-btn:hover {
  background: var(--surface-panel);
  color: var(--text-1);
}
</style>
