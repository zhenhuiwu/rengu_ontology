<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

import { onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { listWorkspaces, createWorkspace, deleteWorkspace, resumeWorkspaceWorkers, pauseWorkspaceWorkers, workspaceCatalog, type OntologyWorkspace } from '@/api/workspaces';
import { currentApiContext, invalidateWorkspaceRequests } from '@/api/http';
import { useAppStore } from '@/stores/app';
import { usePreviewStore } from '@/stores/preview';
import { useConfirmStore } from '@/stores/confirm';
import { resetDraftEdits } from '@/pages/ontology/useDraftEdits';
import { resetDraftState } from '@/pages/ontology/parts/useDraftView';
import { RELEASES } from '@/api/releases';
import { usePagedQuery } from '@/composables/usePagedQuery';
import WorkspaceMembers from '@/components/WorkspaceMembers.vue';
import AppPagination from '@/components/AppPagination.vue';
import { fitColumns } from '@/tableColumns';

const app = useAppStore(), router = useRouter();
const tableEl = ref<HTMLElement | null>(null);
const pq = usePagedQuery({ defaultSize: 10, adaptive: { container: tableEl, rowHeight: 48, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 76, min: 5, max: 50 } });
const items = ref<OntologyWorkspace[]>([]), total = ref(0), loading = ref(false), error = ref(''), canCreate = ref(false);
const managedWorkspace = ref<OntologyWorkspace | null>(null);
const open = ref(false), creating = ref(false);
const form = reactive({ code: '', name: '', description: '', domain: '' });
const target = ref<OntologyWorkspace | null>(null), confirmation = ref(''), lifecycleBusy = ref(false);
const workerTarget = ref<OntologyWorkspace | null>(null);
let seq = 0;
let request: AbortController | undefined;
let loadedIdentity = '';
const roleLabel = { owner: '所有者', editor: '编辑者', viewer: '只读成员' };
async function load() {
  const my = ++seq, identity = currentApiContext().demoAs ?? '';
  request?.abort(); request = new AbortController();
  if (loadedIdentity !== identity) { loadedIdentity = identity; items.value = []; total.value = 0; canCreate.value = false; }
  loading.value = true; error.value = '';
  try {
    const result = await listWorkspaces(pq.page.value, pq.size.value, request.signal);
    if (my !== seq || identity !== (currentApiContext().demoAs ?? '')) return;
    items.value = result.items; total.value = result.total ?? result.items.length; canCreate.value = result.canCreate;
  } catch (e) { if (my === seq && identity === (currentApiContext().demoAs ?? '') && (e as Error)?.name !== 'AbortError') { items.value = []; total.value = 0; error.value = e instanceof Error ? e.message : '本体工作空间加载失败'; } }
  finally { if (my === seq) loading.value = false; }
}
watch([pq.page, pq.size, () => currentApiContext().demoAs], () => void load(), { immediate: true });
onBeforeUnmount(() => { ++seq; request?.abort(); });
function enter(workspace: OntologyWorkspace) {
  return router.push({ name: 'ontology-overview', query: { ontology: String(workspace.id) } });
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
function startCreate() { Object.assign(form, { code: createDefinitionCode('ontology', '-'), name: '', description: '', domain: '' }); open.value = true; }
async function create() {
  if (!/^[a-z][a-z0-9-]{1,62}$/.test(form.code)) { message.error('标识需为2–63位小写字母、数字或连字符，以字母开头'); return; }
  if (!form.name.trim()) { message.error('请输入本体名称'); return; }
  const identity = currentApiContext().demoAs;
  creating.value = true;
  try {
    const workspace = await createWorkspace({ ...form, name: form.name.trim() });
    if (identity !== currentApiContext().demoAs) return;
    open.value = false; message.success('本体工作空间已创建'); await enter(workspace);
  } catch (e) { message.error(e instanceof Error ? e.message : '创建失败'); }
  finally { creating.value = false; }
}
const columns = fitColumns([
  { title: '本体', key: 'name', width: 320 },
  { title: '领域', dataIndex: 'domain', width: 130, ellipsis: true },
  { title: '描述', dataIndex: 'description', width: 380, ellipsis: true },
  { title: '自动化', key: 'workers', width: 130 },
  { title: '我的权限', key: 'role', width: 110 },
  { title: '操作', key: 'action', width: 160 },
]);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-button v-if="canCreate" type="primary" @click="startCreate"><PlusOutlined />新建本体</a-button>
  </Teleport>
  <section class="ws-page panel">
    <div class="panel-head ws-toolbar"><span class="t-16 fw-600">全部本体 <span class="ws-total t-12 c-3 fw-400">{{ total }} 个</span></span><a-button :loading="loading" @click="load">刷新</a-button></div>
    <a-alert v-if="error" type="error" show-icon :message="error"><template #action><a-button size="small" @click="load">重试</a-button></template></a-alert>
    <div ref="tableEl" class="ws-table scroll-area"><a-table :columns="columns" :data-source="items" :loading="loading" :pagination="false" row-key="id" size="middle" table-layout="fixed">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'name'"><span class="ws-name"><button type="button" class="ui-text-btn ws-name-link fw-600" :title="record.name" @click="enter(record)">{{ record.name }}</button><a-tag v-if="String(record.id) === app.ontologyId && app.workspace" class="ws-current">当前</a-tag></span><span class="ws-code t-12 c-3" :title="record.code">{{ record.code }}</span></template>
        <a-badge v-else-if="column.key === 'workers'" :status="record.workersPaused ? 'default' : 'success'" :text="record.workersPaused ? '已暂停' : '已启用'" />
        <template v-else-if="column.key === 'role'">{{ roleLabel[record.role as keyof typeof roleLabel] }}</template>
        <template v-else-if="column.key === 'action'">
          <span class="ws-actions">
            <a-button type="link" size="small" @click="enter(record)">进入本体</a-button>
            <a-dropdown v-if="record.role === 'owner' && canCreate" :trigger="['click']" placement="bottomRight">
              <a-button type="text" size="small" :disabled="lifecycleBusy" :aria-label="`${record.name}的更多操作`">更多 <DownOutlined /></a-button>
              <template #overlay><a-menu>
                <a-menu-item key="members" @click="managedWorkspace = record">成员管理</a-menu-item>
                <a-menu-item key="workers" @click="workerTarget = record">{{ record.workersPaused ? '启用自动化' : '暂停自动化' }}</a-menu-item>
                <a-menu-divider />
                <a-menu-item key="delete" danger @click="target = record; confirmation = ''">永久删除</a-menu-item>
              </a-menu></template>
            </a-dropdown>
          </span>
        </template>
        <template v-else-if="column.dataIndex === 'domain' || column.dataIndex === 'description'">{{ record[column.dataIndex] || '—' }}</template>
      </template>
    </a-table></div>
    <AppPagination class="ws-pager" v-model:page="pq.page.value" v-model:size="pq.size.value" v-model:mode="pq.mode.value" :total="total" :empty="false" />
    <a-modal :open="!!target" title="永久删除工作空间" :width="'min(520px, 94vw)'" ok-text="永久删除" :confirm-loading="lifecycleBusy" :closable="!lifecycleBusy" :mask-closable="!lifecycleBusy" :keyboard="!lifecycleBusy" :cancel-button-props="{ disabled: lifecycleBusy }" :ok-button-props="{ danger: true, disabled: !target || confirmation !== target.name }" @cancel="!lifecycleBusy && (target = null)" @ok="removeWorkspace"><p>删除后无法恢复；必要审计记录及源数据库原始数据会保留，已发送的请求无法撤回。请输入本体名称「{{ target?.name }}」确认。</p><a-input v-model:value="confirmation" /></a-modal>
    <WorkspaceMembers v-if="managedWorkspace" :key="managedWorkspace.id" :workspace="managedWorkspace" @close="managedWorkspace = null" />
    <a-modal :open="!!workerTarget" :title="workerTarget?.workersPaused ? '启用自动化' : '暂停自动化'" :width="'min(480px, 94vw)'" ok-text="确认" cancel-text="取消" :confirm-loading="lifecycleBusy" :closable="!lifecycleBusy" :mask-closable="!lifecycleBusy" :keyboard="!lifecycleBusy" :cancel-button-props="{ disabled: lifecycleBusy }" @cancel="!lifecycleBusy && (workerTarget = null)" @ok="workerTarget && setWorkers(workerTarget, !workerTarget.workersPaused)">
      <p class="fw-600">{{ workerTarget?.name }}</p>
      <p>{{ workerTarget?.workersPaused ? '重新启用后可能处理恢复前积压的未发送任务。' : '暂停后不再发起新的后台任务；已发送的请求仍需核对结果。' }}</p>
    </a-modal>
    <a-modal v-model:open="open" title="新建本体工作空间" :width="'min(520px, 94vw)'" :confirm-loading="creating" :closable="!creating" :mask-closable="!creating" :keyboard="!creating" :cancel-button-props="{ disabled: creating }" ok-text="创建并进入" cancel-text="取消" @ok="create">
      <a-form layout="vertical" class="ws-form">
        <a-form-item label="本体名称" required><a-input v-model:value="form.name" :maxlength="128" placeholder="输入本体名称" /></a-form-item>
        <a-form-item label="系统编码"><DefinitionCodeInput v-model:value="form.code" :disabled="creating" :maxlength="63" /></a-form-item>
        <a-form-item label="领域"><a-input v-model:value="form.domain" :maxlength="64" placeholder="输入业务领域" /></a-form-item>
        <a-form-item label="描述"><a-textarea v-model:value="form.description" :maxlength="1000" :rows="3" placeholder="描述本体用途" /></a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>

<style scoped>
.ws-page { flex: 1; min-height: 0; min-width: 0; max-width: 100%; }
.ws-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.ws-toolbar { padding: 12px 24px; }
.ws-total { margin-left: 8px; }
.ws-pager { flex: none; padding: 4px 16px; border-top: var(--border); }
.ws-table :deep(.ant-table),
.ws-table :deep(.ant-table-container),
.ws-table :deep(.ant-table-content) { width: 100%; }
.ws-table :deep(.ant-table-content > table) { width: 100% !important; table-layout: fixed; }
.ws-table :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ws-table :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; }
.ws-table :deep(.ant-table-tbody > tr > td) { padding-top: 14px; padding-bottom: 14px; }
.ws-table :deep(.ant-table-cell:first-child) { padding-left: 24px; }
.ws-name { display: flex; align-items: center; gap: 8px; max-width: 100%; min-width: 0; }
.ws-name-link { display: block; flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: left; }
.ws-code { display: block; margin-top: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ws-name :deep(.ant-tag) { flex: none; }
.ws-current { margin-left: 0; }
.ws-actions { display: inline-flex; flex-wrap: nowrap; align-items: center; white-space: nowrap; }
.ws-actions :deep(.ant-btn-link) { padding-inline: 6px; }
.ws-table :deep(td:last-child) { text-overflow: clip; white-space: nowrap; }
.ws-form { margin-top: 24px; }
@media (max-width: 1100px) { .ws-table :deep(.ant-table-content > table) { min-width: 960px; } }
</style>
