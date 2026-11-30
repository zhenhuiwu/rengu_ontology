<script setup lang="ts">
import { createDefinitionCode } from '@/utils/definitionCode';
import { EditOutlined, DeleteOutlined, PauseCircleOutlined, PlayCircleOutlined, TeamOutlined } from '@ant-design/icons-vue';

import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { listWorkspaces, createWorkspace, updateWorkspace, deleteWorkspace, resumeWorkspaceWorkers, pauseWorkspaceWorkers, workspaceCatalog, type OntologyWorkspace } from '@/api/workspaces';
import { currentApiContext, invalidateWorkspaceRequests } from '@/api/http';
import { useAppStore } from '@/stores/app';
import { usePreviewStore } from '@/stores/preview';
import { useConfirmStore } from '@/stores/confirm';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { resetDraftEdits } from '@/pages/ontology/useDraftEdits';
import { resetDraftState } from '@/pages/ontology/parts/useDraftView';
import { RELEASES } from '@/api/releases';
import { pauseQuerySync, resumeQuerySync, usePagedQuery } from '@/composables/usePagedQuery';
import AppPagination from '@/components/AppPagination.vue';
import WorkspaceMembers from '@/components/WorkspaceMembers.vue';

const app = useAppStore(), router = useRouter();
const tableEl = ref<HTMLElement | null>(null);
let keepPageQuery = true;
const pq = usePagedQuery({ defaultSize: 10, allowQuerySync: () => keepPageQuery, adaptive: {
  container: tableEl,
  rowHeight: 38,
  rowSelector: '.ant-table-tbody > tr.ant-table-row',
  reserve: () => {
    const elements = tableEl.value?.querySelectorAll<HTMLElement>('.ant-table-thead, .ws-pager, .ant-alert') ?? [];
    return [...elements].reduce((height, element) => height + element.getBoundingClientRect().height, 2);
  },
  observe: () => [...(tableEl.value?.querySelectorAll('.ant-table-thead, .ws-pager, .ant-alert') ?? [])],
  min: 1,
  max: 50,
} });
const items = ref<OntologyWorkspace[]>([]), total = ref(0), loading = ref(false), error = ref(''), canCreate = ref(false);
const open = ref(false), creating = ref(false);
const editing = ref<OntologyWorkspace | null>(null);
let editRevision = 0;
const editorIdentity = () => JSON.stringify([currentApiContext().demoAs, app.persona]);
const form = reactive({ code: '', name: '', description: '', domain: '' });
const initialForm = ref('');
const formDirty = computed(() => open.value && JSON.stringify(form) !== initialForm.value);
const guardForm = useUnsavedGuard(formDirty);
function closeForm() {
  const revision = editRevision;
  if (!creating.value) void guardForm(() => { if (revision === editRevision) open.value = false; });
}
const target = ref<OntologyWorkspace | null>(null), confirmation = ref(''), lifecycleBusy = ref(false);
const workerTarget = ref<OntologyWorkspace | null>(null);
const memberTarget = ref<OntologyWorkspace | null>(null);
let seq = 0;
let request: AbortController | undefined;
let loadedIdentity = '';
async function load() {
  const my = ++seq;
  const identity = editorIdentity();
  request?.abort();
  request = new AbortController();
  // 账号或预览身份变了先清空，避免上一身份的列表在新请求返回前还显示。
  if (loadedIdentity !== identity) {
    loadedIdentity = identity;
    items.value = [];
    total.value = 0;
    canCreate.value = false;
  }
  loading.value = true;
  error.value = '';
  try {
    const result = await listWorkspaces(pq.page.value, pq.size.value, request.signal);
    // 序号或身份已变：这是过期回包，不能写进当前列表。
    if (my !== seq || identity !== editorIdentity()) return;
    items.value = result.items;
    total.value = result.total ?? result.items.length;
    canCreate.value = result.canCreate;
  } catch (e) {
    if (my === seq && identity === editorIdentity() && (e as Error)?.name !== 'AbortError') {
      items.value = [];
      total.value = 0;
      error.value = e instanceof Error ? e.message : '本体工作空间加载失败';
    }
  } finally {
    if (my === seq) loading.value = false;
  }
}
watch([pq.page, pq.size, editorIdentity], () => void load(), { immediate: true });
onBeforeUnmount(() => { ++seq; ++editRevision; request?.abort(); });
// 身份切换时丢掉正在编辑的草稿，避免把上一身份的内容存进当前空间。
watch(editorIdentity, () => {
  ++editRevision;
  open.value = false;
  creating.value = false;
  editing.value = null;
  memberTarget.value = null;
});
function enter(workspace: OntologyWorkspace) {
  keepPageQuery = false;
  pauseQuerySync();
  // 清掉未保存标记，离开确认不会拦住这次跳转。
  initialForm.value = JSON.stringify(form);
  const target = { name: 'ontology-overview' as const, query: { ontology: String(workspace.id) } };
  // push 被取消时返回的是失败对象。立刻再推一次，否则会停在本体列表。
  return router.push(target).then(result => (result ? router.push(target) : result)).finally(() => {
    setTimeout(resumeQuerySync, 0);
  });
}
async function removeWorkspace() {
  const workspace = target.value, identity = app.persona;
  if (!workspace || confirmation.value !== workspace.name || lifecycleBusy.value) return;
  lifecycleBusy.value = true;
  try {
    await deleteWorkspace(workspace.id);
    if (identity !== app.persona) return;
    target.value = null;
    if (String(workspace.id) === app.ontologyId) {
      invalidateWorkspaceRequests(); useConfirmStore().settle(false); usePreviewStore().exit(); resetDraftEdits(); resetDraftState(); RELEASES.splice(0); app.clearWorkspace();
      let catalog;
      try { catalog = await workspaceCatalog(); } catch { message.warning('空间已删除，但无法加载可切换的空间，请重试'); await load(); return; }
      if (identity !== app.persona) return;
      const next = catalog.items.find(w => w.id !== workspace.id);
      if (next) { message.success('工作空间已永久删除'); await enter(next); return; }
    }
    message.success('工作空间已永久删除'); await load();
  } catch (e) { if (identity === app.persona) message.error(e instanceof Error ? e.message : '删除失败'); }
  finally { lifecycleBusy.value = false; }
}
async function setWorkers(workspace: OntologyWorkspace, paused: boolean) {
  if (lifecycleBusy.value) return;
  const identity = app.persona; lifecycleBusy.value = true;
  try {
    await (paused ? pauseWorkspaceWorkers : resumeWorkspaceWorkers)(workspace.id);
    if (identity === app.persona) {
      if (app.workspace?.id === workspace.id) app.workspace = { ...app.workspace, workersPaused: paused };
      workerTarget.value = null;
      message.success(paused ? '自动化任务已暂停' : '自动化任务已重新启用'); await load();
    }
  }
  catch (e) { if (identity === app.persona) message.error(e instanceof Error ? e.message : '更新自动化状态失败'); }
  finally { lifecycleBusy.value = false; }
}
function startCreate() {
  editRevision++;
  editing.value = null;
  Object.assign(form, { code: createDefinitionCode('ontology', '-'), name: '', description: '', domain: '' });
  initialForm.value = JSON.stringify(form);
  open.value = true;
}
function startEdit(workspace: OntologyWorkspace) {
  if (creating.value || workspace.role !== 'owner' || !workspace.lockVersion) return;
  editRevision++;
  editing.value = { ...workspace };
  Object.assign(form, { code: workspace.code, name: workspace.name, description: workspace.description, domain: workspace.domain });
  initialForm.value = JSON.stringify(form);
  open.value = true;
}
async function create() {
  if (creating.value) return;
  if (!editing.value && !/^[a-z][a-z0-9-]{1,62}$/.test(form.code)) { message.error('标识需为2–63位小写字母、数字或连字符，以字母开头'); return; }
  if (!form.name.trim()) { message.error('请输入本体名称'); return; }
  const identity = editorIdentity();
  const revision = editRevision;
  // 保存期间身份或表单代次变了，就不能再关弹窗或进入刚创建的本体。
  const current = () => identity === editorIdentity() && revision === editRevision;
  creating.value = true;
  try {
    const original = editing.value;
    const values = { name: form.name.trim(), description: form.description, domain: form.domain };
    const workspace = original
      ? await updateWorkspace(original.id, { ...values, lockVersion: original.lockVersion! })
      : await createWorkspace({ ...values, code: form.code });
    if (!current()) return;
    if (!original) keepPageQuery = false;
    open.value = false;
    if (original) {
      if (app.workspace?.id === workspace.id) app.workspace = { ...app.workspace, ...workspace };
      app.workspaceEpoch++;
      message.success('本体资料已保存');
      await load();
    } else {
      message.success('本体工作空间已创建');
      await enter(workspace);
    }
  } catch (e) {
    if (current()) message.error(e instanceof Error ? e.message : '保存失败');
  }
  finally { if (current()) creating.value = false; }
}
const columns = [
  { title: '本体', key: 'name', width: 260 },
  { title: '领域', dataIndex: 'domain', width: 130, ellipsis: true },
  { title: '描述', dataIndex: 'description', ellipsis: true },
  { title: '自动化', key: 'workers', width: 110 },
  { title: '操作', key: 'action', width: 260 },
];
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-button v-if="canCreate" type="primary" @click="startCreate"><PlusOutlined />新建本体</a-button>
  </Teleport>
  <div ref="tableEl" class="ws-viewport">
  <section class="ws-page panel">
    <a-alert v-if="error" type="error" show-icon :message="error"><template #action><a-button size="small" @click="load">重试</a-button></template></a-alert>
    <div class="ws-table scroll-area"><a-table :columns="columns" :data-source="items" :loading="loading" :pagination="false" :scroll="{ x: 960 }" row-key="id" size="small" table-layout="fixed">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'name'"><button type="button" class="ui-text-btn ws-name-link" :title="record.name" @click="enter(record)">{{ record.name }}</button></template>
        <a-badge v-else-if="column.key === 'workers'" :status="record.workersPaused ? 'default' : 'success'" :text="record.workersPaused ? '已暂停' : '已启用'" />
        <template v-else-if="column.key === 'action'">
          <span class="ws-actions">
            <a-button type="link" size="small" @click="enter(record)">进入本体</a-button>
            <a-tooltip v-if="record.role === 'owner'" title="成员管理">
              <a-button type="text" size="small" :disabled="lifecycleBusy" :aria-label="`管理${record.name}的成员`" @click="memberTarget = record"><TeamOutlined /></a-button>
            </a-tooltip>
            <template v-if="record.role === 'owner' && canCreate">
              <a-tooltip title="编辑资料"><a-button type="text" size="small" :disabled="lifecycleBusy || !record.lockVersion || creating" :aria-label="`编辑${record.name}`" @click="startEdit(record)"><EditOutlined /></a-button></a-tooltip>
              <a-tooltip :title="record.workersPaused ? '启用自动化' : '暂停自动化'"><a-button type="text" size="small" :disabled="lifecycleBusy" :aria-label="`${record.workersPaused ? '启用' : '暂停'}${record.name}的自动化`" @click="workerTarget = record"><PlayCircleOutlined v-if="record.workersPaused" /><PauseCircleOutlined v-else /></a-button></a-tooltip>
              <a-tooltip :title="record.isDefault ? '默认工作空间不可删除' : '删除本体'"><a-button type="text" danger size="small" :disabled="lifecycleBusy || !!record.isDefault" :aria-label="`删除${record.name}`" @click="target = record; confirmation = ''"><DeleteOutlined /></a-button></a-tooltip>
            </template>
          </span>
        </template>
        <template v-else-if="column.dataIndex === 'domain'">{{ record.domain === 'retail' ? '零售经营' : record.domain || '—' }}</template>
        <template v-else-if="column.dataIndex === 'description'">{{ record.description || '—' }}</template>
      </template>
    </a-table></div>
    <div class="ws-pager"><AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" v-model:mode="pq.mode.value" :total="total" :empty="false" /></div>
    <WorkspaceMembers v-if="memberTarget" :workspace="memberTarget" @close="memberTarget = null" />
    <a-modal :open="!!target" centered title="永久删除工作空间" :width="'min(520px, 94vw)'" ok-text="永久删除" :confirm-loading="lifecycleBusy" :closable="!lifecycleBusy" :mask-closable="!lifecycleBusy" :keyboard="!lifecycleBusy" :cancel-button-props="{ disabled: lifecycleBusy }" :ok-button-props="{ danger: true, disabled: !target || confirmation !== target.name }" @cancel="!lifecycleBusy && (target = null)" @ok="removeWorkspace"><p>删除后将彻底清空该本体内全部定义、记录及托管数据且无法恢复；外部源数据库原始数据及平台删除操作审计会保留，已发送的外部请求无法撤回。请输入本体名称「{{ target?.name }}」确认。</p><a-input v-model:value="confirmation" /></a-modal>
    <a-modal :open="!!workerTarget" centered :title="workerTarget?.workersPaused ? '启用自动化' : '暂停自动化'" :width="'min(480px, 94vw)'" ok-text="确认" cancel-text="取消" :confirm-loading="lifecycleBusy" :closable="!lifecycleBusy" :mask-closable="!lifecycleBusy" :keyboard="!lifecycleBusy" :cancel-button-props="{ disabled: lifecycleBusy }" @cancel="!lifecycleBusy && (workerTarget = null)" @ok="workerTarget && setWorkers(workerTarget, !workerTarget.workersPaused)">
      <p class="fw-600">{{ workerTarget?.name }}</p>
      <p>{{ workerTarget?.workersPaused ? '重新启用后可能处理恢复前积压的未发送任务。' : '暂停后不再发起新的后台任务；已发送的请求仍需核对结果。' }}</p>
    </a-modal>
    <a-modal :open="open" centered :title="editing ? '编辑本体资料' : '新建本体工作空间'" :width="'min(520px, 94vw)'" :confirm-loading="creating" :closable="!creating" :mask-closable="false" :keyboard="!creating" :cancel-button-props="{ disabled: creating }" :ok-text="editing ? '保存' : '创建并进入'" cancel-text="取消" @ok="create" @cancel="closeForm">
      <a-form layout="vertical" class="ws-form" :disabled="creating">
        <a-form-item label="本体名称" required><a-input v-model:value="form.name" :maxlength="128" placeholder="输入本体名称" /></a-form-item>
        <a-form-item label="领域"><a-input v-model:value="form.domain" :maxlength="64" placeholder="输入业务领域" /></a-form-item>
        <a-form-item label="描述"><a-textarea v-model:value="form.description" :maxlength="1000" :rows="3" placeholder="描述本体用途" /></a-form-item>
      </a-form>
    </a-modal>
  </section>
  </div>
</template>

<style scoped>
.ws-viewport { display: flex; align-items: stretch; flex: 1; min-height: 0; min-width: 0; }
.ws-page { flex: 1; width: 100%; min-height: 0; min-width: 0; max-width: 100%; }
.ws-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.ws-pager { flex: none; padding: 4px 16px; border-top: var(--border); }
.ws-table :deep(.ant-table),
.ws-table :deep(.ant-table-container),
.ws-table :deep(.ant-table-content) { width: 100%; }
.ws-table :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ws-table :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; }
.ws-table :deep(.ant-table-cell:first-child) { padding-left: var(--detail-inline-padding); }
.ws-name-link { display: block; max-width: 100%; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: left; }
.ws-actions { display: inline-flex; flex-wrap: nowrap; align-items: center; white-space: nowrap; }
.ws-actions :deep(.ant-btn-link) { padding-inline: 6px; }
.ws-table :deep(td:last-child) { text-overflow: clip; white-space: nowrap; }
.ws-form { margin-top: var(--space-2); }
</style>
