<script setup lang="ts">
/** Complete ontology publications only; individual saves stay outside this page. */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useDebouncedRef } from '@/composables/useDebouncedRef';
import { useReadonly } from '@/composables/useReadonly';
import { currentApiContext, isApiError } from '@/api/http';
import { loadMyProfile } from '@/api/profile';
import { fetchCurrentRelease, fetchReleasePage, loadReleases, type ReleaseDto } from '@/api/releases';
import { publishFormalRelease } from '@/api/static';
import { useAppStore } from '@/stores/app';
import ReleaseBranchesPanel from './parts/ReleaseBranchesPanel.vue';
import ReleaseGatePanel from './parts/ReleaseGatePanel.vue';

const route = useRoute(), router = useRouter(), app = useAppStore();
const releaseTab = computed({
  get: () => (route.query.tab === 'branches' ? 'branches' : 'history'),
  set: (value: string) => {
    void router.replace({ query: { ...route.query, tab: value === 'branches' ? 'branches' : undefined } });
  },
});
const contextKey = () => JSON.stringify(currentApiContext());
const { readonly, reason } = useReadonly();
const search = ref(''), keyword = useDebouncedRef(search);
const tableBox = ref<HTMLElement | null>(null);
const branchesRef = ref<InstanceType<typeof ReleaseBranchesPanel> | null>(null);
const pq = usePagedQuery({
  defaultSize: 20, filters: [keyword],
  adaptive: { container: tableBox, rowHeight: 44, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 48, min: 5, max: 50 },
});
const records = ref<ReleaseDto[]>([]), total = ref(0), current = ref<string | null>(null);
const loading = ref(false), error = ref('');
const mayPublish = ref(false), publishOpen = ref(false), note = ref(''), publishing = ref(false);
const publishGate = ref<InstanceType<typeof ReleaseGatePanel> | null>(null);
const issues = ref<{ section: string; id: string; message: string }[]>([]);
let disposed = false, sequence = 0, profileSequence = 0, publishSequence = 0;
let request: AbortController | undefined;
const readKey = () => JSON.stringify([contextKey(), pq.page.value, pq.size.value, keyword.value]);
async function reload() {
  const seq = ++sequence, key = readKey();
  request?.abort(); request = new AbortController();
  loading.value = true; error.value = '';
  try {
    const page = await fetchReleasePage({ page: pq.page.value, size: pq.size.value, kw: keyword.value || undefined }, request.signal);
    if (disposed || seq !== sequence || key !== readKey()) return;
    records.value = page.items; total.value = page.total; current.value = page.current;
    if (page.page !== pq.page.value) pq.page.value = page.page;
  } catch (cause) {
    if (!disposed && seq === sequence && key === readKey() && (cause as Error).name !== 'AbortError') {
      records.value = []; total.value = 0;
      error.value = cause instanceof Error ? cause.message : '发布记录加载失败';
    }
  } finally { if (!disposed && seq === sequence) loading.value = false; }
}
watch(contextKey, async (key) => {
  ++sequence; request?.abort(); records.value = []; total.value = 0; current.value = null; error.value = '';
  ++publishSequence; publishing.value = false; publishOpen.value = false; note.value = ''; issues.value = [];
  const seq = ++profileSequence; mayPublish.value = false;
  try {
    const profile = await loadMyProfile();
    if (!disposed && seq === profileSequence && key === contextKey()) mayPublish.value = profile?.capabilities.publish === true;
  } catch { /* The list remains readable; publishing requires a confirmed capability. */ }
}, { immediate: true, flush: 'sync' });
watch([contextKey, keyword, pq.page, pq.size], (next, previous) => {
  if (previous && next[0] === previous[0] && next[1] !== previous[1] && pq.page.value !== 1) return;
  void reload();
}, { immediate: true });
onBeforeUnmount(() => { disposed = true; ++sequence; ++profileSequence; ++publishSequence; request?.abort(); });

