<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { CheckOutlined, DownOutlined, MessageOutlined, SearchOutlined } from '@ant-design/icons-vue';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { usePreviewStore } from '@/stores/preview';
import { loadMyProfile } from '@/api/profile';
import { workspaceCatalog, type OntologyWorkspace } from '@/api/workspaces';
import { anyReal } from '@/api/config';
import { currentApiContext, isApiError, setDataPurpose } from '@/api/http';
import { myGovernanceAccess, type Vocabulary } from '@/api/governance';
import { adminApiOn, fetchCurrentAccount, type AccountDetails } from '@/api/admin';
import { PAGES } from '@/nav';
import { useAreaSwitch } from '@/composables/useAreaSwitch';
import VersionPicker from '@/components/VersionPicker.vue';
import NoticeList from '@/components/NoticeList.vue';
import ChangePasswordModal from '@/components/ChangePasswordModal.vue';
import AccountProfile from '@/pages/admin/AccountProfile.vue';
import { isNotificationsReal, notificationContextKey, unreadNotifications } from '@/api/notifications';
import { applyChrome, chrome } from '@/theme';

const app = useAppStore();
const auth = useAuthStore();
const preview = usePreviewStore();
const router = useRouter();
const { areaKey, areaOptions, switchArea } = useAreaSwitch();
const pageList = Array.isArray(PAGES) ? PAGES : [];

