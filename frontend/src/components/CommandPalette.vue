<script setup lang="ts">
/**
 * 全局语义命令面板（Ctrl+K / Cmd+K）：
 * - 0ms 本地即时匹配 PAGES 导航与快捷指令
 * - 180ms 防抖单次请求 GET /api/qa/v1/search/global（覆盖对象类型、指标、动作类型、函数、关系、外部连接器）
 * - 原生 <dialog> 顶层渲染 + IME 安全 Enter 提交 + ↑/↓/Enter/Esc 全键盘闭环
 */
import { computed, nextTick, onBeforeUnmount, onMounted, shallowRef, useTemplateRef, watch } from 'vue';
import { useRouter } from 'vue-router';
import {
  ApartmentOutlined,
  ApiOutlined,
  BulbOutlined,
  CompassOutlined,
  DatabaseOutlined,
  FunctionOutlined,
  LineChartOutlined,
  MenuFoldOutlined,
  MessageOutlined,
  NodeIndexOutlined,
  SearchOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons-vue';
import { apiClient } from '@/api/http';
import { qaReal } from '@/api/qa';
import { PAGES } from '@/nav';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { usePreviewStore } from '@/stores/preview';
import { applyChrome, chrome } from '@/theme';

interface GlobalSearchHit {
  kind: string;
  kindLabel: string;
  id: string;
  title: string;
  subtitle?: string;
  objectType?: string;
  objectCode?: string;
  instanceId?: string;
  route?: { path?: string; query?: Record<string, string> };
}

interface GlobalSearchResponse {
  query: string;
  items: GlobalSearchHit[];
  total: number;
}

interface PaletteEntry {
  uid: string;
  group: string;
  kind: string;
  title: string;
  subtitle?: string;
  run: () => void;
}

const open = defineModel<boolean>('open', { default: false });

const router = useRouter();
const app = useAppStore();
const auth = useAuthStore();
const preview = usePreviewStore();
const qaApi = apiClient('qa');

const dialogRef = useTemplateRef<HTMLDialogElement>('dialog');
const inputRef = useTemplateRef<HTMLInputElement>('searchInput');
const listRef = useTemplateRef<HTMLDivElement>('resultsList');

const query = shallowRef('');
const activeIndex = shallowRef(0);
const loading = shallowRef(false);
const remoteHits = shallowRef<GlobalSearchHit[]>([]);

let searchTimer: ReturnType<typeof setTimeout> | undefined;
let searchController: AbortController | undefined;
let searchSeq = 0;
let pressedOutside = false;

const supportsClosedBy = typeof HTMLDialogElement !== 'undefined' && 'closedBy' in HTMLDialogElement.prototype;

function closePalette() {
  open.value = false;
}

function resolveHitRoute(hit: GlobalSearchHit) {
  const ontology = app.ontologyId || undefined;
  if (hit.kind === 'object') {
    if (app.canPage('object-types') && preview.canPage('object-types')) {
      return { path: '/build/ontology/object-types', query: { ontology, type: hit.id } };
    }
    return { name: 'qa-workbench', query: { ontology, q: hit.title } };
  }
  if (hit.kind === 'metric') {
    return { path: '/build/ontology/metrics', query: { ontology, metric: hit.id } };
  }
  if (hit.kind === 'action') {
    return { path: '/build/ontology/action-types', query: { ontology, action: hit.id } };
  }
  if (hit.kind === 'function') {
    return { path: '/build/ontology/functions', query: { ontology, fn: hit.id } };
  }
  if (hit.kind === 'relation') {
    return { path: '/build/ontology/link-types', query: { ontology, link: hit.id } };
  }
  if (hit.kind === 'connector' || hit.kind === 'external') {
    const colonIdx = hit.id.indexOf(':');
    const sysCode = (colonIdx >= 0 ? hit.id.slice(0, colonIdx) : hit.id).trim() || hit.route?.query?.sys || hit.id;
    return { path: '/build/data/external', query: { ontology, sys: sysCode } };
  }
  if (hit.kind === 'instance') {
    const colonIdx = hit.id.indexOf(':');
    const objCode =
      hit.objectType ||
      hit.objectCode ||
      hit.route?.query?.type ||
      (colonIdx > 0 ? hit.id.slice(0, colonIdx) : '');
    const instId =
      hit.instanceId ||
      hit.route?.query?.id ||
      hit.route?.query?.instance ||
      (colonIdx > 0 ? hit.id.slice(colonIdx + 1) : hit.id);
    return {
      path: '/use/objects/detail',
      query: {
        ontology,
        ...(objCode ? { type: objCode } : {}),
        id: instId,
      },
    };
  }
  if (hit.kind === 'page') {
    const directPath = hit.route?.path || (hit.id.startsWith('/') ? hit.id : '/use/qa/pages');
    const rawQuery: Record<string, string> = { ...(hit.route?.query ?? {}) };
    const pageCode = rawQuery.page_id || rawQuery.workshop || rawQuery.page || (!hit.id.startsWith('/') ? hit.id : '');
    delete rawQuery.page;
    const isWorkshop = hit.kindLabel === '操作页面' || Boolean(rawQuery.workshop);
    if (pageCode && directPath === '/use/qa/pages') {
      if (isWorkshop) {
        rawQuery.workshop = pageCode;
        delete rawQuery.page_id;
      } else {
        rawQuery.page_id = pageCode;
      }
    }
    return { path: directPath, query: { ontology, ...rawQuery } };
  }
  if (hit.route?.path) {
    return { path: hit.route.path, query: { ontology, ...(hit.route.query ?? {}) } };
  }
  return { name: 'qa-workbench', query: { ontology, q: hit.title } };
}

function groupLabelOfKind(kind: string, fallback?: string): string {
  const map: Record<string, string> = {
    page: '页面',
    object: '对象类型',
    instance: '对象实例',
    metric: '指标',
    action: '动作类型',
    function: '函数',
    relation: '关系类型',
    connector: '外部连接器',
    external: '外部连接器',
  };
  return map[kind] ?? fallback ?? '本体资源';
}

const PAGE_KEYWORDS: Record<string, string[]> = {
  'qa-workbench': ['qa', 'assistant', 'chat', 'ask', '智能助手', '问数'],
  'qa-pages': ['pages', 'workshop', 'template', 'dashboard', '页面', '看板', '操作页', '模板'],
  connections: ['connections', 'datasource', 'db', 'database', 'mysql', 'postgres', 'iotdb', 'es', '数据连接', '数据源'],
  'external-systems': ['external', 'connector', 'webhook', 'mcp', 'kafka', 'rabbitmq', 'neo4j', '外部系统', '连接器'],
  'object-types': ['object', 'entity', 'schema', '对象类型', '实体'],
  'link-types': ['link', 'relation', 'pointer', '关系类型', '关联'],
  'action-types': ['action', 'writeback', 'prefetch', '动作类型', '写回'],
  functions: ['function', 'fn', 'udf', 'python', '函数'],
  metrics: ['metric', 'kpi', 'tree', 'container', '指标', '指标口径', '指标体系'],
  rules: ['rule', 'automation', 'trigger', 'workflow', '规则', '规则与自动化', '自动化'],
  settings: ['settings', 'system', 'config', 'model', 'llm', '系统配置', '模型配置'],
  audit: ['audit', 'log', 'trace', '审计', '审计日志', '日志'],
};

interface StaticNavItem {
  uid: string;
  title: string;
  subtitle: string;
  path: string;
  query?: Record<string, string>;
  keywords: string[];
  allowed: () => boolean;
}

const EXTRA_STATIC_PAGES: StaticNavItem[] = [
  {
    uid: 'page:model-hub',
    title: '模型中心',
    subtitle: '管理 / 模型与系统配置',
    path: '/admin/system/settings',
    query: { group: 'model-hub' },
    keywords: ['model', 'llm', 'embedding', 'rerank', 'ml', 'hub', 'route', '模型', '模型中心', '向量', '路由'],
    allowed: () => app.canPage('settings') && preview.canPage('settings'),
  },
];

const pageEntries = computed<PaletteEntry[]>(() => {
  const kw = query.value.trim().toLowerCase();
  const ontology = app.ontologyId || undefined;
  const fromNav: StaticNavItem[] = PAGES.filter((p) => app.canPage(p.key) && preview.canPage(p.key)).map((p) => ({
    uid: `page:${p.key}`,
    title: p.title,
    subtitle: `${p.area.title} / ${p.module.title}`,
    path: p.path,
    keywords: [p.key, p.path, p.title, p.module.title, p.area.title, ...(PAGE_KEYWORDS[p.key] ?? [])],
    allowed: () => true,
  }));
  const allItems: StaticNavItem[] = [
    ...EXTRA_STATIC_PAGES.filter((item) => item.allowed()),
    ...fromNav,
  ];

  const matched = kw
    ? allItems.filter(
        (item) =>
          item.title.toLowerCase().includes(kw) ||
          item.subtitle.toLowerCase().includes(kw) ||
          item.path.toLowerCase().includes(kw) ||
          item.keywords.some((k) => k.toLowerCase().includes(kw)),
      )
    : allItems.slice(0, 8);

  return matched.slice(0, 10).map((item) => ({
    uid: item.uid,
    group: '页面导航',
    kind: 'page',
    title: item.title,
    subtitle: item.subtitle,
    run: () => {
      void router.push({
        path: item.path,
        query: { ...(ontology ? { ontology } : {}), ...(item.query ?? {}) },
      });
      closePalette();
    },
  }));
});

const remoteEntries = computed<PaletteEntry[]>(() =>
  remoteHits.value.map((hit) => ({
    uid: `hit:${hit.kind}:${hit.id}`,
    group: groupLabelOfKind(hit.kind, hit.kindLabel),
    kind: hit.kind,
    title: hit.title,
    subtitle: hit.subtitle || hit.id,
    run: () => {
      void router.push(resolveHitRoute(hit));
      closePalette();
    },
  })),
);

const commandEntries = computed<PaletteEntry[]>(() => {
  const kw = query.value.trim();
  const lower = kw.toLowerCase();
  const list: PaletteEntry[] = [];

  if (kw && app.canPage('qa-workbench') && preview.canPage('qa-workbench')) {
    list.push({
      uid: 'cmd:ask',
      group: '快捷操作',
      kind: 'ask',
      title: `向智能助手提问：「${kw}」`,
      subtitle: '进入智能助手工作台',
      run: () => {
        void router.push({ name: 'qa-workbench', query: { ontology: app.ontologyId || undefined, q: kw } });
        closePalette();
      },
    });
  }

  const baseCommands: PaletteEntry[] = [
    {
      uid: 'cmd:theme',
      group: '快捷操作',
      kind: 'command',
      title: chrome.value === 'navy' ? '切换为浅色品牌蓝主题' : '切换为海军蓝深色主题',
      subtitle: '界面主题',
      run: () => {
        applyChrome(chrome.value === 'navy' ? 'light' : 'navy');
        closePalette();
      },
    },
    {
      uid: 'cmd:sider',
      group: '快捷操作',
      kind: 'command',
      title: '展开 / 收起左侧导航栏',
      subtitle: '工作区布局',
      run: () => {
        window.dispatchEvent(new CustomEvent('toggle-sider-collapse'));
        closePalette();
      },
    },
  ];

  if (auth.canBuildOntology && app.can('build') && preview.canArea('build') && !app.workspaceError) {
    baseCommands.unshift({
      uid: 'cmd:assistant',
      group: '快捷操作',
      kind: 'command',
      title: app.assistantOpen ? '关闭构建助手面板' : '打开构建助手面板',
      subtitle: '本体构建',
      run: () => {
        app.toggleAssistant();
        closePalette();
      },
    });
  }

  for (const cmd of baseCommands) {
    if (!lower || cmd.title.toLowerCase().includes(lower) || (cmd.subtitle ?? '').toLowerCase().includes(lower)) {
      list.push(cmd);
    }
  }
  return list;
});

const groupedResults = computed(() => {
  const order = ['页面导航', '页面', '对象类型', '对象实例', '指标', '动作类型', '函数', '关系类型', '外部连接器', '快捷操作'];
  const all = [...pageEntries.value, ...remoteEntries.value, ...commandEntries.value];
  const buckets = new Map<string, PaletteEntry[]>();
  for (const entry of all) {
    if (!buckets.has(entry.group)) buckets.set(entry.group, []);
    buckets.get(entry.group)!.push(entry);
  }
  const groups: { title: string; items: PaletteEntry[] }[] = [];
  for (const title of order) {
    const items = buckets.get(title);
    if (items?.length) {
      groups.push({ title, items });
      buckets.delete(title);
    }
  }
  for (const [title, items] of buckets.entries()) {
    if (items.length) groups.push({ title, items });
  }
  return groups;
});

const flatEntries = computed(() => groupedResults.value.flatMap((g) => g.items));

const indexMap = computed(() => {
  const map = new Map<string, number>();
  flatEntries.value.forEach((item, idx) => map.set(item.uid, idx));
  return map;
});

async function fetchGlobal(kw: string) {
  searchController?.abort();
  if (!qaReal() || !app.ontologyId || app.workspaceError) {
    remoteHits.value = [];
    loading.value = false;
    return;
  }
  const controller = new AbortController();
  searchController = controller;
  const seq = ++searchSeq;
  loading.value = true;
  try {
    const res = await qaApi.get<GlobalSearchResponse>('/search/global', {
      query: { q: kw, limit: 20 },
      signal: controller.signal,
    });
    if (seq === searchSeq && !controller.signal.aborted) {
      remoteHits.value = res.items ?? [];
    }
  } catch (err) {
    if (seq === searchSeq && (err as Error)?.name !== 'AbortError') {
      remoteHits.value = [];
    }
  } finally {
    if (seq === searchSeq) loading.value = false;
  }
}

watch(
  [open, query],
  ([isOpen, raw]) => {
    clearTimeout(searchTimer);
    if (!isOpen) {
      searchController?.abort();
      loading.value = false;
      return;
    }
    const kw = raw.trim();
    searchTimer = setTimeout(() => {
      void fetchGlobal(kw);
    }, 180);
  },
);

watch(flatEntries, (list) => {
  if (activeIndex.value >= list.length) activeIndex.value = 0;
});

let openFrame: number | undefined;

async function showDialogModal() {
  if (openFrame !== undefined) {
    cancelAnimationFrame(openFrame);
    openFrame = undefined;
  }
  const dlg = dialogRef.value;
  if (!dlg) return;
  if (dlg.open) {
    await nextTick();
    inputRef.value?.focus();
    return;
  }
  query.value = '';
  activeIndex.value = 0;
  // Defer showModal() to the next animation frame so a triggering click on a TopBar button
  // finishes before native closedby="any" light-dismiss evaluates pointer/click targets.
  openFrame = requestAnimationFrame(() => {
    openFrame = undefined;
    if (!open.value) return;
    const current = dialogRef.value;
    if (!current || current.open) return;
    try {
      current.showModal();
    } catch {
      current.setAttribute('open', '');
    }
    void nextTick(() => {
      inputRef.value?.focus();
    });
    void fetchGlobal('');
  });
}

watch(
  open,
  async (isOpen) => {
    const dlg = dialogRef.value;
    if (!dlg) return;
    if (isOpen) {
      await showDialogModal();
    } else {
      if (openFrame !== undefined) {
        cancelAnimationFrame(openFrame);
        openFrame = undefined;
      }
      if (dlg.open) dlg.close();
    }
  },
  { immediate: true },
);

function scrollActiveIntoView() {
  void nextTick(() => {
    const el = listRef.value?.querySelector<HTMLElement>('[data-active="true"]');
    el?.scrollIntoView({ block: 'nearest' });
  });
}

function cycleGroup(step: 1 | -1) {
  const groups = groupedResults.value;
  if (groups.length <= 1) return;
  const starts: number[] = [];
  let cursor = 0;
  for (const g of groups) {
    starts.push(cursor);
    cursor += g.items.length;
  }
  let curGroup = 0;
  for (let i = 0; i < starts.length; i++) {
    if (activeIndex.value >= starts[i]) curGroup = i;
  }
  const nextGroup = (curGroup + step + groups.length) % groups.length;
  activeIndex.value = starts[nextGroup] ?? 0;
  scrollActiveIntoView();
}

function onInputKeydown(e: KeyboardEvent) {
  const total = flatEntries.value.length;
  if (e.key === 'Tab') {
    if (groupedResults.value.length > 0) {
      e.preventDefault();
      cycleGroup(e.shiftKey ? -1 : 1);
    }
    return;
  }
  if (e.key === 'ArrowDown') {
    e.preventDefault();
    if (total > 0) {
      activeIndex.value = (activeIndex.value + 1) % total;
      scrollActiveIntoView();
    }
    return;
  }
  if (e.key === 'ArrowUp') {
    e.preventDefault();
    if (total > 0) {
      activeIndex.value = (activeIndex.value - 1 + total) % total;
      scrollActiveIntoView();
    }
    return;
  }
  if (e.key === 'Escape') {
    e.preventDefault();
    closePalette();
    return;
  }
  if (e.key === 'Enter') {
    // IME 安全：中文输入法选词回车不误触发跳转
    if (e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    const target = flatEntries.value[activeIndex.value];
    if (target) target.run();
  }
}

function isOutsideDialog(e: PointerEvent, dlg: HTMLDialogElement): boolean {
  const r = dlg.getBoundingClientRect();
  return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
}

function onDialogPointerDown(e: PointerEvent) {
  if (supportsClosedBy || !dialogRef.value) return;
  pressedOutside = isOutsideDialog(e, dialogRef.value);
}

function onDialogPointerUp(e: PointerEvent) {
  if (supportsClosedBy || !dialogRef.value) return;
  if (pressedOutside && isOutsideDialog(e, dialogRef.value)) {
    closePalette();
  }
  pressedOutside = false;
}

function onDialogClose() {
  if (open.value) open.value = false;
}

function onGlobalKeydown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    const currentlyOpen = Boolean(dialogRef.value?.open);
    if (currentlyOpen) {
      open.value = false;
    } else if (open.value) {
      void showDialogModal();
    } else {
      open.value = true;
    }
  }
}