const publishDisabled = computed(() => readonly.value || !mayPublish.value || publishing.value);
function openPublish() {
  if (publishDisabled.value) return;
  note.value = ''; issues.value = []; publishOpen.value = true;
}
watch([()=>route.query.gateFormal, mayPublish], ([requested, allowed])=>{
  if(requested==='1' && allowed && !publishOpen.value)openPublish();
},{immediate:true});
async function publish() {
  const lockVersion = publishGate.value?.lockVersion;
  if (!publishOpen.value || publishDisabled.value || !publishGate.value?.canProceed || lockVersion === undefined) return;
  const seq = ++publishSequence, key = contextKey();
  const valid = () => !disposed && seq === publishSequence && key === contextKey();
  publishing.value = true; issues.value = [];
  try {
    const result = await publishFormalRelease(lockVersion, note.value.trim());
    if (!valid()) return;
    app.ontologyVersion = result.ver;
    publishOpen.value = false;
    message.success('本体已发布为 ' + result.ver);
    try {
      const [version] = await Promise.all([fetchCurrentRelease(), loadReleases()]);
      if (!valid()) return;
      if (version.current) app.ontologyVersion = version.current;
      app.ontologyNextVersion = version.next;
      app.ontologyPublishedAt = version.formalRelease?.publishedAt ?? '';
      if (pq.page.value !== 1) await router.replace({ query: { ...route.query, page: undefined } });
      else await reload();
    } catch (cause) {
      if (valid()) message.warning('本体已发布，记录刷新失败：' + (cause instanceof Error ? cause.message : '请刷新页面'));
    }
  } catch (cause) {
    if (!valid()) return;
    if (isApiError(cause) && cause.code === 'FORMAL_RELEASE_BLOCKED') {
      const details = cause.details as { issues?: typeof issues.value } | null;
      if (Array.isArray(details?.issues)) issues.value = details.issues;
    }
    if (isApiError(cause) && cause.status === 409) void publishGate.value?.refresh();
    message.error(cause instanceof Error ? cause.message : '本体发布失败');
  } finally { if (valid()) publishing.value = false; }
}
function viewVersion(release: ReleaseDto) {
  void router.push({ path: '/build/ontology/overview', query: { ontology: currentApiContext().ontologyId, ver: release.ver } });
}
const columns = [
  { title: '版本', key: 'version', width: 240 },
  { title: '发布说明', key: 'note', ellipsis: true },
  { title: '发布人', dataIndex: 'by', key: 'by', width: 140, ellipsis: true },
  { title: '发布时间', dataIndex: 'publishedAt', key: 'publishedAt', width: 180 },
  { title: '操作', key: 'action', width: 100 },
];
</script>

<template>
  <section class="panel release-history">
    <header class="release-head">
      <nav class="release-tabs" role="tablist" aria-label="变更与发布视图">
        <button
          type="button"
          role="tab"
          class="release-tab"
          :class="{ active: releaseTab === 'history' }"
          :aria-selected="releaseTab === 'history'"
          @click="releaseTab = 'history'"
        >
          发布记录
        </button>
        <button
          type="button"
          role="tab"
          class="release-tab"
          :class="{ active: releaseTab === 'branches' }"
          :aria-selected="releaseTab === 'branches'"
          @click="releaseTab = 'branches'"
        >
          定义分支
        </button>
      </nav>
      <div v-if="releaseTab === 'history'" class="release-tools">
        <a-input-search v-model:value="search" allow-clear placeholder="搜索版本或发布说明" aria-label="搜索版本或发布说明" />
        <a-button :loading="loading" @click="reload">刷新</a-button>
        <a-tooltip :title="readonly ? reason : !mayPublish ? '当前账号没有发布权限' : ''">
          <a-button type="primary" :disabled="publishDisabled" @click="openPublish">发布本体</a-button>
        </a-tooltip>
      </div>
      <div v-else class="release-tools">
        <a-button :loading="Boolean(branchesRef?.loading)" @click="branchesRef?.load()">刷新</a-button>
        <a-button type="primary" :disabled="!branchesRef?.canCreate" @click="branchesRef?.openCreate()">创建分支</a-button>
      </div>
    </header>

    <template v-if="releaseTab === 'history'">
      <a-alert v-if="error" type="error" show-icon :message="error" class="release-error">
        <template #action><a-button size="small" @click="reload">重试</a-button></template>
      </a-alert>
      <div ref="tableBox" class="release-table paged-scroll">
        <a-table row-key="ver" size="small" :columns="columns" :data-source="records" :pagination="false"
          :loading="loading" :scroll="{ x: 860 }" table-layout="fixed"
          :locale="{ emptyText: error ? '发布记录暂不可用' : keyword ? '没有符合条件的发布记录' : '暂无本体发布记录' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'version'" class="release-version">
              <span class="num release-ver">{{ record.ver }}</span>
              <span v-if="record.ver === current" class="release-current-pill">当前发布</span>
            </span>
            <span v-else-if="column.key === 'note'" class="c-2" :title="record.note">{{ record.note || '—' }}</span>
            <span v-else-if="column.key === 'by'" class="c-2" :title="record.by">{{ record.by || '—' }}</span>
            <span v-else-if="column.key === 'publishedAt'" class="num c-2">{{ record.publishedAt || '—' }}</span>
            <a-button v-else-if="column.key === 'action'" type="link" size="small" class="release-action-btn" @click="viewVersion(record)">查看本体</a-button>
          </template>
        </a-table>
      </div>
      <footer class="release-footer">
        <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" v-model:mode="pq.mode.value"
          :total="total" :empty="false" />
      </footer>
    </template>
    <ReleaseBranchesPanel v-else ref="branchesRef" />
  </section>
  <a-modal :open="publishOpen" centered title="发布本体" ok-text="发布" :width="'min(620px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :confirm-loading="publishing"
    :ok-button-props="{ disabled: publishDisabled || !publishGate?.canProceed }"
    :closable="!publishing" :mask-closable="!publishing" :keyboard="!publishing" :cancel-button-props="{ disabled: publishing }"
    @cancel="!publishing && (publishOpen = false)" @ok="publish">
    <ReleaseGatePanel v-if="publishOpen" ref="publishGate" :disabled="publishDisabled" />
    <a-form layout="vertical" :disabled="publishing">
      <a-form-item label="发布说明"><a-textarea v-model:value="note" :rows="3" :maxlength="500" placeholder="填写本次本体发布的内容（可选）" /></a-form-item>
    </a-form>
    <a-alert v-if="issues.length" type="error" show-icon message="发布校验未通过">
      <template #description><div v-for="(issue, i) in issues" :key="i">{{ issue.section }} · {{ issue.id }}：{{ issue.message }}</div></template>
    </a-alert>
  </a-modal>
