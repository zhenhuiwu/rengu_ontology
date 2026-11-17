<script setup lang="ts">
/** 共享属性库（第 3 级子界面）：替代原 760px 抽屉，消除抽屉叠弹窗。 */
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import Disclosure from '@/components/Disclosure.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { DEFAULT_PAGE_SIZE } from '@/composables/useAdaptivePageSize';

import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import {
  PROPERTY_TYPES,
  deleteSharedProperty,
  listSharedProperties,
  propertyTypeLabel,
  saveSharedProperty,
  type SharedProperty,
} from '@/api/interfaces';
import { staticContextKey } from '@/api/static';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import AppPagination from '@/components/AppPagination.vue';

const props = defineProps<{ readonly: boolean }>();
const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ changed: [total?: number] }>();

const confirm = useConfirmStore();
const kw = ref('');
const page = ref(1);
const size = ref(DEFAULT_PAGE_SIZE);
const total = ref(0);
const loading = ref(false);
const error = ref('');
const rows = ref<SharedProperty[]>([]);

interface PropForm {
  id: string;
  name: string;
  type: string;
  unit: string;
  description: string;
  lockVersion: number;
}
const blank = (): PropForm => ({ id: createDefinitionCode('shared'), name: '', type: 'string', unit: '', description: '', lockVersion: 0 });
const editOpen = ref(false);
const edit = ref(false);
const busy = ref(false);
const formError = ref('');
const form = ref<PropForm>(blank());
const snapshot = ref('');
const valid = computed(() => /^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.value.id) && !!form.value.name.trim());
const formDirty = computed(() => editOpen.value && JSON.stringify(form.value) !== snapshot.value);
useUnsavedGuard(formDirty);

let listSeq = 0;
let editSeq = 0;

async function load() {
  if (!open.value) return;
  const seq = ++listSeq;
  const key = staticContextKey();
  loading.value = true;
  error.value = '';
  try {
    const result = await listSharedProperties(page.value, size.value, kw.value);
    if (seq !== listSeq || key !== staticContextKey()) return;
    rows.value = result.items;
    total.value = result.total;
    emit('changed', result.total);
    if (page.value > 1 && !result.items.length) {
      page.value = Math.max(1, Math.ceil(result.total / size.value));
    }
  } catch (e) {
    if (seq === listSeq && key === staticContextKey()) {
      error.value = e instanceof Error ? e.message : String(e);
      rows.value = [];
      total.value = 0;
    }
  } finally {
    if (seq === listSeq && key === staticContextKey()) loading.value = false;
  }
}

watch(staticContextKey, () => {
  listSeq++;
  editSeq++;
  editOpen.value = false;
  busy.value = false;
  page.value = 1;
  kw.value = '';
  if (open.value) void load();
});

watch(kw, () => { page.value = 1; });
watch([open, kw, page, size], ([isOpen]) => { if (isOpen) void load(); }, { immediate: true });

onBeforeUnmount(() => {
  listSeq++;
  editSeq++;
});

function openEditor(row?: SharedProperty) {
  if (props.readonly || busy.value) return;
  editSeq++;
  edit.value = !!row;
  formError.value = '';
  form.value = row
    ? { id: row.id, name: row.name, type: row.type, unit: row.unit, description: row.description, lockVersion: row.lockVersion }
    : blank();
  snapshot.value = JSON.stringify(form.value);
  editOpen.value = true;
}

async function closeEditor() {
  if (busy.value) return;
  if (formDirty.value && !(await confirmDiscard())) return;
  editSeq++;
  editOpen.value = false;
}

async function save() {
  if (props.readonly || !valid.value || busy.value) return;
  const seq = editSeq;
  const key = staticContextKey();
  busy.value = true;
  formError.value = '';
  try {
    await saveSharedProperty(
      {
        id: form.value.id,
        name: form.value.name.trim(),
        type: form.value.type,
        unit: form.value.unit,
        description: form.value.description,
        ...(edit.value ? { lockVersion: form.value.lockVersion } : {}),
      },
      edit.value,
    );
    if (seq !== editSeq || key !== staticContextKey()) return;
    editOpen.value = false;
    message.success('共享属性已保存');
    await load();
    emit('changed');
  } catch (e) {
    if (seq === editSeq && key === staticContextKey()) {
      formError.value = e instanceof Error ? e.message : String(e);
    }
  } finally {
    if (seq === editSeq && key === staticContextKey()) busy.value = false;
  }
}

