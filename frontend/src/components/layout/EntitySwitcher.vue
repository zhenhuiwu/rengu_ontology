<script lang="ts">
import { ref } from 'vue';

export type DetailNavMode = 'popover' | 'sidebar';

export interface EntitySwitcherItem {
  id: string;
  name: string;
  group?: string;
  countText?: string;
  statusText?: string;
  statusTone?: 'normal' | 'draft' | 'warning' | 'error' | 'running';
}

const STORAGE_KEY = 'ui-vue:detail-nav-mode';

function loadNavMode(): DetailNavMode {
  try {
    const v = typeof localStorage !== 'undefined' ? localStorage.getItem(STORAGE_KEY) : null;
    return v === 'sidebar' ? 'sidebar' : 'popover';
  } catch {
    return 'popover';
  }
}

export const detailNavMode = ref<DetailNavMode>(loadNavMode());

export function setDetailNavMode(mode: DetailNavMode) {
  detailNavMode.value = mode;
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    /* 隐私模式或无 DOM 沙箱 */
  }
}
</script>

<script setup lang="ts">
/**
 * 实体切换器（双模式）：
 *   1. popover 模式：标题旁弹出式搜索、分组筛选与切换，适合专注看详情；
 *   2. sidebar 模式：固定在详情页左侧的实体列表，点击即切，一键可在两种模式间互切。
 */
