<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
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
const preview = usePreviewStore();
const confirm = useConfirmStore();
const read = useReadonly();
const mayManage = ref(false);
const readonly = computed(() => read.readonly.value || !mayManage.value || preview.level('object-types') !== 'manage');
const tab = computed({
  get: () => (typeof route.query.tab === 'string' && ['properties', 'implementations', 'rules', 'data'].includes(route.query.tab) ? route.query.tab : 'properties'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v } }),
});
const firstId = ref('');
const selected = computed(() => (typeof route.query.interface === 'string' ? route.query.interface : firstId.value));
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
  rowSelector: '.interface-row, .ant-table-tbody > tr',
  reserve: () => 16,
  max: 100,
  initialSize: 10,
  onSizeChange: () => { page.value = 1; },
});
const propertyViewport = ref<HTMLElement | null>(null);
const propertyPage = ref(1);
const propertyPaging = useAdaptivePageSize({ container: propertyViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { propertyPage.value = 1; } });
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

const context = () => `${staticContextKey()}:interfaces:${selected.value}`;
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
  const seq = ++detailSequence, key = context();
  definition.value = undefined;
  detailError.value = '';
  detailLoading.value = false;
  if (!selected.value) return;
  detailLoading.value = true;
  try {
    const row = await getInterface(selected.value);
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
  void router.replace({ query: { ...route.query, interface: id, tab: 'properties' } });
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
    .map((p) => ({ value: p.id, label: `${p.name} · ${p.id} · ${propertyTypeLabel(p.type)}` })),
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
    await router.replace({ query: { ...route.query, interface: row.id } });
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
    target: `${row.name} · ${row.id}`,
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
    await router.replace({ query: { ...route.query, interface: undefined, tab: undefined } });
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

const propColumns = [
  { title: '属性名称', dataIndex: 'name' },
  { title: '属性编号', dataIndex: 'id' },
  { title: '类型', key: 'type' },
  { title: '单位', dataIndex: 'unit' },
  { title: '必须映射', key: 'required' },
  { title: '说明', dataIndex: 'description' },
];
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-button :loading="loading || detailLoading" @click="refresh">刷新</a-button>
    <a-button @click="libraryOpen = true">
      {{ libraryTotal !== null ? `共享属性库 (${libraryTotal})` : '共享属性库' }}
    </a-button>
    <a-button type="primary" :disabled="readonly" @click="editDefinition()">新建接口</a-button>
  </Teleport>

  <div class="interface-layout">
    <aside class="panel side-list interface-sidebar">
      <div class="search">
        <a-input-search v-model:value="kw" placeholder="搜索接口名称或编号" allow-clear />
      </div>
      <a-alert v-if="error" type="error" show-icon :message="error" />
      <div ref="viewport" class="side-list-items interface-directory">
        <a-spin :spinning="loading">
          <button
            v-for="row in interfaces"
            :key="row.id"
            type="button"
            class="side-list-item interface-row"
            :class="{ active: row.id === selected, selected: row.id === selected }"
            :title="`${row.name} · ${row.id}`"
            :aria-pressed="row.id === selected"
            @click="pick(row.id)"
          >
            <span class="side-list-name">{{ row.name }}</span>
          </button>
          <div v-if="!loading && !interfaces.length && !error" class="interface-empty c-3">暂无接口</div>
        </a-spin>
      </div>
      <div class="side-list-foot"><AppPagination v-model:page="page" v-model:size="adaptive.size.value" variant="simple" :total="total" :empty="false" /></div>
    </aside>

    <section class="panel interface-detail">
      <a-spin v-if="detailLoading" class="detail-loading" />
      <a-result v-else-if="detailError" status="error" title="无法加载接口" :sub-title="detailError">
        <template #extra><a-button @click="loadDetail">重试</a-button></template>
      </a-result>
      <template v-else-if="definition">
        <div class="detail-heading">
          <div class="detail-identity">
            <h2 :title="definition.name">{{ definition.name }}</h2>
          </div>
          <a-space class="detail-actions" wrap>
            <a-button :disabled="readonly || busy" @click="editDefinition(definition)">编辑接口</a-button>
            <a-button danger :disabled="readonly || busy" @click="remove(definition)">删除</a-button>
          </a-space>
        </div>
        <a-tabs v-model:activeKey="tab" class="detail-tabs"><a-tab-pane key="properties" tab="属性"/><a-tab-pane key="implementations" tab="实现对象"/><a-tab-pane key="rules" tab="通用规则"/><a-tab-pane key="data" tab="对象数据"/></a-tabs>
        <div class="detail-content">
          <div v-if="tab === 'properties'" ref="propertyViewport" class="paged-scroll">
            <a-table size="small" :pagination="false" row-key="id" :data-source="definition.resolvedProperties.slice((propertyPage - 1) * propertyPaging.size.value, propertyPage * propertyPaging.size.value)" :columns="fitColumns(propColumns)" table-layout="fixed">
              <template #bodyCell="{ column, record }">
                <span v-if="column.key === 'type'">{{ propertyTypeLabel(record.type) }}</span>
                <span v-else-if="column.key === 'required'">{{ record.required ? '是' : '否' }}</span>
              </template>
            </a-table>
          </div>
          <AppPagination v-if="tab === 'properties'" v-model:page="propertyPage" :size="propertyPaging.size.value" :total="definition.resolvedProperties.length" variant="simple" :empty="false" />
          <InterfaceMappings v-if="tab === 'implementations'" :definition="definition" :readonly="readonly" @saved="refresh" />
          <InterfaceRules v-else-if="tab === 'rules'" :definition="definition" :readonly="readonly" @saved="refresh" />
          <InterfaceData v-else-if="tab === 'data'" :definition="definition" />
        </div>
      </template>
      <div v-else class="detail-loading c-3">选择一个接口查看详情</div>
    </section>
  </div>

  <a-drawer
    :open="editorOpen"
    :title="`${edit ? '编辑' : '新建'}对象接口`"
    :width="'min(720px, 100vw)'"
    :mask-closable="!busy && !quickPropOpen"
    :closable="!busy && !quickPropOpen"
    :keyboard="!busy && !quickPropOpen"
    @close="close"
  >
    <a-alert v-if="formError" type="error" show-icon :message="formError" class="form-error" />
    <a-form layout="vertical" :disabled="busy || readonly">
      <div class="form-grid">
        <a-form-item label="系统编码">
          <DefinitionCodeInput v-model:value="form.id" :disabled="edit || busy || readonly" />
          <div v-if="form.id && !/^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.id)" class="c-error t-12">
            使用字母、数字、下划线、点、冒号或连字符
          </div>
        </a-form-item>
        <a-form-item label="名称" required>
          <a-input v-model:value="form.name" :maxlength="128" />
        </a-form-item>
      </div>
      <a-form-item label="说明">
        <a-textarea v-model:value="form.description" :rows="3" :maxlength="2000" />
      </a-form-item>
      <a-form-item label="继承接口">
        <a-select
          v-model:value="form.parents"
          mode="multiple"
          show-search
          option-filter-prop="label"
          :loading="choiceLoading"
          :disabled="choiceLoading || busy"
          :options="parentChoices.map((p) => ({ value: p.id, label: p.name }))"
          placeholder="选择父接口"
        />
      </a-form-item>
      <a-form-item label="接口属性">
        <div class="property-picker-row">
          <a-select
            :value="undefined"
            class="property-picker-select"
            show-search
            option-filter-prop="label"
            :loading="choiceLoading"
            :disabled="choiceLoading || busy"
            :options="availableProperties"
            placeholder="添加已有共享属性"
            @change="(v: any) => form.properties.push({ propertyId: v, required: false })"
          />
          <a-button :disabled="readonly || busy || choiceLoading" @click="openQuickProperty">新建共享属性并加入</a-button>
        </div>
        <a-empty v-if="!form.properties.length && !choiceLoading" description="选择接口使用的共享属性" class="property-empty" />
        <div v-for="(row, index) in selectedProperties" :key="row.propertyId" class="selected-property">
          <div>
            <span>{{ row.definition?.name || row.propertyId }}</span>
            <span class="c-3 t-12">{{ row.propertyId }} · {{ propertyTypeLabel(row.definition?.type || '') }}</span>
          </div>
          <a-space>
            <a-checkbox v-model:checked="form.properties[index].required">必须映射</a-checkbox>
            <a-button type="text" danger size="small" @click="form.properties.splice(index, 1)">移除</a-button>
          </a-space>
        </div>
      </a-form-item>
    </a-form>
    <template #footer>
      <div class="ui-drawer-foot">
        <a-button :disabled="busy" @click="close">取消</a-button>
        <a-button
          type="primary"
          :loading="busy"
          :disabled="readonly || !valid || choiceLoading || (!!formError && !choices.length)"
          @click="save"
        >
          保存
        </a-button>
      </div>
    </template>
  </a-drawer>

  <a-modal
    :open="quickPropOpen"
    :z-index="1050"
    title="新建共享属性并加入接口"
    :width="'min(520px, 94vw)'"
    :body-style="{ maxHeight: '72vh', overflowY: 'auto' }"
    ok-text="创建并加入"
    :confirm-loading="quickPropBusy"
    :closable="!quickPropBusy"
    :mask-closable="false"
    :keyboard="!quickPropBusy"
    :cancel-button-props="{ disabled: quickPropBusy }"
    :ok-button-props="{ disabled: readonly || !quickPropValid || quickPropBusy }"
    @ok="saveQuickProperty"
    @cancel="closeQuickProperty"
  >
    <a-alert v-if="quickPropError" type="error" show-icon :message="quickPropError" class="form-error" />
    <a-form layout="vertical" :disabled="quickPropBusy || readonly">
      <div class="form-grid">
        <a-form-item label="系统编码">
          <DefinitionCodeInput v-model:value="quickProp.id" :disabled="quickPropBusy || readonly" />
          <div v-if="quickProp.id && !/^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(quickProp.id)" class="c-error t-12">
            使用字母、数字、下划线、点、冒号或连字符
          </div>
        </a-form-item>
        <a-form-item label="名称" required>
          <a-input v-model:value="quickProp.name" :maxlength="128" />
        </a-form-item>
        <a-form-item label="数据类型" required>
          <a-select v-model:value="quickProp.type" :options="PROPERTY_TYPES" :dropdown-style="{ zIndex: 1060 }" />
        </a-form-item>
        <a-form-item label="单位">
          <a-input v-model:value="quickProp.unit" :maxlength="32" placeholder="如 ℃、元、%" />
        </a-form-item>
      </div>
      <a-form-item label="说明">
        <a-textarea v-model:value="quickProp.description" :rows="2" :maxlength="2000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <SharedPropertyLibraryDrawer v-model:open="libraryOpen" :readonly="readonly" @changed="handleLibraryChanged" />
</template>

<style scoped>
.interface-layout { flex: 1; min-height: 0; min-width: 0; display: flex; gap: var(--gap); }
.interface-empty { padding: var(--space-4); text-align: center; }
.search { padding: var(--space-3) var(--space-3) var(--space-2); flex: none; }
.interface-directory { flex: 1; }
.interface-detail { flex: 1; }
.detail-heading { padding: var(--detail-header-padding); display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: var(--space-3) var(--space-4); flex: none; }
.detail-identity { flex: 1; min-width: 0; }
.detail-heading h2 { margin: 0 0 var(--space-1); font-size: var(--font-page); font-weight: var(--fw-strong); line-height: var(--line-page); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.detail-actions { flex: none; margin-left: auto; }
.detail-tabs { padding: 0 var(--detail-inline-padding); flex: none; }
.detail-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.detail-content :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.detail-content { padding: var(--detail-body-padding); flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; }
.detail-loading { margin: auto; }
.form-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0 var(--space-4); }
.form-error { margin-bottom: var(--space-4); }
.property-picker-row { display: flex; gap: var(--space-2); align-items: center; }
.property-picker-select { flex: 1; min-width: 0; }
.selected-property { display: flex; align-items: center; justify-content: space-between; gap: var(--space-4); padding: var(--space-3) 0; border-bottom: var(--border); }
.selected-property > div { min-width: 0; display: flex; flex-direction: column; gap: var(--space-1); overflow-wrap: anywhere; }
.property-empty { padding: var(--space-4) 0; }
@media (max-width: 1200px) {
  .detail-heading, .detail-content :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
}
@media (max-width: 700px) {
  .interface-layout { flex-direction: column; }
  .interface-sidebar { width: 100%; height: 220px; }
  .form-grid { grid-template-columns: 1fr; }
  .property-picker-row { flex-direction: column; align-items: stretch; }
}
</style>
