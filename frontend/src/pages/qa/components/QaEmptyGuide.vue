<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import {
  ApartmentOutlined,
  CheckCircleFilled,
  DatabaseOutlined,
  MessageOutlined,
  RightOutlined,
  RobotOutlined,
} from '@ant-design/icons-vue';
import { fetchFullOntologyGraph, isOverviewReal, type FullOntologyGraph } from '@/api/overview';
import { currentApiContext } from '@/api/http';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';

const props = defineProps<{ disabled?: boolean; readonly?: boolean }>();
const emit = defineEmits<{ pick: [question: string]; focusInput: [] }>();

const app = useAppStore();
const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const graph = shallowRef<FullOntologyGraph | null>(null);
const loaded = shallowRef(false);
let seq = 0;
let alive = true;

const scopeKey = computed(() => {
  const ctx = currentApiContext();
  return JSON.stringify([ctx.ontologyId ?? '', ctx.ver ?? '', ctx.previewAs ?? '', app.workspaceEpoch]);
});

async function loadGraph() {
  const my = ++seq;
  graph.value = null;
  loaded.value = false;
  if (!isOverviewReal() || !app.ontologyId || app.workspaceLoading || app.workspaceError) {
    loaded.value = true;
    return;
  }
  try {
    const data = await fetchFullOntologyGraph();
    if (alive && my === seq) graph.value = data;
  } catch {
    // Keep clean minimal empty state if graph endpoint is unavailable.
  } finally {
    if (alive && my === seq) loaded.value = true;
  }
}

watch(scopeKey, () => { void loadGraph(); }, { immediate: true });
onBeforeUnmount(() => { alive = false; seq++; });

const readyObjects = computed(() => (graph.value?.objects ?? []).filter((o) => o.dataReady && o.rowAccess !== 'none'));
const hasObjects = computed(() => (graph.value?.summary.objects ?? 0) > 0);
const hasReadyData = computed(() => readyObjects.value.length > 0);
const canBuild = computed(() => auth.canBuildOntology && app.can('build') && !props.readonly);

const starters = computed<string[]>(() => {
  const g = graph.value;
  if (!g) return [];
  const list: string[] = [];
  const push = (q: string) => {
    if (q && !list.includes(q) && list.length < 4) list.push(q);
  };

  const ready = readyObjects.value;
  const metrics = (g.capabilityNodes ?? []).filter((n) => n.kind === 'metric');
  if (ready.length) {
    const first = ready[0];
    push(`${first.name}一共有多少条记录？`);
    const groupProp = first.properties.find(
      (p) => !p.pk && !p.title && ['enum', 'string', 'text'].includes(String(p.type || '').toLowerCase()) && p.name,
    );
    if (groupProp) push(`按${groupProp.name}统计${first.name}的记录数`);
    else push(`列出${first.name}列表`);
  }
  if (metrics.length) {
    push(`当前${metrics[0].name}是多少？`);
  }
  if (ready.length > 1) {
    push(`${ready[1].name}一共有多少条记录？`);
  }
  if (g.summary.objects > 0) {
    push('当前有哪些已发布的对象类型？');
  }
  return list;
});

const showOnboarding = computed(() => loaded.value && !!graph.value && !hasReadyData.value && canBuild.value);

function openConnections() {
  const oid = route.query.ontology || app.ontologyId;
  void router.push({ path: '/build/data/connections', query: oid ? { ontology: oid } : undefined });
}
function openBuilder() {
  app.setAssistantOpen(true);
}
</script>

