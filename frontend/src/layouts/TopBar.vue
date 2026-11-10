<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { CheckOutlined, DownOutlined, MessageOutlined, SearchOutlined } from '@ant-design/icons-vue';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { loadMyProfile } from '@/api/profile';
import { workspaceCatalog, type OntologyWorkspace } from '@/api/workspaces';
import { anyReal } from '@/api/config';
import { currentApiContext, setDataPurpose } from '@/api/http';
import { myGovernanceAccess, type Vocabulary } from '@/api/governance';
import { adminApiOn } from '@/api/admin';
import { PAGES } from '@/nav';
import { useAreaSwitch } from '@/composables/useAreaSwitch';
import VersionPicker from '@/components/VersionPicker.vue';
import NoticeList from '@/components/NoticeList.vue';
import ChangePasswordModal from '@/components/ChangePasswordModal.vue';
import { isNotificationsReal, notificationContextKey, unreadNotifications } from '@/api/notifications';
import { applyChrome, chrome } from '@/theme';

const app = useAppStore();
const auth = useAuthStore();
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
async function onUserMenu({ key }: { key: string | number }) {
  if (key === 'chrome:light') { applyChrome('light'); return; }
  if (key === 'chrome:navy') { applyChrome('navy'); return; }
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
const searchOpen = ref(false);
async function openSearch() {
  searchOpen.value = true;
  await nextTick();
  inputRef.value?.focus();
}
function closeSearch() { searchOpen.value = false; q.value = ''; }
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
  else if (key === 'start') message.info('按 Ctrl K 搜索对象、指标、页面，或直接提问');
  else if (key === 'feedback') message.info(adminApiOn() ? '请把问题和截图发给平台管理员' : '请把问题和截图发给平台管理员');
}
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));

const userLabel = computed(() => app.user.name || (profileLoading.value ? '身份加载中' : '用户未提供'));
const userInitial = computed(() => {
  const ch = [...app.user.name.trim()][0];
  return ch ? ch.toLocaleUpperCase() : '';
});
const isWorkspacesRoute = computed(() => router.currentRoute.value?.name === 'workspaces');
const isBuildArea = computed(() => areaKey.value === 'build' && !isWorkspacesRoute.value);
const showVersionPicker = computed(
  () => !app.workspaceError && !isWorkspacesRoute.value && (areaKey.value === 'build' || app.viewMode === 'history'),
);

