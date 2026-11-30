<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { CloudDownloadOutlined, ReloadOutlined } from '@ant-design/icons-vue';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import { humanCheckText, declaredEditText, type ActionReview } from './actionReview';

defineOptions({ inheritAttrs: false });

interface PrefetchCardDto {
  alias: string;
  title: string;
  ok: boolean;
  degraded?: boolean;
  protocol?: string;
  fetchedAt?: string;
  errorMessage?: string;
  fields?: { label: string; value: unknown; unit?: string }[];
  raw?: unknown;
}

interface ActionPrefetchResult {
  cards?: PrefetchCardDto[];
}

interface ActionReviewProps extends ActionReview {
  typeId?: string;
  objKind?: string;
  objId?: string;
  status?: string;
  params?: string | Record<string, unknown>;
  prefetchEnrichments?: unknown[];
  showPrefetch?: boolean;
}

const props = defineProps<ActionReviewProps>();
const actionTypeApi = apiClient('action');

const PENDING_STATUSES = new Set(['待确认', '审批中', 'waiting_confirmation', 'waiting_approval']);
const shouldCheckPrefetch = computed(() => {
  if (!actionTypeApi.isReal() || !props.typeId) return false;
  if (props.showPrefetch === false) return false;
  if (props.showPrefetch === true) return true;
  return !props.status || PENDING_STATUSES.has(props.status);
});

const prefetchLoading = ref(false);
const prefetchError = ref('');
const prefetchCards = ref<PrefetchCardDto[]>([]);
const hasConfiguredPrefetch = ref(false);
let prefetchController: AbortController | undefined;
let prefetchSeq = 0;

function parseReviewParams(): Record<string, unknown> {
  const raw = props.params;
  if (!raw) return {};
  if (typeof raw === 'object' && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw === 'string') {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
    } catch { /* ignore non-JSON summary strings */ }
  }
  return {};
}

function formatPrefetchValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

async function loadReviewPrefetch() {
  prefetchController?.abort();
  if (!shouldCheckPrefetch.value || !props.typeId) {
    prefetchCards.value = [];
    prefetchError.value = '';
    prefetchLoading.value = false;
    hasConfiguredPrefetch.value = false;
    return;
  }

  const controller = new AbortController();
  prefetchController = controller;
  const seq = ++prefetchSeq;
  const typeId = props.typeId;

  prefetchLoading.value = true;
  prefetchError.value = '';

  try {
    let enrichments = props.prefetchEnrichments;
    if (enrichments === undefined) {
      const detail = await actionTypeApi.get<{ prefetchEnrichments?: unknown[] }>(
        `/action-types/${encodeURIComponent(typeId)}`,
        { signal: controller.signal },
      );
      if (seq !== prefetchSeq || controller.signal.aborted) return;
      enrichments = Array.isArray(detail?.prefetchEnrichments) ? detail.prefetchEnrichments : [];
    }
    if (!enrichments.length) {
      hasConfiguredPrefetch.value = false;
      prefetchCards.value = [];
      return;
    }
    hasConfiguredPrefetch.value = true;
    const res = await actionTypeApi.post<ActionPrefetchResult>(
      `/action-types/${encodeURIComponent(typeId)}:prefetch`,
      {
        objectId: props.objId || undefined,
        objId: props.objId || undefined,
        objKind: props.objKind || undefined,
        params: parseReviewParams(),
      },
      { signal: controller.signal },
    );
    if (seq === prefetchSeq && !controller.signal.aborted) {
      prefetchCards.value = res.cards ?? [];
    }
  } catch (err) {
    if (seq === prefetchSeq && !controller.signal.aborted && (err as Error)?.name !== 'AbortError') {
      prefetchError.value = isApiError(err) ? err.message : '执行前预取决策上下文获取失败';
    }
  } finally {
    if (seq === prefetchSeq) prefetchLoading.value = false;
  }
}

watch(
  [
    () => props.typeId,
    () => props.objKind,
    () => props.objId,
    () => props.status,
    () => props.showPrefetch,
    () => (Array.isArray(props.prefetchEnrichments) ? props.prefetchEnrichments.length : -1),
    () => JSON.stringify(currentApiContext()),
  ],
  () => { void loadReviewPrefetch(); },
  { immediate: true },
);

onBeforeUnmount(() => {
  prefetchController?.abort();
});
</script>

