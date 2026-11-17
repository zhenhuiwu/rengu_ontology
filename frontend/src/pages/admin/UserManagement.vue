<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { Grid, message } from 'ant-design-vue';
import { EditOutlined, KeyOutlined, PoweroffOutlined, ReloadOutlined } from '@ant-design/icons-vue';
import { useAuthStore } from '@/stores/auth';
import { useConfirmStore } from '@/stores/confirm';
import { currentApiContext, isApiError } from '@/api/http';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { createUser, updateUser, queryUsers, fetchUserOptions, enableUser, disableUser, setUserPassword,
  type UserRow, type UserForm } from '@/api/admin';

const auth = useAuthStore();
const screens = Grid.useBreakpoint();
const confirm = useConfirmStore(), statusConfirming = ref(false);
const readonly = computed(() => !!currentApiContext().ver || !!currentApiContext().previewAs);
const canView = computed(() => ['view','manage'].includes(auth.user?.functionPermissions?.users || ''));
const canManage = computed(() => auth.user?.functionPermissions?.users === 'manage' && !readonly.value);
const rows = ref<UserRow[]>([]), total = ref(0), page = ref(1), keyword = ref('');
const tableEl = ref<HTMLElement | null>(null);
const { size } = useAdaptivePageSize({ container: tableEl, rowHeight: 58, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { page.value = 1; } });
const department = ref('全部'), status = ref('全部');
const options = ref<{depts:string[]; roles:{name:string}[]; canAssignRole:boolean}>({depts:[],roles:[],canAssignRole:false});
const loading = ref(false), busy = ref(false), error = ref(''), modalError = ref('');
const editor = ref(false), edited = ref<UserRow | null>(null), credential = ref<UserRow | null>(null);
const details = ref<UserRow | null>(null);
const password = ref(''), confirmation = ref('');
const form = reactive<UserForm>({name:'',account:'',dept:'',role:'',status:'待激活'});
const baseline = ref('');
const guard = useUnsavedGuard(() => editor.value && JSON.stringify(form) !== baseline.value
  || !!credential.value && !!(password.value || confirmation.value));
