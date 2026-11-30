<script setup lang="ts">
/** 从数据源导入对象定义（宽档居中弹窗）：选择数据连接与库表，核对生成的对象与关系后一次导入。 */
import { computed, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import SourceColumn from '@/components/SourceColumn.vue';
import FormModal from '@/components/layout/FormModal.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { apiClient, currentApiContext } from '@/api/http';
import { listSupportedDatasources, listDsTables, isDataReal, startObjectMirror } from '@/api/datasources';
import { definitionChoices } from '@/api/definitionForms';
import { previewObjectImport, commitObjectImport, type ImportPreview, type ImportObject } from '@/api/objectImport';
import type { Datasource, DsTable } from '@/mock/datasources';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { useReadonly } from '@/composables/useReadonly';
import { fetchCurrentAfterWrite } from '@/api/static';
import { typeLabel } from '@/utils/typeLabels';

const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ saved: [result: { id: string; crId: string; published: boolean }] }>();
const { readonly, reason } = useReadonly();
const router = useRouter();
const sources = ref<Datasource[]>([]), tables = ref<DsTable[]>([]), owners = ref<{ value: string; label: string }[]>([]);
const datasource = ref<string>(), schema = ref<string>(), selected = ref<string[]>([]);
const nativeSource = computed(() => sources.value.find(source => source.id === datasource.value)?.type === 'Elasticsearch');
const preview = ref<ImportPreview>(), objects = ref<ImportObject[]>([]), selectedLinks = ref<string[]>([]);
const loading = ref(false), busy = ref(false), error = ref('');
const releaseLock = ref<number>();
const initialSnapshot = ref('');
const formSignature = () => JSON.stringify([objects.value, selectedLinks.value]);
const dirty = computed(() => open.value && !!preview.value && !!initialSnapshot.value && initialSnapshot.value !== formSignature());
const guard = useUnsavedGuard(dirty);

function close() { if (!busy.value) void guard(() => { open.value = false; }); }
let seq = 0, tablesSeq = 0, previewSeq = 0;
const ctxKey = () => JSON.stringify(currentApiContext());
function resetPreview() { initialSnapshot.value = ''; previewSeq++; preview.value = undefined; objects.value = []; selectedLinks.value = []; releaseLock.value = undefined; }
watch(open, (v) => { if (v) { void load(); } else { seq++; tablesSeq++; resetPreview(); } });
watch(ctxKey, () => { if (open.value) { open.value = false; message.info('身份或版本已切换，请重新打开导入'); } });

async function load() {
  const my = ++seq, key = ctxKey(); loading.value = true; busy.value = false; error.value = '';
  sources.value = []; tables.value = []; owners.value = []; datasource.value = undefined; schema.value = undefined; selected.value = []; resetPreview();
  if (!isDataReal()) { error.value = '数据源导入需要启用真实数据接口'; loading.value = false; return; }
  try {
    const [rows, choices] = await Promise.all([listSupportedDatasources(), definitionChoices('object')]);
    if (my !== seq || key !== ctxKey() || !open.value) return;
    sources.value = rows; owners.value = choices.owners.map((u) => ({ value: u.id, label: u.name }));
  } catch (e) { if (my === seq && key === ctxKey()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === seq && key === ctxKey()) loading.value = false; }
}

watch(datasource, async (id) => {
  const my = ++tablesSeq, key = ctxKey(); tables.value = []; schema.value = undefined; selected.value = []; resetPreview();
  if (!id || !open.value) return;
  loading.value = true; error.value = '';
  try { const result = await listDsTables(id); if (my === tablesSeq && key === ctxKey() && open.value) { tables.value = result; if (nativeSource.value) schema.value = 'elasticsearch'; } }
  catch (e) { if (my === tablesSeq && key === ctxKey()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === tablesSeq && key === ctxKey()) loading.value = false; }
});
watch(schema, () => { selected.value = []; resetPreview(); });
watch(selected, resetPreview);

const schemaOptions = computed(() => [...new Set(tables.value.map((t) => t.schema))].map((value) => ({ value, label: value })));
async function goToSource() {
  if (!datasource.value || (dirty.value && !await confirmDiscard())) return;
  const id = datasource.value;
  open.value = false;
  await router.push({ path: '/build/data/connections', query: { ...router.currentRoute.value.query, ds: id } });
}