<template>
  <div class="unified-empty">
    <span class="unified-empty-mark" aria-hidden="true"><ApartmentOutlined /></span>
    <h2 class="unified-empty-title">有什么可以帮你？</h2>

    <div v-if="starters.length" class="starter-grid" role="list" aria-label="推荐问题">
      <button
        v-for="item in starters"
        :key="item"
        type="button"
        role="listitem"
        class="starter-chip"
        :disabled="disabled || readonly"
        @click="emit('pick', item)"
      >
        <span class="starter-text">{{ item }}</span>
        <RightOutlined class="starter-arrow" aria-hidden="true" />
      </button>
    </div>

    <div v-else-if="showOnboarding" class="onboarding-steps" aria-label="工作空间准备步骤">
      <button type="button" class="step-card" @click="openConnections">
        <span class="step-icon" :class="{ done: hasReadyData }">
          <CheckCircleFilled v-if="hasReadyData" />
          <DatabaseOutlined v-else />
        </span>
        <span class="step-title">1. 数据接入</span>
        <RightOutlined class="step-arrow" aria-hidden="true" />
      </button>
      <button type="button" class="step-card" @click="openBuilder">
        <span class="step-icon" :class="{ done: hasObjects }">
          <CheckCircleFilled v-if="hasObjects" />
          <RobotOutlined v-else />
        </span>
        <span class="step-title">2. 构建助手建模</span>
        <RightOutlined class="step-arrow" aria-hidden="true" />
      </button>
      <button type="button" class="step-card" @click="emit('focusInput')">
        <span class="step-icon"><MessageOutlined /></span>
        <span class="step-title">3. 开始提问</span>
        <RightOutlined class="step-arrow" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.unified-empty { width: 100%; container-type: inline-size; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 16px; padding: 32px 16px; text-align: center; }
.unified-empty-mark { display: inline-grid; place-items: center; width: 46px; height: 46px; border-radius: 14px; background: var(--brand-chip-bg); border: 1px solid var(--brand-border-soft); color: var(--brand-chip-text); font-size: 21px; }
.unified-empty-title { margin: 0; color: var(--text-1); font-size: 20px; font-weight: 600; line-height: 28px; letter-spacing: -0.01em; }
.starter-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; width: 100%; max-width: 620px; margin-top: 8px; }
.starter-chip { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 16px; border-radius: 11px; border: 1px solid var(--divider-subtle, var(--g5)); background: var(--surface-subtle, var(--g2)); color: var(--text-1); font: inherit; font-size: var(--font-secondary, 13px); line-height: 20px; text-align: left; cursor: pointer; transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease; }
.starter-chip:hover:not(:disabled) { border-color: var(--brand); background: var(--brand-bg); color: var(--brand-chip-text, var(--brand)); }
.starter-chip:disabled { background: var(--surface-subtle, var(--g2)); border-color: var(--divider-subtle, var(--g5)); color: var(--text-3); cursor: not-allowed; }
.starter-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.starter-arrow { flex: none; font-size: 11px; color: var(--text-3); transition: transform 0.15s ease, color 0.15s ease; }
.starter-chip:hover:not(:disabled) .starter-arrow { color: var(--brand-chip-text, var(--brand)); transform: translateX(2px); }
.onboarding-steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; width: 100%; max-width: 580px; margin-top: 8px; }
.step-card { display: flex; align-items: center; gap: 8px; padding: 12px; border-radius: 11px; border: 1px solid var(--divider-subtle, var(--g5)); background: var(--surface-subtle, var(--g2)); color: var(--text-1); font: inherit; font-size: var(--font-secondary, 13px); font-weight: 500; cursor: pointer; transition: border-color 0.15s ease, background-color 0.15s ease; }
.step-card:hover { border-color: var(--brand); background: var(--brand-bg); }
.step-icon { display: inline-grid; place-items: center; width: 24px; height: 24px; flex: none; border-radius: 7px; background: var(--brand-chip-bg); color: var(--brand-chip-text, var(--brand)); font-size: 13px; }
.step-icon.done { background: var(--success-bg); color: var(--success); }
.step-title { flex: 1; min-width: 0; text-align: left; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.step-arrow { flex: none; font-size: 11px; color: var(--text-3); }
@container (max-width: 560px) { .starter-grid, .onboarding-steps { grid-template-columns: 1fr; } }
@media (max-width: 680px) { .starter-grid, .onboarding-steps { grid-template-columns: 1fr; } }
</style>
