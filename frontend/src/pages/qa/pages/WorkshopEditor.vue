<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { onBeforeRouteUpdate } from 'vue-router';
import { ArrowLeftOutlined, ArrowUpOutlined, ArrowDownOutlined, CloseOutlined, PlusOutlined } from '@ant-design/icons-vue';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { apiClient, currentApiContext } from '@/api/http';
import * as api from '@/api/qaPages';
import MetricCardPicker, { buildVizCardRequest, isExtendedVizChoice, type CardVizChoice, type ExtendedCardPinPayload } from './MetricCardPicker.vue';
import WorkshopFilters from './WorkshopFilters.vue';

const props = defineProps<{ page?: api.PageAccess; readonly: boolean }>();
const emit = defineEmits<{ saved: [page: api.PageAccess]; close: [] }>();
const qaApi = apiClient('qa');
const labels: Record<api.WorkshopWidget, string> = {
  object_table: '对象表格',
  linked_detail: '关联明细与时间线',
  action_bar: '动作栏',
  report_cards: '报表卡片',
};
const EXTENDED_CARD_PRESETS: CardVizChoice[] = ['指标树', '指标网络', '指标容器图', '时序图'];
const source = props.page?.workshop;
const layoutOnly = computed(() => props.page?.workshopScopeHidden === true);
const draft = ref<api.WorkshopConfig>(
  source
    ? JSON.parse(JSON.stringify(source))
    : {
        objectType: '',
        filters: {},
        relationIds: [],
        actionIds: [],
        widgets:
          props.page?.workshopWidgets?.slice() ??
          (props.page?.cards.length
            ? ['action_bar', 'object_table', 'linked_detail', 'report_cards']
            : ['action_bar', 'object_table', 'linked_detail']),
      },
);
const name = ref(props.page?.name || '');
const pendingCards = ref<ExtendedCardPinPayload[]>([]);
const pickerOpen = shallowRef(false);
const pickerViz = shallowRef<CardVizChoice>('指标树');
const pickerRef = ref<InstanceType<typeof MetricCardPicker>>();
const initial = JSON.stringify([name.value, draft.value, []]);
const saved = ref(false);
const dirty = computed(() => !saved.value && initial !== JSON.stringify([name.value, draft.value, pendingCards.value]));
useUnsavedGuard(dirty);
onBeforeRouteUpdate((to, from) =>
  dirty.value &&
  to.query.ontology === from.query.ontology &&
  (to.query.workshop !== from.query.workshop || to.query.page_id !== from.query.page_id)
    ? confirmDiscard()
    : true,
);
const catalog = ref<api.WorkshopCatalog>();
const issue = ref('');
const saving = ref(false);
const loading = ref(false);
const filterForm = ref<InstanceType<typeof WorkshopFilters>>();
const availableWidgets = computed(() =>
  Object.entries(labels)
    .filter(([key]) => !draft.value.widgets.includes(key as api.WorkshopWidget))
    .map(([value, label]) => ({ value, label })),
);
const obj = computed(() => catalog.value?.objects.find((o) => o.id === draft.value.objectType));
const options = (items: { id: string; name: string }[]) => items.map((i) => ({ value: i.id, label: i.name }));
const collections = computed(() => (catalog.value?.collections || []).filter((c) => c.objectType === obj.value?.id));
const relations = computed(() => (catalog.value?.relations || []).filter((r) => r.from === obj.value?.id || r.to === obj.value?.id));
const actions = computed(() =>
  (catalog.value?.actions || []).filter((a) => a.object === obj.value?.id || (!!obj.value?.api && a.objectApi === obj.value.api)),
);
let alive = true;
const context = JSON.stringify(currentApiContext());
const current = () => alive && context === JSON.stringify(currentApiContext());
onBeforeUnmount(() => {
  alive = false;
});
async function load() {
  loading.value = true;
  issue.value = '';
  try {
    const value = await api.workshopCatalog();
    if (current()) catalog.value = value;
  } catch (e) {
    if (current()) issue.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (current()) loading.value = false;
  }
}
if (!layoutOnly.value) void load();
function changeSource(id: unknown) {
  if (typeof id !== 'string' || id === draft.value.objectType) return;
  draft.value = { objectType: id, widgets: [...draft.value.widgets], filters: {}, relationIds: [], actionIds: [] };
}
function changeCollection(id: unknown) {
  if (id != null && typeof id !== 'string') return;
  if ((id || null) === (draft.value.collectionId || null)) return;
  const { expression: _expr, objectIds: _ids, ...base } = draft.value;
  draft.value = { ...base, collectionId: id || null };
}
function move(index: number, shift: number) {
  const list = draft.value.widgets;
  [list[index + shift], list[index]] = [list[index], list[index + shift]];
}
function addWidget(value: unknown) {
  if (typeof value !== 'string' || !Object.prototype.hasOwnProperty.call(labels, value)) return;
  const widget = value as api.WorkshopWidget;
  if ((widget === 'action_bar' || widget === 'linked_detail') && !draft.value.widgets.includes('object_table')) {
    draft.value.widgets.push('object_table');
  }
  if (!draft.value.widgets.includes(widget)) draft.value.widgets.push(widget);
}
function canRemove(widget: api.WorkshopWidget) {
  return (
    draft.value.widgets.length > 1 &&
    (widget !== 'object_table' || !draft.value.widgets.some((w) => w === 'action_bar' || w === 'linked_detail'))
  );
}
function toggleCardPicker(viz: CardVizChoice = '指标树') {
  if (!draft.value.widgets.includes('report_cards')) draft.value.widgets.push('report_cards');
  if (pickerOpen.value && pickerViz.value === viz) {
    pickerOpen.value = false;
    return;
  }
  pickerViz.value = viz;
  pickerOpen.value = true;
}
function onDraftCard(card: ExtendedCardPinPayload) {
  pendingCards.value = [...pendingCards.value, card];
  pickerOpen.value = false;
}
function removePendingCard(index: number) {
  pendingCards.value.splice(index, 1);
}
function cardSummary(card: ExtendedCardPinPayload): string {
  if (card.title) return card.title;
  if (card.timeseriesSpec?.pathOrTable) return card.timeseriesSpec.pathOrTable;
  if (card.metricId) return card.metricId;
  return card.viz;
}
async function close() {
  if (!saving.value && (!dirty.value || (await confirmDiscard()))) emit('close');
}
const version = props.page?.lockVersion;
async function pinQueuedCards(targetPage: api.PageAccess): Promise<api.PageAccess> {
  let latest = targetPage;
  for (const card of pendingCards.value) {
    if (isExtendedVizChoice(card.viz)) {
      latest = await qaApi.post<api.PageAccess>(
        `/pages/${encodeURIComponent(latest.id)}/viz-cards`,
        buildVizCardRequest(card),
      );
    } else if (card.metricId && card.metricVersion) {
      latest = await api.pinMetricCard(latest.id, {
        metricId: card.metricId,
        metricVersion: card.metricVersion,
        period: card.period ?? 'none',
        viz: card.viz,
        ...(card.title ? { title: card.title } : {}),
      });
    }
  }
  return latest;
}
async function save() {
  if (!current() || props.readonly || saving.value || (!layoutOnly.value && !obj.value) || !draft.value.widgets.length || !name.value.trim()) return;
  if (filterForm.value && !filterForm.value.commitPending()) return;
  if (pickerOpen.value) {
    const autoCard = pickerRef.value?.commitDraft();
    if (autoCard) {
      pendingCards.value = [...pendingCards.value, autoCard];
      pickerOpen.value = false;
    }
  }
  saving.value = true;
  issue.value = '';
  try {
    let value = props.page
      ? await api.saveWorkshop(
          props.page.id,
          version!,
          layoutOnly.value ? { widgets: draft.value.widgets } : { workshop: draft.value },
        )
      : await api.createPage({ name: name.value.trim(), pageType: 'workshop', workshop: draft.value });
    if (pendingCards.value.length && draft.value.widgets.includes('report_cards')) {
      value = await pinQueuedCards(api.access(value));
    }
    if (current()) {
      saved.value = true;
      emit('saved', api.access(value));
    }
  } catch (e) {
    if (current()) issue.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (current()) saving.value = false;
  }
}
watch(
  () => props.readonly,
  (v) => {
    if (v) emit('close');
  },
);
</script>