const signingOut = ref(false);
const purposeOptions = ref<Vocabulary[]>([]), purposeError = ref(''), purposeConfigured = ref(false);
const purposeRevision = ref(0);
const policyUpdated = () => { purposeRevision.value++; };
onMounted(() => window.addEventListener('governance-policy-updated', policyUpdated));
onBeforeUnmount(() => window.removeEventListener('governance-policy-updated', policyUpdated));
let purposeSeq = 0;
watch(() => `${currentApiContext().demoAs}:${currentApiContext().ontologyId}:${app.workspaceEpoch}:${purposeRevision.value}`, async () => {
  const seq = ++purposeSeq;
  purposeOptions.value = []; purposeError.value = ''; purposeConfigured.value = false;
  if (!adminApiOn() || !app.workspace || app.workspaceError) return;
  try {
    const access = await myGovernanceAccess();
    if (seq !== purposeSeq) return;
    purposeOptions.value = access.purposes; purposeConfigured.value = access.configured;
    if (currentApiContext().dataPurpose && !access.purposes.some(p => p.code === currentApiContext().dataPurpose)) setDataPurpose(null);
  } catch { if (seq === purposeSeq) purposeError.value = '用途授权加载失败'; }
}, { immediate: true });
function selectPurpose(value?: string) {
  setDataPurpose(value || null);
  window.location.reload();
}
const passwordOpen = ref(false);
const accountOpen = ref(false), accountLoading = ref(false), accountError = ref('');
const accountDetails = ref<AccountDetails | null>(null);
let accountSeq = 0;
function fallbackAccount(): AccountDetails {
  return {
    id: auth.user?.code || 'current-user',
    name: app.user.name || auth.user?.name || '当前用户',
    account: auth.user?.account || '',
    dept: '',
    status: '启用',
    lastLogin: null,
    createdAt: '',
  };
}
async function loadAccount() {
  const seq = ++accountSeq, key = JSON.stringify([currentApiContext(), auth.user?.code]);
  accountError.value = '';
  if (!adminApiOn() || typeof fetchCurrentAccount !== 'function') {
    accountDetails.value = fallbackAccount();
    return;
  }
  accountLoading.value = true;
  try {
    const result = await fetchCurrentAccount();
    if (seq !== accountSeq || key !== JSON.stringify([currentApiContext(), auth.user?.code])) return;
    accountDetails.value = result ?? fallbackAccount();
  } catch (cause) {
    if (seq === accountSeq && key === JSON.stringify([currentApiContext(), auth.user?.code])) {
      accountError.value = isApiError(cause) ? cause.message : '账号信息加载失败';
      accountDetails.value = null;
    }
  } finally {
    if (seq === accountSeq) accountLoading.value = false;
  }
}
const userMenuOpen = ref(false);
function openAccount() {
  accountOpen.value = true;
  void loadAccount();
}
async function onUserMenu({ key }: { key: string | number }) {
  userMenuOpen.value = false;
  if (key === 'chrome:light') { applyChrome('light'); return; }
  if (key === 'chrome:navy') { applyChrome('navy'); return; }
  if (key === 'account') { openAccount(); return; }
  if (key === 'password') { passwordOpen.value = true; return; }
  if (key !== 'logout' || signingOut.value) return;
  signingOut.value = true;
  try { await auth.signOut(); }
  catch { message.error('退出失败，请重试'); signingOut.value = false; }
}
const workspaces = ref<OntologyWorkspace[]>([]), workspaceListError = ref('');
let workspaceListSeq = 0;
const workspaceOptions = computed(() => workspaces.value.map(workspace => ({ value: String(workspace.id), label: workspace.name })));
async function reloadWorkspaces() {
  if (!anyReal()) return;
  const seq = ++workspaceListSeq;
  try { const result = await workspaceCatalog(); if (seq === workspaceListSeq) { workspaces.value = result.items; workspaceListError.value = ''; } }
  catch { if (seq === workspaceListSeq) { workspaces.value = []; workspaceListError.value = '本体列表加载失败'; } }
}
watch([() => app.persona, () => app.workspaceEpoch], () => void reloadWorkspaces(), { immediate: true });
function switchWorkspace(id: string) {
  if (id === app.ontologyId && !app.workspaceError) return;
  void router.push({ name: 'ontology-overview', query: { ontology: id } });
}
const profileLoading = ref(false), profileError = ref('');
let profileSeq = 0;
async function reloadProfile() {
  if (!adminApiOn()) return;
  const my = ++profileSeq, key = currentApiContext().demoAs;
  profileLoading.value = true; profileError.value = '';
  try { const profile = await loadMyProfile(); if (my === profileSeq && key === currentApiContext().demoAs && profile) app.user = { name: profile.name, role: profile.roleNames.join('、') || '未分配角色' }; }
  catch { if (my === profileSeq && key === currentApiContext().demoAs) profileError.value = '当前身份加载失败'; }
  finally { if (my === profileSeq && key === currentApiContext().demoAs) profileLoading.value = false; }
}
watch(() => currentApiContext().demoAs, () => { void reloadProfile(); }, { immediate: true });
const q = ref('');
const noticeOpen = ref(false);
let unreadSequence = 0;
function invalidateUnread() { unreadSequence++; }
async function reloadUnread() {
  const seq = ++unreadSequence, key = notificationContextKey();
  if (!isNotificationsReal() || !app.workspace || app.workspaceError) { app.notificationUnread = 0; return; }
  try { const result = await unreadNotifications(); if (seq === unreadSequence && key === notificationContextKey()) app.setNotificationUnread(key, result.unread); }
  catch { /* The opened inbox shows its own loading error; never substitute sample notices. */ }
}
watch([notificationContextKey, () => app.workspaceEpoch, () => app.workspaceError], () => { noticeOpen.value = false; void reloadUnread(); }, { immediate: true });
onMounted(() => window.addEventListener('focus', reloadUnread));
onBeforeUnmount(() => { unreadSequence++; window.removeEventListener('focus', reloadUnread); });
const inputRef = ref<{ focus: () => void } | null>(null);
const searchTrigger = ref<HTMLButtonElement>();
const searchOpen = ref(false);
async function openSearch() {
  searchOpen.value = true;
  await nextTick();
  inputRef.value?.focus();
}
function closeSearch(restoreFocus = true) {
  searchOpen.value = false; q.value = '';
  if (restoreFocus) void nextTick(() => searchTrigger.value?.focus());
}
function toggleSearch() { if (searchOpen.value) closeSearch(); else void openSearch(); }

