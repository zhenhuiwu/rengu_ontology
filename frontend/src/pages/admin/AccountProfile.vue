<script setup lang="ts">
import type { AccountDetails } from '@/api/admin';

defineProps<{ account: AccountDetails; role?: string; mustChangePassword?: boolean }>();
defineEmits<{ password: [] }>();
</script>

<template>
  <div class="account-profile">
    <header class="profile-identity">
      <div class="profile-avatar" aria-hidden="true">{{ [...(account.name || account.account)][0]?.toUpperCase() }}</div>
      <div class="profile-name"><h2>{{ account.name || account.account }}</h2><p>{{ account.account }}</p></div>
      <a-badge :status="account.status === '启用' ? 'success' : 'default'" :text="account.status" />
    </header>
    <section class="profile-section" aria-label="账号资料">
      <h3>账号资料</h3>
      <dl class="profile-fields">
        <div><dt>所属部门</dt><dd>{{ account.dept || '—' }}</dd></div>
        <div v-if="role"><dt>角色</dt><dd>{{ role }}</dd></div>
        <div><dt>最近登录</dt><dd class="num">{{ account.lastLogin || '暂无登录记录' }}</dd></div>
        <div><dt>创建时间</dt><dd class="num">{{ account.createdAt || '—' }}</dd></div>
      </dl>
    </section>
    <section class="profile-section profile-security" aria-label="登录安全">
      <div><h3>登录密码</h3><p>{{ mustChangePassword ? '当前使用初始密码，请设置自己的密码。' : '使用原密码验证身份后设置新密码。' }}</p></div>
      <a-button @click="$emit('password')">修改密码</a-button>
    </section>
    <details class="profile-reference"><summary>账号标识</summary><dl class="profile-fields"><div><dt>用户编号</dt><dd class="num">{{ account.id }}</dd></div></dl></details>
  </div>
</template>

<style scoped>
.account-profile { min-width: 0; color: var(--text-1); }
.profile-identity { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); padding-bottom: var(--space-6); }
.profile-avatar { display: grid; place-items: center; width: 44px; height: 44px; flex: none; border-radius: var(--radius-panel); background: var(--brand-bg); color: var(--brand); font-size: var(--font-page); font-weight: var(--fw-strong); }
.profile-name { flex: 1; min-width: 160px; }
.profile-name h2 { font-size: var(--font-page); line-height: var(--line-page); overflow-wrap: anywhere; }
.profile-name p { margin: 2px 0 0; font-size: var(--font-body); color: var(--text-3); overflow-wrap: anywhere; }
.profile-section { padding: var(--space-5) 0; border-top: var(--border); }
.profile-section h3 { margin: 0 0 var(--space-3); font-size: var(--font-section); line-height: var(--line-section); }
.profile-fields { margin: 0; display: grid; gap: var(--space-3); }
.profile-fields > div { display: grid; grid-template-columns: 88px minmax(0, 1fr); gap: var(--space-3); align-items: baseline; }
.profile-fields dt { color: var(--text-3); font-size: var(--font-body); }
.profile-fields dd { margin: 0; min-width: 0; font-size: var(--font-body); overflow-wrap: anywhere; }
.profile-security { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--space-3); }
.profile-security h3 { margin-bottom: var(--space-1); }
.profile-security p { margin: 0; color: var(--text-3); font-size: var(--font-caption); }
.profile-reference { padding-top: var(--space-3); border-top: var(--border); color: var(--text-3); }
.profile-reference summary { cursor: pointer; font-size: var(--font-caption); }
.profile-reference summary:focus-visible { outline: 2px solid var(--brand); outline-offset: 3px; }
.profile-reference dl { margin-top: var(--space-3); }
</style>
