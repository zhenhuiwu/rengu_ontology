<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import Disclosure from '@/components/Disclosure.vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { message } from 'ant-design-vue';
import {
  PROPERTY_TYPES,
  deleteInterface,
  getInterface,
  interfaceChoices,
  listInterfaces,
  listSharedProperties,
  propertyTypeLabel,
  saveInterface,
  saveSharedProperty,
  type InterfaceDefinition,
  type SharedProperty,
} from '@/api/interfaces';
import { staticContextKey } from '@/api/static';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { usePreviewStore } from '@/stores/preview';
import { useConfirmStore } from '@/stores/confirm';
import { loadMyProfile } from '@/api/profile';
import AppPagination from '@/components/AppPagination.vue';
import InterfaceMappings from './parts/interfaces/InterfaceMappings.vue';
import InterfaceRules from './parts/interfaces/InterfaceRules.vue';
import InterfaceData from './parts/interfaces/InterfaceData.vue';
import SharedPropertyLibraryDrawer from './parts/interfaces/SharedPropertyLibraryDrawer.vue';

const route = useRoute();
const router = useRouter();
const navigate = (query: LocationQueryRaw, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace({ query }));

const preview = usePreviewStore();
const confirm = useConfirmStore();
const read = useReadonly();
const mayManage = ref(false);
const readonly = computed(() => read.readonly.value || !mayManage.value || preview.level('object-types') !== 'manage');
const tab = computed({
  get: () => (typeof route.query.tab === 'string' && ['properties', 'implementations', 'rules', 'data'].includes(route.query.tab) ? route.query.tab : 'properties'),
  set: (v: string) => navigate({ ...route.query, ...(activeId.value ? { interface: activeId.value } : {}), tab: v === 'properties' ? undefined : v }),
});
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const firstId = ref('');
const selected = computed(() => (typeof route.query.interface === 'string' ? route.query.interface : ''));
const activeId = computed(() => selected.value || (!listMode.value ? firstId.value : ''));
const kw = ref('');
const page = ref(1);
const total = ref(0);
const loading = ref(false);
const error = ref('');
const detailLoading = ref(false);
const detailError = ref('');
const interfaces = ref<InterfaceDefinition[]>([]);
const definition = ref<InterfaceDefinition>();
const viewport = ref<HTMLElement>();
const adaptive = useAdaptivePageSize({
  container: viewport,
  rowHeight: 36,
  rowSelector: '.ant-table-tbody > tr',
  reserve: () => 16,
  max: 100,
  onSizeChange: () => { page.value = 1; },
});
const propertyViewport = ref<HTMLElement | null>(null);
const propertyPage = ref(1);
const propertyPaging = useAdaptivePageSize({ container: propertyViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100, onSizeChange: () => { propertyPage.value = 1; } });
watch(selected, () => { propertyPage.value = 1; });
let listSequence = 0, detailSequence = 0, editSequence = 0, profileSequence = 0, libraryCountSeq = 0;

const editorOpen = ref(false);
const edit = ref(false);
const busy = ref(false);
const formError = ref('');
const choiceLoading = ref(false);
interface EditForm {
  id: string;
  name: string;
  description: string;
  lockVersion: number;
  parents: string[];
  properties: { propertyId: string; required: boolean }[];
}
const blank = (): EditForm => ({ id: createDefinitionCode('interface'), name: '', description: '', lockVersion: 0, parents: [], properties: [] });
const form = ref<EditForm>(blank());
const formSnapshot = ref('');
const editorDirty = computed(() => editorOpen.value && JSON.stringify(form.value) !== formSnapshot.value);
useUnsavedGuard(editorDirty);

const choices = ref<SharedProperty[]>([]);
const parentChoices = ref<InterfaceDefinition[]>([]);

const libraryOpen = ref(route.query.section === 'properties');
const libraryTotal = ref<number | null>(null);
watch(
  () => route.query.section,
  (section) => {
    if (section === 'properties') libraryOpen.value = true;
  },
);
watch(libraryOpen, (open) => {
  if (!open && route.query.section === 'properties') {
    const query = { ...route.query };
    delete query.section;
    void router.replace({ query });
  }
});

const quickPropOpen = ref(false);
const quickPropBusy = ref(false);
const quickPropError = ref('');
const quickProp = reactive({ id: '', name: '', type: 'string', unit: '', description: '' });
const quickPropValid = computed(() => /^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(quickProp.id) && !!quickProp.name.trim());