// Ctrl K / ⌘K 打开搜索兼提问；Esc 关闭
function onKey(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); toggleSearch(); }
  else if (e.key === 'Escape' && searchOpen.value) { e.preventDefault(); closeSearch(); }
}
onMounted(() => window.addEventListener('keydown', onKey));
watch(() => router.currentRoute.value?.name, (name) => { if (name === 'workspaces') void reloadProfile(); });
// 顶栏 ⓘ 使用帮助菜单
function onHelp({ key }: { key: string | number }) {
  if (key === 'kbd') void openSearch();
  else if (key === 'start') message.info('按 Ctrl K 搜索页面，或输入问题进入智能助手');
  else if (key === 'feedback') message.info(adminApiOn() ? '请把问题和截图发给平台管理员' : '请把问题和截图发给平台管理员');
}
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));

const userLabel = computed(() => app.user.name || (profileLoading.value ? '身份加载中' : '用户未提供'));
const userInitial = computed(() => {
  const ch = [...app.user.name.trim()][0];
  return ch ? ch.toLocaleUpperCase() : '';
});
const isWorkspacesRoute = computed(() => router.currentRoute.value?.name === 'workspaces');
const canOpenBuildAssistant = computed(() => !isWorkspacesRoute.value && auth.canBuildOntology && app.can('build') && preview.canArea('build'));
const showVersionPicker = computed(
  () => !app.workspaceError && !isWorkspacesRoute.value && (areaKey.value === 'build' || app.viewMode === 'history'),
);

const options = () => {
  const kw = q.value.trim();
  const pages = kw ? pageList.filter((p) => app.canPage(p.key) && preview.canPage(p.key) && p.title.includes(kw)).slice(0, 6) : [];
  return [
    ...pages.map((p) => ({ value: `page:${p.key}`, label: `${p.module.title} / ${p.title}` })),
    ...(kw ? [{ value: `ask:${kw}`, label: `提问：${kw}` }] : []),
  ];
};
function onSelect(v: string) {
  const query = { ontology: app.ontologyId };
  if (v.startsWith('page:')) {
    const key = v.slice(5);
    if (!pageList.some(page => page.key === key && app.canPage(key) && preview.canPage(key))) return;
    void router.push({ name: key, query });
  } else if (v.startsWith('ask:')) {
    void router.push({ name: 'qa-workbench', query: { ...query, q: v.slice(4) } });
  } else return;
  closeSearch(false);
}
</script>

