<script setup lang="ts">
/** 顶栏版本号：点开选历史发布版本（只读查看，URL ?ver=）。 */
import { computed, ref } from 'vue';
import { DownOutlined } from '@ant-design/icons-vue';
import { useAppStore } from '@/stores/app';
import { useVersion } from '@/composables/useVersion';
import { RELEASES } from '@/api/releases';

const app = useAppStore();
const { view, exit } = useVersion();
const visible = ref(false);
const shown = () => app.viewVersion ?? RELEASES[0]?.ver ?? '未发布';
const hasDraft = computed(() => app.viewMode !== 'history' && RELEASES.length > 0 && app.ontologyVersion !== RELEASES[0]?.ver);
function pick(v: string) { visible.value = false; view(v); }
function backToCurrent() { visible.value = false; exit(); }
</script>

<template>
  <a-popover v-model:open="visible" trigger="click" placement="bottomRight">
    <template #content>
      <div class="vp">
        <div class="vp-head">
          <div class="vp-head-main">
            <span class="fw-600 c-1">发布记录</span>
            <span v-if="app.viewMode === 'history'" class="t-12 c-warning">历史只读</span>
            <span v-else-if="hasDraft" class="t-12 c-warning">有未发布更改</span>
            <span v-else-if="RELEASES.length" class="t-12 c-3">最新正式发布</span>
          </div>
          <a-button v-if="app.viewMode === 'history'" size="small" type="link" @click="backToCurrent">返回当前</a-button>
        </div>
        <div v-if="!RELEASES.length" class="vp-empty t-12 c-3">暂无发布记录</div>
        <ul class="vp-list">
          <li v-for="r in RELEASES" :key="r.ver" class="vp-item">
            <button
              type="button"
              class="vp-btn"
              :class="{ on: r.ver === shown() }"
              :title="r.note"
              :aria-current="r.ver === shown() ? 'true' : undefined"
              @click="pick(r.ver)"
            >
              <span class="num fw-600 c-1">{{ r.ver }}</span>
              <a-tag v-if="r.ver === RELEASES[0]?.ver" class="vp-tag">最新</a-tag>
              <span class="vp-sp" />
              <span class="vp-by c-2">{{ r.by }}</span>
              <span class="num vp-at c-3">{{ r.publishedAt }}</span>
            </button>
          </li>
        </ul>
      </div>
    </template>
    <button
      type="button"
      class="vp-trigger t-12 num"
      :class="app.viewMode === 'history' ? 'is-history' : hasDraft ? 'is-draft' : !RELEASES.length ? 'is-unpublished' : ''"
      :title="`当前版本：${shown()}${app.viewMode === 'history' ? '（历史只读）' : hasDraft ? '（有未发布更改）' : ''}`"
      aria-label="切换查看本体发布版本"
    >
      <span class="vp-dot" aria-hidden="true" />
      <span class="vp-ver">{{ shown() }}</span>
      <span v-if="app.viewMode === 'history'" class="vp-suffix">历史</span>
      <span v-else-if="hasDraft" class="vp-suffix">有更改</span>
      <DownOutlined class="vp-caret" />
    </button>
  </a-popover>
</template>

<style scoped>
.vp-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 8px;
  border: var(--border);
  border-radius: 4px;
  background: var(--g2);
  color: var(--g9);
  font: inherit;
  font-size: var(--fs-12);
  cursor: pointer;
  white-space: nowrap;
}
.vp-trigger:hover { background: var(--g3); color: var(--g10); }
.vp-trigger:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.vp-trigger.is-history,
.vp-trigger.is-draft { color: var(--warning); }
.vp-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; background: var(--success); }
.vp-trigger.is-history .vp-dot,
.vp-trigger.is-draft .vp-dot { background: var(--warning); }
.vp-trigger.is-unpublished .vp-dot { background: var(--g7); }
.vp-ver { max-width: 108px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.vp-suffix { font-size: var(--fs-12); }
.vp { width: 360px; max-width: calc(100vw - 32px); }
.vp-empty { padding: 16px 0; text-align: center; }
.vp-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-bottom: 8px; border-bottom: var(--border); }
.vp-head-main { display: flex; align-items: center; gap: 8px; }
.vp-list {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: min(360px, max(0px, calc(100dvh - var(--topbar-h) - 80px)));
  overflow-y: auto;
  overscroll-behavior-y: contain;
}
.vp-item { border-bottom: var(--border); }
.vp-btn { width: 100%; display: flex; align-items: center; gap: 8px; padding: 8px; border: 0; background: transparent; cursor: pointer; text-align: left; font: inherit; color: var(--g9); }
.vp-btn:hover { background: var(--g3); }
.vp-btn.on { background: var(--brand-bg); }
.vp-btn:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.vp-tag { margin: 0; }
.vp-sp { flex: 1; }
.vp-by { flex: none; white-space: nowrap; }
.vp-at { flex: none; white-space: nowrap; }
.vp-caret { color: var(--g8); font-size: var(--fs-12); }
</style>