function onExternalOpen() {
  if (!open.value) {
    open.value = true;
  } else if (!dialogRef.value?.open) {
    void showDialogModal();
  }
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown);
  window.addEventListener('command-palette:open', onExternalOpen);
  if (open.value) void showDialogModal();
});
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown);
  window.removeEventListener('command-palette:open', onExternalOpen);
  if (openFrame !== undefined) {
    cancelAnimationFrame(openFrame);
    openFrame = undefined;
  }
  clearTimeout(searchTimer);
  searchController?.abort();
});
</script>

<template>
  <dialog
    ref="dialog"
    class="cmd-dialog"
    aria-label="全局命令与资源搜索"
    closedby="any"
    @close="onDialogClose"
    @pointerdown="onDialogPointerDown"
    @pointerup="onDialogPointerUp"
  >
    <div class="cmd-shell">
      <div class="cmd-input-row">
        <SearchOutlined class="cmd-search-icon" aria-hidden="true" />
        <input
          ref="searchInput"
          v-model="query"
          type="text"
          class="cmd-input"
          placeholder="搜索页面、对象类型、指标、动作、函数或快捷命令…"
          aria-label="全局搜索"
          autocomplete="off"
          spellcheck="false"
          @keydown="onInputKeydown"
        />
        <button v-if="query" type="button" class="cmd-clear-btn" aria-label="清空搜索词" @click="query = ''; inputRef?.focus()">×</button>
        <span v-if="loading" class="cmd-status t-12 c-3">检索中…</span>
        <button type="button" class="cmd-kbd cmd-esc-btn" aria-label="关闭命令面板" @click="closePalette">Esc</button>
      </div>

      <div ref="resultsList" class="cmd-results" role="listbox" aria-label="搜索结果">
        <template v-if="groupedResults.length">
          <div v-for="group in groupedResults" :key="group.title" class="cmd-group">
            <div class="cmd-group-title t-12">{{ group.title }}</div>
            <button
              v-for="item in group.items"
              :key="item.uid"
              type="button"
              role="option"
              class="cmd-item"
              :class="{ active: indexMap.get(item.uid) === activeIndex }"
              :data-active="indexMap.get(item.uid) === activeIndex"
              :aria-selected="indexMap.get(item.uid) === activeIndex"
              @mouseenter="activeIndex = indexMap.get(item.uid) ?? 0"
              @click="item.run()"
            >
              <span class="cmd-item-icon" aria-hidden="true">
                <CompassOutlined v-if="item.kind === 'page'" />
                <DatabaseOutlined v-else-if="item.kind === 'object' || item.kind === 'instance'" />
                <LineChartOutlined v-else-if="item.kind === 'metric'" />
                <ThunderboltOutlined v-else-if="item.kind === 'action'" />
                <FunctionOutlined v-else-if="item.kind === 'function'" />
                <NodeIndexOutlined v-else-if="item.kind === 'relation'" />
                <ApiOutlined v-else-if="item.kind === 'connector' || item.kind === 'external'" />
                <MessageOutlined v-else-if="item.kind === 'ask'" />
                <MenuFoldOutlined v-else-if="item.uid === 'cmd:sider'" />
                <BulbOutlined v-else-if="item.uid === 'cmd:theme'" />
                <ApartmentOutlined v-else />
              </span>
              <span class="cmd-item-main">
                <span class="cmd-item-title">{{ item.title }}</span>
                <span v-if="item.subtitle" class="cmd-item-sub t-12">{{ item.subtitle }}</span>
              </span>
              <span v-if="indexMap.get(item.uid) === activeIndex" class="cmd-enter-hint t-12">↵</span>
            </button>
          </div>
        </template>
        <div v-else class="cmd-empty t-14 c-3">未找到匹配的页面或本体资产</div>
      </div>

      <footer class="cmd-foot t-12 c-3">
        <span><kbd class="cmd-kbd">↑</kbd> <kbd class="cmd-kbd">↓</kbd> 选择</span>
        <span><kbd class="cmd-kbd">Tab</kbd> 切换分组</span>
        <span><kbd class="cmd-kbd">Enter</kbd> 跳转</span>
        <span><kbd class="cmd-kbd">Esc</kbd> 关闭</span>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.cmd-dialog {
  padding: 0;
  border: 0;
  background: transparent;
  width: min(600px, 92vw);
  max-width: 92vw;
  margin: min(11vh, 96px) auto auto;
  overflow: visible;
  color: var(--text-1);
}
.cmd-dialog[open] {
  display: flex;
  flex-direction: column;
}
.cmd-dialog:modal {
  overscroll-behavior: contain;
}
.cmd-dialog::backdrop {
  background: var(--overlay-mask);
  backdrop-filter: blur(2px);
  overflow: hidden;
  overscroll-behavior: contain;
}
.cmd-shell {
  display: flex;
  flex-direction: column;
  width: 100%;
  max-height: min(72vh, 560px);
  background: var(--surface-panel);
  border: var(--card-border);
  border-radius: var(--radius-panel);
  box-shadow: var(--panel-float-shadow);
  overflow: hidden;
}
.cmd-input-row {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--divider-subtle);
}
.cmd-search-icon {
  flex: none;
  font-size: 16px;
  color: var(--text-3);
}
.cmd-input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--text-1);
  font-size: var(--font-body);
  line-height: 22px;
}
.cmd-input::placeholder {
  color: var(--text-3);
}
.cmd-clear-btn {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: var(--soft-chip-bg);
  color: var(--text-3);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}