const context = () => `${staticContextKey()}:interfaces:${activeId.value}`;
const valid = computed(
  () => /^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.value.id)
    && !!form.value.name.trim()
    && (form.value.properties.length > 0 || form.value.parents.length > 0),
);

async function loadList() {
  const seq = ++listSequence, key = staticContextKey();
  loading.value = true;
  error.value = '';
  try {
    const result = await listInterfaces(page.value, adaptive.size.value, kw.value);
    if (seq !== listSequence || key !== staticContextKey()) return;
    total.value = result.total;
    interfaces.value = result.items as InterfaceDefinition[];
    if (!firstId.value) firstId.value = result.items[0]?.id ?? '';
    if (page.value > 1 && !result.items.length) {
      page.value = Math.max(1, Math.ceil(result.total / adaptive.size.value));
    }
  } catch (e) {
    if (seq === listSequence && key === staticContextKey()) {
      error.value = e instanceof Error ? e.message : String(e);
      interfaces.value = [];
      total.value = 0;
    }
  } finally {
    if (seq === listSequence && key === staticContextKey()) loading.value = false;
  }
}

async function loadLibraryTotal() {
  const seq = ++libraryCountSeq, key = staticContextKey();
  try {
    const result = await listSharedProperties(1, 1, '');
    if (seq === libraryCountSeq && key === staticContextKey()) libraryTotal.value = result.total;
  } catch {
    if (seq === libraryCountSeq && key === staticContextKey()) libraryTotal.value = null;
  }
}

async function loadDetail() {
  const seq = ++detailSequence, key = context(), id = activeId.value;
  definition.value = undefined;
  detailError.value = '';
  detailLoading.value = false;
  if (!id) return;
  detailLoading.value = true;
  try {
    const row = await getInterface(id);
    if (seq === detailSequence && key === context()) definition.value = row;
  } catch (e) {
    if (seq === detailSequence && key === context()) detailError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === detailSequence && key === context()) detailLoading.value = false;
  }
}

watch(staticContextKey, async () => {
  const seq = ++profileSequence, key = staticContextKey();
  mayManage.value = false;
  try {
    const profile = await loadMyProfile();
    if (seq === profileSequence && key === staticContextKey()) mayManage.value = profile?.func['object-types'] === 'manage';
  } catch { /* Editing requires a confirmed permission. */ }
}, { immediate: true });

watch(staticContextKey, () => {
  firstId.value = '';
  interfaces.value = [];
  total.value = 0;
  page.value = 1;
  kw.value = '';
  libraryTotal.value = null;
  void loadLibraryTotal();
}, { immediate: true });

watch([staticContextKey, kw, page, adaptive.size], loadList, { immediate: true });
watch(kw, () => { page.value = 1; });
watch(context, () => {
  editSequence++;
  editorOpen.value = false;
  quickPropOpen.value = false;
  busy.value = false;
  choiceLoading.value = false;
  void loadDetail();
}, { immediate: true });

onBeforeUnmount(() => {
  listSequence++;
  detailSequence++;
  editSequence++;
  profileSequence++;
  libraryCountSeq++;
});

function pick(id: string) {
  void navigate({ ...route.query, mode: undefined, interface: id, tab: undefined }, true);
}
function toCatalog() {
  void navigate({ ...route.query, mode: 'list', tab: undefined }, true);
}
const switcherItems = computed<EntitySwitcherItem[]>(() => interfaces.value.map((row) => ({
  id: row.id,
  name: row.name,
  countText: row.properties?.length ? `${row.properties.length} 属性` : undefined,
})));
function catalogRowProps(record: { id: string }) {
  return { onClick: () => pick(record.id), class: 'oi-click-row' };
}
function pickSharedProp(v: string) {
  form.value.properties.push({ propertyId: v, required: false });
}

async function editDefinition(row?: InterfaceDefinition) {
  if (readonly.value) return;
  const seq = ++editSequence, key = context();
  edit.value = !!row;
  formError.value = '';
  form.value = row
    ? {
        id: row.id,
        name: row.name,
        description: row.description,
        lockVersion: row.lockVersion,
        parents: [...row.parents],
        properties: row.properties.map((p) => ({ ...p })),
      }
    : blank();
  formSnapshot.value = JSON.stringify(form.value);
  editorOpen.value = true;
  choiceLoading.value = true;
  try {
    const [result, parents] = await Promise.all([
      interfaceChoices<SharedProperty>('/shared-properties'),
      interfaceChoices<InterfaceDefinition>('/object-interfaces'),
    ]);
    if (seq === editSequence && key === context()) {
      choices.value = result;
      parentChoices.value = parents.filter((p) => p.id !== form.value.id);
    }
  } catch (e) {
    if (seq === editSequence && key === context()) formError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === editSequence && key === context()) choiceLoading.value = false;
  }
}

