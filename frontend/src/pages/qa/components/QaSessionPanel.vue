<script setup lang="ts">
/**
 * 智能助手左栏：按工作台可用高度自动分页，支持固定条数；快捷入口依次排列，小窗口整栏滚动。
 * 翻页、搜索、筛选写在 URL：?sessPage=2&sessQ=库存&sessRange=7d
 * 悬停会话显示“…”菜单：重命名（行内编辑）、删除（Popconfirm 二次确认）。
 * “常用问题 · 管理”打开本页抽屉（?panel=favorites）。
 */
import { computed, ref, watch, nextTick, onBeforeUnmount } from 'vue';
import { message } from 'ant-design-vue';
import { PlusOutlined, SearchOutlined, EllipsisOutlined, FilterOutlined, DownOutlined } from '@ant-design/icons-vue';
import { QA_TODAY, QA_FAVORITES } from '@/mock';
import type { QaSession } from '@/mock/qa';
import { useQaSession, errText } from '../useQaSession';
import { qaFallBackIfDown } from '../qaFallback';
import * as qaApi from '@/api/qa';
import { currentApiContext } from '@/api/http';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { useQueryParam, useQueryPage } from '../useQueryParam';
import { useReadonly } from '@/composables/useReadonly';
import { usePreview } from '@/composables/usePreview';
import { useScopeCaliber } from '../qaScope';

const { readonly, reason } = useReadonly();