const tableOptions = computed(() => tables.value.filter((t) => t.schema === schema.value).map((t) => ({ value: t.name, label: t.comment ? `${t.comment} · ${t.name}` : t.name })));
const canPreview = computed(() => isDataReal() && !readonly.value && !loading.value && !busy.value && !!datasource.value && !!schema.value && !!selected.value.length && selected.value.every((name) => tableOptions.value.some((t) => t.value === name)));

async function buildPreview() {
  if (!canPreview.value || (dirty.value && !await confirmDiscard())) return;
  if (!canPreview.value || !open.value) return;
  const my = ++previewSeq, key = ctxKey(); busy.value = true; error.value = ''; preview.value = undefined;
  try {
    const [result, head] = await Promise.all([previewObjectImport(datasource.value!, schema.value!, [...selected.value]), fetchCurrentAfterWrite()]);
    if (my !== previewSeq || key !== ctxKey() || !open.value) return;
    preview.value = result;
    releaseLock.value = head.lockVersion;
    const usedApis = new Set<string>();
    objects.value = result.proposal.objectTypes.map((o) => {
      let api = /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(o.api) && !usedApis.has(o.api) ? o.api : createDefinitionCode('object');
      while (usedApis.has(api)) api = createDefinitionCode('object');
      usedApis.add(api);
      return { ...o, api, id: api, pk: o.pk || '', titleField: o.props.find(p => p.title)?.api || o.pk || '' };
    });
    selectedLinks.value = [];
    initialSnapshot.value = formSignature();
  } catch (e) { if (my === previewSeq && key === ctxKey()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === previewSeq && key === ctxKey()) busy.value = false; }
}

function sourceTable(object: ImportObject) {
  return preview.value?.tables.find(t => t.name === object.table || `${preview.value?.schema}.${t.name}` === object.table);
}
function primaryOptions(object: ImportObject) {
  const table = sourceTable(object); if (!table) return [];
  const keys = nativeSource.value ? ['_id'] : table.kind === 'view' ? table.columns.filter(c => /int|char|text/i.test(c.type)).map(c => c.name) : table.pk.length === 1 ? table.pk : [];
  return object.props.filter(p => keys.includes(p.source)).map(p => ({ value: p.api, label: `${p.name}（${p.source}）` }));
}

const validation = computed(() => {
  if (!preview.value) return nativeSource.value ? '请先选择索引并生成真实预览' : '请先选择库表并生成真实预览';
  if (releaseLock.value === undefined) return '版本信息尚未加载，请重新预览';
  if (objects.value.some(o => !primaryOptions(o).some(p => p.value === o.pk))) return nativeSource.value ? '索引必须使用 _id 作为稳定文档身份' : '请选择真实表主键；视图须显式选择唯一键，后台将验证空值和重复';
  if (objects.value.some(o => !o.titleField || !o.props.some(p => p.api === o.titleField))) return '请选择显示标题属性';
  if (!objects.value.length) return '当前选择未产生对象类型；请调整库表选择';
  if (objects.value.some((o) => !o.name.trim() || !o.owner || !owners.value.some((u) => u.value === o.owner))) return '请填写对象名称并选择负责人';
  return '';
});

const dataApi = apiClient('data');
const autoActivateData = ref(true);
const canCommit = computed(() => isDataReal() && !readonly.value && !loading.value && !busy.value && !validation.value);

async function activateImportedObjects(objectIds: string[]) {
  const src = sources.value.find((s) => s.id === datasource.value);
  if (!src || !objectIds.length) return { bound: 0, synced: 0, partial: false };
  const isExternal = ['达梦 DM8', 'MySQL', 'Elasticsearch'].includes(src.type) || (src.type === 'PostgreSQL' && src.isExternal === true);
  let bound = 0, synced = 0, partial = false;
  for (const objId of objectIds) {
    try {
      if (isExternal) {
        const b = await dataApi.get<{ version: number; availableColumns: string[]; requiredColumn: string; sourceKind?: 'table' | 'view' }>(`/external-read-bindings/${encodeURIComponent(objId)}`);
        await dataApi.put(`/external-read-bindings/${encodeURIComponent(objId)}`, {
          version: b.version,
          readColumns: b.availableColumns,
          ...(b.sourceKind === 'view' ? { declaredUniqueKey: b.requiredColumn } : {}),
        });
        bound++;
        if (src.type !== 'Elasticsearch') {
          await startObjectMirror(objId, { maxRows: 5000, restart: true });
          synced++;
        }
      } else {
        const g = await dataApi.get<{ columns: { column: string; writable: boolean }[] }>(`/governed-bindings/${encodeURIComponent(objId)}`);
        const readColumns = g.columns.map((c) => c.column);
        const writeColumns = g.columns.filter((c) => c.writable).map((c) => c.column);
        if (readColumns.length) {
          await dataApi.put(`/governed-bindings/${encodeURIComponent(objId)}`, { readColumns, writeColumns });
          bound++;
        }
      }
    } catch {
      partial = true;
    }
  }
  return { bound, synced, partial };
}