const options = () => {
  const kw = q.value.trim();
  const pages = kw ? pageList.filter((p) => p.title.includes(kw)).slice(0, 6) : [];
  return [
    ...pages.map((p) => ({ value: `page:${p.key}`, label: `${p.module.title} / ${p.title}` })),
    ...(kw ? [{ value: `ask:${kw}`, label: `提问：${kw}` }] : []),
  ];
};
function onSelect(v: string) {
  if (v.startsWith('page:')) router.push({ name: v.slice(5) });
  else router.push({ name: 'qa-workbench', query: { q: v.slice(4) } });
  closeSearch();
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
      <div class="tb-workspace-meta">
        <span class="t-12 c-3">当前本体</span>
        <VersionPicker v-if="showVersionPicker" />
      </div>
    </div>

    <nav class="tb-center" aria-label="主导航">
      <button v-if="anyReal()" type="button" class="tb-nav-btn tb-workspaces-btn t-14" :class="{ on: isWorkspacesRoute }" :aria-current="isWorkspacesRoute ? 'page' : undefined" @click="router.push({ name: 'workspaces' })">工作空间</button>
      <span v-if="anyReal() && areaOptions.length" class="tb-nav-sep" aria-hidden="true" />
      <button
        v-for="opt in areaOptions"
        :key="opt.value"
        type="button"
        class="tb-nav-btn t-16"
        :class="{ on: !isWorkspacesRoute && areaKey === opt.value }"
        :aria-current="!isWorkspacesRoute && areaKey === opt.value ? 'page' : undefined"
        @click="switchArea(opt.value)"
      >{{ opt.label }}</button>
    </nav>

    <div class="tb-right">
      <VersionPicker v-if="showVersionPicker && !anyReal()" />
      <button type="button" class="tb-search-trigger" :class="{ on: searchOpen }" aria-label="搜索" title="搜索（Ctrl K）" :aria-pressed="searchOpen" @click="toggleSearch"><SearchOutlined /><span class="tb-tool-label">搜索</span></button>
      <a-button
        v-if="isBuildArea && !app.workspaceLoading && !app.workspaceError"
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
      <a-dropdown placement="bottomRight" :trigger="['click']">
        <button type="button" class="tb-user" :disabled="signingOut" :aria-label="`账户菜单，${userLabel}`">
          <span class="tb-avatar" aria-hidden="true">{{ userInitial || '—' }}</span>
          <span class="t-14 c-1 tb-user-name" :title="profileError || userLabel">{{ userLabel }}</span>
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
            <a-menu-item key="password" :disabled="signingOut">修改密码</a-menu-item>
            <a-menu-item key="logout" :disabled="signingOut">{{ signingOut ? '正在退出…' : '退出登录' }}</a-menu-item>
          </a-menu>
        </template>
      </a-dropdown>
    </div>
  </header>
  <Teleport to="body">
    <div v-if="searchOpen" class="tb-search-layer">
      <button type="button" class="tb-search-mask" aria-label="关闭搜索" @click="closeSearch" />
      <div class="tb-search" role="search" @click.stop>
        <a-auto-complete v-model:value="q" :options="options()" class="tb-ac" :dropdown-match-select-width="true" @select="onSelect">
          <a-input ref="inputRef" placeholder="搜索对象、指标、页面，或直接输入问题" allow-clear>
            <template #prefix><SearchOutlined class="c-3" /></template>
            <template #suffix><span class="tb-kbd t-12 c-3">Ctrl K</span></template>
          </a-input>
        </a-auto-complete>
      </div>
    </div>
  </Teleport>
  <ChangePasswordModal v-model:open="passwordOpen" />
</template>

<style scoped>
.tb { position: relative; box-sizing: border-box; height: var(--topbar-h); flex: none; min-width: 0; display: flex; align-items: center; gap: 24px; padding: 0 24px; background: var(--g1); border-bottom: var(--border); }
.tb-brand { flex: none; display: flex; align-items: center; gap: 8px; width: calc(var(--sider-w) - 24px); height: 40px; border-right: var(--border); text-decoration: none; color: inherit; }
.tb-mark { width: 28px; height: 32px; flex: none; background: var(--mark); -webkit-mask: url('../assets/rengu-mark.png') center / contain no-repeat; mask: url('../assets/rengu-mark.png') center / contain no-repeat; }
.tb-word { display: flex; flex-direction: column; min-width: 0; }
.tb-cn { color: var(--g10); font-size: var(--fs-16); font-weight: var(--fw-strong); line-height: 20px; white-space: nowrap; }
.tb-en { color: var(--g8); font-size: var(--fs-12); line-height: 14px; letter-spacing: 0.01em; white-space: nowrap; }
.tb-workspace { display: flex; flex-direction: column; justify-content: center; min-width: 160px; width: clamp(180px, 20vw, 320px); gap: 2px; }
.tb-workspace-select { width: 100%; font-size: var(--fs-16); font-weight: var(--fw-strong); }
.tb-workspace-select :deep(.ant-select-selector) { padding-left: 0 !important; height: 28px !important; }
.tb-workspace-select :deep(.ant-select-selection-item), .tb-workspace-select :deep(.ant-select-selection-placeholder) { line-height: 28px !important; }
.tb-workspace-select :deep(.ant-select-arrow) { right: 0; }
.tb-workspace-select:focus-within { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: var(--radius); }
.tb-workspace-meta { display: flex; align-items: center; gap: 12px; min-height: 20px; white-space: nowrap; }
.tb-workspace-meta :deep(.vp-trigger) { height: 20px; padding: 0; border: 0; background: transparent; }
.tb-center { flex: none; min-width: 0; height: 100%; display: flex; align-items: center; gap: 4px; }
.tb-nav-sep { width: 1px; height: 16px; margin: 0 6px; background: var(--g5); }
.tb-nav-btn { position: relative; height: 100%; min-width: 72px; padding: 0 20px; border: 0; background: transparent; color: var(--g8); font-family: inherit; font-weight: var(--fw-strong); cursor: pointer; white-space: nowrap; }
.tb-nav-btn::after { content: ''; position: absolute; bottom: 0; left: 16px; right: 16px; height: 3px; border-radius: 2px 2px 0 0; background: transparent; }
.tb-nav-btn:hover { background: var(--g2); color: var(--g10); }
.tb-nav-btn.on { background: var(--brand-bg); color: var(--g10); }
.tb-nav-btn.on::after { background: var(--brand); }
.tb-nav-btn:focus-visible { outline: 2px solid var(--brand); outline-offset: -4px; }
.tb-workspaces-btn { min-width: auto; font-weight: var(--fw-regular); padding-inline: 12px; }
.tb-search-layer { position: fixed; inset: 0; z-index: 1000; }
.tb-search-mask { position: absolute; inset: 0; border: 0; padding: 0; background: transparent; cursor: default; }
.tb-search { position: absolute; left: 50%; top: calc(var(--topbar-h) + 8px); transform: translateX(-50%); width: min(520px, calc(100vw - 32px)); padding: 8px; background: var(--g1); border: var(--border); border-radius: 4px; box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12); }
.tb-ac { width: 100%; }
.tb-kbd { border: var(--border); border-radius: 2px; padding: 0 4px; line-height: 18px; }
.tb-right { display: flex; align-items: center; gap: 8px; flex: none; margin-left: auto; }
.tb-assistant-btn { flex: none; display: inline-flex; align-items: center; gap: 6px; }
.tb-assistant-btn:not(.ant-btn-primary) { color: var(--g9); }
.tb-search-trigger { display: inline-flex; align-items: center; justify-content: center; gap: 8px; height: 36px; padding: 0 12px; border: 0; border-radius: var(--radius); background: transparent; color: var(--g9); font: inherit; cursor: pointer; }
.tb-search-trigger:hover, .tb-search-trigger.on { background: var(--g4); color: var(--g10); }
.tb-search-trigger:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.tb-purpose { width: 140px; flex: none; }
.tb-tools-divider { width: 1px; height: 24px; background: var(--g5); margin: 0 4px; flex: none; }
.tb-icon { width: 36px; height: 36px; padding: 0; color: var(--g9); }
.tb-user { display: flex; align-items: center; gap: 8px; height: 36px; cursor: pointer; padding: 0 8px; border: 0; border-radius: var(--radius); color: inherit; background: transparent; font: inherit; }
.tb-user:hover { background: var(--g4); }
.tb-user:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.tb-user:disabled { cursor: wait; opacity: .65; }
.tb-user-name { max-width: 96px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tb-avatar { width: 28px; height: 28px; flex: none; display: grid; place-items: center; border-radius: 50%; background: var(--g4); color: var(--g10); font-size: var(--fs-12); font-weight: var(--fw-strong); line-height: 1; }
.tb-caret { flex: none; color: var(--g8); font-size: 10px; }
.tb-help { min-width: 200px; }
.tb-user-menu { min-width: 156px; }
.tb-help-row { display: flex; justify-content: space-between; align-items: center; gap: 16px; white-space: nowrap; }

@media (max-width: 1440px) {
  .tb { gap: 16px; padding: 0 16px; }
  .tb-brand { width: 168px; }
  .tb-workspace { width: 220px; }
  .tb-tool-label { display: none; }
  .tb-search-trigger { width: 36px; padding: 0; }
  .tb-assistant-btn { width: 36px; padding-inline: 0; justify-content: center; }
  .tb-purpose { width: 120px; }
}
@media (max-width: 1280px) {
  .tb-user-name { display: none; }
  .tb-nav-btn { padding: 0 16px; }
  .tb-right { gap: 4px; }
}
@media (max-width: 1100px) {
  .tb { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; grid-template-rows: minmax(0, 1fr) 48px; gap: 0 16px; }
  .tb-brand { grid-area: 1 / 1; width: auto; border: 0; }
  .tb-en { display: none; }
  .tb-workspace { grid-area: 1 / 2; width: 100%; min-width: 0; max-width: 320px; }
  .tb-right { grid-area: 1 / 3; }
  .tb-center { grid-area: 2 / 1 / 3 / -1; overflow-x: auto; border-top: var(--border); }
  .tb-nav-btn { flex: none; }
}
@media (max-width: 700px) {
  .tb { padding-inline: 12px; column-gap: 12px; }
  .tb-word { display: none; }
  .tb-right { max-width: calc(100vw - 160px); min-width: 0; overflow-x: auto; }
  .tb-right > * { flex-shrink: 0; }
  .tb-purpose { width: 112px; }
  .tb-workspace-meta { gap: 6px; }
  .tb-workspace-meta > span { display: none; }
}
</style>