const identity = () => JSON.stringify([currentApiContext(),auth.user?.code,canView.value,canManage.value]);
const departmentOptions = computed(() => [...new Set(['全部',...options.value.depts])].map(value => ({value,label:value==='全部'?'全部部门':value})));
const statusOptions = ['全部','启用','停用','待激活'].map(value => ({value,label:value==='全部'?'全部状态':value}));
const filtered = computed(() => !!keyword.value || department.value !== '全部' || status.value !== '全部');
const columns = computed(() => fitColumns([
  {title:'用户',key:'identity',width:260},
  {title:'部门',dataIndex:'dept',width:180}, {title:'角色',dataIndex:'role',width:180},
  {title:'登录状态',key:'access',width:140},
  ...(canManage.value ? [{title:'操作',key:'actions',width:100,fixed:'right' as const}] : []),
].filter(column => screens.value.xl || !('dataIndex' in column) || column.dataIndex !== 'dept')).map(column => ({ ...column, ellipsis: true })));
const credentialLabel = (row: UserRow) => row.loginEnabled === undefined ? '凭据状态未知' : row.loginEnabled ? row.mustChangePassword ? '首次登录需改密' : '登录已开通' : '登录尚未开通';
let sequence = 0, epoch = 0, alive = true;
const fail = (e: unknown) => isApiError(e) ? e.message : '请求未完成，请核对列表后重试';
async function load() {
  const seq = ++sequence, revision = epoch;
  if (!canView.value) return;
  loading.value = true; error.value = '';
  try {
    const [data, meta] = await Promise.all([queryUsers({kw:keyword.value,dept:department.value,status:status.value,page:page.value,size:size.value}),fetchUserOptions()]);
    if (!alive || seq !== sequence || revision !== epoch) return;
    rows.value = data?.items || []; total.value = data?.total || 0; options.value = meta;
    if (details.value) details.value = rows.value.find(row => row.id === details.value?.id) ?? null;
  } catch (e) { if (alive && revision === epoch && seq === sequence) error.value = fail(e); }
  finally { if (alive && revision === epoch && seq === sequence) loading.value = false; }
}
function edit(row?: UserRow) {
  if (busy.value || !canManage.value) return;
  details.value = null;
  edited.value = row || null; modalError.value = '';
  Object.assign(form, row ? {name:row.name,account:row.account,dept:row.dept,role:row.role,status:row.status}
    : {name:'',account:'',dept:'',role:'',status:'待激活'});
  baseline.value = JSON.stringify(form); editor.value = true;
}
function searchUsers() { if(page.value !== 1) page.value = 1; else void load(); }
function resetFilters() {
  keyword.value = ''; department.value = '全部'; status.value = '全部';
  searchUsers();
}
function passwords(row: UserRow) {
  if (busy.value || !canManage.value || !options.value.canAssignRole || row.id === auth.user?.code || row.status === '停用') return;
  details.value = null;
  credential.value = row; password.value = ''; confirmation.value = ''; modalError.value = '';
}
function closeEditor() { if(!busy.value) void guard(() => { editor.value = false; edited.value = null; modalError.value = ''; }); }
function closePassword() { if (!busy.value) void guard(() => { credential.value = null; password.value = ''; confirmation.value = ''; modalError.value = ''; }); }
async function save() {
  if (busy.value || !canManage.value) return;
  if (!form.name.trim() || !form.account.trim() || !form.dept.trim() || !form.role) { modalError.value = '请填写姓名、账号、部门并选择角色'; return; }
  const revision = epoch, creating = !edited.value; busy.value = true; modalError.value = '';
  try {
    const row = edited.value ? await updateUser(edited.value.id,{...form,lockVersion:edited.value.lockVersion}) : await createUser({...form});
    if (!alive || revision !== epoch) return;
    editor.value = false; await load();
    if (alive && revision === epoch && creating) { busy.value = false; passwords(row); }
  } catch (e) { if (alive && revision === epoch) modalError.value = fail(e); }
  finally { if (alive && revision === epoch) busy.value = false; }
}
async function savePassword() {
  if (busy.value || !credential.value || !canManage.value) return;
  if (password.value.length < 8 || password.value.length > 128 || password.value !== confirmation.value) {
    modalError.value = '密码须为8–128位，且两次输入一致'; return;
  }
  const revision = epoch; busy.value = true; modalError.value = '';
  try {
    await setUserPassword(credential.value.id,password.value);
    if (!alive || revision !== epoch) return;
    password.value = ''; confirmation.value = ''; credential.value = null;
    message.success('登录已开通，下次登录需修改初始密码'); await load();
  } catch (e) { if (alive && revision === epoch) modalError.value = fail(e); }
  finally { if (alive && revision === epoch) busy.value = false; }
}
async function setStatus(row: UserRow) {
  if (busy.value || !canManage.value || row.id === auth.user?.code) return;
  const revision = epoch; busy.value = true;
  try { await (row.status === '启用' ? disableUser(row.id) : enableUser(row.id)); if (alive && revision === epoch) await load(); }
  catch (e) { if (alive && revision === epoch) error.value = fail(e); }
  finally { if (alive && revision === epoch) busy.value = false; }
}
async function requestStatus(row: UserRow) {
  if (busy.value || statusConfirming.value || !canManage.value || row.id === auth.user?.code) return;
  const revision = epoch, disabling = row.status === '启用';
  statusConfirming.value = true;
  try {
    const accepted = await confirm.ask({
      title: disabling ? '停用账号' : '启用账号', target: `${row.name} · ${row.account}`,
      impact: disabling ? '停用后将撤销该账号的登录会话。已有待审批事项需先处理。' : '启用后可按该账号已有权限登录。',
      danger: disabling, okText: disabling ? '停用账号' : '启用账号',
    });
    if (accepted && alive && revision === epoch) await setStatus(row);
  } finally { if (revision === epoch) statusConfirming.value = false; }
}
watch(identity, () => {
  if(statusConfirming.value) confirm.settle(false);
  statusConfirming.value = false;
  epoch++; rows.value = []; details.value = null; editor.value = false; credential.value = null; password.value = ''; confirmation.value = '';
  sequence++; busy.value = false; loading.value = false; error.value = ''; modalError.value = '';
  options.value={depts:[],roles:[],canAssignRole:false}; department.value='全部'; status.value='全部'; keyword.value=''; page.value=1;
}, {immediate:true,flush:'sync'});
watch([identity,page,size],load,{immediate:true});
onBeforeUnmount(() => { if(statusConfirming.value) confirm.settle(false); alive = false; epoch++; password.value = ''; confirmation.value = ''; });
</script>