async function commit() {
  if (!canCommit.value) { if (validation.value) message.warning(validation.value); return; }
  if (!preview.value || releaseLock.value === undefined) return;
  const my = previewSeq, key = ctxKey(); busy.value = true; error.value = '';
  try {
    const rows = objects.value.map((o) => ({ ...o, id: o.api }));
    const result = await commitObjectImport(preview.value, [...selected.value], rows, !!selectedLinks.value.length, releaseLock.value, [...selectedLinks.value]);
    if (my !== previewSeq || key !== ctxKey() || !open.value) return;
    const importedIds = result.targets.filter((t) => t.kind === 'object').map((t) => t.id);
    const targetIds = importedIds.length ? importedIds : rows.map((r) => r.id);
    initialSnapshot.value = formSignature();
    if (autoActivateData.value) {
      const stats = await activateImportedObjects(targetIds);
      if (stats.partial) {
        message.warning(`对象定义已发布（${result.ver}），部分读取授权或同步请前往数据连接核对`);
      } else if (stats.synced > 0) {
        message.success(`对象已导入并开通读取授权，已自动启动数据同步（${result.ver}）`);
      } else if (stats.bound > 0) {
        message.success(`对象已导入并自动开通全部字段读取授权（${result.ver}）`);
      } else {
        message.success(`对象定义已保存并生效 · ${result.ver}`);
      }
    } else {
      message.success(`对象定义已保存并生效 · ${result.ver}`);
    }
    emit('saved', { id: targetIds[0] ?? rows[0].id, crId: result.crId, published: true });
    open.value = false;
  } catch (e) { if (my === previewSeq && key === ctxKey()) error.value = `${e instanceof Error ? e.message : String(e)}；输入已保留，结构变化时请重新生成预览。`; }
  finally { if (my === previewSeq && key === ctxKey()) busy.value = false; }
}

const previewPropColumns = computed(() => [
  { title: '属性名称', dataIndex: 'name', width: 220 },
  { title: '数据类型', key: 'type', width: 160 },
  { title: nativeSource.value ? '索引字段' : '来源字段', key: 'source' },
]);
</script>