const emit = defineEmits<{ (e: 'panel', v: 'favorites'): void }>();
const panelEl = ref<HTMLElement>();
const allocatedEl = computed(() => panelEl.value?.parentElement);
const paging = useAdaptivePageSize({
  container: allocatedEl, rowHeight: 38, min: 4, max: 50,
  reserve: () => {
    const panel = panelEl.value;
    if (!panel) return 320;
    const style = getComputedStyle(panel);
    let reserved = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom) + 2;
    for (const child of panel.children) {
      if (child.classList.contains('qa-ss-list')) continue;
      const css = getComputedStyle(child);
      reserved += child.getBoundingClientRect().height + parseFloat(css.marginTop) + parseFloat(css.marginBottom);
    }
    // Reserve the same pager space while loading, before its count has arrived.
    // Account for date-group headers inside .qa-ss-list so the session panel stays unscrollable.
    reserved += 160;
    if (!panel.querySelector('.qa-ss-pager')) reserved += 42;
    return reserved;
  },
  observe: () => [...(panelEl.value?.children ?? [])].filter(child => !child.classList.contains('qa-ss-list')),
  onSizeChange: () => { page.value = 1; },
});
const pageSize = paging.size;
const { sessions: mockList, activeId: active, newSession, real, live, detail, listTick, favTick, newSessionReal, creating, loading, updatingScope } = useQaSession();
/* 自动和手动条数都进入真实列表请求；不按已返回行数反推容器容量。 */
const contextKey = () => { const c = currentApiContext(); return JSON.stringify([c.ontologyId, c.demoAs, c.ver, c.previewAs]); };
const filterKey = () => JSON.stringify([contextKey(), kw.value.trim(), range.value]);
const listKey = () => JSON.stringify([filterKey(), page.value, pageSize.value]);
const srv = ref({ items: [] as QaSession[], total: 0, filter: '', key: '' });
const list = computed<QaSession[]>({ get: () => (live.value ? (srv.value.key === listKey() ? srv.value.items : []) : mockList.value), set: (v) => { mockList.value = v; } });
function requestContext() {
  const c = currentApiContext();
  return { headers: { 'X-Demo-As': c.demoAs ?? '', 'X-Ontology-Id': c.ontologyId ?? '' }, readonlyParams: false, query: { ver: c.ver, previewAs: c.previewAs } };
}
const favTop = ref<string[]>(live.value ? [] : QA_FAVORITES);
// 仅显式 mock 模式使用原演示快捷入口。
watch(live, (on) => { if (!on) favTop.value = QA_FAVORITES; });
const readErr = (what: string) => (e: unknown) => { if (!qaFallBackIfDown(e)) message.error(`${what}加载失败：${errText(e)}`); };
const editing = ref('');
const draft = ref('');
const menuId = ref('');
const delId = ref('');
const editInput = ref<{ focus: () => void }[]>([]);
async function onMenu(id: string, key: string) {
  menuId.value = '';
  const s = list.value.find((x) => x.id === id); if (!s) return;
  if (key === 'rename') { editing.value = id; draft.value = s.title; await nextTick(); editInput.value[0]?.focus(); }
  else delId.value = id;
}
async function saveRename() {
  const id = editing.value;
  const s = list.value.find((x) => x.id === id);
  editing.value = '';
  if (!s || !draft.value.trim() || draft.value.trim() === s.title) return;
  if (!real) { s.title = draft.value.trim(); return; }
  const key = contextKey();
  try {
    const d = await qaApi.patchSession(id, { title: draft.value.trim() }, requestContext());
    if (key !== contextKey() || disposed) return;
    s.title = d.title;
    if (detail.value?.id === id) detail.value.title = d.title;
  } catch (e) { if (key === contextKey() && !disposed) message.error(`重命名失败：${errText(e)}`); }
}
async function doDelete(id: string) {
  delId.value = '';
  if (real) {
    const key = contextKey();
    try { await qaApi.deleteSession(id, requestContext()); } catch (e) { if (key === contextKey() && !disposed) message.error(`删除失败：${errText(e)}`); return; }
    if (key !== contextKey() || disposed) return;
    message.success('会话已删除');
    await load();
    if (key !== contextKey() || disposed) return;
    if (active.value === id) {
      active.value = srv.value.items[0]?.id ?? '';
      // 删的是最后一个会话：清掉屏上的旧对话，回到空状态
      if (!active.value) detail.value = null;
    }
    return;
  }
  list.value = list.value.filter((x) => x.id !== id);
  if (active.value === id) active.value = list.value[0]?.id ?? '';
  message.success('会话已删除');
}
const sc = useScopeCaliber();
const pvScope = usePreview().scopeOf;
async function onNew() {
  if (readonly.value || (real && (creating.value || loading.value || updatingScope.value))) return;
  kw.value = ''; range.value = 'all'; page.value = 1;
  // 新会话沿用当前会话的范围口径；没有就用默认范围 / 第一个口径（后台口径目前只收 不含税/含税，见 handoff）
  if (real) await newSessionReal(detail.value?.scope || sc.defaultScope(pvScope), detail.value?.caliber || (sc.caliberOpts.value[0]?.value ?? ''));
  else newSession();
}
function select(id: string) { if (editing.value !== id) active.value = id; }
const pageModel = computed({ get: () => current.value, set: (p: number) => { page.value = p; } });
const kw = useQueryParam('sessQ');
const range = useQueryParam('sessRange', 'all');
const page = useQueryPage('sessPage');
const RANGES = [
  { value: 'all', label: '全部时间' },
  { value: 'today', label: '今天' },
  { value: '7d', label: '近 7 天' },
  { value: '30d', label: '近 30 天' },
];
const daysAgo = (date: string) => Math.round((Date.parse(QA_TODAY) - Date.parse(date)) / 86400000);
const filtered = computed(() => {
  const k = kw.value.trim();
  const limit = range.value === 'today' ? 0 : range.value === '7d' ? 6 : range.value === '30d' ? 29 : Infinity;
  return list.value.filter((s) => (!k || s.title.includes(k)) && daysAgo(s.date) <= limit);
});
const total = computed(() => (live.value ? (srv.value.filter === filterKey() ? srv.value.total : 0) : filtered.value.length));
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));
const current = computed(() => Math.min(page.value, pageCount.value));
const rows = computed(() => (live.value ? list.value : filtered.value.slice((current.value - 1) * pageSize.value, current.value * pageSize.value)));
let reqSeq = 0;
let shortcutSeq = 0;
let disposed = false;
async function load() {
  const my = ++reqSeq;
  if (!live.value) return;
  const key = listKey(), filter = filterKey(), selected = active.value;
  const query = { q: kw.value.trim() || undefined, range: range.value, page: page.value, size: pageSize.value };
  const valid = () => !disposed && live.value && my === reqSeq && key === listKey();
  try {
    const r = await qaApi.listSessions(query, requestContext());
    if (!valid()) return;
    srv.value = { items: r.items, total: r.total, filter, key };
    // 删除末页或总数改变时收敛；不以旧页响应覆盖用户随后选中的会话。
    const last = Math.max(1, Math.ceil(r.total / query.size));
    if (query.page > last) { page.value = last; return; }
    if (!creating.value && !selected && active.value === selected && r.items.length) active.value = r.items[0].id;
  } catch (e) { if (valid()) { srv.value = { ...srv.value, items: [], key }; readErr('会话列表')(e); } }
}
async function loadShortcuts() {
  const my = ++shortcutSeq, key = contextKey();
  favTop.value = [];
  if (!live.value) return;
  const options = requestContext();
  const results = await Promise.allSettled([
    qaApi.listFavorites({ page: 1, size: 3 }, options),
  ]);
  if (disposed || my !== shortcutSeq || key !== contextKey() || !live.value) return;
  if (results[0].status === 'fulfilled') favTop.value = results[0].value.items.map((x) => x.question);
  else readErr('常用问题')(results[0].reason);
}
if (real) {
  watch([contextKey, live, kw, range, page, pageSize, listTick], load, { immediate: true });
  watch([contextKey, live, favTick], loadShortcuts, { immediate: true });
}
onBeforeUnmount(() => { disposed = true; ++reqSeq; ++shortcutSeq; });
const dateString = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const todayString = () => (real ? dateString(new Date()) : QA_TODAY);
const dayLabel = (date: string) => {
  const today = todayString();
  if (date === today) return '今天';
  const yesterday = new Date(`${today}T00:00:00`);
  yesterday.setDate(yesterday.getDate() - 1);
  if (date === dateString(yesterday)) return '昨天';
  return date.slice(5);
};
const groups = computed(() => {
  const out: { label: string; items: QaSession[] }[] = [];
  for (const s of rows.value) {
    const label = dayLabel(s.date);
    const last = out[out.length - 1];
    if (last?.label === label) last.items.push(s);
    else out.push({ label, items: [s] });
  }
  return out;
});
const rangeLabel = computed(() => RANGES.find((item) => item.value === range.value)?.label ?? '全部时间');
const onRange = ({ key }: { key: string | number }) => { range.value = String(key); };
// 改关键词或时间范围后回到第 1 页
watch([kw, range], () => { if (page.value !== 1) page.value = 1; });
</script>