<template>
  <div class="wse">
    <header class="wse-header">
      <div class="wse-title">
        <a-button type="text" :disabled="saving" aria-label="返回" @click="close"><ArrowLeftOutlined /></a-button>
        <h2>{{ page ? `编排操作页 · ${page.name}` : '新建操作页' }}</h2>
      </div>
      <div class="wse-actions">
        <a-button :disabled="saving" @click="close">取消</a-button>
        <a-button
          type="primary"
          :disabled="readonly || (!layoutOnly && !obj) || !name.trim() || !draft.widgets.length || (page && !version)"
          :loading="saving"
          @click="save"
        >
          保存并打开
        </a-button>
      </div>
    </header>

    <div class="wse-body">
      <a-alert v-if="issue" type="error" :message="issue" show-icon class="wse-alert">
        <template v-if="!catalog" #action><a-button size="small" @click="load">重新加载</a-button></template>
      </a-alert>

      <a-spin :spinning="loading">
        <a-form layout="vertical" :disabled="readonly || saving || loading">
          <div class="wse-grid" :class="{ 'wse-grid-single': layoutOnly }">
            <!-- 左栏：主对象、范围与动作配置 -->
            <section v-if="!layoutOnly" class="wse-panel">
              <h3 class="wse-sec-title">对象范围与交互</h3>
              <a-form-item v-if="!page" label="页面名称" required>
                <a-input v-model:value="name" :maxlength="30" placeholder="例如：异常采购单处置工作台" />
              </a-form-item>
              <a-form-item label="主对象" required>
                <a-select
                  :value="draft.objectType || undefined"
                  show-search
                  option-filter-prop="label"
                  placeholder="选择对象类型"
                  :options="options(catalog?.objects || [])"
                  @change="changeSource"
                />
              </a-form-item>
              <a-form-item label="对象集合">
                <a-select
                  :value="draft.collectionId || undefined"
                  :disabled="!obj"
                  show-search
                  allow-clear
                  option-filter-prop="label"
                  placeholder="全部可见对象"
                  :options="options(collections)"
                  @change="changeCollection"
                />
              </a-form-item>
              <a-form-item v-if="obj" label="预设关键词">
                <a-input v-model:value="draft.kw" :maxlength="100" allow-clear />
              </a-form-item>
              <a-form-item v-if="draft.expression || draft.objectIds?.length" label="已固定的来源范围">
                <div class="ws-editor-row">
                  <span>{{ draft.expression ? '对话中的对象集' : '' }} {{ draft.objectIds?.length ? `${draft.objectIds.length} 个指定对象` : '' }}</span>
                  <a-button size="small" @click="draft.expression = null; draft.objectIds = []">移除范围</a-button>
                </div>
              </a-form-item>
              <a-form-item v-if="obj" label="预设筛选">
                <WorkshopFilters
                  :key="obj.id"
                  ref="filterForm"
                  v-model="draft.filters"
                  :object-type="obj.id"
                  :properties="obj.properties"
                  :objects="catalog?.objects"
                  :disabled="saving || readonly"
                />
              </a-form-item>
              <a-form-item v-if="obj && draft.widgets.includes('linked_detail')" label="联动关系">
                <a-select
                  mode="multiple"
                  v-model:value="draft.relationIds"
                  show-search
                  option-filter-prop="label"
                  placeholder="选择已发布关系"
                  :options="options(relations)"
                />
              </a-form-item>
              <a-form-item v-if="obj && draft.widgets.includes('action_bar')" label="对象动作">
                <a-select
                  mode="multiple"
                  v-model:value="draft.actionIds"
                  show-search
                  option-filter-prop="label"
                  placeholder="选择已发布动作"
                  :options="options(actions)"
                />
              </a-form-item>
            </section>

            <!-- 右栏：组件编排与报表卡片内联配置 -->
            <section class="wse-panel">
              <h3 class="wse-sec-title">页面组件与报表卡片</h3>
              <a-form-item label="页面组件">
                <div v-for="(widget, i) in draft.widgets" :key="widget" class="ws-editor-row">
                  <span>{{ labels[widget] }}</span>
                  <a-button type="text" size="small" :aria-label="`上移${labels[widget]}`" :disabled="i === 0" @click="move(i, -1)"><ArrowUpOutlined /></a-button>
                  <a-button type="text" size="small" :aria-label="`下移${labels[widget]}`" :disabled="i === draft.widgets.length - 1" @click="move(i, 1)"><ArrowDownOutlined /></a-button>
                  <a-button type="text" size="small" :aria-label="`移除${labels[widget]}`" :disabled="!canRemove(widget)" @click="draft.widgets.splice(i, 1)"><CloseOutlined /></a-button>
                </div>
                <a-select
                  v-if="availableWidgets.length"
                  aria-label="添加组件"
                  placeholder="添加组件"
                  :value="undefined"
                  :options="availableWidgets"
                  @change="addWidget"
                />
              </a-form-item>

              <a-form-item v-if="draft.widgets.includes('report_cards')" label="报表卡片">
                <div class="ws-card-presets">
                  <a-button
                    v-for="preset in EXTENDED_CARD_PRESETS"
                    :key="preset"
                    size="small"
                    :type="pickerOpen && pickerViz === preset ? 'primary' : 'default'"
                    @click="toggleCardPicker(preset)"
                  >
                    <PlusOutlined />{{ preset }}
                  </a-button>
                  <a-button
                    size="small"
                    :type="pickerOpen && !EXTENDED_CARD_PRESETS.includes(pickerViz) ? 'primary' : 'default'"
                    @click="toggleCardPicker('指标卡')"
                  >
                    <PlusOutlined />指标 / 图表卡
                  </a-button>
                </div>

                <!-- 原地内联展开可视化卡片配置（零嵌套弹窗） -->
                <MetricCardPicker
                  v-if="pickerOpen"
                  ref="pickerRef"
                  inline
                  draft-mode
                  :initial-viz="pickerViz"
                  @draft="onDraftCard"
                  @close="pickerOpen = false"
                />

                <div v-if="page?.cards?.length || pendingCards.length" class="ws-card-list">
                  <div v-for="card in page?.cards ?? []" :key="card.key" class="ws-editor-row">
                    <span class="ws-card-name">{{ card.title }}</span>
                    <a-tag class="ws-card-tag">{{ card.viz }}</a-tag>
                  </div>
                  <div v-for="(card, idx) in pendingCards" :key="`new-${idx}`" class="ws-editor-row">
                    <span class="ws-card-name">{{ cardSummary(card) }}</span>
                    <a-tag color="blue" class="ws-card-tag">{{ card.viz }} · 待添加</a-tag>
                    <a-button type="text" size="small" aria-label="移除待添加卡片" @click="removePendingCard(idx)"><CloseOutlined /></a-button>
                  </div>
                </div>
              </a-form-item>
            </section>
          </div>
        </a-form>
      </a-spin>
    </div>
  </div>
