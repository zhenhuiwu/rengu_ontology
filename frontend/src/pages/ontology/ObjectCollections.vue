<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import CollectionFilterEditor from '@/components/CollectionFilterEditor.vue';
import DeliveryError from '@/components/DeliveryError.vue';
import AutomationDrawer from './parts/AutomationDrawer.vue';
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
const setQuery = (patch: Record<string, string | undefined>) =>
  router.replace({ query: { ...route.query, ...patch } });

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
const total = ref(0);
const PAGE_SIZE = 12;

const selectedId = computed(() => q('col'));
const selected = computed(() => sets.value.find((item) => item.id === selectedId.value) ?? sets.value[0] ?? null);
const detailTab = ref<'definition' | 'members'>('definition');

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

const editDirty = computed(() => !!selected.value && JSON.stringify(editForm) !== editSnap.value);
const editInvalid = computed(() => !editForm.name.trim() || !editForm.objectType || hasEmptyRange(editForm.query.filters));
const createInvalid = computed(
  () => !createForm.name.trim() || !createForm.objectType || hasEmptyRange(createForm.query.filters),
);

useUnsavedGuard(editDirty);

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
  if (selected.value?.id === item.id) return;
  if (editDirty.value && !(await confirmDiscard())) return;
  void setQuery({ col: item.id });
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
        query: { page: page.value, size: PAGE_SIZE, ...(kw.value.trim() ? { kw: kw.value.trim() } : {}) },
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
    busy.value = false;
    page.value = 1;
    rows.value = undefined;
    void loadList();
  },
  { immediate: true },
);
watch([page, kw], () => {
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
    message.success('集合定义已保存');
  });
}

function resetEdit() {
  hydrateEdit(selected.value);
}