<template>
  <div
    v-if="shouldCheckPrefetch && (hasConfiguredPrefetch || prefetchLoading) && (prefetchLoading || prefetchCards.length || prefetchError)"
    class="ar-prefetch"
  >
    <div class="ar-prefetch-head">
      <span class="t-12 fw-600"><CloudDownloadOutlined /> 执行前预取决策上下文</span>
      <a-button size="small" type="text" :loading="prefetchLoading" @click="loadReviewPrefetch">
        <template #icon><ReloadOutlined /></template>
      </a-button>
    </div>
    <a-skeleton v-if="prefetchLoading" active :paragraph="{ rows: 2 }" />
    <a-alert v-else-if="prefetchError" type="warning" show-icon :message="prefetchError" />
    <div v-else class="ar-prefetch-grid">
      <div v-for="card in prefetchCards" :key="card.alias" class="ar-prefetch-card" :class="{ degraded: card.degraded || !card.ok }">
        <div class="ar-prefetch-card-head">
          <span class="fw-600 t-12">{{ card.title }}</span>
          <a-tag v-if="card.degraded || !card.ok" color="orange">已降级</a-tag>
          <a-tag v-else-if="card.protocol" color="blue">{{ card.protocol }}</a-tag>
        </div>
        <div v-if="card.errorMessage" class="t-12 c-warning">{{ card.errorMessage }}</div>
        <div v-else-if="card.fields?.length" class="ar-prefetch-fields">
          <div v-for="(f, idx) in card.fields" :key="idx" class="ar-prefetch-kv t-12">
            <span class="c-3">{{ f.label }}</span>
            <span class="num fw-600 c-1">{{ formatPrefetchValue(f.value) }}<span v-if="f.unit" class="c-3"> {{ f.unit }}</span></span>
          </div>
        </div>
        <div v-else-if="card.raw != null" class="t-12 c-2 ar-prefetch-raw">{{ formatPrefetchValue(card.raw) }}</div>
      </div>
    </div>
  </div>
  <a-descriptions v-if="httpLifecycle" size="small" :column="3" class="lifecycle-evidence">
    <a-descriptions-item label="并发校验">{{ httpLifecycle.concurrency === 'etag' ? '强版本 If-Match' : '期望状态条件' }}</a-descriptions-item>
    <a-descriptions-item label="外部合同回执">{{ httpLifecycle.outcome === 'SUCCESS' ? '已校验成功证据' : httpLifecycle.outcome === 'NOT_EXECUTED' ? '已确认未执行' : '尚无已验证回执' }}</a-descriptions-item>
    <a-descriptions-item v-if="httpLifecycle.contractDigest" label="合同摘要" :span="3"><span class="lifecycle-digest">{{ httpLifecycle.contractDigest }}</span></a-descriptions-item>
  </a-descriptions>
  <a-alert v-if="reviewUnavailable" type="info" :message="reviewUnavailable" show-icon />
  <div v-else-if="humanChecks?.length || declaredEdits?.length" class="action-review">
    <div v-if="humanChecks?.length">
      <div class="fw-600">需人工复核</div>
      <div v-for="(item, index) in humanChecks" :key="index">{{ index + 1 }}. {{ humanCheckText(item) }}</div>
    </div>
    <div v-if="declaredEdits?.length">
      <div class="fw-600">外部系统声明效果</div>
      <div class="c-3">以下由外部系统承担，不代表本地已完成。</div>
      <div v-for="(item, index) in declaredEdits" :key="index">{{ index + 1 }}. {{ declaredEditText(item) }}</div>
    </div>
  </div>
</template>

<style scoped>
.action-review { display: flex; flex-direction: column; gap: 12px; padding: 12px 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.lifecycle-evidence { margin: 12px 0; }
.lifecycle-digest { overflow-wrap: anywhere; font-family: monospace; }
.ar-prefetch { margin-bottom: 12px; padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); }
.ar-prefetch-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; color: var(--text-1); }
.ar-prefetch-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 8px; }
.ar-prefetch-card { padding: 8px 10px; border: var(--border); border-radius: var(--radius); background: var(--surface-panel); display: flex; flex-direction: column; gap: 6px; }
.ar-prefetch-card.degraded { border-color: var(--warning-border); background: var(--warning-bg); }
.ar-prefetch-card-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.ar-prefetch-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 10px; }
.ar-prefetch-kv { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.ar-prefetch-raw { max-height: 72px; overflow: auto; font-family: var(--font-mono); word-break: break-all; }
</style>
