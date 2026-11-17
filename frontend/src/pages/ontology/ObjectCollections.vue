<script setup lang="ts">
/**
 * 对象集合（三级页面结构）：
 *   第 1 级 目录页（无 ?col=）：全宽集合表格 + 搜索 + 新建集合 + 20 条分页。
 *   第 2 级 详情页（?col=）：名称、所属对象与成员方式、批量流程/编辑集合 + 更多菜单、平铺页签（筛选规则 / 成员预览）。
 *   第 3 级 子界面：新建对象集合、编辑对象集合（替代原 820px 弹窗与底栏保存条）。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { message } from 'ant-design-vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import AppPagination from '@/components/AppPagination.vue';
import CollectionFilterEditor from '@/components/CollectionFilterEditor.vue';
import DeliveryError from '@/components/DeliveryError.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import AutomationDrawer from './parts/AutomationDrawer.vue';
import { DEFAULT_PAGE_SIZE } from '@/composables/useAdaptivePageSize';
import { validationDetails } from '@/api/deliveryErrors';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import type { FacetFilterValue } from '@/api/static';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import { usePreviewStore } from '@/stores/preview';

interface CatalogItem {
  key: string;
  target: string;
  id: string;
  name: string;
  api: string;
}
interface CollectionDefinition {
  mode: string;
  query: {
    filters: Record<string, FacetFilterValue>;
    kw?: string;
  };
  ids: string[];
}
interface Collection {
  id: string;
  name: string;
  objectType: string;
  lockVersion: number;
  definition: CollectionDefinition;
}
interface QueryRows {
  items: { id: string; values: Record<string, unknown> }[];
  page: number;
  total: number;
}

const api = apiClient('static');
const route = useRoute();
const router = useRouter();
const preview = usePreviewStore();
const confirm = useConfirmStore();
const useReadonlyState = useReadonly();
const readonly = computed(() => useReadonlyState.readonly.value || preview.level('releases') !== 'manage');

const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>, push = false) => {
  const query: LocationQueryRaw = { ...route.query, ...patch };
  return push && router.push ? router.push({ query }) : router.replace({ query });
};

const catalog = ref<CatalogItem[]>([]);
const sets = ref<Collection[]>([]);
const loading = ref(false);
const busy = ref(false);
const error = ref('');
const errorDetails = ref<string[]>([]);
const mockNotice = ref('');

const searchInput = ref(q('kw'));
const kw = ref(q('kw'));
const page = ref(1);
const pageSize = ref(DEFAULT_PAGE_SIZE);
const total = ref(0);

const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const selectedId = computed(() => q('col'));
const activeId = computed(() => selectedId.value || (!listMode.value ? (sets.value[0]?.id || '') : ''));
const selected = computed(() => activeId.value ? sets.value.find((item) => item.id === activeId.value) ?? null : null);
const detailTab = ref<'definition' | 'members'>('definition');
const editing = ref(false);

const emptyForm = () => ({
  name: '',
  objectType: '',
  mode: 'dynamic',
  query: { filters: {} as Record<string, FacetFilterValue>, kw: '' },
  ids: [] as string[],
  idsText: '',
});
const editForm = reactive(emptyForm());
const editSnap = ref('');

const createOpen = ref(false);
const createForm = reactive(emptyForm());

const rows = ref<QueryRows>();
const rowsPage = ref(1);
const rowsSize = ref(DEFAULT_PAGE_SIZE);
const rowsLoading = ref(false);

const automationOpen = ref(false);
const automationCollection = ref<{ id: string; name: string; version: number }>();

let epoch = 0;

const copy = <T,>(value: T): T => (value === undefined ? value : JSON.parse(JSON.stringify(value)));
const scope = () => {
  const c = currentApiContext();
  return `${c.ontologyId}|${c.demoAs}|${c.ver}|${c.previewAs}`;
};
const objectOptions = computed(() =>
  catalog.value.filter((x) => x.target === 'object').map((x) => ({ value: x.id, label: x.name })),
);
const objectName = (id: string) => catalog.value.find((x) => x.target === 'object' && x.id === id)?.name || id || '—';

const hasEmptyRange = (filters: Record<string, unknown>) =>
  Object.values(filters).some(
    (value) => value !== null && typeof value === 'object' && !Array.isArray(value) && !Object.keys(value).length,
  );

const editDirty = computed(() => editing.value && !!selected.value && JSON.stringify(editForm) !== editSnap.value);
const createDirty = computed(() => createOpen.value && Boolean(createForm.name.trim() || createForm.objectType || createForm.idsText.trim()));
const editInvalid = computed(() => !editForm.name.trim() || !editForm.objectType || hasEmptyRange(editForm.query.filters));
const createInvalid = computed(() => !createForm.name.trim() || !createForm.objectType || hasEmptyRange(createForm.query.filters));

useUnsavedGuard(computed(() => editDirty.value || createDirty.value));

function clearError() {
  error.value = '';
  errorDetails.value = [];
}
function showError(value: unknown) {
  if (isApiError(value) && value.code === 'MOCK_ONLY') {
    mockNotice.value = '当前为前端演示模式，对象集合功能需连接静态本体后端接口后使用。';
    clearError();
    return;
  }
  error.value = value instanceof Error ? value.message : String(value);
  errorDetails.value = isApiError(value) ? validationDetails(value.details) : [];
}
async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  const generation = epoch;
  busy.value = true;
  clearError();
  try {
    await fn();
  } catch (e) {
    if (generation === epoch) showError(e);
  } finally {
    if (generation === epoch) busy.value = false;
  }
}

function hydrateEdit(item: Collection | null) {
  if (!item) {
    Object.assign(editForm, emptyForm());
    editSnap.value = '';
    return;
  }
  const cloned = copy(item.definition);
  Object.assign(editForm, {
    name: item.name,
    objectType: item.objectType,
    mode: cloned.mode || 'dynamic',
    query: { filters: cloned.query?.filters || {}, kw: cloned.query?.kw || '' },
    ids: cloned.ids || [],
    idsText: (cloned.ids || []).join('\n'),
  });
  editSnap.value = JSON.stringify(editForm);
}

watch(
  selected,
  (item) => {
    hydrateEdit(item);
    rows.value = undefined;
    rowsPage.value = 1;
    if (item && detailTab.value === 'members' && api.isReal()) void loadMembers(item, 1);
  },
  { immediate: true },
);

async function selectItem(item: Collection) {
  if (editDirty.value && !(await confirmDiscard())) return;
  editing.value = false;
  void setQuery({ mode: undefined, col: item.id }, true);
}

async function pickCollection(id: string) {
  if (editDirty.value && !(await confirmDiscard())) return;
  editing.value = false;
  void setQuery({ mode: undefined, col: id }, true);
}

async function toCatalog() {
  if (editDirty.value && !(await confirmDiscard())) return;
  editing.value = false;
  void setQuery({ mode: 'list' }, true);
}

async function loadList() {
  const generation = epoch;
  loading.value = true;
  clearError();
  mockNotice.value = '';
  if (!api.isReal()) {
    catalog.value = [];
    sets.value = [];
    total.value = 0;
    loading.value = false;
    mockNotice.value = '当前为前端演示模式，对象集合功能需连接静态本体后端接口后使用。';
    return;
  }
  try {
    const [metadata, list] = await Promise.all([
      api.get<{ items: CatalogItem[] }>('/delivery/catalog'),
      api.get<{ items: Collection[]; total: number }>('/collections', {
        query: { page: page.value, size: pageSize.value, ...(kw.value.trim() ? { kw: kw.value.trim() } : {}) },
      }),
    ]);
    if (generation !== epoch) return;
    catalog.value = metadata.items;
    sets.value = list.items;
    total.value = list.total;
  } catch (e) {
    if (generation === epoch) showError(e);
  } finally {
    if (generation === epoch) loading.value = false;
  }
}

watch(
  scope,
  () => {
    epoch++;
    automationOpen.value = false;
    automationCollection.value = undefined;
    createOpen.value = false;
    editing.value = false;
    busy.value = false;
    page.value = 1;
    rows.value = undefined;
    void loadList();
  },
  { immediate: true },
);
watch([page, pageSize, kw], () => {
  if (api.isReal()) void loadList();
});

function onSearch(value: string) {
  kw.value = value.trim();
  page.value = 1;
  void setQuery({ kw: kw.value || undefined });
}

function openCreate() {
  Object.assign(createForm, emptyForm());
  clearError();
  createOpen.value = true;
}

async function cancelCreate() {
  if (busy.value) return;
  if (createDirty.value && !(await confirmDiscard())) return;
  createOpen.value = false;
}

function beginEdit() {
  if (!selected.value || readonly.value) return;
  hydrateEdit(selected.value);
  clearError();
  editing.value = true;
}

async function cancelEdit() {
  if (busy.value) return;
  if (editDirty.value && !(await confirmDiscard())) return;
  hydrateEdit(selected.value);
  editing.value = false;
}

async function saveCreate() {
  await run(async () => {
    const body = {
      name: createForm.name.trim(),
      objectType: createForm.objectType,
      mode: createForm.mode,
      query: { filters: copy(createForm.query.filters), ...(createForm.query.kw?.trim() ? { kw: createForm.query.kw.trim() } : {}) },
      ids: createForm.idsText.split(/\s*[,\n]\s*/).filter(Boolean),
    };
    const created = await api.post<Collection>('/collections', body);
    createOpen.value = false;
    await loadList();
    if (created?.id) void setQuery({ col: created.id });
    message.success('对象集合已创建');
  });
}

