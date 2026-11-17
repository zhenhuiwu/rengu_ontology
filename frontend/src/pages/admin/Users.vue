<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { adminApiOn, fetchCurrentAccount, type AccountDetails } from '@/api/admin';
import { currentApiContext, isApiError } from '@/api/http';
import { useAuthStore } from '@/stores/auth';
import ChangePasswordModal from '@/components/ChangePasswordModal.vue';
import UserManagement from './UserManagement.vue';
import AccountProfile from './AccountProfile.vue';

const auth = useAuthStore();
const canViewUsers = computed(() => ['view', 'manage'].includes(auth.user?.functionPermissions?.users || ''));
const activeTab = ref('account'), passwordOpen = ref(false);
const account = ref<AccountDetails | null>(null);
const loading = ref(false);
const error = ref('');
let request = 0, alive = true;

async function reload() {
  const sequence = ++request;
  const context = JSON.stringify(currentApiContext());
  account.value = null;
  error.value = '';
  loading.value = false;
  if (!adminApiOn()) {
    error.value = '账号信息需要连接平台服务';
    return;
  }
  loading.value = true;
  try {
    const result = await fetchCurrentAccount();
    if (!alive || sequence !== request || context !== JSON.stringify(currentApiContext())) return;
    account.value = result;
    if (!account.value) error.value = '当前账号信息不可用';
  } catch (cause) {
    if (alive && sequence === request && context === JSON.stringify(currentApiContext())) {
      error.value = isApiError(cause) ? cause.message : '账号信息加载失败';
    }
  } finally {
    if (alive && sequence === request) loading.value = false;
  }
}

watch(canViewUsers, value => { activeTab.value = value ? 'users' : 'account'; }, { immediate: true });
watch(() => JSON.stringify([currentApiContext(), auth.user?.code]), () => {
  passwordOpen.value = false;
  void reload();
}, { immediate: true });
onBeforeUnmount(() => { alive = false; request++; });
</script>

<template>
  <section class="accounts-page">
    <UserManagement v-if="canViewUsers"><template #toolbar-actions><a-button @click="activeTab = 'account'">我的账号</a-button></template></UserManagement>
    <section v-else class="admin-workspace personal-account" aria-label="我的账号">
      <header class="admin-toolbar"><h2>我的账号</h2><a-button :loading="loading" @click="reload">刷新</a-button></header>
      <div class="admin-scroll personal-account-body">
        <a-alert v-if="error" type="error" show-icon :message="error"><template #action><a-button size="small" @click="reload">重试</a-button></template></a-alert>
        <a-spin :spinning="loading"><AccountProfile v-if="account" :account="account" :role="auth.user?.role" :must-change-password="auth.user?.mustChangePassword" @password="passwordOpen = true" /><a-empty v-else-if="!loading && !error" description="暂无账号信息" /></a-spin>
      </div>
    </section>
    <a-drawer :open="canViewUsers && activeTab === 'account'" title="我的账号" :width="'min(520px, 100vw)'" @close="activeTab = 'users'">
      <a-alert v-if="error" type="error" show-icon :message="error"><template #action><a-button size="small" @click="reload">重试</a-button></template></a-alert>
      <a-spin :spinning="loading"><AccountProfile v-if="account" :account="account" :role="auth.user?.role" :must-change-password="auth.user?.mustChangePassword" @password="passwordOpen = true" /><a-empty v-else-if="!loading && !error" description="暂无账号信息" /></a-spin>
      <template #footer><div class="profile-footer"><a-button :loading="loading" @click="reload">刷新资料</a-button><a-button @click="activeTab = 'users'">关闭</a-button></div></template>
    </a-drawer>
    <ChangePasswordModal v-model:open="passwordOpen" />
  </section>
</template>

<style scoped>
.accounts-page { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; }
.personal-account .admin-toolbar h2 { font-size: var(--font-section); }
.personal-account-body { padding: var(--detail-body-padding); }
.personal-account-body > :deep(.ant-spin-nested-loading) { max-width: 720px; }
.accounts-page :deep(.ant-alert) { margin-bottom: var(--space-4); }
.profile-footer { display: flex; justify-content: flex-end; gap: var(--space-2); }
</style>