async function remove(row: SharedProperty) {
  if (props.readonly || busy.value) return;
  const seq = editSeq;
  const key = staticContextKey();
  const ok = await confirm.ask({
    title: '删除共享属性',
    target: row.name,
    impact: '删除共享属性定义。仍被接口引用的属性无法删除。',
    danger: true,
    okText: '删除',
  });
  if (!ok || seq !== editSeq || key !== staticContextKey() || props.readonly) return;
  busy.value = true;
  try {
    await deleteSharedProperty(row);
    if (seq !== editSeq || key !== staticContextKey()) return;
    message.success('共享属性已删除');
    await load();
    emit('changed');
  } catch (e) {
    if (seq === editSeq && key === staticContextKey()) {
      message.error(e instanceof Error ? e.message : String(e));
    }
  } finally {
    if (seq === editSeq && key === staticContextKey()) busy.value = false;
  }
}

function handleClose() {
  if (busy.value || editOpen.value) return;
  open.value = false;
}

const columns = [
  { title: '属性名称', dataIndex: 'name', width: 200, ellipsis: true },
  { title: '数据类型', key: 'type', width: 130 },
  { title: '单位', dataIndex: 'unit', width: 100 },
  { title: '业务说明', dataIndex: 'description', ellipsis: true },
  { title: '操作', key: 'action', width: 130 },
];
</script>

<template>
  <SubPage v-if="open" title="共享属性库" back-label="返回对象接口" readonly @back="handleClose">
    <template #actions>
      <a-input-search v-model:value="kw" placeholder="搜索属性名称..." allow-clear class="spl-search" />
      <a-button type="primary" :disabled="readonly || busy" @click="openEditor()">新建共享属性</a-button>
    </template>

    <div class="spl-body">
      <a-alert v-if="error" type="error" show-icon :message="error" class="spl-alert" />
      <div class="spl-table paged-scroll">
        <a-table size="middle" row-key="id" :pagination="false" :loading="loading" :data-source="rows" :columns="columns" :locale="{ emptyText: '暂无共享属性' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'type'">{{ propertyTypeLabel(record.type) }}</span>
            <a-space v-else-if="column.key === 'action'" :size="12">
              <button type="button" class="ui-text-btn" :disabled="readonly || busy" @click="openEditor(record)">编辑</button>
              <button type="button" class="ui-text-btn spl-danger" :disabled="readonly || busy" @click="remove(record)">删除</button>
            </a-space>
          </template>
        </a-table>
      </div>
      <div class="spl-foot">
        <AppPagination v-model:page="page" v-model:size="size" :total="total" unit="个" :empty="false" />
      </div>
    </div>

    <a-modal :open="editOpen" :title="edit ? '编辑共享属性' : '新建共享属性'" :width="'min(560px, 94vw)'"
      :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="保存" :confirm-loading="busy" :closable="!busy"
      :mask-closable="false" :keyboard="!busy" :cancel-button-props="{ disabled: busy }"
      :ok-button-props="{ disabled: readonly || !valid || busy }" @ok="save" @cancel="closeEditor">
      <a-alert v-if="formError" type="error" show-icon :message="formError" class="spl-err" />
      <a-form layout="vertical" :disabled="busy || readonly">
        <div class="spl-grid">
          <a-form-item label="属性名称" required><a-input v-model:value="form.name" :maxlength="128" /></a-form-item>
          <a-form-item label="数据类型" required><a-select v-model:value="form.type" :options="PROPERTY_TYPES" /></a-form-item>
          <a-form-item label="单位"><a-input v-model:value="form.unit" :maxlength="32" placeholder="例如：℃、元、%" /></a-form-item>
        </div>
        <a-form-item label="说明"><a-textarea v-model:value="form.description" :auto-size="{ minRows: 2, maxRows: 4 }" :maxlength="2000" /></a-form-item>
        <Disclosure title="调用标识（高级）">
          <a-form-item label="调用标识" class="spl-code-item">
            <DefinitionCodeInput v-model:value="form.id" :disabled="edit || busy || readonly" />
            <div v-if="form.id && !/^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$/.test(form.id)" class="c-error t-12">仅允许字母、数字、下划线、点、冒号或连字符</div>
          </a-form-item>
        </Disclosure>
      </a-form>
    </a-modal>
  </SubPage>
</template>

<style scoped>
.spl-search { width: 220px; }
.spl-body { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.spl-alert { margin: 12px 24px 0; }
.spl-table { flex: 1; min-height: 0; padding: 0 12px; }
.spl-foot { flex: none; padding: 4px 24px; border-top: var(--border); }
.spl-danger:not(:disabled) { color: var(--error); }
.spl-err { margin-bottom: 14px; }
.spl-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 16px; }
.spl-code-item { margin-bottom: 0 !important; }
@media (max-width: 640px) {
  .spl-search { width: 100%; }
  .spl-grid { grid-template-columns: 1fr; }
}
</style>