async function saveEdit() {
  if (!selected.value) return;
  const current = selected.value;
  await run(async () => {
    const body = {
      name: editForm.name.trim(),
      objectType: editForm.objectType,
      mode: editForm.mode,
      query: { filters: copy(editForm.query.filters), ...(editForm.query.kw?.trim() ? { kw: editForm.query.kw.trim() } : {}) },
      ids: editForm.idsText.split(/\s*[,\n]\s*/).filter(Boolean),
      lockVersion: current.lockVersion,
    };
    await api.put(`/collections/${current.id}`, body);
    await loadList();
    editSnap.value = JSON.stringify(editForm);
    editing.value = false;
    message.success('集合定义已保存');
  });
}

async function removeCollection(item: Collection) {
  if (readonly.value || busy.value) return;
  const ok = await confirm.ask({
    title: '删除对象集合',
    target: item.name,
    okText: '删除',
    danger: true,
    fields: [
      { label: '对象类型', value: objectName(item.objectType) },
      { label: '成员方式', value: item.definition.mode === 'fixed' ? '固定编号' : '动态筛选' },
    ],
    impact: '删除后引用该集合的批量流程需重新指定输入集合；操作不可恢复。',
  });
  if (!ok) return;
  await run(async () => {
    await api.delete(`/collections/${item.id}`, {
      query: { lockVersion: item.lockVersion },
    });
    if (selectedId.value === item.id) void setQuery({ col: undefined });
    await loadList();
    message.success(`已删除集合：${item.name}`);
  });
}