<template>
  <section ref="panelEl" class="panel qa-sessions">
    <a-tooltip :title="reason">
      <a-button block type="primary" class="qa-ss-new" :disabled="readonly || (real && (loading || updatingScope))" :loading="creating" @click="onNew">
        <template #icon><PlusOutlined /></template>新建会话
      </a-button>
    </a-tooltip>
    <a-input class="qa-ss-search" :value="kw" placeholder="搜索会话" allow-clear @change="(e: Event) => (kw = (e.target as HTMLInputElement).value)">
      <template #prefix><SearchOutlined class="c-3" /></template>
    </a-input>
    <div class="qa-ss-head">
      <span class="qa-ss-heading">历史会话<em v-if="total && pageCount <= 1" class="qa-ss-count">{{ total }}</em></span>
      <a-dropdown :trigger="['click']" placement="bottomRight">
        <button type="button" class="qa-ss-range" :aria-label="`时间范围：${rangeLabel}`">
          <FilterOutlined /> {{ rangeLabel }}<DownOutlined class="qa-ss-caret" />
        </button>
        <template #overlay>
          <a-menu :selected-keys="[range]" @click="onRange">
            <a-menu-item v-for="r in RANGES" :key="r.value">{{ r.label }}</a-menu-item>
          </a-menu>
        </template>
      </a-dropdown>
    </div>
    <div class="qa-ss-list">
      <template v-for="g in groups" :key="g.label">
        <div class="qa-ss-day">{{ g.label }}</div>
        <div v-for="s in g.items" :key="s.id" class="qa-ss-item"
          :class="{ on: s.id === active, hold: menuId === s.id || delId === s.id, edit: editing === s.id }">
          <a-input v-if="editing === s.id" ref="editInput" v-model:value="draft" size="small" class="qa-ss-edit"
            @press-enter="saveRename" @blur="saveRename" @keydown.esc="editing = ''" />
          <template v-else>
            <button type="button" class="qa-ss-trigger" :title="s.title" :aria-current="s.id === active ? 'true' : undefined" @click="select(s.id)">
              <span class="qa-ss-title">{{ s.title }}</span>
            </button>
            <a-popconfirm :open="delId === s.id" title="删除这个会话？" description="删除后不可恢复。"
              ok-text="删除" cancel-text="取消" :ok-button-props="{ danger: true }" placement="right"
              @confirm="doDelete(s.id)" @cancel="delId = ''" @open-change="(v: boolean) => { if (!v) delId = ''; }">
              <a-dropdown :trigger="['click']" :open="menuId === s.id" @open-change="(v: boolean) => (menuId = v ? s.id : '')">
                <a-button type="text" size="small" class="qa-ss-more" title="更多" :aria-label="`${s.title}的更多操作`" @click.stop><EllipsisOutlined /></a-button>
                <template #overlay>
                  <a-menu @click="({ key }: { key: string }) => onMenu(s.id, key)">
                    <a-menu-item key="rename">重命名</a-menu-item>
                    <a-menu-item key="delete" danger>删除</a-menu-item>
                  </a-menu>
                </template>
              </a-dropdown>
            </a-popconfirm>
          </template>
        </div>
      </template>
      <div v-if="!rows.length" class="qa-ss-empty">没有匹配的会话</div>
    </div>
    <div v-if="total && pageCount > 1" class="qa-ss-pager">
      <AppPagination v-model:page="pageModel" variant="simple" :total="total" :size="pageSize" unit="个会话" :empty="false" />
    </div>
    <div v-if="favTop.length" class="qa-ss-bottom">
      <div class="qa-ss-fav-head">常用问题<button type="button" class="ui-text-btn" @click="emit('panel', 'favorites')">管理</button></div>
      <div v-for="s in favTop" :key="s" class="qa-ss-item" :title="s"><span class="qa-ss-title">{{ s }}</span></div>
    </div>
  </section>
