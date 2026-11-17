<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { UnorderedListOutlined } from '@ant-design/icons-vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import AppPagination from '@/components/AppPagination.vue';
import Disclosure from '@/components/Disclosure.vue';
import InfoTip from '@/components/InfoTip.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { DEFAULT_PAGE_SIZE } from '@/composables/useAdaptivePageSize';
import { useConfirmStore } from '@/stores/confirm';
import { useAuthStore } from '@/stores/auth';
import { useAppStore } from '@/stores/app';
import { currentApiContext } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { formatDateTime } from '@/utils/dateTime';
import { paginate } from '@/mock/paginate';
import * as api from '@/api/conditions';
import * as goals from '@/api/goals';
import GoalResourcePicker from '@/pages/qa/components/GoalResourcePicker.vue';
import ConditionTree from './parts/ConditionTree.vue';
import ConditionFacts from './parts/ConditionFacts.vue';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const app = useAppStore();
const confirmStore = useConfirmStore();
const { readonly } = useReadonly();

const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const navigate = (query: Record<string, any>, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace({ query }));

const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => q('mode') === 'list');
const firstId = ref('');
const lastSelected = ref('');
const maintenanceOpen = ref(q('sub') === 'facts');
const canManage = computed(
  () =>
    (app.workspace?.role === 'owner' || auth.user?.functionPermissions?.rules === 'manage') &&
    ['owner', 'editor'].includes(app.workspace?.role || '') &&
    !readonly.value,
);

const rows = ref<api.BusinessCondition[]>([]);
const cursors = ref<number[]>([0]);
const next = ref<number | null>(null);
const search = ref('');
const retired = ref(false);
const busy = ref(false);
const error = ref('');
const loading = ref(false);
const detailLoading = ref(false);
const selected = ref<api.BusinessCondition | null>(null);
const history = ref<api.Observation[]>([]);
const result = ref<api.ConditionResult | null>(null);
const historyPage = ref(1);
const historySize = ref(DEFAULT_PAGE_SIZE);
const historyPaged = computed(() => paginate(history.value, { page: historyPage.value, size: historySize.value }));

const selectedTab = computed({
  get: () => {
    const t = q('tab');
    return ['verify', 'history', 'definition'].includes(t) ? t : 'verify';
  },
  set: (v: string) => {
    void navigate({ ...route.query, tab: v === 'verify' ? undefined : v });
  },
});

const selectedReference = computed(() =>
  selected.value
    ? JSON.stringify({ v: 2, condition: { id: selected.value.id, version: selected.value.publishedVersion } })
    : '',
);
const objects = ref<{ id: string; name: string }[]>([]);
const nextObjects = ref<number | null>(null);
const objectQuery = ref('');
const objectId = ref<string>();

const editOpen = ref(q('sub') === 'edit' || q('sub') === 'new');
const editing = ref<api.BusinessCondition | null>(null);
const types = ref<string[]>([]);
const fields = ref<api.Property[]>([]);
const refs = ref<api.BusinessCondition[]>([]);
const refCursor = ref<number | null>(null);
const preparing = ref(false);
const editError = ref('');
const baseline = ref('');

const blank = (): api.ConditionDefinition => ({
  name: '',
  description: '',
  objectType: '',
  expression: { kind: 'all', children: [{ kind: 'field', op: 'eq', value: '' }] },
  freshnessSeconds: 300,
});
const draft = ref<api.ConditionDefinition>(blank());
const draftKey = ref('');
const context = () => JSON.stringify([currentApiContext(), auth.user?.code]);
let epoch = 0, listSeq = 0, detailSeq = 0, objectSeq = 0, fieldsSeq = 0, alive = true;
const fail = (e: unknown) => (e instanceof Error ? e.message : '请求未完成，请刷新核对');
const editDirty = computed(() => editOpen.value && JSON.stringify([draft.value, types.value]) !== baseline.value);
const guard = useUnsavedGuard(editDirty);