<template>
  <section v-if="canView" class="admin-workspace user-management" aria-label="账号管理">
    <header class="user-toolbar">
      <div class="user-filters">
        <a-input-search v-model:value="keyword" class="user-search" placeholder="搜索姓名或账号" aria-label="搜索姓名或账号" allow-clear @search="searchUsers" />
        <a-select v-model:value="department" class="user-filter" :options="departmentOptions" aria-label="按部门筛选账号" @change="searchUsers" />
        <a-select v-model:value="status" class="user-status-filter" :options="statusOptions" aria-label="按状态筛选账号" @change="searchUsers" />
        <a-button v-if="filtered" type="text" @click="resetFilters">清除筛选</a-button>
      </div>
      <a-space wrap>
        <slot name="toolbar-actions" />
        <a-button type="text" :loading="loading" :disabled="busy" aria-label="刷新账号列表" title="刷新账号列表" @click="load"><ReloadOutlined /></a-button>
        <a-button v-if="canManage" type="primary" :disabled="busy || !options.canAssignRole" @click="edit()">新建账号</a-button>
      </a-space>
    </header>
    <a-alert v-if="error" :message="error" type="error" show-icon />
    <div ref="tableEl" class="user-table scroll-area">
      <a-table :data-source="rows" row-key="id" size="small" :loading="loading" :pagination="false" table-layout="fixed" :columns="columns" :locale="{emptyText: filtered ? '没有符合筛选条件的账号' : '暂无账号'}">
        <template #bodyCell="{column,record}">
          <div v-if="column.key === 'identity'" class="user-identity"><button type="button" class="ui-text-btn user-name" :title="record.name" @click="details = record">{{ record.name }}</button><span :title="record.account">{{ record.account }}</span></div>
          <div v-else-if="column.key === 'access'" class="user-access"><a-badge :status="record.status === '启用' ? 'success' : 'default'" :text="record.status" /><span class="user-credential">{{ credentialLabel(record) }}</span></div>
          <a-space v-else-if="column.key === 'actions' && canManage" :size="2">
            <a-tooltip :trigger="['hover', 'focus']" title="编辑账号"><a-button type="text" size="small" :disabled="busy" :aria-label="`编辑${record.name}`" @click="edit(record)"><EditOutlined /></a-button></a-tooltip>
            <a-tooltip :trigger="['hover', 'focus']" :title="record.loginEnabled ? '重置密码' : '开通登录'"><a-button type="text" size="small" :disabled="busy || !options.canAssignRole || record.id === auth.user?.code || record.status === '停用'" :aria-label="`${record.name}的登录凭据`" @click="passwords(record)"><KeyOutlined /></a-button></a-tooltip>
            <a-tooltip :trigger="['hover', 'focus']" :title="record.status === '启用' ? '停用账号' : '启用账号'"><a-button type="text" size="small" :danger="record.status === '启用'" :disabled="busy || record.id === auth.user?.code || statusConfirming" :aria-label="`${record.status === '启用' ? '停用' : '启用'}${record.name}`" @click="requestStatus(record)"><PoweroffOutlined /></a-button></a-tooltip>
          </a-space>
        </template>
      </a-table>
    </div>
    <footer class="user-footer">
      <a-tooltip :trigger="['hover', 'focus']" title="账号开通、角色和本体成员分别管理。开通登录后仍需授予本体访问权限，停用前须处理已有审批。"><span class="user-help" tabindex="0">账号与权限说明</span></a-tooltip>
      <a-pagination v-model:current="page" size="small" :total="total" :page-size="size" :show-size-changer="false" :show-total="() => `共 ${total} 个账号`" />
    </footer>
    <a-drawer :open="editor" :title="edited ? '编辑账号' : '新建账号'" :width="'min(520px, 100vw)'" :closable="!busy" :mask-closable="false" :keyboard="!busy" @close="closeEditor">
      <a-alert v-if="modalError" :message="modalError" type="error" show-icon />
      <a-form layout="vertical" :disabled="busy || !canManage" class="user-editor">
        <h3 class="admin-section-title">基本资料</h3>
        <a-form-item label="姓名" required><a-input v-model:value="form.name" :maxlength="64" placeholder="输入用户姓名" /></a-form-item>
        <a-form-item label="登录账号（邮箱）" required :extra="edited ? '账号创建后固定，姓名和部门可继续维护。' : undefined"><a-input v-model:value="form.account" :disabled="!!edited" :maxlength="128" autocomplete="off" placeholder="name@example.com" /></a-form-item>
        <a-form-item label="部门" required><a-input v-model:value="form.dept" :maxlength="128" placeholder="输入所属部门" /></a-form-item>
        <section class="user-permission-fields"><h3 class="admin-section-title">访问权限</h3><a-form-item label="角色" required><a-select v-model:value="form.role" :disabled="!options.canAssignRole" :options="options.roles.map(r=>({value:r.name,label:r.name}))" placeholder="选择角色" /></a-form-item><p class="admin-muted">访问具体本体还需要该本体的成员权限。</p></section>
      </a-form>
      <template #footer><div class="user-editor-footer"><span v-if="!edited" class="admin-muted">创建后继续设置初始密码</span><a-button :disabled="busy" @click="closeEditor">取消</a-button><a-button type="primary" :loading="busy" @click="save">{{ edited ? '保存修改' : '创建账号' }}</a-button></div></template>
    </a-drawer>
    <a-drawer :open="!!details" title="账号详情" :width="'min(480px, 100vw)'" @close="details = null">
      <template v-if="details"><div class="user-detail-heading"><h2>{{ details.name }}</h2><p>{{ details.account }}</p></div><dl class="user-detail-fields"><div><dt>部门</dt><dd>{{ details.dept || '—' }}</dd></div><div><dt>角色</dt><dd>{{ details.role || '—' }}</dd></div><div><dt>账号状态</dt><dd>{{ details.status }}</dd></div><div><dt>登录凭据</dt><dd>{{ credentialLabel(details) }}</dd></div><div><dt>最近登录</dt><dd>{{ details.lastLogin || '暂无登录记录' }}</dd></div><div><dt>创建时间</dt><dd>{{ details.createdAt || '—' }}</dd></div><div><dt>用户编号</dt><dd class="num">{{ details.id }}</dd></div></dl></template>
      <template v-if="details && canManage" #footer><div class="user-editor-footer"><a-button @click="details && edit(details)">编辑账号</a-button><a-button :disabled="!options.canAssignRole || details.id === auth.user?.code || details.status === '停用'" @click="details && passwords(details)">{{ details.loginEnabled ? '重置密码' : '开通登录' }}</a-button></div></template>
    </a-drawer>
    <a-modal :open="!!credential" :title="credential?.loginEnabled ? '重置登录密码' : '开通账号登录'" ok-text="设置初始密码" :confirm-loading="busy" :closable="!busy" :mask-closable="false" :keyboard="!busy" :cancel-button-props="{disabled:busy}" @ok="savePassword" @cancel="closePassword">
      <p>{{ credential?.name }} · {{ credential?.account }}</p><p class="c-3">原登录会话将失效；该用户下次登录必须修改初始密码。</p>
      <a-alert v-if="modalError" :message="modalError" type="error" show-icon />
      <a-form layout="vertical" :disabled="busy || !canManage"><a-form-item label="初始密码" required><a-input-password v-model:value="password" autocomplete="new-password" /></a-form-item><a-form-item label="再次输入" required><a-input-password v-model:value="confirmation" autocomplete="new-password" /></a-form-item></a-form>
    </a-modal>
  </section>
