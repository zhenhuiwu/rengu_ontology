<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { loadNotificationSettings } from '@/api/settings';

const loading = ref(false), ready = ref(false), error = ref('');
const types = ref<string[]>([]);
const enabled = ref(false), externalConfigured = ref(false);
const typeLabel = (source: string) => source === 'cr-review' ? '历史变更通知' : source === 'page-subscription' ? '页面订阅' : source === 'rule-hit' ? '规则命中通知' : source;
const typeDescription = (source: string) => source === 'cr-review' ? '历史变更记录相关消息' : source === 'page-subscription' ? '已订阅页面的更新消息' : source === 'rule-hit' ? '规则命中后送达指定收件人的站内通知' : '';
let sequence = 0;
const identity = () => currentApiContext().demoAs;
async function load() {
  const seq = ++sequence, key = identity(); loading.value = true; ready.value = false; error.value = '';
  try {
    const result = await loadNotificationSettings();
    if (seq === sequence && key === identity()) { enabled.value = result.inbox.enabled; types.value = result.inbox.sources; externalConfigured.value = result.externalChannelsConfigured; ready.value = true; }
  } catch (e) { if (seq === sequence && key === identity()) error.value = e instanceof Error ? e.message : '读取失败'; }
  finally { if (seq === sequence) loading.value = false; }
}
watch(identity, load, { immediate: true });
onBeforeUnmount(() => { sequence++; });
</script>

<template>
  <div class="notification-settings admin-scroll">
    <div class="notification-tools"><a-button type="text" size="small" :disabled="loading" @click="load">刷新状态</a-button></div>
    <a-spin :spinning="loading">
      <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" :disabled="loading" @click="load">重试</a-button></template></a-alert>
      <template v-else-if="ready">
        <section class="notification-section" aria-label="站内通知">
          <h3>站内通知</h3>
          <div class="notification-types">
            <a-badge :status="enabled ? 'success' : 'default'" :text="enabled ? '已启用' : '已停用'" />
            <ul v-if="types.length"><li v-for="source in types" :key="source"><span class="t-14 c-1">{{ typeLabel(source) }}</span><span v-if="typeDescription(source)" class="t-12 c-2">{{ typeDescription(source) }}</span></li></ul>
            <span v-else class="t-14 c-3">暂无通知类型</span>
          </div>
        </section>
        <section class="notification-section notification-external" aria-label="外部渠道"><h3>外部渠道</h3><div class="notification-types"><a-badge :status="externalConfigured ? 'success' : 'default'" :text="externalConfigured ? '已接入' : '未接入'" /></div></section>
      </template>
    </a-spin>
  </div>
</template>

<style scoped>
.notification-settings { flex: 1; min-height: 0; min-width: 0; overflow: auto; padding: var(--detail-body-padding); }
.notification-tools { display: flex; justify-content: flex-end; max-width: 920px; margin-bottom: var(--space-4); }
.notification-section { display: grid; grid-template-columns: 140px minmax(0, 1fr); gap: var(--space-6); max-width: 920px; }
.notification-section h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 500; }
.notification-types { min-width: 0; }
.notification-types ul { list-style: none; margin: var(--space-4) 0 0; padding: 0; }
.notification-types li { display: grid; grid-template-columns: 150px minmax(0, 1fr); align-items: start; gap: var(--space-4); padding: var(--space-3) 0; }
.notification-types li + li { border-top: var(--border); }
.notification-external { margin-top: var(--space-6); padding-top: var(--space-5); border-top: var(--border); }
@media (max-width: 1000px) { .notification-section { grid-template-columns: minmax(0, 1fr); gap: var(--space-4); } }
@media (max-width: 640px) { .notification-types li { grid-template-columns: minmax(0, 1fr); gap: var(--space-1); } }
</style>