const selectedProperties = computed(() => form.value.properties.map((row) => ({ ...row, definition: choices.value.find((p) => p.id === row.propertyId) })));
const availableProperties = computed(() =>
  choices.value
    .filter((p) => !form.value.properties.some((r) => r.propertyId === p.id))
    .map((p) => ({ value: p.id, label: `${p.name} · ${propertyTypeLabel(p.type)}` })),
);

function openQuickProperty() {
  if (readonly.value || busy.value || choiceLoading.value) return;
  quickPropError.value = '';
  Object.assign(quickProp, { id: createDefinitionCode('shared'), name: '', type: 'string', unit: '', description: '' });
  quickPropOpen.value = true;
}

function closeQuickProperty() {
  if (quickPropBusy.value) return;
  quickPropOpen.value = false;
}

async function saveQuickProperty() {
  if (readonly.value || quickPropBusy.value || !quickPropValid.value) return;
  const key = context();
  const seq = editSequence;
  quickPropBusy.value = true;
  quickPropError.value = '';
  try {
    const created = await saveSharedProperty(
      {
        id: quickProp.id,
        name: quickProp.name.trim(),
        type: quickProp.type,
        unit: quickProp.unit,
        description: quickProp.description,
      },
      false,
    );
    if (key !== context() || seq !== editSequence) return;
    choices.value = [...choices.value, created];
    if (!form.value.properties.some((p) => p.propertyId === created.id)) {
      form.value.properties.push({ propertyId: created.id, required: false });
    }
    quickPropOpen.value = false;
    message.success(`已新建共享属性「${created.name}」并加入接口`);
    void loadLibraryTotal();
  } catch (e) {
    if (key === context() && seq === editSequence) {
      quickPropError.value = e instanceof Error ? e.message : String(e);
    }
  } finally {
    if (key === context() && seq === editSequence) quickPropBusy.value = false;
  }
}

async function save() {
  if (readonly.value || !valid.value || busy.value || choiceLoading.value) return;
  const seq = editSequence, key = context();
  busy.value = true;
  formError.value = '';
  try {
    const row = await saveInterface(
      {
        id: form.value.id,
        name: form.value.name.trim(),
        description: form.value.description,
        ...(edit.value ? { lockVersion: form.value.lockVersion } : {}),
        properties: form.value.properties,
        parents: form.value.parents,
      },
      edit.value,
    );
    if (seq !== editSequence || key !== context()) return;
    formSnapshot.value = JSON.stringify(form.value);
    editorOpen.value = false;
    message.success('接口已保存');
    await navigate({ ...route.query, interface: row.id });
    await Promise.all([loadDetail(), loadList()]);
  } catch (e) {
    if (seq === editSequence && key === context()) formError.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (seq === editSequence && key === context()) busy.value = false;
  }
}

async function remove(row: InterfaceDefinition) {
  if (readonly.value || busy.value) return;
  const key = context(), seq = editSequence;
  const ok = await confirm.ask({
    title: '删除对象接口',
    target: row.name,
    impact: '删除接口定义和实现映射，保留对象及其原始数据。已有通用规则时需先删除规则。',
    danger: true,
    okText: '删除',
  });
  if (!ok || key !== context() || seq !== editSequence || readonly.value) return;
  busy.value = true;
  try {
    await deleteInterface(row);
    if (key !== context() || seq !== editSequence) return;
    message.success('已删除');
    firstId.value = '';
    await navigate({ ...route.query, interface: undefined, tab: undefined });
    await Promise.all([loadList(), loadDetail()]);
  } catch (e) {
    if (key === context() && seq === editSequence) message.error(e instanceof Error ? e.message : String(e));
  } finally {
    if (key === context() && seq === editSequence) busy.value = false;
  }
}

async function close() {
  if (busy.value || quickPropOpen.value) return;
  if (editorDirty.value && !(await confirmDiscard())) return;
  editSequence++;
  editorOpen.value = false;
  choiceLoading.value = false;
}