const labels: Record<string, string> = {
  true: '已满足',
  false: '未满足',
  unknown: '无法核验',
  conflict: '证据冲突',
};
const truthTone = (truth: string): StatusTone => (truth === 'true' ? 'normal' : truth === 'false' ? 'draft' : 'warning');
const rowStatusText = (row: api.BusinessCondition) =>
  row.retired ? '已删除' : !row.publishedVersion ? '草稿' : row.enabled ? `已发布 · v${row.publishedVersion}` : '已停用';
const rowStatusTone = (row: api.BusinessCondition): StatusTone =>
  row.retired ? 'draft' : !row.publishedVersion ? 'warning' : row.enabled ? 'normal' : 'draft';

async function load(direction: 'reset' | 'next' | 'prev' = 'reset') {
  const seq = ++listSeq, revision = epoch;
  loading.value = true;
  error.value = '';
  let after = 0;
  if (direction === 'next' && next.value !== null) {
    after = next.value;
    cursors.value = [...cursors.value, next.value];
  } else if (direction === 'prev' && cursors.value.length > 1) {
    cursors.value = cursors.value.slice(0, -1);
    after = cursors.value[cursors.value.length - 1];
  } else {
    cursors.value = [0];
    after = 0;
  }
  try {
    const data = await api.list(search.value, after, undefined, retired.value);
    if (alive && seq === listSeq && revision === epoch) {
      rows.value = data.items;
      next.value = data.nextAfter;
      if (!firstId.value && data.items[0]?.id) firstId.value = data.items[0].id;
      const condId = q('cond');
      if (condId && !selected.value) {
        const matched = data.items.find((r) => r.id === condId);
        if (matched) void choose(matched, true, false);
      } else if (!condId && !listMode.value && !q('sub') && !selected.value && data.items[0]) {
        void choose(data.items[0], true, false);
      }
    }
  } catch (e) {
    if (alive && revision === epoch && seq === listSeq) error.value = fail(e);
  } finally {
    if (seq === listSeq) loading.value = false;
  }
}

async function choose(row: api.BusinessCondition, fromWrite = false, pushRoute = true) {
  if (busy.value && !fromWrite) return;
  const seq = ++detailSeq;
  objectSeq++;
  selected.value = row;
  lastSelected.value = row.id;
  historyPage.value = 1;
  result.value = null;
  history.value = [];
  objects.value = [];
  nextObjects.value = null;
  objectId.value = undefined;
  objectQuery.value = '';
  error.value = '';
  detailLoading.value = true;
  if (pushRoute) {
    void navigate({ ...route.query, cond: row.id, mode: undefined, tab: undefined, sub: undefined }, true);
  }
  try {
    const [log, data] = await Promise.all([api.observations(row.id), api.choices(row.id)]);
    if (seq === detailSeq && alive) {
      history.value = log.items;
      objects.value = data.items;
      nextObjects.value = data.nextPage;
    }
  } catch (e) {
    if (seq === detailSeq) error.value = fail(e);
  } finally {
    if (seq === detailSeq) detailLoading.value = false;
  }
}

function pickById(id: string) {
  const matched = rows.value.find((r) => r.id === id);
  if (matched) void choose(matched);
}

function toCatalog() {
  if (selected.value) lastSelected.value = selected.value.id;
  selected.value = null;
  result.value = null;
  history.value = [];
  void navigate({ ...route.query, cond: undefined, mode: 'list', tab: undefined, sub: undefined }, true);
}

async function choices(more = false) {
  if (!selected.value || busy.value) return;
  const row = selected.value;
  const selection = detailSeq;
  const seq = ++objectSeq;
  error.value = '';
  try {
    const data = await api.choices(row.id, objectQuery.value, more ? nextObjects.value || 1 : 1);
    if (alive && seq === objectSeq && selection === detailSeq) {
      objects.value = more ? [...objects.value, ...data.items] : data.items;
      nextObjects.value = data.nextPage;
    }
  } catch (e) {
    if (alive && seq === objectSeq && selection === detailSeq) error.value = fail(e);
  }
}