async function loadMembers(item: Collection, pageNumber = rowsPage.value) {
  if (!api.isReal()) return;
  const generation = epoch;
  rowsLoading.value = true;
  clearError();
  try {
    rowsPage.value = pageNumber;
    const result = await api.post<QueryRows>(`/collections/${item.id}/query`, {
      page: pageNumber,
      size: rowsSize.value,
      withFacets: false,
    });
    if (generation === epoch) rows.value = result;
  } catch (e) {
    if (generation === epoch) showError(e);
  } finally {
    if (generation === epoch) rowsLoading.value = false;
  }
}

watch(detailTab, (next) => {
  if (next === 'members' && selected.value && api.isReal()) {
    void loadMembers(selected.value, rowsPage.value);
  }
});
watch([rowsPage, rowsSize], ([next]) => {
  if (detailTab.value === 'members' && selected.value && api.isReal()) {
    void loadMembers(selected.value, next);
  }
});

const catalogColumns = [
  { title: '集合名称', key: 'name', ellipsis: true },
  { title: '所属对象类型', key: 'objectType', width: 200, ellipsis: true },
  { title: '成员方式', key: 'mode', width: 140 },
];
const customCatalogRow = (record: Collection) => ({ onClick: () => selectItem(record), class: 'oc-click-row' });