async function refresh() {
  await Promise.all([loadList(), loadDetail(), loadLibraryTotal()]);
}

function handleLibraryChanged(nextTotal?: number) {
  if (typeof nextTotal === 'number') libraryTotal.value = nextTotal;
  else void loadLibraryTotal();
  void loadDetail();
}

const catalogColumns = [
  { title: '接口名称', key: 'name', width: 240, ellipsis: true },
  { title: '业务说明', key: 'description', ellipsis: true },
  { title: '属性数', key: 'props', width: 110, align: 'right' as const },
];

const propColumns = [
  { title: '属性名称', dataIndex: 'name', width: 220 },
  { title: '数据类型', key: 'type', width: 140 },
  { title: '单位', dataIndex: 'unit', width: 100 },
  { title: '必须映射', key: 'required', width: 110 },
  { title: '业务说明', dataIndex: 'description', ellipsis: true },
];

const detailTabs: DetailTab[] = [
  { key: 'properties', label: '属性' },
  { key: 'implementations', label: '实现对象' },
  { key: 'rules', label: '通用规则' },
  { key: 'data', label: '对象数据' },
];

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'library', label: '共享属性库' },
  { key: 'refresh', label: '刷新数据' },
  { key: 'copy', label: '复制调用标识', disabled: !definition.value?.id },
  { key: 'delete', label: '删除对象接口', danger: true, disabled: readonly.value || busy.value || !definition.value },
]);

async function copyIdentifier() {
  if (!definition.value?.id) return;
  try {
    await navigator.clipboard?.writeText(definition.value.id);
    message.success('已复制调用标识');
  } catch {
    message.info(`调用标识：${definition.value.id}`);
  }
}