async function inspect() {
  if (!selected.value || !objectId.value || busy.value) return;
  const row = selected.value, revision = epoch, selection = detailSeq, id = objectId.value;
  busy.value = true;
  error.value = '';
  try {
    const value = await api.evaluate(row, id);
    if (alive && revision === epoch && selection === detailSeq) {
      result.value = value;
      const observations = await api.observations(row.id);
      if (alive && revision === epoch && selection === detailSeq) {
        history.value = observations.items;
        historyPage.value = 1;
      }
    }
  } catch (e) {
    if (revision === epoch) error.value = fail(e);
  } finally {
    if (revision === epoch) busy.value = false;
  }
}

async function fieldsForType() {
  const code = types.value[0], seq = ++fieldsSeq;
  fields.value = [];
  refs.value = [];
  refCursor.value = null;
  if (!code) {
    preparing.value = false;
    return;
  }
  preparing.value = true;
  editError.value = '';
  try {
    const accumulated: api.Property[] = [];
    let offset: number | null = 0;
    do {
      const page = await goals.definition('objects', code, 'properties', offset);
      if (!alive || seq !== fieldsSeq || !editOpen.value) return;
      accumulated.push(...(page.data as { value: api.Property }[]).map((r) => r.value));
      offset = page.nextOffset as number | null;
    } while (offset !== null);
    const choices = await api.list('', 0, code);
    if (alive && seq === fieldsSeq && editOpen.value) {
      fields.value = accumulated;
      refs.value = choices.items.filter((r) => r.id !== editing.value?.id);
      refCursor.value = choices.nextAfter;
    }
  } catch (e) {
    if (seq === fieldsSeq) editError.value = fail(e);
  } finally {
    if (seq === fieldsSeq) preparing.value = false;
  }
}

async function moreReferences() {
  const seq = fieldsSeq;
  try {
    const data = await api.list('', refCursor.value || 0, types.value[0]);
    if (alive && seq === fieldsSeq && editOpen.value) {
      refs.value.push(...data.items.filter((r) => r.id !== editing.value?.id));
      refCursor.value = data.nextAfter;
    }
  } catch (e) {
    if (alive && seq === fieldsSeq) editError.value = fail(e);
  }
}

function edit(row?: api.BusinessCondition) {
  draftKey.value = crypto.randomUUID();
  editing.value = row || null;
  draft.value = row ? JSON.parse(JSON.stringify(row.draft)) : blank();
  types.value = row ? [row.objectType] : [];
  editError.value = '';
  editOpen.value = true;
  baseline.value = JSON.stringify([draft.value, types.value]);
  void navigate({ ...route.query, cond: row?.id ?? route.query.cond, sub: row ? 'edit' : 'new' }, true);
}

function closeEditor() {
  if (busy.value) return;
  void guard(() => {
    editOpen.value = false;
    fieldsSeq++;
    preparing.value = false;
    void navigate({ ...route.query, sub: undefined }, true);
  });
}

function openMaintenance() {
  maintenanceOpen.value = true;
  void navigate({ ...route.query, sub: 'facts' }, true);
}
function closeMaintenance() {
  maintenanceOpen.value = false;
  void navigate({ ...route.query, sub: undefined }, true);
}

async function save() {
  if (busy.value || preparing.value) return;
  busy.value = true;
  editError.value = '';
  const revision = epoch;
  try {
    const row = await api.save(
      { ...draft.value, objectType: types.value[0] || '', expectedVersion: editing.value?.version },
      editing.value?.id,
      draftKey.value,
    );
    if (revision === epoch && alive) {
      editOpen.value = false;
      await load();
      if (!alive || revision !== epoch) return;
      await choose(row, true, false);
      void navigate({ ...route.query, cond: row.id, sub: undefined }, true);
      message.success('草稿已保存，发布后供其他能力引用');
    }
  } catch (e) {
    if (revision === epoch) editError.value = fail(e);
  } finally {
    if (revision === epoch) busy.value = false;
  }
}