const detailTabs: DetailTab[] = [
  { key: 'definition', label: '筛选规则' },
  { key: 'members', label: '成员预览' },
];

const rowColumns = computed(() => [
  { title: '对象主标识', dataIndex: 'id', width: 220 },
  ...Object.keys(rows.value?.items?.[0]?.values || {}).map((key) => ({
    title: key,
    key,
    dataIndex: ['values', key],
    ellipsis: true,
  })),
]);

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'refresh', label: '刷新数据' },
  { key: 'copy', label: '复制集合标识', disabled: !selected.value?.id },
  { key: 'delete', label: '删除集合', danger: true, disabled: readonly.value || busy.value || !api.isReal() || !selected.value },
]);

async function copyIdentifier() {
  if (!selected.value?.id) return;
  try {
    await navigator.clipboard?.writeText(selected.value.id);
    message.success('已复制集合标识');
  } catch {
    message.info(`集合标识：${selected.value.id}`);
  }
}

function onMoreSelect(key: string) {
  if (key === 'refresh') { void loadList(); return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete' && selected.value) { void removeCollection(selected.value); }
}

const switcherItems = computed<EntitySwitcherItem[]>(() => sets.value.map((item) => ({
  id: item.id,
  name: item.name,
  group: objectName(item.objectType),
  countText: item.definition.mode === 'fixed' ? '固定编号' : '动态筛选',
})));

const filterEntries = computed(() => Object.entries(selected.value?.definition.query?.filters || {}));
</script>

<template>
  <!-- 第 3 级：自动化流程编排 -->
  <AutomationDrawer v-if="automationOpen" v-model:open="automationOpen" :collection-target="automationCollection" />

  <!-- 第 3 级：新建或编辑集合子界面 -->
  <SubPage v-else-if="createOpen || (editing && selected)" :title="createOpen ? '新建对象集合' : `编辑集合 · ${selected?.name}`"
    :back-label="createOpen ? '返回对象集合' : '返回集合详情'" :dirty="createOpen ? createDirty : editDirty" :saving="busy"
    :can-save="!readonly && !busy && (createOpen ? !createInvalid : (editDirty && !editInvalid))" :readonly="readonly"
    @back="createOpen ? cancelCreate() : cancelEdit()" @cancel="createOpen ? cancelCreate() : cancelEdit()"
    @save="createOpen ? saveCreate() : saveEdit()">
    <div class="oc-sub-wrap">
      <DeliveryError v-if="error" :message="error" :details="errorDetails" class="oc-mb" @close="clearError" />
      <a-form v-if="createOpen" layout="vertical" :disabled="busy" class="oc-form">
        <div class="oc-grid">
          <a-form-item label="集合名称" required><a-input v-model:value="createForm.name" :maxlength="120" placeholder="例如：华东待处理工单" /></a-form-item>
          <a-form-item label="对象类型" required>
            <a-select v-model:value="createForm.objectType" :options="objectOptions" show-search option-filter-prop="label" placeholder="选择对象类型" @change="createForm.query.filters = {}" />
          </a-form-item>
          <a-form-item label="成员方式">
            <a-radio-group v-model:value="createForm.mode">
              <a-radio value="dynamic">动态筛选</a-radio>
              <a-radio value="fixed">固定编号</a-radio>
            </a-radio-group>
          </a-form-item>
          <a-form-item label="关键词过滤"><a-input v-model:value="createForm.query.kw" placeholder="按对象关键属性过滤（可选）" /></a-form-item>
        </div>
        <a-form-item v-if="createForm.mode === 'fixed'" label="对象编号（每行一个）">
          <a-textarea v-model:value="createForm.idsText" :rows="4" class="num" />
        </a-form-item>
        <a-form-item label="属性筛选条件">
          <CollectionFilterEditor v-model="createForm.query.filters" :object-type="createForm.objectType" />
        </a-form-item>
      </a-form>

      <a-form v-else layout="vertical" :disabled="readonly || busy" class="oc-form">
        <div class="oc-grid">
          <a-form-item label="集合名称" required><a-input v-model:value="editForm.name" :maxlength="120" /></a-form-item>
          <a-form-item label="对象类型" required>
            <a-select v-model:value="editForm.objectType" :options="objectOptions" show-search option-filter-prop="label" @change="editForm.query.filters = {}" />
          </a-form-item>
          <a-form-item label="成员方式">
            <a-radio-group v-model:value="editForm.mode">
              <a-radio value="dynamic">动态筛选</a-radio>
              <a-radio value="fixed">固定编号</a-radio>
            </a-radio-group>
          </a-form-item>
          <a-form-item label="关键词过滤"><a-input v-model:value="editForm.query.kw" placeholder="按对象关键属性过滤（可选）" /></a-form-item>
        </div>
        <a-form-item v-if="editForm.mode === 'fixed'" label="对象编号（每行一个）">
          <a-textarea v-model:value="editForm.idsText" :rows="4" class="num" />
        </a-form-item>
        <a-form-item label="属性筛选条件">
          <CollectionFilterEditor v-model="editForm.query.filters" :object-type="editForm.objectType" />
        </a-form-item>
      </a-form>
    </div>
  </SubPage>

  <template v-else>
    <Teleport v-if="extraMounted" to="#page-extra">
      <a-button :disabled="readonly || !api.isReal()" @click="openCreate">新建集合</a-button>
    </Teleport>

    <!-- 第 1 级：对象集合目录（仅 ?mode=list 或空库时展示） -->
    <CatalogPage v-if="listMode || !activeId" title="对象集合">
      <template #filters>
        <a-input-search v-model:value="searchInput" allow-clear placeholder="搜索集合名称..." aria-label="搜索集合名称" class="oc-search" @search="onSearch" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pickCollection(activeId)">返回集合详情</a-button>
        <a-button type="primary" :disabled="readonly || !api.isReal()" @click="openCreate">新建集合</a-button>
      </template>

      <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="oc-inline-alert" />
      <DeliveryError v-else-if="error" :message="error" :details="errorDetails" class="oc-inline-alert" @close="clearError" />

      <a-table :columns="catalogColumns" :data-source="sets" :loading="loading" :pagination="false" row-key="id" size="middle"
        :custom-row="customCatalogRow">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="oc-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'objectType'"><span class="c-2">{{ objectName(record.objectType) }}</span></template>
          <template v-else-if="column.key === 'mode'"><span class="c-2">{{ record.definition.mode === 'fixed' ? '固定编号' : '动态筛选' }}</span></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="page" v-model:size="pageSize" :total="total" unit="个" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 2 级：集合详情（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="detailTab" :title="selected?.name || activeId" :tabs="detailTabs" :seed="selected?.objectType || activeId">
      <template #switcher>
        <EntitySwitcher
          :current-name="selected?.name || activeId"
          :active-id="activeId"
          :current-group="selected ? objectName(selected.objectType) : ''"
          :items="switcherItems"
          :loading="loading"
          :total="total"
          :page="page"
          :size="pageSize"
          :kw="kw"
          search-placeholder="搜索集合名称..."
          empty-text="没有匹配的对象集合"
          aria-label="切换对象集合"
          unit="个"
          list-label="查看目录"
          @pick="pickCollection"
          @update:kw="searchInput = $event; onSearch($event)"
          @update:page="page = $event"
          @update:size="pageSize = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button type="primary" size="small" :disabled="readonly || !api.isReal()" @click="openCreate">新建集合</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template v-if="selected" #status>
        <span class="oc-chip">{{ objectName(selected.objectType) }}</span>
        <span class="oc-chip">{{ selected.definition.mode === 'fixed' ? '固定编号' : '动态筛选' }}</span>
      </template>

      <template #actions>
        <a-button :disabled="readonly || busy || !api.isReal() || !selected"
          @click="selected && (automationCollection = { id: selected.id, name: selected.name, version: selected.lockVersion }, automationOpen = true)">
          批量流程
        </a-button>
        <a-button type="primary" :disabled="readonly || busy || !api.isReal() || !selected" @click="beginEdit">编辑集合</a-button>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

    <template #meta>
      <div v-if="selected" class="oc-fact-bar">
        <span><span class="oc-fact-label">所属对象：</span><span class="oc-fact-val">{{ objectName(selected.objectType) }}</span></span>
        <span><span class="oc-fact-label">成员方式：</span><span class="oc-fact-val">{{ selected.definition.mode === 'fixed' ? '固定编号' : '动态筛选' }}</span></span>
      </div>
    </template>

    <template #toolbar>
      <a-button v-if="detailTab === 'members' && selected" :loading="rowsLoading" @click="loadMembers(selected, rowsPage)">刷新成员</a-button>
    </template>

    <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="oc-inline-alert" />
    <DeliveryError v-else-if="error" :message="error" :details="errorDetails" class="oc-inline-alert" @close="clearError" />

    <div v-if="!selected" class="oc-empty-pad c-3">正在读取集合定义…</div>

    <div v-else-if="detailTab === 'definition'" class="oc-def-pane">
      <section class="oc-section">
        <h3 class="oc-h3">集合规则</h3>
        <dl class="oc-kv-grid">
          <div class="oc-kv-row"><dt>对象类型</dt><dd>{{ objectName(selected.objectType) }}</dd></div>
          <div class="oc-kv-row"><dt>成员方式</dt><dd>{{ selected.definition.mode === 'fixed' ? '固定编号' : '动态筛选' }}</dd></div>
          <div class="oc-kv-row"><dt>关键词过滤</dt><dd>{{ selected.definition.query?.kw || '—' }}</dd></div>
          <div class="oc-kv-row">
            <dt>集合标识</dt>
            <dd class="oc-code-cell">
              <code class="num">{{ selected.id }}</code>
              <button type="button" class="ui-text-btn" @click="copyIdentifier">复制</button>
            </dd>
          </div>
          <div v-if="selected.definition.mode === 'fixed'" class="oc-kv-row oc-kv-wide">
            <dt>固定对象</dt>
            <dd class="num">{{ selected.definition.ids?.length ? selected.definition.ids.join('、') : '未填写' }}</dd>
          </div>
        </dl>
      </section>

      <section v-if="filterEntries.length" class="oc-section">
        <h3 class="oc-h3">属性筛选条件</h3>
        <dl class="oc-kv-grid">
          <div v-for="[field, val] in filterEntries" :key="field" class="oc-kv-row">
            <dt>{{ field }}</dt>
            <dd class="num">{{ typeof val === 'object' ? JSON.stringify(val) : String(val) }}</dd>
          </div>
        </dl>
      </section>
    </div>

    <div v-else class="oc-tab-pane">
      <a-table row-key="id" size="middle" :data-source="rows?.items || []" :columns="rowColumns" :loading="rowsLoading"
        :pagination="false" :locale="{ emptyText: '当前筛选条件下暂无符合成员' }" />
    </div>

      <template v-if="selected && detailTab === 'members'" #footer>
        <AppPagination v-model:page="rowsPage" v-model:size="rowsSize" :total="rows?.total || 0" :empty="false" unit="条" />
      </template>
    </DetailPage>
  </template>
</template>

<style scoped>
.oc-search { width: 220px; }
.oc-row-title { color: var(--text-1); font-weight: 500; }
.oc-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
:deep(.oc-click-row) { cursor: pointer; }
.oc-inline-alert { margin: 12px 24px 0; }
.oc-empty-pad { padding: 20px 24px; }
.oc-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.oc-fact-label { color: var(--text-3); }
.oc-fact-val { color: var(--text-2); }
.oc-def-pane, .oc-sub-wrap { max-width: 960px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.oc-section { padding: 10px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.oc-section:last-child { border-bottom: 0; }
.oc-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.oc-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.oc-form :deep(.ant-form-item) { margin-bottom: 14px; }
.oc-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.oc-kv-row { display: grid; grid-template-columns: 96px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.oc-kv-wide { grid-column: 1 / -1; }
.oc-kv-row dt { margin: 0; color: var(--text-3); }
.oc-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow-wrap: anywhere; }
.oc-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.oc-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.oc-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.oc-mb { margin-bottom: 12px; }
@media (max-width: 900px) {
  .oc-def-pane, .oc-sub-wrap { padding: 12px 16px 28px; }
  .oc-grid, .oc-kv-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