async function removeCollection(item: Collection) {
  if (readonly.value || busy.value) return;
  const ok = await confirm.ask({
    title: '删除对象集合',
    target: `${item.name}（${item.id}）`,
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
      size: 15,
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
watch(rowsPage, (next) => {
  if (detailTab.value === 'members' && selected.value && api.isReal()) {
    void loadMembers(selected.value, next);
  }
});

const rowColumns = computed(() => [
  { title: '对象编号', dataIndex: 'id', width: 220 },
  ...Object.keys(rows.value?.items?.[0]?.values || {}).map((key) => ({
    title: key,
    key,
    dataIndex: ['values', key],
    ellipsis: true,
  })),
]);
</script>

<template>
  <div class="oc">
    <aside class="panel side-list" aria-label="对象集合列表">
      <div class="panel-head">
        <span class="t-14 fw-600 c-1">对象集合</span>
        <a-button type="primary" size="small" :disabled="readonly || !api.isReal()" @click="openCreate">
          新建集合
        </a-button>
      </div>
      <div class="oc-search">
        <a-input-search
          v-model:value="searchInput"
          allow-clear
          placeholder="搜索集合名称"
          aria-label="搜索集合名称"
          @search="onSearch"
        />
      </div>
      <ul class="side-list-items">
        <li
          v-for="item in sets"
          :key="item.id"
          class="side-list-item"
          :class="{ active: selected?.id === item.id }"
          role="button"
          tabindex="0"
          @click="selectItem(item)"
          @keydown.enter="selectItem(item)"
          @keydown.space.prevent="selectItem(item)"
        >
          <span class="side-list-row">
            <span class="side-list-name t-14">{{ item.name }}</span>
            <span class="side-list-meta">{{ item.definition.mode === 'fixed' ? '固定' : '动态' }}</span>
          </span>
        </li>
      </ul>
      <div v-if="!loading && !sets.length" class="oc-list-empty t-12 c-3">
        {{ mockNotice ? '演示模式暂无远程集合' : '暂无对象集合' }}
      </div>
      <div class="side-list-foot">
        <AppPagination v-model:page="page" variant="simple" :size="PAGE_SIZE" :total="total" unit="个" :empty="false" />
      </div>
    </aside>

    <section class="panel oc-main">
      <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="oc-alert" />
      <DeliveryError v-else-if="!createOpen && error" :message="error" :details="errorDetails" class="oc-alert" @close="clearError" />

      <template v-if="selected">
        <div class="panel-head oc-head">
          <div class="oc-title-group">
            <span class="t-20 fw-600 c-1">{{ selected.name }}</span>
            <a-tag color="blue">{{ selected.definition.mode === 'fixed' ? '固定成员' : '动态筛选' }}</a-tag>
            <span class="t-12 c-3 num">{{ selected.id }} · {{ objectName(selected.objectType) }}</span>
          </div>
          <div class="oc-actions">
            <a-button :loading="loading" :disabled="busy" @click="loadList">刷新</a-button>
            <a-button
              :disabled="readonly || busy || !api.isReal()"
              @click="
                automationCollection = { id: selected.id, name: selected.name, version: selected.lockVersion };
                automationOpen = true;
              "
            >
              批量流程
            </a-button>
            <a-button danger :disabled="readonly || busy || !api.isReal()" @click="removeCollection(selected)">
              删除
            </a-button>
          </div>
        </div>

        <div class="oc-tab-bar">
          <a-tabs v-model:active-key="detailTab" class="oc-tabs">
            <a-tab-pane key="definition" tab="筛选条件" />
            <a-tab-pane key="members" tab="成员预览" />
          </a-tabs>
        </div>

        <div class="oc-body scroll-area">
          <template v-if="detailTab === 'definition'">
            <a-form layout="vertical" class="oc-form" :disabled="readonly || busy">
              <div class="oc-form-row">
                <a-form-item label="集合名称" required>
                  <a-input v-model:value="editForm.name" :maxlength="120" />
                </a-form-item>
                <a-form-item label="对象类型" required>
                  <a-select
                    v-model:value="editForm.objectType"
                    :options="objectOptions"
                    show-search
                    option-filter-prop="label"
                    @change="editForm.query.filters = {}"
                  />
                </a-form-item>
              </div>
              <a-form-item label="成员方式">
                <a-radio-group v-model:value="editForm.mode">
                  <a-radio-button value="dynamic">动态筛选</a-radio-button>
                  <a-radio-button value="fixed">固定编号</a-radio-button>
                </a-radio-group>
              </a-form-item>
              <a-form-item v-if="editForm.mode === 'fixed'" label="对象编号，每行一个">
                <a-textarea v-model:value="editForm.idsText" :rows="4" class="num" />
              </a-form-item>
              <a-form-item label="筛选条件" help="每次读取都会按当前登录身份的数据权限实时过滤。">
                <CollectionFilterEditor v-model="editForm.query.filters" :object-type="editForm.objectType" />
              </a-form-item>
              <a-form-item label="关键词过滤">
                <a-input v-model:value="editForm.query.kw" placeholder="按对象关键属性全文过滤（可选）" />
              </a-form-item>
            </a-form>
          </template>

          <template v-else>
            <div class="oc-member-bar">
              <span class="t-12 c-3">成员列表按当前账号的数据权限实时查询计算。</span>
              <a-button size="small" :loading="rowsLoading" @click="selected && loadMembers(selected, rowsPage)">
                重新查询成员
              </a-button>
            </div>
            <a-table
              row-key="id"
              size="small"
              :data-source="rows?.items || []"
              :columns="rowColumns"
              :loading="rowsLoading"
              :pagination="false"
              :scroll="{ x: 900 }"
              :locale="{ emptyText: '当前筛选条件下暂无符合成员' }"
            />
            <div class="oc-member-pager">
              <AppPagination v-model:page="rowsPage" :size="15" :total="rows?.total || 0" :empty="false" unit="条对象" />
            </div>
          </template>
        </div>

        <div v-if="detailTab === 'definition' && editDirty" class="oc-savebar">
          <span class="t-14 c-1">当前集合定义有未保存的修改</span>
          <a-space>
            <a-button :disabled="busy" @click="resetEdit">放弃修改</a-button>
            <a-button type="primary" :loading="busy" :disabled="readonly || editInvalid" @click="saveEdit">
              保存修改
            </a-button>
          </a-space>
        </div>
      </template>

      <div v-else class="oc-empty">
        <a-empty :description="mockNotice ? '请连接静态本体后端后管理对象集合' : '选择左侧集合查看条件与成员，或点击新建集合'" />
      </div>
    </section>

    <a-modal
      :open="createOpen"
      title="新建对象集合"
      :width="'min(820px, 94vw)'"
      :body-style="{ maxHeight: '72vh', overflowY: 'auto' }"
      :closable="!busy"
      :mask-closable="false"
      :keyboard="!busy"
      :cancel-button-props="{ disabled: busy }"
      :confirm-loading="busy"
      :ok-button-props="{ disabled: readonly || createInvalid }"
      @ok="saveCreate"
      @cancel="!busy && (createOpen = false)"
    >
      <DeliveryError v-if="error" :message="error" :details="errorDetails" class="oc-mb" @close="clearError" />
      <a-form layout="vertical" :disabled="busy">
        <a-form-item label="集合名称" required>
          <a-input v-model:value="createForm.name" :maxlength="120" placeholder="例如 华东高客单会员" />
        </a-form-item>
        <a-form-item label="对象类型" required>
          <a-select
            v-model:value="createForm.objectType"
            :options="objectOptions"
            show-search
            option-filter-prop="label"
            placeholder="选择集合绑定的对象类型"
            @change="createForm.query.filters = {}"
          />
        </a-form-item>
        <a-form-item label="成员方式">
          <a-radio-group v-model:value="createForm.mode">
            <a-radio-button value="dynamic">动态筛选</a-radio-button>
            <a-radio-button value="fixed">固定编号</a-radio-button>
          </a-radio-group>
        </a-form-item>
        <a-form-item v-if="createForm.mode === 'fixed'" label="对象编号，每行一个">
          <a-textarea v-model:value="createForm.idsText" :rows="4" class="num" />
        </a-form-item>
        <a-form-item label="筛选条件">
          <CollectionFilterEditor v-model="createForm.query.filters" :object-type="createForm.objectType" />
        </a-form-item>
        <a-form-item label="关键词">
          <a-input v-model:value="createForm.query.kw" />
        </a-form-item>
      </a-form>
    </a-modal>

    <AutomationDrawer v-model:open="automationOpen" :collection-target="automationCollection" />
  </div>
</template>

<style scoped>
.oc { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.oc-search { padding: 10px 12px 6px; flex: none; }
.oc-list-empty { padding: 24px 16px; text-align: center; }
.oc-main { flex: 1; min-width: 0; }
.oc-alert { flex: none; margin: 12px 16px 0; }
.oc-head { flex-wrap: wrap; }
.oc-title-group { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0; }
.oc-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.oc-tab-bar { flex: none; padding: 0 16px; border-bottom: var(--border); }
.oc-tabs :deep(.ant-tabs-nav) { margin: 0; }
.oc-tabs :deep(.ant-tabs-nav::before) { border-bottom: 0; }
.oc-body { flex: 1; min-height: 0; padding: 20px; display: flex; flex-direction: column; gap: 16px; }
.oc-form { max-width: 820px; }
.oc-form-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.oc-member-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.oc-member-pager { margin-top: 8px; }
.oc-savebar { flex: none; display: flex; justify-content: space-between; align-items: center; padding: 10px 20px; border-top: var(--border); background: var(--g1); }
.oc-empty { flex: 1; display: grid; place-items: center; padding: 32px; }
.oc-mb { margin-bottom: 12px; }
@media (max-width: 900px) {
  .oc-form-row { grid-template-columns: minmax(0, 1fr); }
}
</style>