import { computed, nextTick, watch } from 'vue';
import { Empty } from 'ant-design-vue';
import { CheckOutlined, DownOutlined, SearchOutlined, UnorderedListOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import EntityGlyph from '@/components/EntityGlyph.vue';

const props = withDefaults(defineProps<{
  currentName: string;
  activeId: string;
  currentGroup?: string;
  items: EntitySwitcherItem[];
  loading?: boolean;
  total?: number;
  page?: number;
  size?: number;
  kw?: string;
  groupFilter?: string;
  groupOptions?: { value: string; label: string }[];
  searchPlaceholder?: string;
  emptyText?: string;
  ariaLabel?: string;
  unit?: string;
  listLabel?: string;
}>(), {
  loading: false,
  total: undefined,
  page: 1,
  size: 20,
  kw: '',
  groupFilter: '',
  groupOptions: () => [],
  searchPlaceholder: '搜索名称...',
  emptyText: '没有匹配的项目',
  ariaLabel: '切换当前项目',
  unit: '项',
  listLabel: '',
});

const emit = defineEmits<{
  pick: [id: string];
  'update:kw': [kw: string];
  'update:groupFilter': [group: string];
  'update:page': [page: number];
  'update:size': [size: number];
  backToList: [];
}>();

const open = ref(false);
const localKw = ref('');
const searchRef = ref<{ focus: () => void } | null>(null);

watch(open, (val) => {
  if (val) {
    void nextTick(() => searchRef.value?.focus());
  }
});

const effectiveKw = computed(() => props.kw || localKw.value);

const visibleItems = computed(() => {
  if (props.kw) return props.items;
  const k = localKw.value.trim().toLowerCase();
  if (!k) return props.items;
  return props.items.filter(item =>
    item.name.toLowerCase().includes(k) || (item.group && item.group.toLowerCase().includes(k)),
  );
});

const groupedItems = computed(() => {
  const hasGroup = visibleItems.value.some(item => !!item.group);
  if (!hasGroup) return [{ group: '', rows: visibleItems.value }];
  const groups = new Map<string, EntitySwitcherItem[]>();
  for (const item of visibleItems.value) {
    const key = item.group || '未分组';
    const bucket = groups.get(key);
    if (bucket) bucket.push(item);
    else groups.set(key, [item]);
  }
  return Array.from(groups.entries()).map(([group, rows]) => ({ group, rows }));
});

const normalizedGroupOptions = computed(() => {
  const seen = new Set<string>();
  const out: { value: string; label: string }[] = [];
  for (const opt of props.groupOptions) {
    const value = (opt.value ?? '').trim();
    const label = value ? (opt.label?.trim() || value) : '全部';
    if (seen.has(value)) continue;
    seen.add(value);
    out.push({ value, label });
  }
  return out;
});
const showGroupPills = computed(() => normalizedGroupOptions.value.length > 2 && normalizedGroupOptions.value.length <= 8);
const effectiveTotal = computed(() => props.total ?? props.items.length);
const showPagination = computed(() => effectiveTotal.value > props.size || props.page > 1);

function onPick(id: string) {
  open.value = false;
  if (id && id !== props.activeId) {
    emit('pick', id);
  }
}

function onKwInput(val: string) {
  localKw.value = val;
  emit('update:kw', val);
}

function onBackToList() {
  open.value = false;
  emit('backToList');
}

function pinSidebar() {
  open.value = false;
  setDetailNavMode('sidebar');
}

function switchToPopover() {
  open.value = false;
  setDetailNavMode('popover');
}

function close() {
  open.value = false;
}

defineExpose({ close });
</script>

<template>
  <!-- 模式 A：标题旁弹出式切换 + 左侧列表切换快捷入口 -->
  <div v-if="detailNavMode === 'popover'" class="es-popover-mode">
    <a-popover
      v-model:open="open"
      trigger="click"
      placement="bottomLeft"
      :arrow="false"
      overlay-class-name="es-popover"
      :overlay-inner-style="{ padding: 0, borderRadius: '12px', overflow: 'hidden' }"
    >
      <button type="button" class="es-trigger" :aria-expanded="open" :aria-label="ariaLabel">
        <span class="es-hero-icon" aria-hidden="true">
          <EntityGlyph :seed="currentGroup || activeId" :size="16" />
        </span>
        <span class="es-title-text" :title="currentName || activeId">{{ currentName || activeId }}</span>
        <span class="es-caret-box" aria-hidden="true">
          <DownOutlined class="es-caret" :class="{ open }" />
        </span>
      </button>

      <template #content>
        <div class="es-panel">
          <div class="es-search-wrap">
            <SearchOutlined class="es-search-icon" aria-hidden="true" />
            <a-input
              ref="searchRef"
              :value="effectiveKw"
              :placeholder="searchPlaceholder"
              :bordered="false"
              allow-clear
              class="es-search-input"
              @update:value="onKwInput"
            />
            <button type="button" class="es-mode-chip" title="固定为左侧列表" @click="pinSidebar">
              左侧列表
            </button>
          </div>

          <nav v-if="showGroupPills" class="es-pills" aria-label="按分组筛选">
            <button
              v-for="opt in normalizedGroupOptions"
              :key="opt.value"
              type="button"
              class="es-pill"
              :class="{ active: groupFilter === opt.value }"
              @click="emit('update:groupFilter', opt.value)"
            >
              {{ opt.label }}
            </button>
          </nav>

          <div class="es-list">
            <div v-if="loading && !visibleItems.length" class="es-loading">
              <a-spin size="small" />
            </div>
            <a-empty
              v-else-if="!visibleItems.length"
              :image="Empty.PRESENTED_IMAGE_SIMPLE"
              :description="emptyText"
              class="es-empty"
            />
            <template v-else>
              <div v-for="grp in groupedItems" :key="grp.group || 'default'" class="es-group">
                <div v-if="grp.group" class="es-group-label">{{ grp.group }}</div>
                <button
                  v-for="item in grp.rows"
                  :key="item.id"
                  type="button"
                  class="es-row"
                  :class="{ active: item.id === activeId }"
                  @click="onPick(item.id)"
                >
                  <span class="es-row-left">
                    <span class="es-row-icon" aria-hidden="true">
                      <EntityGlyph :seed="item.group || item.id" :size="13" />
                    </span>
                    <span class="es-row-name">{{ item.name }}</span>
                    <span
                      v-if="item.statusTone && item.statusTone !== 'normal'"
                      class="es-row-dot"
                      :class="`tone-${item.statusTone}`"
                      :title="item.statusText"
                    />
                  </span>
                  <span class="es-row-right">
                    <span v-if="item.countText" class="es-row-count num">{{ item.countText }}</span>
                    <CheckOutlined v-if="item.id === activeId" class="es-row-check" />
                  </span>
                </button>
              </div>
            </template>
          </div>

          <div v-if="showPagination" class="es-pager">
            <AppPagination
              variant="simple"
              :page="page"
              :size="size"
              :total="effectiveTotal"
              :unit="unit"
              :empty="false"
              @update:page="emit('update:page', $event)"
              @update:size="emit('update:size', $event)"
            />
          </div>

          <footer v-if="$slots.footer || listLabel" class="es-foot">
            <button v-if="listLabel" type="button" class="es-foot-btn secondary" @click="onBackToList">
              <UnorderedListOutlined />{{ listLabel }}
            </button>
            <span v-else />
            <div class="es-foot-slot" @click="close">
              <slot name="footer" />
            </div>
          </footer>
        </div>
      </template>
    </a-popover>

    <button
      type="button"
      class="es-pin-btn"
      title="切换为左侧列表选择"
      aria-label="切换为左侧列表选择"
      @click="pinSidebar"
    >
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="3" y="4" width="18" height="16" rx="2" />
        <path d="M9 4v16" />
      </svg>
    </button>
  </div>

  <!-- 模式 B：固定左侧实体列表 -->
  <div v-else class="es-side">
    <div class="es-search-wrap es-side-head">
      <SearchOutlined class="es-search-icon" aria-hidden="true" />
      <a-input
        :value="effectiveKw"
        :placeholder="searchPlaceholder"
        :bordered="false"
        allow-clear
        class="es-search-input"
        @update:value="onKwInput"
      />
      <button
        type="button"
        class="es-pin-btn is-active"
        title="切换为顶部弹出选择"
        aria-label="切换为顶部弹出选择"
        @click="switchToPopover"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M9 4v16" />
        </svg>
      </button>
    </div>

    <nav v-if="showGroupPills" class="es-pills" aria-label="按分组筛选">
      <button
        v-for="opt in normalizedGroupOptions"
        :key="opt.value"
        type="button"
        class="es-pill"
        :class="{ active: groupFilter === opt.value }"
        @click="emit('update:groupFilter', opt.value)"
      >
        {{ opt.label }}
      </button>
    </nav>

    <div class="es-list es-side-list">
      <div v-if="loading && !visibleItems.length" class="es-loading">
        <a-spin size="small" />
      </div>
      <a-empty
        v-else-if="!visibleItems.length"
        :image="Empty.PRESENTED_IMAGE_SIMPLE"
        :description="emptyText"
        class="es-empty"
      />
      <template v-else>
        <div v-for="grp in groupedItems" :key="grp.group || 'default'" class="es-group">
          <div v-if="grp.group" class="es-group-label">{{ grp.group }}</div>
          <button
            v-for="item in grp.rows"
            :key="item.id"
            type="button"
            class="es-row es-side-row"
            :class="{ active: item.id === activeId }"
            @click="onPick(item.id)"
          >
            <span class="es-row-left">
              <span class="es-row-icon" aria-hidden="true">
                <EntityGlyph :seed="item.group || item.id" :size="13" />
              </span>
              <span class="es-row-name">{{ item.name }}</span>
              <span
                v-if="item.statusTone && item.statusTone !== 'normal'"
                class="es-row-dot"
                :class="`tone-${item.statusTone}`"
                :title="item.statusText"
              />
            </span>
            <span class="es-row-right">
              <span v-if="item.countText" class="es-row-count num">{{ item.countText }}</span>
            </span>
          </button>
        </div>
      </template>
    </div>

    <div v-if="showPagination" class="es-pager">
      <AppPagination
        variant="simple"
        :page="page"
        :size="size"
        :total="effectiveTotal"
        :unit="unit"
        :empty="false"
        @update:page="emit('update:page', $event)"
        @update:size="emit('update:size', $event)"
      />
    </div>

    <footer v-if="$slots.footer || listLabel" class="es-foot es-side-foot">
      <button v-if="listLabel" type="button" class="es-foot-btn secondary" @click="onBackToList">
        <UnorderedListOutlined />{{ listLabel }}
      </button>
      <div class="es-foot-slot">
        <slot name="footer" />
      </div>
    </footer>
  </div>
</template>

<style scoped>
.es-popover-mode {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
}
.es-trigger {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  max-width: 100%;
  padding: 2px 8px 2px 2px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  cursor: pointer;
  text-align: left;
  transition: background-color 0.16s ease;
}
.es-trigger:hover { background: var(--soft-chip-bg); }
.es-trigger:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.es-hero-icon {
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text);
}
.es-title-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--font-page);
  line-height: var(--line-page);
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-1);
}
.es-caret-box {
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 6px;
  display: grid;
  place-items: center;
  color: var(--text-3);
  background: var(--soft-chip-bg);
  transition: color 0.15s ease, background-color 0.15s ease;
}
.es-trigger:hover .es-caret-box { color: var(--text-1); }
.es-caret { font-size: 10px; transition: transform 0.16s ease; }
.es-caret.open { transform: rotate(180deg); }
.es-pin-btn {
  flex: none;
  width: 26px;
  height: 26px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-3);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: color 0.15s ease, background-color 0.15s ease, border-color 0.15s ease;
}
.es-pin-btn:hover { background: var(--soft-chip-bg); color: var(--text-1); }
.es-pin-btn.is-active { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.es-pin-btn:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }

.es-panel {
  width: 368px;
  max-width: calc(100vw - 24px);
  display: flex;
  flex-direction: column;
  background: var(--surface-panel);
  color: var(--text-1);
}
.es-side {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--surface-panel);
  color: var(--text-1);
}
.es-search-wrap {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px 12px;
  border-bottom: 1px solid var(--divider-subtle);
}
.es-search-icon { color: var(--text-3); font-size: 13px; flex: none; }
.es-search-input { flex: 1; min-width: 0; }
.es-mode-chip {
  flex: none;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--divider-subtle);
  border-radius: 6px;
  background: var(--soft-chip-bg);
  color: var(--text-2);
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}
.es-mode-chip:hover { color: var(--text-1); border-color: var(--brand); }
.es-pills {
  flex: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 3px 4px;
  padding: 6px 8px;
  border-bottom: 1px solid var(--divider-subtle);
}
.es-pill {
  flex: none;
  height: 23px;
  padding: 0 5px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.es-pill:hover { background: var(--soft-chip-bg); color: var(--text-1); }
.es-pill.active { background: var(--brand-chip-bg); color: var(--brand-chip-text); font-weight: 500; }
.es-list { max-height: 320px; overflow-y: auto; padding: 6px 8px; }
.es-side-list { flex: 1; min-height: 0; max-height: none; }
.es-loading { display: flex; justify-content: center; padding: 28px 0; }
.es-empty { margin: 20px 0; }
.es-group + .es-group { margin-top: 6px; }
.es-group-label { padding: 4px 8px 2px; font-size: 11px; font-weight: 500; color: var(--text-3); }
.es-row {
  width: 100%;
  height: 34px;
  padding: 0 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  cursor: pointer;
  text-align: left;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.es-row:hover { background: var(--soft-chip-bg); color: var(--text-1); }
.es-row.active { background: var(--brand-bg); color: var(--text-1); font-weight: 500; }
.es-row-left { display: inline-flex; align-items: center; gap: 8px; min-width: 0; }
.es-row-icon {
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  display: grid;
  place-items: center;
  background: var(--soft-chip-bg);
  color: var(--text-3);
}
.es-row.active .es-row-icon { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.es-row-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; }
.es-row-dot { flex: none; width: 6px; height: 6px; border-radius: 50%; background: var(--warning); }
.es-row-dot.tone-error { background: var(--error); }
.es-row-dot.tone-running { background: var(--brand); }
.es-row-right { flex: none; display: inline-flex; align-items: center; gap: 8px; }
.es-row-count { font-size: 12px; color: var(--text-3); }
.es-row-check { font-size: 12px; color: var(--brand-chip-text); }
.es-pager { flex: none; padding: 2px 10px; border-top: 1px solid var(--divider-subtle); }
.es-foot {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 8px;
  padding: 8px 10px;
  background: var(--surface-subtle);
  border-top: 1px solid var(--divider-subtle);
}
.es-foot-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  font-size: 12px;
  color: var(--text-2);
  cursor: pointer;
}
.es-foot-btn:hover { background: var(--soft-chip-bg); color: var(--text-1); }
.es-foot-slot { display: flex; align-items: center; gap: 6px; margin-left: auto; }
.es-foot-slot :deep(.ant-btn) { height: 26px; font-size: 12px; border-radius: 6px; padding-inline: 10px; }
</style>

<style>
.es-popover .ant-popover-inner {
  background: var(--surface-panel);
  border: var(--card-border);
  box-shadow: var(--overlay-shadow);
}
</style>