async function control(row: api.BusinessCondition, op: 'publish' | 'enable' | 'disable' | 'delete') {
  if (busy.value) return;
  const revision = epoch;
  busy.value = true;
  error.value = '';
  try {
    const updated = op === 'delete' ? await api.remove(row) : await api.control(row, op);
    if (revision === epoch && alive) {
      await load();
      if (!alive || revision !== epoch) return;
      await choose(updated, true, false);
      message.success(op === 'publish' ? '已发布新版本；原版本保留' : '状态已更新');
    }
  } catch (e) {
    if (revision === epoch) error.value = fail(e);
  } finally {
    if (revision === epoch) busy.value = false;
  }
}

async function confirmDelete(selected: api.BusinessCondition) {
  const ok = await confirmStore.ask({
    title: '删除业务条件',
    target: selected.name,
    okText: '删除',
    danger: true,
    impact: '删除后停止未来引用，保留原版本与观察记录。',
  });
  if (ok) await control(selected, 'delete');
}

async function copyReference() {
  if (!selected.value) return;
  try {
    await navigator.clipboard.writeText(
      JSON.stringify({
        v: 2,
        condition: { id: selected.value.id, version: selected.value.publishedVersion },
      }),
    );
    message.success('已复制固定版本引用，可粘贴到动作提交条件或规则表达式');
  } catch {
    error.value = '复制失败，请在详情中查看引用';
  }
}

const catalogColumns = [
  { title: '条件名称', key: 'name', width: 220, ellipsis: true },
  { title: '适用对象', key: 'objectType', width: 160, ellipsis: true },
  { title: '证据有效期', key: 'freshness', width: 130 },
  { title: '备注', key: 'desc', ellipsis: true },
  { title: '状态', key: 'status', width: 150 },
];
const customCatalogRow = (record: api.BusinessCondition) => ({ onClick: () => void choose(record), class: 'cond-click-row' });

const returnId = computed(() => q('cond') || lastSelected.value || firstId.value);
const switcherItems = computed<EntitySwitcherItem[]>(() => rows.value.map((r) => ({
  id: r.id,
  name: r.name,
  group: r.draft?.objectType || r.objectType || '业务条件',
  countText: `${r.draft?.freshnessSeconds ?? 300} 秒`,
  statusText: rowStatusText(r),
  statusTone: rowStatusTone(r),
})));

const detailTabs: DetailTab[] = [
  { key: 'verify', label: '核验对象' },
  { key: 'history', label: '观察记录' },
  { key: 'definition', label: '条件定义' },
];

const headerFacts = computed(() => selected.value ? [
  ['适用对象', selected.value.draft.objectType || selected.value.objectType || '—'],
  ['已发布版本', selected.value.publishedVersion ? `v${selected.value.publishedVersion}` : '尚未发布'],
  ['证据有效期', `${selected.value.draft.freshnessSeconds} 秒`],
] : []);

const moreMenuItems = computed<ActionMenuItem[]>(() => {
  const row = selected.value;
  if (!row) return [];
  return [
    { key: 'facts', label: '持续事实维护' },
    ...(canManage.value && !row.retired && row.publishedVersion ? [{ key: 'toggle', label: row.enabled ? '停用条件' : '启用条件', disabled: busy.value }] : []),
    ...(row.publishedVersion && !row.retired ? [{ key: 'copy', label: '复制固定版本引用' }] : []),
    ...(canManage.value && !row.retired ? [{ key: 'delete', label: '删除条件', danger: true, disabled: busy.value }] : []),
  ];
});
function onMoreSelect(key: string) {
  const row = selected.value;
  if (key === 'facts') { openMaintenance(); return; }
  if (!row) return;
  if (key === 'toggle') { void control(row, row.enabled ? 'disable' : 'enable'); return; }
  if (key === 'copy') { void copyReference(); return; }
  if (key === 'delete') { void confirmDelete(row); }
}

const objectSelectOptions = computed(() => objects.value.map((o) => ({ value: o.id, label: o.name })));
const openRulesPage = () => router.push({ path: '/build/ontology/rules', query: { ontology: currentApiContext().ontologyId } });

