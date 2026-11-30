<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { formatDateTime } from '@/utils/dateTime';
import GovernedBindingModal from './GovernedBindingModal.vue';
import { message } from 'ant-design-vue';
import { apiClient, currentApiContext } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { getObjectMirror, getObjectCdc, startObjectMirror, type CdcState, type MirrorState } from '@/api/datasources';
import { useAppStore } from '@/stores/app';
import OverlayShell from '@/components/layout/OverlayShell.vue';
const props = defineProps<{ objectId: string; datasourceType?: string; inline?: boolean }>();
const emit = defineEmits<{ saved: [] }>();
const open = defineModel<boolean>('open', { default: false });
const { readonly } = useReadonly();
const app = useAppStore();
const api = apiClient('data');
interface Binding { version: number; datasourceId: string; datasourceType?: string; schema: string; table: string; availableColumns: string[]; requiredColumn: string; readColumns: string[]; sourceKind?: 'table' | 'view'; declaredUniqueKey?: string | null }
const declareViewKey = ref(false), compositionOpen = ref(false);
const binding = ref<Binding>(), columns = ref<string[]>([]), busy = ref(false), error = ref('');
const nativeSource = computed(() => (binding.value?.datasourceType ?? props.datasourceType) === 'Elasticsearch');
const mirror = ref<MirrorState>();
const cdc = ref<CdcState>();
const cdcLocked = computed(() => !!cdc.value?.enabled);
const mirrorUpgradeMessage = '数据库尚未完成 0048 增量升级，请联系管理员应用该迁移，完成后刷新状态；无需重建或解除源绑定。';
const search = ref('');
const filtered = computed(() => (binding.value?.availableColumns ?? []).filter(c => c.toLowerCase().includes(search.value.trim().toLowerCase())));
const section = ref('fields'), page = ref(1), fieldViewport = ref<HTMLElement | null>(null);
const { size } = useAdaptivePageSize({ container: fieldViewport, rowHeight: 36, rowSelector: '.binding-field-visible', reserve: 2, min: 1, max: 50 });
const visibleColumns = computed(() => new Set(filtered.value.slice((page.value - 1) * size.value, page.value * size.value)));
watch([search, size], () => { page.value = 1; });
const selection = computed(() => JSON.stringify([[...columns.value].sort(), declareViewKey.value]));
const initialSelection = ref('');
const closeGuard = useUnsavedGuard(() => open.value && !!initialSelection.value && selection.value !== initialSelection.value);
async function close() {
  if (busy.value) return;
  const request = seq;
  await closeGuard(() => { if (request === seq && !busy.value) open.value = false; });
}
const context = () => JSON.stringify(currentApiContext());
const hasChanges = computed(() => !binding.value?.version || JSON.stringify([...columns.value].sort()) !== JSON.stringify([...binding.value.readColumns].sort()) || (binding.value.sourceKind === 'view' && declareViewKey.value !== (binding.value.declaredUniqueKey === binding.value.requiredColumn)));
const valid = computed(() => !readonly.value && !busy.value && (!cdcLocked.value || !hasChanges.value) && !mirror.value?.migrationRequired && !!binding.value && (binding.value.sourceKind !== 'view' || declareViewKey.value) && columns.value.includes(binding.value.requiredColumn) && columns.value.every(c => binding.value!.availableColumns.includes(c)));
const removedColumns = computed(() => binding.value?.readColumns.filter(c => !binding.value!.availableColumns.includes(c)) ?? []);
const mirrorSummary = computed(() => { const s = mirror.value; return !s ? '状态暂不可用' : s.migrationRequired ? '需升级数据库' : s.stale || (s.restartRequired && !s.complete) ? '配置需重新确认' : s.status === 'running' || s.status === 'queued' ? '正在同步，尚未完整' : s.complete ? s.deletionsAligned === true ? '本轮扫描及删除核对已完成' : '扫描完成，删除待核对' : s.status === 'not_started' ? '尚未同步' : '尚未完整同步'; });
function mirrorTime(value?: string | null) { return value ? formatDateTime(value) : '—'; }
let seq = 0;
onScopeDispose(() => { seq++; });
watch(() => [open.value, props.objectId, context()], () => { if (open.value) void load(); else seq++; }, { immediate: true });
async function load() {
  const n = ++seq, key = context(), id = props.objectId; binding.value = undefined; mirror.value = undefined; cdc.value = undefined; compositionOpen.value = false; error.value = ''; search.value = ''; section.value = 'fields'; page.value = 1; initialSelection.value = ''; busy.value = true;
  try { const result = await api.get<Binding>(`/external-read-bindings/${encodeURIComponent(id)}`); if (n !== seq || key !== context() || !open.value) return;
    binding.value = result; declareViewKey.value = result.declaredUniqueKey === result.requiredColumn;
    columns.value = result.version === 0 && !result.readColumns.length
      ? [...result.availableColumns]
      : [...new Set([...result.readColumns.filter(c => result.availableColumns.includes(c)), result.requiredColumn])];
    initialSelection.value = selection.value;
    if (nativeSource.value) return;
    const [status, capture] = await Promise.allSettled([getObjectMirror(id), getObjectCdc(id)]); if (n !== seq || key !== context() || !open.value) return;
    if (status.status === 'fulfilled') mirror.value = status.value;
    if (capture.status === 'fulfilled') cdc.value = capture.value;
  }
  catch (e) {
    if (n !== seq || key !== context() || !open.value) return;
    if (!binding.value && !nativeSource.value) {
      const status = await getObjectMirror(id).catch(() => undefined);
      if (n !== seq || key !== context() || !open.value) return;
      if (status?.migrationRequired) { mirror.value = status; error.value = mirrorUpgradeMessage; return; }
    }
    error.value = e instanceof Error ? e.message : '加载失败';
  }
  finally { if (n === seq) busy.value = false; }
}
async function save(syncNow = false) {
  if (!valid.value || !binding.value) return;
  const n = seq, key = context(), id = props.objectId;
  busy.value = true; error.value = '';
  try {
    const result = await api.put<{ changed?: boolean }>(`/external-read-bindings/${encodeURIComponent(id)}`, { version: binding.value.version, readColumns: columns.value, ...(binding.value.sourceKind === 'view' ? { declaredUniqueKey: declareViewKey.value ? binding.value.requiredColumn : null } : {}) });
    if (n !== seq || key !== context() || id !== props.objectId || !open.value) return;
    if (syncNow && !nativeSource.value) {
      await startObjectMirror(id, { maxRows: 5000, restart: true });
      if (n !== seq || key !== context() || id !== props.objectId) return;
      message.success('读取授权已保存，已启动数据同步');
      emit('saved');
    } else if (result.changed === false) {
      message.info('读取授权未变化');
    } else {
      message.success(nativeSource.value ? '读取授权已保存，可直接查询 Elasticsearch' : '读取授权已保存');
      emit('saved');
    }
    open.value = false;
  }
  catch (e) { if (n === seq && key === context()) error.value = e instanceof Error ? e.message : '保存失败'; } finally { if (n === seq) busy.value = false; }
}
async function compositionSaved() {
  const n = seq, key = context(), id = props.objectId;
  emit('saved');
  if (nativeSource.value) return;
  const [status, capture] = await Promise.allSettled([getObjectMirror(id), getObjectCdc(id)]);
  if (n !== seq || key !== context() || id !== props.objectId || !open.value) return;
  if (status.status === 'fulfilled') mirror.value = status.value;
  if (capture.status === 'fulfilled') cdc.value = capture.value;
}
async function remove() {
  if (!binding.value || readonly.value || busy.value || cdcLocked.value || mirror.value?.migrationRequired) return;
  const n = seq, key = context(), id = props.objectId;
  busy.value = true;
  try { await api.delete(`/external-read-bindings/${encodeURIComponent(id)}`, { query: { version: binding.value.version } }); if (n !== seq || key !== context() || id !== props.objectId) return; message.success('只读绑定已解除'); emit('saved'); open.value = false; }
  catch (e) { if (n === seq && key === context()) error.value = e instanceof Error ? e.message : '解除失败'; } finally { if (n === seq) busy.value = false; }
}
</script>
<template>
  <template v-if="inline && compositionOpen && !nativeSource">
    <div class="binding-sub-bar">
      <a-button type="link" class="binding-sub-back" @click="compositionOpen = false">← 返回读取字段</a-button>
      <span class="binding-note">配置补充来源 · {{ objectId }}</span>
    </div>
    <GovernedBindingModal v-model:open="compositionOpen" :object-id="objectId" external inline @saved="compositionSaved" />
  </template>
  <template v-else>
    <OverlayShell
      :inline="inline"
      :open="open"
      title="配置外部只读绑定"
      :z-index="1020"
      width="min(640px, 94vw)"
      :closable="!busy"
      :mask-closable="false"
      :keyboard="!busy"
      @update:open="open = $event"
      @cancel="close"
    >
      <a-alert v-if="error" type="error" :message="error" show-icon />
      <a-spin :spinning="busy">
        <template v-if="binding">
        <a-tabs v-model:active-key="section"><a-tab-pane key="fields" tab="读取字段" /><a-tab-pane key="status" tab="绑定状态" /></a-tabs>
        <a-alert v-if="cdcLocked" type="warning" message="修改字段或解除绑定前，请先在同步计划暂停消费。" show-icon class="ui-mb-16" />
        <a-alert v-if="mirror?.migrationRequired || mirror?.error" type="error" :message="mirror?.migrationRequired ? mirrorUpgradeMessage : mirror?.error" show-icon class="ui-mb-16" />
        <template v-if="section === 'fields'">
          <a-form-item v-if="binding.sourceKind === 'view'" label="视图唯一键声明" required extra="每批读取会验证空值与重复，失败时停止发布镜像。视图不支持 binlog CDC。">
            <a-checkbox v-model:checked="declareViewKey" :disabled="readonly || busy || cdcLocked">确认 {{ binding.requiredColumn }} 唯一且非空，用于此视图镜像身份</a-checkbox>
          </a-form-item>
          <a-alert v-if="removedColumns.length" type="warning" message="部分原授权字段已不可用，请核对当前字段后保存。" show-icon class="ui-mb-16" />
          <div class="binding-head">
            <a-input-search v-model:value="search" placeholder="搜索字段" aria-label="搜索读取字段" allow-clear class="binding-search" />
          </div>
          <div ref="fieldViewport" class="binding-list">
            <a-checkbox-group v-model:value="columns" :disabled="readonly || busy || cdcLocked || mirror?.migrationRequired" class="binding-fields">
              <a-checkbox v-for="column in binding.availableColumns" v-show="visibleColumns.has(column)"
                :key="column" :value="column" :class="{ 'binding-field-visible': visibleColumns.has(column) }" :disabled="column === binding.requiredColumn">
                <span class="binding-field-name" :title="column">{{ column }}</span>
                <span v-if="column === binding.requiredColumn" class="binding-note">（主键）</span>
              </a-checkbox>
            </a-checkbox-group>
            <a-empty v-if="!filtered.length" description="没有匹配的字段" :image-style="{ height: '40px' }" />
          </div>
          <AppPagination v-model:page="page" v-model:size="size" :total="filtered.length" variant="simple" :empty="false" />
        </template>
        <template v-else>
          <a-descriptions :column="1" size="small">
            <a-descriptions-item label="数据来源"><span class="binding-source">{{ binding.datasourceId }} · {{ nativeSource ? binding.table : `${binding.schema}.${binding.table}` }}</span></a-descriptions-item>
            <a-descriptions-item v-if="nativeSource" label="读取方式">按授权字段直接查询 Elasticsearch</a-descriptions-item>
            <a-descriptions-item v-else label="读取镜像">{{ mirrorSummary }}</a-descriptions-item>
            <a-descriptions-item v-if="mirror?.dataCheckedAt" label="核验时间">{{ mirrorTime(mirror.dataCheckedAt) }}</a-descriptions-item>
            <a-descriptions-item v-if="cdc?.installed" label="变更捕获">{{ cdc.captureMode === 'binlog' ? 'MySQL binlog CDC' : '达梦事务触发器 CDC' }} · {{ cdc.enabled ? '消费已启用' : '消费已暂停或未启用' }}</a-descriptions-item>
          </a-descriptions>
          <p v-if="!nativeSource && !mirror?.migrationRequired && !cdc?.enabled" class="binding-note">修改授权字段后，请在同步计划核对捕获配置并更新镜像。</p>
          <a-button v-if="binding.version && !nativeSource" :disabled="readonly || busy || mirror?.migrationRequired" @click="compositionOpen = true">配置补充来源</a-button>
        </template>
        </template>
      </a-spin>
      <template #footer>
        <div class="binding-footer">
          <a-popconfirm v-if="binding?.version" title="解除后对象无法通过此绑定读取，确定解除？" @confirm="remove">
            <a-button danger :disabled="readonly || busy || cdcLocked || mirror?.migrationRequired">解除绑定</a-button>
          </a-popconfirm>
          <span class="binding-spacer" />
          <a-button :disabled="busy" @click="close">取消</a-button>
          <a-button :loading="busy" :disabled="!valid" :type="nativeSource ? 'primary' : 'default'" @click="save(false)">保存授权</a-button>
          <a-button v-if="!nativeSource" type="primary" :loading="busy" :disabled="!valid || app.workspace?.workersPaused === true" @click="save(true)">保存并立即同步</a-button>
        </div>
      </template>
    </OverlayShell>
    <GovernedBindingModal v-if="!inline && !nativeSource" v-model:open="compositionOpen" :object-id="objectId" external @saved="compositionSaved" />
  </template>
</template>
<style scoped>
.binding-sub-bar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; padding-bottom: 10px; border-bottom: var(--border); }
.binding-sub-back { padding-inline: 0; height: auto; }
.binding-source { overflow-wrap: anywhere; color: var(--g8); }
.binding-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.binding-search { width: 200px; max-width: 100%; }
.binding-list { height: clamp(180px, 32vh, 360px); border: var(--border); border-radius: var(--radius); }
.binding-fields { display: flex; flex-direction: column; }
.binding-fields :deep(.ant-checkbox-wrapper) { margin: 0; padding: 7px 12px; min-width: 0; }
.binding-fields :deep(.ant-checkbox-wrapper > span:last-child) { display: flex; min-width: 0; }
.binding-field-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.binding-note { color: var(--g8); }
.binding-footer { display: flex; align-items: center; gap: 8px; }
.binding-spacer { flex: 1; }
</style>
