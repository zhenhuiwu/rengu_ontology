<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext, isApiError } from '@/api/http';
import { getExtSystem, getHttpEndpoints, type HttpEndpoint } from '@/api/integration';
const props = defineProps<{ modelValue: Record<string, any>; disabled?: boolean }>();
const emit = defineEmits<{ 'update:modelValue': [value: Record<string, any>] }>();
const endpoints = ref<HttpEndpoint[]>([]);
const loading = ref(false);
const database = ref(false);
let sequence = 0;
async function loadEndpoints(system = props.modelValue.sysId) {
  const seq = ++sequence; endpoints.value = []; database.value = false; loading.value = false;
  if (!system) return;
  const context = JSON.stringify(currentApiContext());
  const current = () => seq === sequence && system === props.modelValue.sysId && context === JSON.stringify(currentApiContext());
  loading.value = true;
  try {
    const detail = await getExtSystem(String(system));
    if (!current()) return;
    database.value = detail.endpoint.startsWith('database://');
    if (database.value) {
      const nextEndpoint = props.modelValue.endpoint && props.modelValue.endpoint !== '—' ? props.modelValue.endpoint : 'db_writeback';
      if (props.modelValue.httpEndpointId || props.modelValue.httpMapping || props.modelValue.endpoint !== nextEndpoint) {
        emit('update:modelValue', { ...props.modelValue, endpoint: nextEndpoint, httpEndpointId: null, httpMapping: null });
      }
      return;
    }
    const result = await getHttpEndpoints(String(system)); if (current()) endpoints.value = result.endpoints.filter(x => x.purpose === 'action');
  }
  catch (e) { if (current()) message.error(isApiError(e) ? e.message : String(e)); }
  finally { if (seq === sequence) loading.value = false; }
}
watch([() => props.modelValue.sysId, () => JSON.stringify(currentApiContext())], ([system], old) => {
  if (old?.length && system !== old[0]) emit('update:modelValue', { ...props.modelValue, httpEndpointId: null, endpoint: system ? '' : '—', httpMapping: null });
  void loadEndpoints(system);
}, { immediate: true });
onBeforeUnmount(() => { sequence++; });
function choose(id: string) {
  const item = endpoints.value.find(x => x.id === id);
  if (item) emit('update:modelValue', { ...props.modelValue, httpEndpointId: item.id, endpoint: `${item.method} ${item.path}`, httpMapping: item.httpMapping ? JSON.parse(JSON.stringify(item.httpMapping)) : null });
}
</script>
<template>
  <div v-if="database" class="db-channel-badge">数据库直写通道（已自动关联）</div>
  <div v-else class="endpoint-select"><a-select :value="modelValue.httpEndpointId || undefined" :loading="loading" :disabled="disabled || !modelValue.sysId || loading" placeholder="选择系统中已配置的业务接口" :options="endpoints.map(x => ({value:x.id,label:`${x.name} · ${x.method} ${x.path}`}))" @select="choose" /><a-button :disabled="disabled || !modelValue.sysId || loading" :loading="loading" aria-label="刷新系统接口" @click="loadEndpoints()">刷新</a-button></div>
  <div v-if="database" class="hint">发布动作后，在外部系统“数据库写回授权”中配置独立写账号与字段映射即可生效。</div>
  <div v-else-if="modelValue.endpoint && !modelValue.httpEndpointId && modelValue.sysId" class="hint">当前为旧版接口配置：{{ modelValue.endpoint }}。可选择新接口替换。</div>
  <div v-if="!database && modelValue.httpEndpointId" class="hint">请求和响应映射来自系统接口；修改接口后需重新选择并保存动作。</div>
</template>
<style scoped>.endpoint-select { display:flex;gap:8px;min-width:0; }.endpoint-select :deep(.ant-select) { flex:1;min-width:0; }.db-channel-badge { display:inline-flex; align-items:center; height:32px; padding:0 12px; border-radius:var(--radius); background:var(--g2); border:var(--border); color:var(--text-2); font-size:var(--font-body); }.hint { color: var(--g8); font-size: var(--fs-12); margin-top: 4px; }</style>