<template>
  <FormModal :open="open" size="wide" title="从数据源导入对象类型" :dirty="dirty" :saving="busy" :can-save="canCommit"
    save-text="导入并生效" :readonly="readonly" @back="close" @cancel="close" @save="commit">
    <div class="im-wrap">
      <a-alert v-if="readonly" type="warning" :message="reason" show-icon class="im-alert" />
      <a-alert v-if="error" type="error" :message="error" show-icon class="im-alert" />

      <a-spin :spinning="loading">
        <a-form layout="vertical" :disabled="readonly || busy || loading" class="im-form">
          <section class="im-section">
            <h3 class="im-h3">选择数据源与库表</h3>
            <div class="im-grid">
              <a-form-item label="数据连接" required>
                <a-select v-model:value="datasource" :disabled="!!preview" :options="sources.map((s) => ({ value: s.id, label: `${s.name} · ${s.type}` }))" placeholder="选择数据连接" show-search option-filter-prop="label" />
              </a-form-item>
              <a-form-item v-if="!nativeSource" label="数据库模式（Schema）" required>
                <a-select v-model:value="schema" :disabled="!!preview" :options="schemaOptions" placeholder="选择 Schema" />
              </a-form-item>
            </div>
            <div v-if="datasource && !loading && !tables.length && !error" class="im-empty import-empty">{{ nativeSource ? '尚未获取索引，请先测试连接或刷新索引目录。' : '尚未获取库表，请先测试连接。' }}<a-button type="link" size="small" @click="goToSource">前往数据连接</a-button></div>
            <a-form-item :label="nativeSource ? '索引' : '数据表'" required>
              <a-select v-model:value="selected" :disabled="!!preview" mode="multiple" :options="tableOptions" option-filter-prop="label" :placeholder="nativeSource ? '选择要导入的索引' : '选择要导入的数据表（可多选）'" />
            </a-form-item>
            <div class="im-actions">
              <a-button :type="preview ? 'default' : 'primary'" :disabled="!canPreview" :loading="busy" @click="buildPreview">{{ preview ? '重新生成预览' : '生成对象预览' }}</a-button>
              <a-button v-if="preview" @click="guard(resetPreview)">{{ nativeSource ? '重新选择索引' : '重新选择数据表' }}</a-button>
            </div>
          </section>

          <template v-if="preview">
            <a-alert v-for="warning in preview.warnings" :key="warning" type="warning" :message="warning" show-icon class="im-alert" />

            <section v-for="(object, index) in objects" :key="object.table" class="im-section">
              <h3 class="im-h3">{{ index + 1 }}. {{ object.name || (nativeSource ? object.table.replace(/^elasticsearch\./, '') : object.table) }}<span class="im-table-name">{{ nativeSource ? object.table.replace(/^elasticsearch\./, '') : object.table }}</span></h3>
              <div class="im-grid">
                <a-form-item label="对象名称" required><a-input v-model:value="object.name" :maxlength="64" /></a-form-item>
                <a-form-item label="负责人" required><a-select v-model:value="object.owner" :options="owners" placeholder="选择负责人" show-search option-filter-prop="label" /></a-form-item>
                <a-form-item :label="nativeSource ? '文档身份' : '主键属性'" required>
                  <a-select v-model:value="object.pk" :disabled="nativeSource" :options="primaryOptions(object)" placeholder="选择唯一非空主键" />
                </a-form-item>
                <a-form-item label="标题字段" required>
                  <a-select v-model:value="object.titleField" :options="object.props.map(p => ({ value: p.api, label: `${p.name}（${p.source}）` }))" placeholder="选择展示标题的属性" />
                </a-form-item>
              </div>
              <a-table :columns="previewPropColumns" :data-source="object.props" size="small" :pagination="{ pageSize: 20, hideOnSinglePage: true }" row-key="api" class="im-table">
                <template #bodyCell="{ column, record }">
                  <template v-if="column.key === 'type'">{{ typeLabel(record.type) }}</template>
                  <template v-else-if="column.key === 'source'"><SourceColumn :name="record.source" /></template>
                </template>
              </a-table>
            </section>

            <section v-if="!nativeSource && preview.proposal.linkTypes.length" class="im-section">
              <h3 class="im-h3">发现的外键关系</h3>
              <a-table :columns="[{ title: '关系名称', dataIndex: 'name' }, { title: '源对象', dataIndex: 'from' }, { title: '目标对象', dataIndex: 'to' }]"
                :data-source="preview.proposal.linkTypes" row-key="id" size="small"
                :row-selection="{ selectedRowKeys: selectedLinks, onChange: (keys: (string | number)[]) => selectedLinks = keys.map(String) }"
                :pagination="{ pageSize: 20, hideOnSinglePage: true }" />
            </section>

            <section class="im-section">
              <a-checkbox v-model:checked="autoActivateData">
                导入后自动开通全部字段读取授权{{ nativeSource ? '' : '，并立即启动首轮数据同步' }}（推荐，立即可在对象浏览与问答中查到数据）
              </a-checkbox>
            </section>
          </template>
        </a-form>
      </a-spin>
    </div>
  </FormModal>
</template>

<style scoped>
.im-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.im-alert { margin-bottom: 4px; }
.im-form :deep(.ant-form-item) { margin-bottom: 14px; }
.im-section { padding: 16px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.im-section:first-child { padding-top: 4px; }
.im-section:last-child { border-bottom: 0; }
.im-h3 { margin: 0 0 14px; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); display: flex; align-items: baseline; gap: 10px; }
.im-table-name { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: var(--font-caption); font-weight: 400; color: var(--text-3); }
.im-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.im-actions { display: flex; align-items: center; gap: 8px; }
.im-empty { margin-bottom: 12px; font-size: var(--font-secondary); color: var(--text-3); }
.im-code-item { max-width: 420px; margin-bottom: 8px !important; }
.im-table { margin-top: 10px; }
@media (max-width: 760px) {
  .im-wrap { padding: 12px 16px 32px; }
  .im-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
