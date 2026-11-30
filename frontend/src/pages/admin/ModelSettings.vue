<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext, isApiError } from '@/api/http';
import { loadModelSettings, saveModelSettings, testModelConnection, type ModelSettingsData, type ModelConnectionResult } from '@/api/settings';
import { confirmDiscard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';

const props = defineProps<{ readonly: boolean; reason: string }>();
const emit = defineEmits<{ dirty: [value: boolean] }>();
type ModelDraft = Omit<ModelSettingsData, 'fastModel' | 'embeddingModel'> & { fastModel: string; embeddingModel: string; changeKey: boolean; apiKey: string };
const items = ref<ModelDraft[]>([]);
const saved = ref<ModelSettingsData[]>([]);
const selected = ref<ModelSettingsData['usage']>('qa');
const section = ref('connection');
const active = computed(() => items.value.find(row => row.usage === selected.value) ?? items.value[0]);
const loading = ref(false), saving = ref(''), testing = ref(''), error = ref(''), canManage = ref(false);
const connections = ref<Partial<Record<ModelSettingsData['usage'], ModelConnectionResult>>>({});
const activeConnection = computed(() => (active.value ? connections.value[active.value.usage] : undefined));
function onProviderChange(value: unknown) {
  if (active.value) changeProvider(active.value, value);
}
const confirm = useConfirmStore();
let sequence = 0, connectionSequence = 0;
const editable = computed(() => canManage.value && !props.readonly && !loading.value && !saving.value);
const disabledReason = computed(() => props.reason || (!canManage.value ? '没有系统配置管理权限' : ''));
const fields = (row: ModelSettingsData) => ({
  provider: row.provider ?? 'openai',
  model: row.model,
  fastModel: row.fastModel?.trim() || null,
  embeddingModel: row.usage === 'qa' ? (row.embeddingModel?.trim() || null) : null,
  baseUrl: row.baseUrl,
  timeoutSec: row.timeoutSec,
  enabled: row.enabled,
  authMode: row.authMode,
  lockVersion: row.lockVersion,
});
const signature = (row: ModelDraft) => JSON.stringify({ ...fields(row), changeKey: row.changeKey, apiKey: row.apiKey });
const connectionSignature = (row: ModelDraft) => JSON.stringify({ provider: row.provider, baseUrl: row.baseUrl, authMode: row.authMode, changeKey: row.changeKey, apiKey: row.apiKey, timeoutSec: row.timeoutSec });
const payload = (row: ModelDraft) => ({ ...fields(row), ...(row.authMode === 'key' && row.changeKey ? { apiKey: row.apiKey } : {}) });
const dirtyRow = (row: ModelDraft) => {
  const old = saved.value.find(x => x.usage === row.usage);
  return !old || row.changeKey || JSON.stringify(fields(row)) !== JSON.stringify(fields(old));
};
const dirty = computed(() => items.value.some(dirtyRow));
watch(dirty, (value) => emit('dirty', value), { immediate: true });
watch(() => items.value.map(connectionSignature), (next, previous) => {
  for (const [i, row] of items.value.entries()) if (next[i] !== previous?.[i]) delete connections.value[row.usage];
});
const errText = (e: unknown) => isApiError(e) ? `${e.message}（${e.code}）` : '请求失败，请稍后重试';
const identity = () => currentApiContext().demoAs ?? '';
const context = () => JSON.stringify(currentApiContext());
const emptyKey = () => { for (const row of items.value) { row.apiKey = ''; row.changeKey = false; } };
const providerOptions = [{ value: 'openai', label: 'OpenAI 兼容服务' }, { value: 'ollama', label: 'Ollama' }];
const filterModel = (input: string, option: { value: string }) => option.value.toLowerCase().includes(input.toLowerCase());
function reusableKey(row: ModelDraft, requirePresent = true): boolean {
  const old = saved.value.find(x => x.usage === row.usage);
  try { return !!old && (!requirePresent || old.hasKey) && old.authMode === 'key' && (old.provider ?? 'openai') === row.provider && new URL(old.baseUrl).origin === new URL(row.baseUrl).origin; }
  catch { return false; }
}
function changeProvider(row: ModelDraft, provider: unknown) {
  if (provider !== 'openai' && provider !== 'ollama') return;
  row.provider = provider;
  row.baseUrl = provider === 'ollama' ? 'http://localhost:11434' : 'https://api.openai.com/v1';
  row.authMode = provider === 'ollama' ? 'none' : 'key';
  row.apiKey = ''; row.changeKey = false;
}
function resetKey(row: ModelDraft) {
  row.apiKey = '';
  row.changeKey = false;
}
function selectUsage(value: string | number) {
  const row = items.value.find(item => item.usage === value);
  if (row) selected.value = row.usage;
}
async function load() {
  const seq = ++sequence, user = identity();
  ++connectionSequence; testing.value = ''; connections.value = {};
  loading.value = true; error.value = '';
  try {
    const data = await loadModelSettings();
    if (seq !== sequence || user !== identity()) return;
    emptyKey();
    saved.value = data.items.map(row => ({ ...row, provider: row.provider ?? 'openai', fastModel: row.fastModel ?? '', embeddingModel: row.embeddingModel ?? '' }));
    items.value = saved.value.map(row => ({ ...row, fastModel: row.fastModel ?? '', embeddingModel: row.embeddingModel ?? '', changeKey: false, apiKey: '' }));
    canManage.value = data.canManage;
  } catch (e) { if (seq === sequence && user === identity()) error.value = `模型配置加载失败：${errText(e)}`; }
  finally { if (seq === sequence) loading.value = false; }
}
watch(context, () => { emptyKey(); items.value = []; saved.value = []; canManage.value = false; saving.value = ''; void load(); }, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { sequence++; connectionSequence++; emptyKey(); emit('dirty', false); });
async function reload() {
  if (loading.value || saving.value) return;
  const seq = sequence, scope = context();
  if (dirty.value && !(await confirmDiscard())) return;
  if (seq === sequence && scope === context()) await load();
}
function validation(row: ModelDraft, requireModel = true): string {
  if ((requireModel || row.model) && !/^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$/.test(row.model)) return '请输入有效模型名';
  const fast = row.fastModel?.trim() ?? '';
  if (fast && !/^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$/.test(fast)) return '请输入有效快速模型名';
  const embed = row.usage === 'qa' ? (row.embeddingModel?.trim() ?? '') : '';
  if (embed && !/^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$/.test(embed)) return '请输入有效向量模型名';
  try {
    const url = new URL(row.baseUrl);
    if (!['http:', 'https:'].includes(url.protocol) || row.baseUrl.includes('\\') || /[\s\x00-\x1f]/.test(row.baseUrl)) return '请输入有效的 HTTP(S) Base URL';
    if (url.username || url.password || /^https?:\/\/[^/]*@/i.test(row.baseUrl)) return '地址不能包含凭据，请填写密钥字段';
    if (row.baseUrl.includes('?') || url.search) return '暂不支持查询参数，请移除后重试';
    if (row.baseUrl.includes('#') || url.hash) return '地址片段不会发送给模型服务，请移除后重试';
  } catch { return '请输入有效的 HTTP(S) Base URL'; }
  if (!(row.timeoutSec >= 5 && row.timeoutSec <= 300)) return '超时须在 5～300 秒之间';
  if (row.authMode === 'key' && row.changeKey && !/^[\x21-\x7e]{1,4096}$/.test(row.apiKey)) return '新密钥不能为空或包含空白';
  if (row.authMode === 'key' && !row.changeKey && !reusableKey(row) && (!requireModel || row.enabled || !reusableKey(row, false))) return '请为当前服务填写新密钥';
  return '';
}
async function testConnection(row: ModelDraft) {
  if (!editable.value || testing.value) return;
  const invalid = validation(row, false);
  if (invalid) { connections.value[row.usage] = { ok: false, provider: row.provider, baseUrl: row.baseUrl, modelOptions: [], selectedModelAvailable: null, error: invalid }; return; }
  const id = ++connectionSequence, seq = sequence, scope = context(), snapshot = signature(row);
  const { lockVersion: _version, ...body } = payload(row);
  testing.value = row.usage;
  const current = () => id === connectionSequence && seq === sequence && scope === context() && items.value.includes(row) && snapshot === signature(row) && !props.readonly;
  try {
    const result = await testModelConnection(row.usage, body);
    if (current()) connections.value[row.usage] = result;
  } catch (e) {
    if (current()) connections.value[row.usage] = { ok: false, provider: row.provider, baseUrl: row.baseUrl, modelOptions: [], selectedModelAvailable: null, error: errText(e) };
  } finally { if (id === connectionSequence) testing.value = ''; }
}
async function save(row: ModelDraft) {
  if (!editable.value || !dirtyRow(row)) return;
  const invalid = validation(row);
  if (invalid) { section.value = invalid.startsWith('请输入有效模型名') || invalid.startsWith('请输入有效快速模型名') || invalid.startsWith('请输入有效向量模型名') || invalid.startsWith('超时') ? 'runtime' : 'connection'; message.error(invalid); return; }
  const seq = sequence, scope = context(), snapshot = signature(row), body = payload(row);
  const ok = await confirm.ask({ title: '保存模型配置', target: row.label, okText: '保存',
    fields: [{ label: '服务', value: row.provider === 'ollama' ? 'Ollama' : 'OpenAI 兼容服务' }, { label: '地址', value: row.baseUrl }, { label: '模型', value: row.model }, ...(body.fastModel ? [{ label: '快速模型', value: body.fastModel }] : []), ...(body.embeddingModel ? [{ label: '向量模型', value: body.embeddingModel }] : []), { label: '状态', value: row.enabled ? '启用' : '停用' }, { label: '认证', value: row.authMode === 'none' ? '无鉴权' : row.changeKey ? '更换密钥，保存后不可查看' : '保留当前密钥' }],
    impact: '配置对之后新发起的调用生效，并记入审计；本次保存不会调用模型。' });
  if (!ok || !editable.value) return;
  if (seq !== sequence || scope !== context() || !items.value.includes(row) || snapshot !== signature(row)) { message.info('配置已变化，请重新确认后保存'); return; }
  saving.value = row.usage; error.value = '';
  try {
    const data = await saveModelSettings(row.usage, body);
    if (seq !== sequence || scope !== context() || !items.value.includes(row)) return;
    const value = { ...data, provider: data.provider ?? 'openai' as const, fastModel: data.fastModel ?? '', embeddingModel: data.embeddingModel ?? '' };
    saved.value = saved.value.map(x => x.usage === row.usage ? value : x);
    Object.assign(row, value, { changeKey: false, apiKey: '' });
    message.success('模型配置已保存');
  } catch (e) {
    if (seq !== sequence || scope !== context()) return;
    error.value = isApiError(e) && e.code === 'VERSION_CONFLICT'
      ? '配置已被其他人修改，当前输入已保留。请重新加载最新配置后再编辑。'
      : `保存失败，当前输入已保留：${errText(e)}`;
    message.error(error.value);
  } finally { if (seq === sequence) saving.value = ''; }
}
async function discard(row: ModelDraft) {
  if (!editable.value || !dirtyRow(row)) return;
  const seq = sequence, scope = context(), snapshot = signature(row);
  if (!(await confirmDiscard()) || seq !== sequence || scope !== context() || snapshot !== signature(row) || !items.value.includes(row)) return;
  const original = saved.value.find((x) => x.usage === row.usage);
  if (original) Object.assign(row, original, { fastModel: original.fastModel ?? '', embeddingModel: original.embeddingModel ?? '', changeKey: false, apiKey: '' });
}
</script>

<template>
  <div class="models">
    <div class="models-tools">
      <a-tabs v-if="active" :active-key="active.usage" class="model-purpose-tabs" @change="selectUsage">
        <a-tab-pane v-for="row in items" :key="row.usage">
          <template #tab><span class="model-usage-title">{{ row.usage === 'qa' ? '智能问答' : '本体构建' }}<span v-if="dirtyRow(row)" class="model-dirty" aria-label="有未保存修改" /></span></template>
        </a-tab-pane>
      </a-tabs>
      <div class="model-sub-pills" role="tablist" aria-label="模型配置区域">
        <button
          v-for="item in [{ value: 'connection', label: '连接与认证' }, { value: 'runtime', label: '模型与运行' }]"
          :key="item.value"
          type="button"
          role="tab"
          :aria-selected="section === item.value"
          class="model-sub-pill"
          :class="{ on: section === item.value }"
          @click="section = item.value"
        >{{ item.label }}</button>
      </div>
      <a-button type="text" size="small" :disabled="loading || !!saving" @click="reload">刷新</a-button>
    </div>
    <div class="models-scroll admin-scroll">
      <a-alert v-if="error" type="error" show-icon :message="error" class="model-error" />
      <a-spin :spinning="loading" class="models-loading">
        <a-form v-if="active" layout="vertical" :disabled="!editable" class="model-form" :aria-label="active.label">
          <section v-show="section === 'connection'" class="model-section">
            <h3>服务连接</h3>
            <div class="model-fields">
              <a-form-item label="服务类型"><a-select :value="active.provider" :options="providerOptions" @change="onProviderChange" /></a-form-item>
              <a-form-item label="服务地址" required><a-input v-model:value="active.baseUrl" :maxlength="1000" class="num" autocomplete="off" :placeholder="active.provider === 'ollama' ? 'http://localhost:11434' : 'https://api.openai.com/v1'" /></a-form-item>
              <a-form-item label="认证方式"><a-select v-model:value="active.authMode" :options="[{ value: 'key', label: 'API 密钥' }, { value: 'none', label: '无鉴权' }]" @change="resetKey(active)" /></a-form-item>
              <a-form-item v-if="active.authMode === 'key'" label="API 密钥" :required="!reusableKey(active)">
                <div v-if="reusableKey(active) && !active.changeKey" class="model-key-state"><span>已保存密钥</span><a-button type="link" size="small" :disabled="!editable" @click="active.changeKey = true">更换密钥</a-button></div>
                <template v-else>
                  <a-input-password v-model:value="active.apiKey" :visibility-toggle="false" autocomplete="new-password" placeholder="输入 API 密钥" :maxlength="4096" @update:value="active.changeKey = true" />
                  <a-button v-if="reusableKey(active)" type="link" size="small" :disabled="!editable" class="model-cancel-key" @click="resetKey(active)">保留原密钥</a-button>
                </template>
              </a-form-item>
              <div class="model-test-actions"><a-button :loading="testing === active.usage" :disabled="!editable || !!testing" @click="testConnection(active)">检测连接</a-button></div>
              <div v-if="activeConnection" class="model-connection" :class="{ failed: !activeConnection.ok }" :role="activeConnection.ok ? 'status' : 'alert'">
                <template v-if="activeConnection.ok">连接成功，发现 {{ activeConnection.modelOptions.length }} 个模型<span v-if="active.model && !activeConnection.modelOptions.some(option => option.value === active.model)" class="model-connection-note">请核对当前模型名称是否受该服务支持。</span><span v-if="active.fastModel?.trim() && !activeConnection.modelOptions.some(option => option.value === active.fastModel.trim())" class="model-connection-note">请核对快速模型名称是否受该服务支持。</span><span v-if="active.usage === 'qa' && active.embeddingModel?.trim() && !activeConnection.modelOptions.some(option => option.value === active.embeddingModel.trim())" class="model-connection-note">请核对向量模型名称是否受该服务支持。</span></template>
                <template v-else>{{ activeConnection.error || '连接失败，请检查服务地址与认证配置' }}</template>
              </div>
            </div>
          </section>
          <section v-show="section === 'runtime'" class="model-section">
            <h3>模型与运行</h3>
            <div class="model-fields">
              <a-form-item label="模型名称" required>
                <a-auto-complete v-model:value="active.model" :options="connections[active.usage]?.modelOptions ?? []" :filter-option="filterModel" :show-action="['focus']" class="model-full"><a-input :maxlength="128" autocomplete="off" placeholder="输入模型名称，或检测连接后选择" class="num" /></a-auto-complete>
              </a-form-item>
              <a-form-item label="快速模型">
                <a-auto-complete v-model:value="active.fastModel" :options="connections[active.usage]?.modelOptions ?? []" :filter-option="filterModel" :show-action="['focus']" class="model-full"><a-input :maxlength="128" autocomplete="off" placeholder="可选，用于快速总结与润色（留空同主模型）" class="num" /></a-auto-complete>
              </a-form-item>
              <a-form-item v-if="active.usage === 'qa'" label="向量模型">
                <a-auto-complete v-model:value="active.embeddingModel" :options="connections[active.usage]?.modelOptions ?? []" :filter-option="filterModel" :show-action="['focus']" class="model-full"><a-input :maxlength="128" autocomplete="off" placeholder="可选，用于同义词与认证问答语义检索（留空用离线词向量）" class="num" /></a-auto-complete>
              </a-form-item>
              <a-form-item label="请求超时"><a-input-number v-model:value="active.timeoutSec" :min="5" :max="300" addon-after="秒" /></a-form-item>
              <a-form-item label="启用此用途"><span class="switch-field"><a-switch v-model:checked="active.enabled" /><span>{{ active.enabled ? '已启用' : '已停用' }}</span></span></a-form-item>
            </div>
          </section>
        </a-form>
        <a-empty v-else-if="!loading && !error" description="暂无模型配置" />
      </a-spin>
    </div>
    <footer v-if="active" class="model-actions admin-actions">
      <div class="model-save-status"><span v-if="dirtyRow(active)">有未保存修改</span><span v-else-if="active.updatedAt">最近修改 {{ active.updatedAt }}</span></div>
      <a-button :disabled="!editable || !dirtyRow(active)" @click="discard(active)">放弃修改</a-button>
      <a-tooltip :title="disabledReason"><a-button type="primary" :disabled="!editable || !dirtyRow(active)" :loading="saving === active.usage" @click="save(active)">保存{{ active.usage === 'qa' ? '问答' : '构建' }}配置</a-button></a-tooltip>
    </footer>
  </div>
</template>

<style scoped>
.models { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; }
.models-tools { flex: none; display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); padding: 0 var(--detail-inline-padding); border-bottom: var(--border); }
.model-purpose-tabs { min-width: 0; }
.model-purpose-tabs :deep(.ant-tabs-nav) { margin: 0; }
.model-purpose-tabs :deep(.ant-tabs-nav::before) { border-bottom: 0; }
.model-purpose-tabs :deep(.ant-tabs-content-holder) { display: none; }
.model-sub-pills { display: inline-flex; align-items: center; gap: 4px; }
.model-sub-pill { height: 28px; padding: 0 12px; border: 1px solid transparent; border-radius: var(--radius); background: transparent; color: var(--text-2); font: inherit; font-size: var(--font-caption); cursor: pointer; }
.model-sub-pill:hover { color: var(--text-1); background: var(--surface-subtle); }
.model-sub-pill.on { color: var(--brand-chip-text, var(--brand)); background: var(--brand-bg); border-color: color-mix(in srgb, var(--brand) 30%, transparent); font-weight: 500; }
.models-scroll { flex: 1; min-height: 0; overflow: auto; padding: var(--detail-body-padding); }
.model-form { width: 100%; max-width: 920px; }
.model-section { display: grid; grid-template-columns: 140px minmax(0, 1fr); gap: var(--space-6); padding-block: var(--space-2) var(--space-5); }
.model-section + .model-section { padding-top: var(--space-2); }
.model-section h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 500; }
.model-fields { min-width: 0; max-width: 600px; }
.model-fields :deep(.ant-form-item:last-child) { margin-bottom: 0; }
.model-usage-title { display: flex; align-items: center; gap: 8px; }
.model-dirty { width: 6px; height: 6px; border-radius: 50%; background: var(--warning); }
.model-full { width: 100%; }
.model-key-state { display: flex; align-items: center; justify-content: space-between; min-height: var(--control-height); gap: var(--space-3); color: var(--text-3); }
.model-key-state :deep(.ant-btn), .model-cancel-key { padding-inline: 0; }
.model-cancel-key { margin-top: var(--space-1); }
.model-connection { margin-top: var(--space-3); color: var(--success); font-size: var(--font-caption); overflow-wrap: anywhere; }
.model-connection.failed { color: var(--error); }
.model-connection-note { display: block; color: var(--warning); margin-top: 4px; }
.model-actions { flex: none; display: flex; align-items: center; justify-content: flex-end; gap: var(--space-2); padding: var(--space-3) var(--detail-inline-padding); border-top: var(--border); }
.model-save-status { margin-right: auto; color: var(--text-3); font-size: var(--font-caption); }
.model-error { max-width: 920px; margin-bottom: var(--space-4); }
@media (max-width: 1000px) { .model-section { grid-template-columns: minmax(0, 1fr); gap: var(--space-4); } }
@media (max-width: 640px) { .models-tools, .model-actions { flex-wrap: wrap; } .model-save-status { flex-basis: 100%; } }
</style>