<template>
  <header class="tb">
    <router-link to="/" class="tb-brand" aria-label="仁谷科技">
      <span class="tb-mark" aria-hidden="true" />
      <span class="tb-word">
        <span class="tb-cn">仁谷科技</span>
        <span class="tb-en">RenGu Technology</span>
      </span>
    </router-link>

    <div v-if="anyReal()" class="tb-workspace">
      <a-select :value="app.workspace ? app.ontologyId : undefined" :options="workspaceOptions" :loading="app.workspaceLoading" :placeholder="workspaceListError || '选择本体工作空间'" :bordered="false" class="tb-workspace-select" aria-label="本体工作空间" :title="app.workspace?.name" @change="switchWorkspace" />
      <div v-if="showVersionPicker" class="tb-workspace-meta"><VersionPicker /></div>
    </div>

    <nav class="tb-center" aria-label="主导航">
      <button v-if="anyReal()" type="button" class="tb-nav-btn tb-workspaces-btn" :class="{ on: isWorkspacesRoute }" :aria-current="isWorkspacesRoute ? 'page' : undefined" @click="router.push({ name: 'workspaces' })">工作空间</button>
      <span v-if="anyReal() && areaOptions.length" class="tb-nav-sep" aria-hidden="true" />
      <button
        v-for="opt in areaOptions"
        :key="opt.value"
        type="button"
        class="tb-nav-btn"
        :class="{ on: !isWorkspacesRoute && areaKey === opt.value }"
        :aria-current="!isWorkspacesRoute && areaKey === opt.value ? 'page' : undefined"
        @click="switchArea(opt.value)"
      >{{ opt.label }}</button>
    </nav>

    <div class="tb-right">
      <VersionPicker v-if="showVersionPicker && !anyReal()" />
      <button ref="searchTrigger" type="button" class="tb-search-trigger" :class="{ on: searchOpen }" aria-label="搜索" title="搜索（Ctrl K）" :aria-pressed="searchOpen" @click="toggleSearch"><SearchOutlined aria-hidden="true" /><span class="tb-tool-label">搜索</span></button>
      <a-button
        v-if="canOpenBuildAssistant && !app.workspaceLoading && !app.workspaceError"
        :type="app.assistantOpen ? 'primary' : 'text'"
        class="tb-assistant-btn"
        aria-label="构建助手"
        :aria-pressed="app.assistantOpen"
        @click="app.toggleAssistant()"
      >
        <MessageOutlined />
        <span class="tb-tool-label">构建助手</span>
      </a-button>
      <a-select v-if="purposeConfigured || purposeError" :value="currentApiContext().dataPurpose || undefined" :options="purposeOptions.map(p => ({ value: p.code, label: p.name }))" :placeholder="purposeError || '选择数据用途'" :disabled="!!purposeError" allow-clear class="tb-purpose" aria-label="数据使用用途" @change="selectPurpose" />
      <a-button
        type="text"
        class="tb-icon tb-theme-toggle"
        :aria-label="chrome === 'navy' ? '切换到白色主题' : '切换到海军蓝主题'"
        :title="chrome === 'navy' ? '切换到白色主题' : '切换到海军蓝主题'"
        @click="applyChrome(chrome === 'navy' ? 'light' : 'navy')"
      >
        <svg v-if="chrome === 'navy'" viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">
          <circle cx="8" cy="8" r="3.2" />
          <path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1" />
        </svg>
        <svg v-else viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">
          <path d="M13.2 9.8A5.5 5.5 0 0 1 6.2 2.8a5.6 5.6 0 1 0 7 7z" />
        </svg>
      </a-button>
      <a-popover v-model:open="noticeOpen" trigger="click" placement="bottomRight">
        <template #content><NoticeList :active="noticeOpen" @updated="invalidateUnread" @picked="noticeOpen = false" /></template>
        <a-badge :count="app.unread" size="small" :number-style="{ backgroundColor: 'var(--g8)', color: '#fff', boxShadow: 'none' }">
          <a-button type="text" class="tb-icon" aria-label="通知" title="通知"><BellOutlined /></a-button>
        </a-badge>
      </a-popover>
      <a-dropdown trigger="click" placement="bottomRight">
        <a-button type="text" class="tb-icon" aria-label="使用帮助" title="使用帮助"><QuestionCircleOutlined /></a-button>
        <template #overlay>
          <a-menu class="tb-help" @click="onHelp">
            <a-menu-item-group title="使用帮助">
              <a-menu-item key="start">快速入门</a-menu-item>
              <a-menu-item key="kbd"><span class="tb-help-row">快捷键：搜索<span class="tb-kbd t-12 c-2">Ctrl K</span></span></a-menu-item>
              <a-menu-item key="feedback">反馈问题</a-menu-item>
              <a-menu-item key="ver" disabled><span class="tb-help-row c-2">版本<span class="num">{{ app.ontologyVersion }}</span></span></a-menu-item>
            </a-menu-item-group>
          </a-menu>
        </template>
      </a-dropdown>
      <span class="tb-tools-divider" aria-hidden="true" />
      <a-dropdown v-model:open="userMenuOpen" placement="bottomRight" :trigger="['click']">
        <button type="button" class="tb-user" :disabled="signingOut" :aria-label="`账户菜单，${userLabel}`">
          <span class="tb-avatar" aria-hidden="true">{{ userInitial || '—' }}</span>
          <span class="tb-user-name" :title="profileError || userLabel">{{ userLabel }}</span>
          <DownOutlined class="tb-caret" />
        </button>
        <template #overlay>
          <a-menu class="tb-user-menu" @click="onUserMenu">
            <a-menu-item-group title="界面配色">
              <a-menu-item key="chrome:light">
                <span class="tb-help-row"><span>白色</span><CheckOutlined v-if="chrome === 'light'" /></span>
              </a-menu-item>
              <a-menu-item key="chrome:navy">
                <span class="tb-help-row"><span>海军蓝</span><CheckOutlined v-if="chrome === 'navy'" /></span>
              </a-menu-item>
            </a-menu-item-group>
            <a-menu-divider />
            <a-menu-item key="account">我的账号</a-menu-item>
            <a-menu-item key="password" :disabled="signingOut">修改密码</a-menu-item>
            <a-menu-item key="logout" :disabled="signingOut">{{ signingOut ? '正在退出…' : '退出登录' }}</a-menu-item>
          </a-menu>
        </template>
      </a-dropdown>
    </div>
  </header>
  <Teleport to="body">
    <div v-if="searchOpen" class="tb-search-layer">
      <button type="button" class="tb-search-mask" aria-label="关闭搜索" @click="closeSearch()" />
      <div class="tb-search" role="search" @click.stop>
        <a-auto-complete v-model:value="q" :options="options()" class="tb-ac" :dropdown-match-select-width="true" @select="onSelect">
          <a-input ref="inputRef" placeholder="搜索页面，或输入问题" allow-clear>
            <template #prefix><SearchOutlined class="c-3" /></template>
            <template #suffix><span class="tb-kbd t-12 c-3">Ctrl K</span></template>
          </a-input>
        </a-auto-complete>
      </div>
    </div>
  </Teleport>
  <ChangePasswordModal v-model:open="passwordOpen" />
  <a-drawer :open="accountOpen" title="我的账号" :width="'min(520px, 100vw)'" @close="accountOpen = false">
    <a-alert v-if="accountError" type="error" show-icon :message="accountError" class="tb-account-alert">
      <template #action><a-button size="small" @click="loadAccount">重试</a-button></template>
    </a-alert>
    <a-spin :spinning="accountLoading">
      <AccountProfile
        v-if="accountDetails"
        :account="accountDetails"
        :role="app.user.role || auth.user?.role"
        :must-change-password="auth.user?.mustChangePassword"
        @password="accountOpen = false; passwordOpen = true"
      />
      <a-empty v-else-if="!accountLoading && !accountError" description="暂无账号信息" />
    </a-spin>
    <template #footer>
      <div class="tb-account-footer">
        <a-button :loading="accountLoading" @click="loadAccount">刷新资料</a-button>
        <a-button @click="accountOpen = false">关闭</a-button>
      </div>
    </template>
  </a-drawer>