</template>

<style scoped>
.user-management { display:flex; flex-direction:column; height:100%; box-sizing:border-box; min-width:0; min-height:0; }
.user-toolbar { display:flex; align-items:center; justify-content:space-between; gap:var(--space-3); flex-wrap:wrap; padding:var(--detail-header-padding); border-bottom:var(--border); flex:none; }
.user-filters { display:flex; align-items:center; flex-wrap:wrap; gap:8px; min-width:0; }
.user-search { width:240px; }
.user-filter { width:144px; }
.user-status-filter { width:120px; }
.user-table { flex:1; min-height:0; min-width:0; }
.user-table :deep(.ant-table-thead > tr > th) { position:sticky;top:0;z-index:2; }
.user-table :deep(.ant-table-cell) { font-size:var(--font-body,13px); }
.user-identity, .user-access { display:flex; flex-direction:column; align-items:flex-start; gap:var(--space-1); min-width:0; }
.user-identity > span { max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--text-3); font-size:var(--font-caption); }
.user-name { display:block; font-weight:500; max-width:100%; text-align:left; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.user-credential { color:var(--text-2); font-size:var(--font-caption,12px); }
.user-footer { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px 16px; padding:10px 16px; border-top:1px solid var(--line-subtle,var(--g5)); flex:none; }
.user-help { font-size:var(--font-caption,12px);color:var(--text-3);cursor:help; }
.user-help:focus-visible { outline:2px solid var(--brand);outline-offset:3px; }
.user-editor { padding-block:var(--space-1); }
.user-editor :deep(.ant-alert) { margin-bottom:var(--space-4); }
.user-permission-fields { margin-top:var(--space-5); padding-top:var(--space-5); border-top:var(--border); }
.user-permission-fields p { margin:var(--space-2) 0 0; }
.user-editor-footer { display:flex; justify-content:flex-end; align-items:center; flex-wrap:wrap; gap:var(--space-2); }
.user-editor-footer > span { margin-right:auto; }
.user-detail-heading { margin-bottom:var(--space-5); padding-bottom:var(--space-5); border-bottom:var(--border); }
.user-detail-heading h2 { font-size:var(--font-page); overflow-wrap:anywhere; }
.user-detail-heading p { margin:var(--space-1) 0 0; color:var(--text-3); overflow-wrap:anywhere; }
.user-detail-fields { display:grid; gap:var(--space-4); margin:0; }
.user-detail-fields > div { display:grid; grid-template-columns:88px minmax(0,1fr); gap:var(--space-3); }
.user-detail-fields dt { color:var(--text-3); }
.user-detail-fields dd { margin:0; overflow-wrap:anywhere; }
@media(max-width:700px){.user-toolbar{padding:12px;align-items:flex-start}.user-filters{flex:1}.user-search{width:100%}.user-filter{width:140px}.user-footer{padding:10px 12px}}
</style>