</template>

<style scoped>
.wse {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--surface-canvas);
  overflow: hidden;
}
.wse-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: var(--border);
  background: var(--surface-panel);
  flex-wrap: wrap;
}
.wse-title,
.wse-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.wse-title {
  min-width: 0;
}
.wse-title h2 {
  margin: 0;
  font-size: var(--font-page);
  color: var(--text-1);
  overflow-wrap: anywhere;
}
.wse-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: auto;
  padding: 16px;
}
.wse-body > :deep(.ant-spin-nested-loading),
.wse-body > :deep(.ant-spin-nested-loading > .ant-spin-container),
.wse-body :deep(.ant-spin-container > .ant-form) {
  flex: 1;
  min-height: 100%;
  display: flex;
  flex-direction: column;
}
.wse-alert {
  margin-bottom: 12px;
}
.wse-grid {
  flex: 1;
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(0, 0.95fr);
  gap: 16px;
  align-items: stretch;
}
.wse-grid-single {
  grid-template-columns: minmax(0, 1fr);
}
.wse-panel {
  min-width: 0;
  padding: 16px 18px;
  border: var(--border);
  border-radius: var(--radius-panel);
  background: var(--surface-panel);
}
.wse-sec-title {
  margin: 0 0 14px;
  font-size: var(--font-section);
  font-weight: 600;
  color: var(--text-1);
}
.ws-editor-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 36px;
  border-bottom: var(--border);
}
.ws-editor-row span {
  flex: 1;
}
.ws-editor-row:last-of-type {
  margin-bottom: 8px;
}
.ws-card-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.ws-card-list {
  display: flex;
  flex-direction: column;
  margin-top: 8px;
}
.ws-card-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-card-tag {
  margin-inline-end: 0;
  flex: none;
}
@media (max-width: 960px) {
  .wse-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