</template>

<style scoped>
.qa-sessions { width: 280px; align-self: stretch; flex: none; min-height: 0; padding: 16px 12px 12px; overflow: hidden; border-radius: var(--radius); }
.qa-sessions > *:not(.qa-ss-list) { flex-shrink: 0; }
.qa-ss-new { height: 36px; border-radius: 6px; font-weight: var(--fw-strong); box-shadow: none; }
.qa-ss-search { height: 32px; margin: 10px 0 0; border-color: transparent; border-radius: 6px; background: var(--g4); box-shadow: none; }
.qa-ss-search:hover { border-color: transparent; background: var(--g5); }
.qa-ss-search.ant-input-affix-wrapper-focused { border-color: var(--brand); background: var(--g1); box-shadow: none; }
.qa-ss-search :deep(.ant-input) { background: transparent; }
.qa-ss-search :deep(.ant-input::placeholder) { color: var(--g9); }
.qa-ss-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 12px 8px 4px; }
.qa-ss-heading { color: var(--g9); font-size: var(--fs-12); font-weight: var(--fw-strong); letter-spacing: 0.02em; }
.qa-ss-count { display: inline-flex; align-items: center; justify-content: center; min-width: 18px; height: 18px; margin-left: 6px; padding: 0 5px; border-radius: 9px; background: var(--g4); color: var(--g9); font-size: var(--fs-12); font-style: normal; font-weight: var(--fw-regular); font-variant-numeric: tabular-nums; }
.qa-ss-range { display: inline-flex; align-items: center; gap: 4px; height: 24px; padding: 0 6px; border: 0; border-radius: 4px; background: transparent; color: var(--g9); font-size: var(--fs-12); cursor: pointer; white-space: nowrap; }
.qa-ss-range:hover { background: var(--g4); color: var(--g10); }
.qa-ss-caret { font-size: var(--fs-12); opacity: 0.7; }
.qa-ss-list { flex: 1; min-width: 0; min-height: 0; overflow-y: auto; }
.qa-ss-day { padding: 10px 10px 4px; color: var(--g9); font-size: var(--fs-12); line-height: 18px; }
.qa-ss-day:first-child { padding-top: 6px; }
.qa-ss-item { position: relative; display: flex; align-items: center; gap: 8px; min-height: 40px; padding: 9px 8px 9px 16px; border-radius: var(--radius); color: var(--g9); transition: background 0.15s ease, color 0.15s ease; }
.qa-ss-item:hover { background: var(--g4); color: var(--g10); }
.qa-ss-item.on { background: var(--brand-bg); color: var(--g10); font-weight: var(--fw-strong); }
.qa-ss-item.on::before { content: ""; position: absolute; left: 7px; top: 50%; width: 4px; height: 4px; margin-top: -2px; border-radius: 50%; background: var(--brand); }
.qa-ss-trigger { flex: 1; min-width: 0; min-height: 20px; display: flex; align-items: center; padding: 0; border: 0; background: transparent; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.qa-ss-trigger:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: 4px; }
.qa-ss-title { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.qa-ss-item.edit { padding: 2px 4px; }
.qa-ss-edit { min-width: 0; }
.qa-ss-more { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; padding: 0; border-radius: 4px; color: var(--g9); opacity: 0; pointer-events: none; }
.qa-ss-item:hover .qa-ss-more, .qa-ss-item.on .qa-ss-more, .qa-ss-item.hold .qa-ss-more, .qa-ss-item:focus-within .qa-ss-more { opacity: 1; pointer-events: auto; }
.qa-ss-empty { padding: 28px 8px; color: var(--g9); font-size: var(--fs-12); text-align: center; }
.qa-ss-pager { padding: 8px 4px 0; }
.qa-ss-pager :deep(.pg) { min-height: 30px; gap: 2px; }
.qa-ss-pager :deep(.pg > .t-12) { color: var(--g9); }
.qa-ss-fav-head { display: flex; align-items: center; justify-content: space-between; padding: 4px 8px 4px; color: var(--g9); font-size: var(--fs-12); }
.qa-ss-fav-head a, .qa-ss-fav-head .ui-text-btn { color: var(--brand); font-size: var(--fs-12); }
.qa-ss-bottom { margin-top: 8px; border-top: 1px solid var(--g4); padding-top: 4px; }
@media (min-width: 2200px) { .qa-sessions { width: 300px; } }
@media (max-width: 1200px) { .qa-sessions { width: 236px; } }
</style>