.cmd-clear-btn:hover {
  color: var(--text-1);
}
.cmd-status {
  flex: none;
}
.cmd-results {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px;
}
.cmd-group + .cmd-group {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--divider-subtle);
}
.cmd-group-title {
  padding: 4px 10px;
  color: var(--text-3);
  font-weight: 500;
}
.cmd-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 0;
  border-radius: var(--radius);
  background: transparent;
  color: var(--text-1);
  text-align: left;
  cursor: pointer;
}
.cmd-item.active {
  background: var(--brand-bg);
  color: var(--brand-text);
}
:global(html[data-chrome="navy"]) .cmd-item.active {
  color: var(--g10);
}
.cmd-item-icon {
  flex: none;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border-radius: 6px;
  background: var(--soft-chip-bg);
  color: var(--text-2);
  font-size: 13px;
}
.cmd-item.active .cmd-item-icon {
  background: var(--brand);
  color: #ffffff;
}
.cmd-item-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.cmd-item-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}
.cmd-item-sub {
  flex: none;
  max-width: 45%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-3);
}
.cmd-item.active .cmd-item-sub {
  color: inherit;
  opacity: 0.85;
}
.cmd-enter-hint {
  flex: none;
  opacity: 0.75;
}
.cmd-empty {
  padding: 36px 16px;
  text-align: center;
}
.cmd-foot {
  flex: none;
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 8px 16px;
  border-top: 1px solid var(--divider-subtle);
  background: var(--surface-subtle);
}
.cmd-kbd {
  display: inline-block;
  padding: 0 5px;
  border: 1px solid var(--line-subtle);
  border-radius: 4px;
  background: var(--surface-panel);
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 18px;
}
.cmd-esc-btn {
  cursor: pointer;
}
.cmd-esc-btn:hover {
  border-color: var(--brand);
  color: var(--text-1);
}
</style>