</template>

<style scoped>
.tb { position:relative;box-sizing:border-box;height:var(--topbar-h);flex:none;min-width:0;display:flex;align-items:center;gap:20px;padding:0 20px;background:var(--surface-panel,var(--g1));border-bottom:1px solid var(--line-subtle,var(--g5));font-size:var(--font-body,13px); }
.tb-brand { flex:none;display:flex;align-items:center;gap:8px;width:calc(var(--sider-w) - 20px);height:32px;text-decoration:none;color:inherit; }
.tb-mark { width:24px;height:28px;flex:none;background:var(--mark);-webkit-mask:url('../assets/rengu-mark.png') center / contain no-repeat;mask:url('../assets/rengu-mark.png') center / contain no-repeat; }
.tb-word { display:flex;flex-direction:column;min-width:0; }
.tb-cn { color:var(--text-1);font-size:var(--font-section,14px);font-weight:600;line-height:18px;white-space:nowrap; }
.tb-en { color:var(--text-3);font-size:10px;line-height:13px;letter-spacing:.01em;white-space:nowrap; }
.tb-workspace { display:flex;align-items:center;gap:10px;min-width:160px;width:clamp(220px,22vw,320px);padding-left:18px;border-left:1px solid var(--line-subtle,var(--g5)); }
.tb-workspace-select { flex:1;min-width:0;font-size:var(--font-body,13px);font-weight:500; }
.tb-workspace-select :deep(.ant-select-selector) { padding-left:0 !important;height:28px !important; }
.tb-workspace-select :deep(.ant-select-selection-item),.tb-workspace-select :deep(.ant-select-selection-placeholder) { line-height:28px !important; }
.tb-workspace-select :deep(.ant-select-arrow) { right:0; }
.tb-workspace-select:focus-within { outline:2px solid var(--brand);outline-offset:2px;border-radius:4px; }
.tb-workspace-meta { display:flex;align-items:center;flex:none;min-width:0;max-width:112px;white-space:nowrap; }
.tb-workspace-meta :deep(.vp-trigger) { height:24px;padding:0 6px;background:var(--surface-subtle,var(--g2));border:1px solid var(--line-subtle,var(--g5)); }
.tb-workspace-meta :deep(.vp-ver) { max-width:70px; }
.tb-workspace-meta :deep(.vp-suffix) { display:none; }
.tb-center { flex:none;min-width:0;display:flex;align-items:center;gap:4px;align-self:stretch; }
.tb-nav-sep { width:1px;height:16px;margin:0 8px;background:var(--line-subtle,var(--g5)); }
.tb-nav-btn { position:relative;align-self:center;height:32px;min-width:54px;padding:0 13px;border:0;border-radius:6px;background:transparent;color:var(--text-3);font:inherit;font-weight:400;cursor:pointer;white-space:nowrap; }
.tb-nav-btn:hover { background:var(--surface-subtle,var(--g2));color:var(--text-1); }
.tb-nav-btn.on { background:var(--brand-bg);color:var(--brand-chip-text,var(--brand));font-weight:500; }
:global(html[data-chrome="navy"]) .tb-nav-btn.on { color:var(--g10); }
.tb-nav-btn:focus-visible { outline:2px solid var(--brand);outline-offset:2px; }
.tb-workspaces-btn { min-width:auto;padding-inline:10px; }
.tb-search-layer { position:fixed;inset:0;z-index:1000; }
.tb-search-mask { position:absolute;inset:0;border:0;padding:0;background:rgb(0 0 0 / 12%);cursor:default; }
.tb-search { position:absolute;left:50%;top:calc(var(--topbar-h) + 12px);transform:translateX(-50%);width:min(560px,calc(100vw - 32px));padding:10px;background:var(--surface-panel,var(--g1));border:1px solid var(--line-strong,var(--g6));border-radius:10px;box-shadow:0 12px 40px rgb(0 0 0 / 12%); }
.tb-ac { width:100%; }
.tb-kbd { border:1px solid var(--line-subtle,var(--g5));border-radius:3px;padding:0 4px;font-size:var(--font-caption,12px);line-height:18px; }
.tb-right { display:flex;align-items:center;gap:4px;flex:none;margin-left:auto; }
.tb-assistant-btn { flex:none;display:inline-flex;align-items:center;gap:5px;height:30px;font-size:var(--font-body,13px); }
.tb-assistant-btn:not(.ant-btn-primary) { color:var(--text-2); }
.tb-search-trigger { display:inline-flex;align-items:center;justify-content:center;gap:7px;height:30px;padding:0 9px;border:0;border-radius:6px;background:transparent;color:var(--text-3);font:inherit;cursor:pointer; }
.tb-search-trigger:hover,.tb-search-trigger.on { background:var(--surface-subtle,var(--g2));color:var(--text-1); }
.tb-search-trigger:focus-visible { outline:2px solid var(--brand);outline-offset:2px; }
.tb-purpose { width:128px;flex:none;font-size:var(--font-caption,12px); }
.tb-tools-divider { width:1px;height:18px;background:var(--line-subtle,var(--g5));margin:0 6px;flex:none; }
.tb-icon { width:30px;height:30px;padding:0;color:var(--text-3); }
.tb-user { display:flex;align-items:center;gap:7px;height:32px;cursor:pointer;padding:0 6px;border:0;border-radius:6px;color:var(--text-2);background:transparent;font:inherit; }
.tb-user:hover { background:var(--surface-subtle,var(--g2)); }
.tb-user:focus-visible { outline:2px solid var(--brand);outline-offset:2px; }
.tb-user:disabled { cursor:wait;opacity:.65; }
.tb-user-name { max-width:88px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap; }
.tb-avatar { width:24px;height:24px;flex:none;display:grid;place-items:center;border-radius:50%;background:var(--surface-subtle,var(--g3));color:var(--text-2);font-size:var(--font-caption,12px);font-weight:500;line-height:1; }
.tb-caret { flex:none;color:var(--text-3);font-size:9px; }
.tb-help { min-width:200px; }
.tb-user-menu { min-width:156px; }
.tb-help-row { display:flex;justify-content:space-between;align-items:center;gap:16px;white-space:nowrap; }
@media (max-width:1440px) {
  .tb { gap:14px;padding:0 16px; }
  .tb-brand { width:154px; }
  .tb-workspace { width:260px;padding-left:14px; }
  .tb-tool-label { display:none; }
  .tb-search-trigger { width:30px;padding:0; }
  .tb-assistant-btn { width:30px;padding-inline:0;justify-content:center; }
  .tb-purpose { width:116px; }
}
@media (max-width:1280px) {
  .tb-user-name { display:none; }
  .tb-nav-btn { padding-inline:11px; }
  .tb-workspace { width:200px; }
}
@media (max-width:1100px) {
  .tb { display:grid;grid-template-columns:auto minmax(0,1fr) auto;grid-template-rows:52px 52px;gap:0 14px; }
  .tb-brand { grid-area:1 / 1;width:auto; }
  .tb-en { display:none; }
  .tb-workspace { grid-area:1 / 2;width:100%;min-width:0;max-width:360px;padding-left:0;border:0; }
  .tb-right { grid-area:1 / 3; }
  .tb-center { grid-area:2 / 1 / 3 / -1;flex-wrap:wrap;border-top:1px solid var(--line-subtle,var(--g5));gap:4px; }
  .tb-nav-btn { flex:none; }
}
.tb-account-alert { margin-bottom: 12px; }
.tb-account-footer { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width:700px) {
  .tb { padding-inline:12px;column-gap:10px;grid-template-rows:minmax(52px,auto) minmax(52px,auto);height:auto;min-height:var(--topbar-h); }
  .tb-word { display:none; }
  .tb-workspace { flex-direction:row;align-items:center;gap:6px; }
  .tb-workspace-select { min-width:0;flex:1; }
  .tb-right { max-width:calc(100vw - 176px);min-width:0;flex-wrap:wrap;justify-content:flex-end;row-gap:2px;padding-block:4px; }
  .tb-right > * { flex-shrink:0; }
  .tb-purpose { width:108px; }
  .tb-workspace-meta { max-width:100%; }
  .tb-workspace-meta :deep(.vp-trigger) { height:24px;padding:0;border:0;background:transparent; }
  .tb-workspace-meta :deep(.vp-ver) { max-width:78px; }
}
</style>