watch(types, (value, previous) => {
  if (!editing.value && value[0] !== previous?.[0]) draft.value.expression = blank().expression;
  draft.value.objectType = value[0] || '';
  void fieldsForType();
});
watch(objectId, () => { result.value = null; });
watch(retired, () => {
  detailSeq++; objectSeq++; selected.value = null; history.value = []; result.value = null; detailLoading.value = false;
  void load();
});
watch(() => [q('cond'), q('sub'), q('mode')], ([condId, sub, mode]) => {
  maintenanceOpen.value = sub === 'facts';
  if (sub === 'edit' || sub === 'new') {
    editOpen.value = true;
  } else {
    editOpen.value = false;
  }
  if (mode === 'list') {
    if (selected.value) lastSelected.value = selected.value.id;
    selected.value = null;
    result.value = null;
    history.value = [];
  } else if (!condId && !sub && !selected.value && rows.value[0]) {
    void choose(rows.value[0], true, false);
  } else if (condId && selected.value?.id !== condId) {
    const matched = rows.value.find((r) => r.id === condId);
    if (matched) void choose(matched, true, false);
  }
});
watch(
  context,
  () => {
    epoch++;
    firstId.value = ''; lastSelected.value = '';
    maintenanceOpen.value = false;
    listSeq++; detailSeq++; objectSeq++; fieldsSeq++;
    rows.value = []; selected.value = null; history.value = []; result.value = null;
    objects.value = []; nextObjects.value = null; objectId.value = undefined;
    editOpen.value = false; busy.value = false; preparing.value = false; detailLoading.value = false;
    void load();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  alive = false;
  epoch++; listSeq++; detailSeq++; objectSeq++; fieldsSeq++;
});
</script>