function onMoreSelect(key: string) {
  if (key === 'library') { libraryOpen.value = true; return; }
  if (key === 'refresh') { void refresh(); return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete' && definition.value) { void remove(definition.value); }
}
</script>

<template>
  <!-- 第 3 级：共享属性库子界面 -->
  <SharedPropertyLibraryDrawer v-model:open="libraryOpen" :readonly="readonly" @changed="handleLibraryChanged" />

  <!-- 第 3 级：新建 / 编辑对象接口子界面 -->
  <SubPage v-if="!libraryOpen && editorOpen" :title="`${edit ? '编辑' : '新建'}对象接口${edit && form.name ? ` · ${form.name}` : ''}`"
    :back-label="edit ? '返回接口详情' : '返回对象接口'" :dirty="editorDirty" :saving="busy"
    :can-save="!readonly && valid && !choiceLoading && !(!!formError && !choices.length)" :readonly="readonly"
    @back="close" @cancel="close" @save="save">
    <div class="oi-sub-wrap">
      <a-alert v-if="formError" type="error" show-icon :message="formError" class="oi-alert" />
      <a-form layout="vertical" :disabled="busy || readonly" class="oi-form">
        <section class="oi-section">
          <h3 class="oi-h3">基本信息</h3>
          <div class="oi-grid">
            <a-form-item label="接口名称" required><a-input v-model:value="form.name" :maxlength="128" placeholder="例如：传感器、可验收工单" /></a-form-item>
            <a-form-item label="继承父接口">
              <a-select v-model:value="form.parents" mode="multiple" show-search option-filter-prop="label" :loading="choiceLoading"
                :disabled="choiceLoading || busy" :options="parentChoices.map((p) => ({ value: p.id, label: p.name }))" placeholder="可选：选择父接口" />
            </a-form-item>
          </div>
          <a-form-item label="业务说明"><a-textarea v-model:value="form.description" :auto-size="{ minRows: 2, maxRows: 4 }" :maxlength="2000" /></a-form-item>
          <Disclosure title="调用标识（高级）">
            <a-form-item label="调用标识" class="oi-code-item">
              <DefinitionCodeInput v-model:value="form.id" :disabled="edit || busy || readonly" />
              <div v-if="form.id && !/^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.id)" class="c-error t-12">仅允许字母、数字、下划线、点、冒号或连字符</div>
            </a-form-item>
          </Disclosure>
        </section>

        <section class="oi-section">
          <div class="oi-section-head">
            <h3 class="oi-h3">接口属性</h3>
            <a-button size="small" :disabled="readonly || busy || choiceLoading" @click="openQuickProperty">新建共享属性并加入</a-button>
          </div>
          <a-select :value="undefined" class="oi-picker" show-search option-filter-prop="label" :loading="choiceLoading"
            :disabled="choiceLoading || busy" :options="availableProperties" placeholder="从共享属性库选择并加入接口"
            @change="pickSharedProp" />
          <p v-if="!form.properties.length && !choiceLoading" class="c-3 oi-empty-note">尚未加入属性，可从上方选择已有共享属性或新建。</p>
          <div v-for="(row, index) in selectedProperties" :key="row.propertyId" class="oi-prop-row">
            <div class="oi-prop-info">
              <span class="oi-row-title">{{ row.definition?.name || row.propertyId }}</span>
              <span class="c-3">{{ propertyTypeLabel(row.definition?.type || '') }}</span>
            </div>
            <div class="oi-prop-ops">
              <a-checkbox v-model:checked="form.properties[index].required">必须映射</a-checkbox>
              <button type="button" class="ui-text-btn oi-danger" @click="form.properties.splice(index, 1)">移除</button>
            </div>
          </div>
        </section>
      </a-form>
    </div>

    <!-- 单层轻量弹窗：新建共享属性 -->
    <a-modal :open="quickPropOpen" title="新建共享属性并加入接口" :width="'min(440px, 94vw)'"
      :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="创建并加入" :confirm-loading="quickPropBusy"
      :closable="!quickPropBusy" :mask-closable="false" :keyboard="!quickPropBusy"
      :cancel-button-props="{ disabled: quickPropBusy }" :ok-button-props="{ disabled: readonly || !quickPropValid || quickPropBusy }"
      @ok="saveQuickProperty" @cancel="closeQuickProperty">
      <a-alert v-if="quickPropError" type="error" show-icon :message="quickPropError" class="oi-alert" />
      <a-form layout="vertical" :disabled="quickPropBusy || readonly">
        <a-form-item label="属性名称" required><a-input v-model:value="quickProp.name" :maxlength="128" /></a-form-item>
        <div class="oi-grid">
          <a-form-item label="数据类型" required><a-select v-model:value="quickProp.type" :options="PROPERTY_TYPES" /></a-form-item>
          <a-form-item label="单位"><a-input v-model:value="quickProp.unit" :maxlength="32" placeholder="例如：℃、元、%" /></a-form-item>
        </div>
        <a-form-item label="说明"><a-textarea v-model:value="quickProp.description" :rows="2" :maxlength="2000" /></a-form-item>
        <Disclosure title="调用标识（高级）">
          <a-form-item label="调用标识" class="oi-code-item">
            <DefinitionCodeInput v-model:value="quickProp.id" :disabled="quickPropBusy || readonly" />
          </a-form-item>
        </Disclosure>
      </a-form>
    </a-modal>
  </SubPage>

  <template v-else-if="!libraryOpen">
    <Teleport v-if="extraMounted" to="#page-extra">
      <a-button @click="libraryOpen = true">共享属性库</a-button>
      <a-button :disabled="readonly" @click="editDefinition()">新建接口</a-button>
    </Teleport>

    <!-- 第 1 级：对象接口目录（仅 ?mode=list 或空库时展示） -->
    <CatalogPage v-if="listMode || !activeId" title="对象接口">
      <template #filters>
        <a-input-search v-model:value="kw" placeholder="搜索接口名称..." allow-clear class="oi-search" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pick(activeId)">返回接口详情</a-button>
        <a-button @click="libraryOpen = true">共享属性库</a-button>
        <a-button type="primary" :disabled="readonly" @click="editDefinition()">新建接口</a-button>
      </template>

      <a-alert v-if="error" type="error" show-icon :message="error" class="oi-inline-alert" />
      <div ref="viewport" class="paged-scroll">
        <a-table :columns="catalogColumns" :data-source="interfaces" :loading="loading" :pagination="false" row-key="id" size="middle"
          :custom-row="catalogRowProps">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'"><span class="oi-row-title">{{ record.name }}</span></template>
            <template v-else-if="column.key === 'description'"><span class="c-2">{{ record.description || '—' }}</span></template>
            <template v-else-if="column.key === 'props'"><span class="num c-2">{{ record.properties?.length ?? '—' }}</span></template>
          </template>
        </a-table>
      </div>

      <template #footer>
        <AppPagination v-model:page="page" v-model:size="adaptive.size.value" :total="total" unit="个" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 2 级：对象接口详情（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="tab" :title="definition?.name || activeId" :tabs="detailTabs" :seed="activeId">
      <template #switcher>
        <EntitySwitcher
          :current-name="definition?.name || activeId"
          :active-id="activeId"
          :items="switcherItems"
          :loading="loading"
          :total="total"
          :page="page"
          :size="adaptive.size.value"
          :kw="kw"
          search-placeholder="搜索接口名称..."
          empty-text="没有匹配的对象接口"
          aria-label="切换对象接口"
          unit="个"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:page="page = $event"
          @update:size="adaptive.size.value = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button size="small" @click="libraryOpen = true">共享属性库</a-button>
            <a-button type="primary" size="small" :disabled="readonly" @click="editDefinition()">新建接口</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template v-if="definition?.resolvedProperties?.length" #status>
        <span class="oi-chip">{{ definition.resolvedProperties.length }} 个属性</span>
      </template>

      <template #actions>
        <a-button type="primary" :disabled="readonly || busy || !definition" @click="definition && editDefinition(definition)">编辑接口</a-button>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="definition?.description" #description>
        <p class="oi-hero-desc">{{ definition.description }}</p>
      </template>

      <a-spin v-if="detailLoading" class="oi-center-pad" />
      <a-alert v-else-if="detailError" type="error" show-icon :message="detailError" class="oi-inline-alert">
        <template #action><a-button size="small" @click="loadDetail">重试</a-button></template>
      </a-alert>
      <template v-else-if="definition">
        <div v-if="tab === 'properties'" class="oi-tab-pane">
          <div ref="propertyViewport" class="paged-scroll">
            <a-table size="middle" :pagination="false" row-key="id" :data-source="definition.resolvedProperties.slice((propertyPage - 1) * propertyPaging.size.value, propertyPage * propertyPaging.size.value)" :columns="fitColumns(propColumns)" table-layout="fixed">
              <template #bodyCell="{ column, record }">
                <TypeBadge v-if="column.key === 'type'" :type="record.type" :text="propertyTypeLabel(record.type)" />
                <span v-else-if="column.key === 'required'" class="oi-req-chip">{{ record.required ? '必须' : '可选' }}</span>
              </template>
            </a-table>
          </div>
        </div>
        <div v-else class="oi-inner-pad">
          <InterfaceMappings v-if="tab === 'implementations'" :definition="definition" :readonly="readonly" @saved="refresh" />
          <InterfaceRules v-else-if="tab === 'rules'" :definition="definition" :readonly="readonly" @saved="refresh" />
          <InterfaceData v-else-if="tab === 'data'" :definition="definition" />
        </div>
      </template>

      <template v-if="definition && tab === 'properties'" #footer>
        <AppPagination v-model:page="propertyPage" v-model:size="propertyPaging.size.value" :total="definition.resolvedProperties.length" unit="个" :empty="false" />
      </template>
    </DetailPage>
  </template>
</template>

<style scoped>
.oi-search { width: 220px; }
.oi-row-title { color: var(--text-1); font-weight: 500; }
.oi-chip, .oi-req-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
.oi-hero-desc { margin: 0 0 0 48px; color: var(--text-2); font-size: var(--font-body); line-height: 1.6; }
:deep(.oi-click-row) { cursor: pointer; }
.oi-inline-alert { margin: 12px 24px 0; }
.oi-alert { margin-bottom: 12px; }
.oi-title-desc { min-width: 0; max-width: 480px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.oi-center-pad { padding: 32px; display: flex; justify-content: center; }
.oi-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.oi-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.oi-tab-pane :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.oi-inner-pad { flex: 1; min-height: 0; padding: 16px 24px; display: flex; flex-direction: column; }
.oi-sub-wrap { max-width: 960px; padding: 16px 24px 36px; }
.oi-section { padding: 12px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.oi-section:last-child { border-bottom: 0; }
.oi-section-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.oi-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.oi-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.oi-form :deep(.ant-form-item) { margin-bottom: 14px; }
.oi-code-item { max-width: 420px; margin-bottom: 0 !important; }
.oi-picker { max-width: 480px; }
.oi-empty-note { margin: 0; font-size: var(--font-secondary); }
.oi-prop-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 9px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.oi-prop-info { display: flex; align-items: baseline; gap: 12px; min-width: 0; }
.oi-prop-ops { display: flex; align-items: center; gap: 16px; flex: none; }
.oi-danger { color: var(--error); }
@media (max-width: 800px) {
  .oi-title-desc { display: none; }
  .oi-sub-wrap, .oi-inner-pad { padding: 12px 16px; }
  .oi-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