</template>

<style scoped>
.release-history { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.release-head {
  flex: none;
  min-height: 48px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  border-bottom: 1px solid var(--divider-subtle);
}
.release-tabs { display: flex; align-items: stretch; gap: 24px; min-width: 0; }
.release-tab {
  position: relative;
  flex: none;
  height: 48px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  display: inline-flex;
  align-items: center;
  font: inherit;
  font-size: var(--font-body);
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.15s ease;
}
.release-tab:hover { color: var(--text-1); }
.release-tab.active { color: var(--text-1); font-weight: 600; }
.release-tab.active::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--brand);
}
.release-tab:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.release-tools { display: flex; align-items: center; gap: 8px; padding: 8px 0; margin-left: auto; min-width: 0; }
.release-tools :deep(.ant-input-search) { width: 240px; }
.release-tools :deep(.ant-btn) { height: 32px; padding-inline: 14px; border-radius: 7px; font-size: 13px; }
.release-tools :deep(.ant-input-affix-wrapper) { height: 32px !important; border-radius: 7px !important; }
.release-tools :deep(.ant-input-search .ant-input-affix-wrapper) { border-start-end-radius: 0 !important; border-end-end-radius: 0 !important; }
.release-tools :deep(.ant-input-search .ant-input-search-button) { height: 32px; padding-inline: 10px; border-start-start-radius: 0 !important; border-end-start-radius: 0 !important; }
.release-error { flex: none; margin: 12px 24px 0; }
.release-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.release-table :deep(.ant-table-thead > tr > th) { padding: 10px 16px; }
.release-table :deep(.ant-table-tbody > tr > td) { padding: 11px 16px; font-size: var(--font-body); }
.release-table :deep(.ant-table-thead > tr > th:first-child),
.release-table :deep(.ant-table-tbody > tr > td:first-child) { padding-left: 24px; }
.release-table :deep(.ant-table-thead > tr > th:last-child),
.release-table :deep(.ant-table-tbody > tr > td:last-child) { padding-right: 24px; }
.release-version { display: inline-flex; align-items: center; gap: 8px; min-width: 0; }
.release-ver { color: var(--text-1); font-weight: 500; }
.release-current-pill {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border-radius: 999px;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text);
  font-size: var(--font-caption);
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
}
.release-action-btn { padding: 0; height: auto; font-size: var(--font-body); line-height: inherit; }
.release-footer { flex: none; padding: 6px 24px; border-top: 1px solid var(--divider-subtle); }
@media (max-width: 900px) {
  .release-head { padding: 0 16px; }
  .release-tools { flex: 1 1 100%; flex-wrap: wrap; }
  .release-tools :deep(.ant-input-search) { width: auto; min-width: 200px; flex: 1; }
  .release-error { margin: 12px 16px 0; }
  .release-table :deep(.ant-table-thead > tr > th:first-child),
  .release-table :deep(.ant-table-tbody > tr > td:first-child) { padding-left: 16px; }
  .release-table :deep(.ant-table-thead > tr > th:last-child),
  .release-table :deep(.ant-table-tbody > tr > td:last-child) { padding-right: 16px; }
  .release-footer { padding: 6px 16px; }
}
</style>