<template>
  <Teleport v-if="extraMounted && !editOpen && !maintenanceOpen" to="#page-extra">
    <a-button v-if="!listMode && selected" @click="toCatalog">
      <template #icon><UnorderedListOutlined /></template>
      全部条件
    </a-button>
  </Teleport>

  <!-- 第 3 级 A：新建 / 编辑业务条件子界面（替代 960px 弹窗） -->
  <SubPage v-if="editOpen" :title="editing ? `编辑业务条件 · ${editing.name}` : '新建业务条件'"
    :back-label="editing ? '返回条件详情' : '返回条件列表'" :dirty="editDirty" :saving="busy"
    :can-save="canManage && !preparing && !!draft.name.trim() && types.length > 0" save-text="保存草稿"
    @back="closeEditor" @cancel="closeEditor" @save="save">
    <div class="cond-sub-wrap">
      <a-alert v-if="editError" type="error" :message="editError" show-icon />
      <a-form layout="vertical" :disabled="busy">
        <section class="cond-sub-section">
          <h3 class="cond-h3">基本信息</h3>
          <div class="cond-form-grid">
            <a-form-item label="条件名称" required><a-input v-model:value="draft.name" :maxlength="120" /></a-form-item>
            <a-form-item label="证据有效时长（秒）"><a-input-number v-model:value="draft.freshnessSeconds" :min="1" :max="86400" :precision="0" class="cond-wide-input" /></a-form-item>
            <a-form-item label="适用对象类型" required class="cond-wide">
              <GoalResourcePicker v-model="types" kind="objects" single :disabled="busy || !!editing" />
            </a-form-item>
            <a-form-item label="业务说明" class="cond-wide"><a-textarea v-model:value="draft.description" :rows="2" :maxlength="2000" /></a-form-item>
          </div>
        </section>

        <section class="cond-sub-section">
          <div class="cond-sub-head">
            <h3 class="cond-h3">满足哪些条件 <InfoTip text="保存草稿不会替换已发布版本；引用其他条件时固定版本；缺少事实不会当作条件不成立。" /></h3>
          </div>
          <a-spin :spinning="preparing">
            <ConditionTree v-model="draft.expression" :fields="fields" :references="refs" :object-type="types[0]" :disabled="busy || preparing" />
            <div v-if="refCursor" class="cond-more-refs">
              <button type="button" class="ui-text-btn" @click="moreReferences">加载更多可引用条件</button>
            </div>
          </a-spin>
        </section>
      </a-form>
    </div>
  </SubPage>

  <!-- 第 3 级 B：持续事实维护子界面（替代 880px 抽屉） -->
  <SubPage v-else-if="maintenanceOpen" title="持续事实维护" :back-label="selected ? '返回条件详情' : '返回条件列表'"
    readonly @back="closeMaintenance">
    <div class="cond-facts-wrap">
      <ConditionFacts :condition-id="selected?.id" :disabled="!canManage" />
    </div>
  </SubPage>

  <!-- 第 1 级：业务条件目录页（?mode=list 或空库） -->
  <CatalogPage v-else-if="listMode || !selected" title="业务条件">
    <template #filters>
      <a-input-search v-model:value="search" placeholder="搜索业务条件..." allow-clear class="cond-search-input" @search="load()" />
      <a-checkbox v-model:checked="retired">已删除</a-checkbox>
      <a-button :loading="loading" @click="load()">刷新</a-button>
    </template>
    <template #actions>
      <a-button v-if="listMode && returnId" @click="pickById(returnId)">返回条件详情</a-button>
      <a-button @click="openMaintenance">持续维护</a-button>
      <a-button @click="openRulesPage">规则与自动化</a-button>
      <a-button type="primary" :disabled="!canManage || busy" @click="edit()">新建条件</a-button>
    </template>

    <a-alert v-if="error" type="error" :message="error" show-icon class="cond-inline-alert" />
    <a-table :columns="catalogColumns" :data-source="rows" :loading="loading" :pagination="false" row-key="id" size="middle"
      :custom-row="customCatalogRow" :locale="{ emptyText: '尚无业务条件' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'name'"><span class="cond-row-title">{{ record.name }}</span></template>
        <template v-else-if="column.key === 'objectType'"><span class="c-2">{{ record.draft?.objectType || record.objectType || '—' }}</span></template>
        <template v-else-if="column.key === 'freshness'"><span class="num c-2">{{ record.draft?.freshnessSeconds ?? 300 }} 秒</span></template>
        <template v-else-if="column.key === 'desc'"><span class="c-2" :title="record.draft?.description">{{ record.draft?.description || '—' }}</span></template>
        <template v-else-if="column.key === 'status'"><StatusDot :tone="rowStatusTone(record)" :text="rowStatusText(record)" /></template>
      </template>
    </a-table>

    <template #footer>
      <AppPagination variant="cursor" :has-prev="cursors.length > 1" :has-next="next !== null" @prev="load('prev')" @next="load('next')" />
    </template>
  </CatalogPage>

  <!-- 第 2 级：条件详情页 -->
  <DetailPage v-else v-model:tab="selectedTab" :title="selected.name" :tabs="detailTabs" :seed="selected.draft.objectType || selected.objectType || selected.id">
    <template #switcher>
      <EntitySwitcher
        :current-name="selected.name"
        :active-id="selected.id"
        :current-group="selected.draft.objectType || selected.objectType || '业务条件'"
        :items="switcherItems"
        :loading="loading"
        search-placeholder="搜索业务条件..."
        aria-label="切换业务条件"
        unit="条"
        list-label="查看全部条件目录"
        @pick="pickById"
        @back-to-list="toCatalog"
      >
        <template #footer>
          <a-button size="small" type="primary" :disabled="!canManage || busy" @click="edit()">新建条件</a-button>
        </template>
      </EntitySwitcher>
    </template>

    <template #status>
      <StatusDot :tone="rowStatusTone(selected)" :text="rowStatusText(selected)" />
    </template>

    <template v-if="selected.draft.description" #description>{{ selected.draft.description }}</template>

    <template #actions>
      <template v-if="canManage && !selected.retired">
        <a-button :type="selected.publishedVersion ? 'primary' : 'default'" :disabled="busy" @click="edit(selected)">编辑草稿</a-button>
        <a-button :type="selected.publishedVersion ? 'default' : 'primary'" :disabled="busy" @click="control(selected, 'publish')">发布版本</a-button>
      </template>
      <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
    </template>

    <template #meta>
      <div class="cond-fact-bar">
        <span v-for="[label, value] in headerFacts" :key="label" class="cond-fact-item">
          <span class="cond-fact-label">{{ label }}：</span><span class="cond-fact-val" :title="value">{{ value }}</span>
        </span>
      </div>
    </template>

    <a-alert v-if="error" type="error" :message="error" show-icon class="cond-inline-alert" />

    <!-- 页签 1：核验对象 -->
    <div v-if="selectedTab === 'verify'" class="cond-detail-pane">
      <section class="cond-observe">
        <div class="cond-verify-bar">
          <a-input-search v-model:value="objectQuery" :disabled="busy || detailLoading" placeholder="搜索实际对象..." class="cond-obj-search" @search="choices()" />
          <a-select v-model:value="objectId" placeholder="选择需要核验的对象" :options="objectSelectOptions" :disabled="busy || detailLoading" aria-label="核验对象" class="cond-obj-select" />
          <a-button v-if="nextObjects" :disabled="busy" @click="choices(true)">加载更多对象</a-button>
          <a-button type="primary" :loading="busy" :disabled="!objectId || !selected.enabled || !selected.publishedVersion || selected.retired || readonly" @click="inspect">重新核验</a-button>
        </div>

        <div v-if="result" class="cond-result" role="status">
          <div class="cond-result-head">
            <StatusDot :tone="truthTone(result.truth)" :text="labels[result.truth] || result.truth" />
            <span class="cond-muted">读取于 {{ formatDateTime(result.observedAt) }}</span>
          </div>
          <p v-if="result.reason" class="cond-reason">{{ result.reason }}</p>
          <dl class="cond-kv-grid">
            <div v-for="(fact, name) in result.facts" :key="name" class="cond-kv-row">
              <dt>{{ fact.label || name }}</dt>
              <dd>{{ fact.status === 'unknown' ? fact.reason : typeof fact.value === 'boolean' ? (fact.value ? '是' : '否') : fact.value === '' ? '未填写' : (fact.value ?? '空值') }}</dd>
            </div>
          </dl>
          <Disclosure title="推导与来源证据">
            <pre>{{ JSON.stringify(result, null, 2) }}</pre>
          </Disclosure>
        </div>
      </section>
    </div>

    <!-- 页签 2：观察记录 -->
    <div v-else-if="selectedTab === 'history'" class="cond-detail-pane">
      <div class="cond-history-head">
        <h3 class="cond-h3">历史观察记录 <InfoTip text="历史记录保留当时依据，当前最新状态可在“核验对象”页签重新读取。" /></h3>
      </div>
      <a-empty v-if="!history.length" description="还没有观察记录" />
      <div v-else class="cond-observations">
        <div v-for="row in historyPaged.items" :key="row.id" class="observation">
          <div class="observation-head">
            <span class="num">{{ formatDateTime(row.observedAt) }} · 当时{{ labels[row.result.truth] }}</span>
            <StatusDot :tone="row.validity === 'observed' ? 'normal' : 'warning'"
              :text="row.validity === 'invalidated' ? '依赖已变化' : row.validity === 'expired' ? '证据已过期' : '当时观测'" />
          </div>
          <p v-if="row.result.objectId" class="cond-muted">核验对象 {{ row.result.objectId }} · 条件版本 v{{ row.result.version }}</p>
          <p v-if="row.reason" class="cond-reason">{{ row.reason }}</p>
        </div>
      </div>
    </div>

    <!-- 页签 3：条件定义 -->
    <div v-else-if="selectedTab === 'definition'" class="cond-detail-pane">
      <section class="cond-sub-section">
        <div class="cond-sub-head">
          <h3 class="cond-h3">条件规格</h3>
          <a-button v-if="selected.publishedVersion && !selected.retired" @click="copyReference">复制固定版本引用</a-button>
        </div>
        <dl class="cond-kv-grid">
          <div class="cond-kv-row"><dt>适用对象</dt><dd>{{ selected.draft.objectType }}</dd></div>
          <div class="cond-kv-row"><dt>已发布版本</dt><dd class="num">{{ selected.publishedVersion ? `v${selected.publishedVersion}` : '尚未发布' }}</dd></div>
          <div class="cond-kv-row"><dt>证据有效期</dt><dd class="num">{{ selected.draft.freshnessSeconds }} 秒</dd></div>
          <div class="cond-kv-row"><dt>业务说明</dt><dd>{{ selected.draft.description || '—' }}</dd></div>
        </dl>
      </section>

      <Disclosure title="定义与引用详情">
        <dl class="cond-kv-grid">
          <div class="cond-kv-row"><dt>条件标识</dt><dd class="num">{{ selected.id }}</dd></div>
          <div v-if="selected.publishedVersion" class="cond-kv-row"><dt>固定版本引用</dt><dd class="num">{{ selectedReference }}</dd></div>
        </dl>
        <pre class="cond-json">{{ JSON.stringify(selected.draft, null, 2) }}</pre>
      </Disclosure>
    </div>

    <template v-if="selectedTab === 'history' && history.length > 0" #footer>
      <AppPagination v-model:page="historyPage" v-model:size="historySize" :total="history.length" unit="条" :empty="false" />
    </template>
  </DetailPage>
</template>

<style scoped>
.cond-search-input { width: 220px; }
.cond-row-title { color: var(--text-1); font-weight: 500; }
:deep(.cond-click-row) { cursor: pointer; }
.cond-inline-alert { margin: 12px 24px 0; }
.cond-title-desc { min-width: 0; max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.cond-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.cond-fact-item { display: inline-flex; align-items: baseline; min-width: 0; max-width: 340px; }
.cond-fact-label { flex: none; color: var(--text-3); }
.cond-fact-val { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cond-sub-wrap { max-width: 1080px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.cond-detail-pane { padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.cond-facts-wrap { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 16px 24px 20px; }
.cond-sub-section { display: flex; flex-direction: column; gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.cond-sub-section:last-of-type { border-bottom: 0; }
.cond-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.cond-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); display: inline-flex; align-items: center; gap: 6px; }
.cond-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.cond-wide { grid-column: 1 / -1; }
.cond-wide-input { width: 100%; }
.cond-more-refs { margin-top: 8px; }
.cond-observe { display: flex; flex-direction: column; gap: 16px; }
.cond-verify-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cond-obj-search { width: 220px; }
.cond-obj-select { min-width: 240px; flex: 1; max-width: 420px; }
.cond-result { border-top: 1px solid var(--line-subtle, var(--g4)); padding-top: 16px; display: flex; flex-direction: column; gap: 12px; }
.cond-result-head { display: flex; align-items: center; gap: 12px; }
.cond-muted { margin: 0; color: var(--text-3); font-size: var(--font-secondary); }
.cond-reason { margin: 4px 0 0; color: var(--text-2); }
.cond-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.cond-kv-row { display: grid; grid-template-columns: 120px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.cond-kv-row dt { margin: 0; color: var(--text-3); }
.cond-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow-wrap: anywhere; }
.cond-history-head { display: flex; align-items: center; justify-content: space-between; }
.cond-observations { display: flex; flex-direction: column; }
.observation { padding: 12px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.observation-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.cond-json { margin-top: 12px; }
pre { margin: 0; padding: 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); max-height: 360px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--font-secondary); }
@media (max-width: 900px) {
  .cond-title-desc { display: none; }
  .cond-form-grid, .cond-kv-grid { grid-template-columns: minmax(0, 1fr); }
  .cond-sub-wrap, .cond-detail-pane, .cond-facts-wrap { padding: 12px 16px 24px; }
}
</style>
