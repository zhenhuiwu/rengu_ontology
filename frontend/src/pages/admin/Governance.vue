<script setup lang="ts">
import { createDefinitionCode } from '@/utils/definitionCode';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { computed, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext, isApiError } from '@/api/http';
import { loadPolicy, savePolicy, policyEffective, OPERATIONS, OP_NAMES, type Operation, type PolicyDocument, type PolicyDefinition, type ResourcePolicy, type Downgrade, type Vocabulary } from '@/api/governance';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';

const { readonly, reason } = useReadonly();
const document = ref<PolicyDocument>();
const draft = ref<PolicyDefinition>({ classes: [], levels: [], purposes: [], grants: [], resources: [], downgrades: [] });
const baseline = ref(''), loading = ref(false), saving = ref(false), error = ref('');
const tab = ref('resources'), selectedResource = ref<string>(), effectiveSearch = ref(''), resourceSearch = ref('');
const grantIndex = ref<number | null>(null);
const currentGrant = computed(() => grantIndex.value === null ? undefined : draft.value.grants[grantIndex.value]);
const grantRows = computed(() => draft.value.grants.map((grant, index) => ({ ...grant, index })));
const grantColumns = fitColumns([{ title: '角色', key: 'role', width: 170 }, { title: '数据用途', key: 'purposes' }, { title: '数据分类', key: 'classes' }, { title: '最高等级', key: 'level', width: 130 }, { title: '允许操作', key: 'operations' }, { title: '操作', key: 'edit', width: 88 }]).map(column => ({ ...column, ellipsis: true }));
const grantViewport = ref<HTMLElement | null>(null), effectiveViewport = ref<HTMLElement | null>(null), resourceViewport = ref<HTMLElement | null>(null), vocabularyViewport = ref<HTMLElement | null>(null);
const grantPage = ref(1), effectivePage = ref(1), resourcePage = ref(1), vocabularyPage = ref(1);
const vocabularyKind = ref<'classes' | 'levels' | 'purposes'>('classes'), resourceSection = ref('definition');
const { size: grantSize } = useAdaptivePageSize({ container: grantViewport, rowHeight: 58, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
const { size: effectiveSize } = useAdaptivePageSize({ container: effectiveViewport, rowHeight: 40, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50 });
const { size: resourceSize } = useAdaptivePageSize({ container: resourceViewport, rowHeight: 40, rowSelector: '.gov-resource-button', reserve: 0, min: 1, max: 50 });
const { size: vocabularySize } = useAdaptivePageSize({ container: vocabularyViewport, rowHeight: 44, rowSelector: '.gov-vocab-row', reserve: 128, min: 1, max: 50 });
watch([resourceSearch, resourceSize], () => { resourcePage.value = 1; });
watch([vocabularyKind, vocabularySize], () => { vocabularyPage.value = 1; });
watch(() => draft.value[vocabularyKind.value].length, count => { vocabularyPage.value = Math.min(vocabularyPage.value, Math.max(1, Math.ceil(count / vocabularySize.value))); });
watch([effectiveSearch, effectiveSize], () => { effectivePage.value = 1; });
watch(grantSize, () => { grantPage.value = 1; });
function addVocabulary(key: 'classes' | 'levels' | 'purposes') {
  draft.value[key].push({ code: createDefinitionCode(key), name: '' });
  vocabularyPage.value = Math.ceil(draft.value[key].length / vocabularySize.value);
}
function filterResourceOption(input: string, option: { label?: string }) {
  return String(option?.label ?? '').toLowerCase().includes(input.toLowerCase());
}
function selectCurrentResource(v: unknown) {
  if (current.value) {
    const val = String(v);
    current.value.resource = val;
    selectedResource.value = val;
  }
}
const diagnosisOpen = ref(false), diagnosisResource = ref<string>();
const operationOptions = OPERATIONS.map(value => ({ value, label: OP_NAMES[value] }));
function grantOperationText(operations: Operation[]) {
  return operations.map(op => OP_NAMES[op]).join('、') || '未设置';
}
const checkRole = ref<string>(), checkPurpose = ref<string>(), checkOperation = ref<Operation>('read');
const decisions = ref<Record<string, { allowed: boolean; mask: string; reason?: string }>>({}), checking = ref(false), checkError = ref('');
let checkSeq = 0;
watch([checkRole, checkPurpose, checkOperation, () => document.value?.revision, () => JSON.stringify(currentApiContext())], async () => {
  const seq = ++checkSeq;
  decisions.value = {}; checkError.value = ''; checking.value = false;
  if (!checkRole.value || !checkPurpose.value || !document.value) return;
  checking.value = true;
  try { const result = await policyEffective(checkRole.value, checkPurpose.value, checkOperation.value); if (seq === checkSeq) decisions.value = result; }
  catch (e) { if (seq === checkSeq) checkError.value = isApiError(e) ? e.message : String(e); }
  finally { if (seq === checkSeq) checking.value = false; }
});
const dirty = computed(() => JSON.stringify(draft.value) !== baseline.value);
useUnsavedGuard(dirty);
const locked = computed(() => readonly.value || loading.value || saving.value || !document.value);
const options = (rows: Vocabulary[]) => rows.map(r => ({ value: r.code, label: r.name || r.code }));
const vocabularyName = (rows: Vocabulary[], code: string | null) => code ? rows.find(row => row.code === code)?.name || code : '未设置';
const vocabularyNames = (rows: Vocabulary[], codes: string[]) => codes.map(code => vocabularyName(rows, code)).join('、') || '未设置';
const resources = computed(() => (document.value?.resources ?? []).map(n => ({ value: n.id, label: `${n.name} · ${n.code}` })));
const resourceName = (id: string) => resources.value.find(n => n.value === id)?.label ?? id;
const resourceTitle = (id: string) => document.value?.resources.find(row => row.id === id)?.name || id;
const visibleResources = computed(() => draft.value.resources.filter(row => resourceName(row.resource).toLowerCase().includes(resourceSearch.value.trim().toLowerCase())));
const current = computed(() => draft.value.resources.find(r => r.resource === selectedResource.value));
const effectiveRows = computed(() => Object.entries(document.value?.effective ?? {}).filter(([id, state]) => state.protected && resourceName(id).toLowerCase().includes(effectiveSearch.value.toLowerCase())).map(([id, state]) => ({ id, ...state })));
const diagnosisOptions = computed(() => effectiveRows.value.map(row => ({ value: row.id, label: resourceName(row.id) })));
const currentDiagnosis = computed(() => effectiveRows.value.find(row => row.id === diagnosisResource.value) ?? effectiveRows.value[0]);
function openDiagnosis(id?: string) { diagnosisResource.value = id; diagnosisOpen.value = true; }
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
let sequence = 0;
async function reload() {
  const seq = ++sequence, context = JSON.stringify(currentApiContext());
  loading.value = true; error.value = ''; document.value = undefined; diagnosisOpen.value = false; diagnosisResource.value = undefined; grantIndex.value = null;
  try {
    const result = await loadPolicy();
    if (seq !== sequence || context !== JSON.stringify(currentApiContext())) return;
    document.value = result; draft.value = clone(result.definition); baseline.value = JSON.stringify(draft.value);
    selectedResource.value = draft.value.resources[0]?.resource;
  } catch (e) { if (seq === sequence) error.value = isApiError(e) ? e.message : String(e); }
  finally { if (seq === sequence) loading.value = false; }
}
watch(() => JSON.stringify(currentApiContext()), () => { void reload(); }, { immediate: true });
async function save() {
  if (locked.value || !document.value) return;
  saving.value = true; error.value = '';
  try {
    await savePolicy(document.value.revision, clone(draft.value));
    window.dispatchEvent(new Event('governance-policy-updated'));
    baseline.value = JSON.stringify(draft.value);
    await reload(); message.success('治理策略已保存');
  } catch (e) { error.value = isApiError(e) ? e.message : String(e); }
  finally { saving.value = false; }
}
function addResource() {
  const first = resources.value.find(n => !draft.value.resources.some(r => r.resource === n.value));
  if (!first) return;
  const row: ResourcePolicy = { resource: first.value, classes: [], level: null, purposes: [], mask: 'none', dependencies: [], dependencies_complete: false, downgrade: null, reason: '' };
  draft.value.resources.push(row); selectedResource.value = row.resource;
}
function removeResource() {
  draft.value.resources = draft.value.resources.filter(r => r.resource !== selectedResource.value);
  selectedResource.value = draft.value.resources[0]?.resource;
}
function addGrant() {
  draft.value.grants.push({ role: '', purposes: [], classes: [], level: null, operations: [], unmask: false });
  grantIndex.value = draft.value.grants.length - 1;
}
function removeGrant() {
  if (grantIndex.value === null || locked.value) return;
  draft.value.grants.splice(grantIndex.value, 1);
  grantIndex.value = null;
}
function resetDraft() {
  if (!document.value || saving.value) return;
  draft.value = clone(document.value.definition);
  baseline.value = JSON.stringify(draft.value);
  selectedResource.value = draft.value.resources[0]?.resource;
  grantIndex.value = null;
}
const downgradeLabel = (r: Downgrade) => `${r.from_level ?? '未分级'} → ${r.to_level ?? '未分级'}${r.remove_classes.length ? ` · 移除 ${r.remove_classes.join('、')}` : ''}`;
const downgradeValue = computed({
  get: () => current.value?.downgrade ? JSON.stringify(current.value.downgrade) : undefined,
  set: (v: string | undefined) => { if (current.value) current.value.downgrade = v ? JSON.parse(v) : null; },
});
const vocabularySections = [{ key: 'classes', title: '分类集合' }, { key: 'levels', title: '等级顺序 · 从低到高' }, { key: 'purposes', title: '数据用途' }] as const;
watch(() => grantRows.value.length, count => { grantPage.value = Math.min(grantPage.value, Math.max(1, Math.ceil(count / grantSize.value))); });
watch(() => visibleResources.value.length, count => { resourcePage.value = Math.min(resourcePage.value, Math.max(1, Math.ceil(count / resourceSize.value))); });
watch(() => effectiveRows.value.length, count => { effectivePage.value = Math.min(effectivePage.value, Math.max(1, Math.ceil(count / effectiveSize.value))); });
const downgradeViewport = ref<HTMLElement | null>(null), downgradePage = ref(1);
const { size: downgradeSize } = useAdaptivePageSize({ container: downgradeViewport, rowHeight: 220, rowSelector: '.gov-downgrade-row', reserve: 0, min: 1, max: 10 });
watch(downgradeSize, () => { downgradePage.value = 1; });
watch(() => draft.value.downgrades.length, count => { downgradePage.value = Math.min(downgradePage.value, Math.max(1, Math.ceil(count / downgradeSize.value))); });
function addDowngrade() {
  draft.value.downgrades.push({ from_level: null, to_level: null, remove_classes: [] });
  downgradePage.value = Math.ceil(draft.value.downgrades.length / downgradeSize.value);
}
</script>

<template>
  <section class="admin-workspace gov">
    <div class="gov-tools"><div class="gov-heading"><span v-if="document" class="t-12 c-3">策略版本 {{ document.revision }}</span><span v-if="dirty" class="gov-dirty">有未保存的策略修改</span></div><a-button type="text" :loading="loading" :disabled="saving || dirty" @click="reload">刷新</a-button></div>
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
    <a-spin :spinning="loading">
      <a-tabs v-model:active-key="tab" class="gov-tabs">
        <a-tab-pane key="vocabulary" tab="分类与用途">
          <div class="gov-paged-panel"><div class="gov-sub-pills" role="tablist" aria-label="分类与用途区域"><button v-for="sec in vocabularySections" :key="sec.key" type="button" role="tab" :aria-selected="vocabularyKind === sec.key" class="gov-sub-pill" :class="{ on: vocabularyKind === sec.key }" @click="vocabularyKind = sec.key">{{ sec.title }}</button></div>
          <div ref="vocabularyViewport" class="gov-vocab gov-table-viewport">
            <section v-for="section in vocabularySections.filter(item => item.key === vocabularyKind)" :key="section.key" class="gov-card" :class="{ 'gov-levels': section.key === 'levels' }">
              <div class="gov-section"><h3>{{ section.title }}</h3><a-button :disabled="locked" @click="addVocabulary(section.key)">添加</a-button></div>
              <div v-if="draft[section.key].length" class="gov-vocab-labels"><span v-if="section.key === 'levels'">顺序</span><span>名称</span><span /></div>
              <div v-for="(item, index) in draft[section.key].slice((vocabularyPage - 1) * vocabularySize, vocabularyPage * vocabularySize)" :key="item.code" class="gov-vocab-row">
                <span v-if="section.key === 'levels'" class="c-3">{{ (vocabularyPage - 1) * vocabularySize + index + 1 }}</span>
                <a-input v-model:value="item.name" :disabled="locked" placeholder="显示名称" aria-label="显示名称" />
                <a-button type="text" danger :disabled="locked" @click="draft[section.key].splice((vocabularyPage - 1) * vocabularySize + index, 1)">移除</a-button>
              </div>
              <p v-if="!draft[section.key].length" class="gov-empty">尚未声明</p>
            </section>
          </div>
          <AppPagination v-model:page="vocabularyPage" :size="vocabularySize" :total="draft[vocabularyKind].length" variant="simple" unit="项定义" :empty="false" /></div>
        </a-tab-pane>
        <a-tab-pane key="grants" tab="角色授权">
          <div class="gov-paged-panel">
          <div class="gov-section"><span class="gov-note">配置角色使用受保护数据的用途和操作范围。</span><a-button type="primary" :disabled="locked" @click="addGrant">添加授权</a-button></div>
          <div ref="grantViewport" class="gov-table-viewport"><a-table size="small" table-layout="fixed" row-key="index" :pagination="false" :columns="grantColumns" :data-source="grantRows.slice((grantPage - 1) * grantSize, grantPage * grantSize)">
            <template #bodyCell="{ column, record }"><span v-if="column.key === 'role'">{{ vocabularyName(document?.roles ?? [], record.role) }}</span><span v-else-if="column.key === 'purposes'">{{ vocabularyNames(draft.purposes, record.purposes) }}</span><span v-else-if="column.key === 'classes'" :title="vocabularyNames(draft.classes, record.classes)">{{ vocabularyNames(draft.classes, record.classes) }}</span><span v-else-if="column.key === 'level'" class="c-2">{{ vocabularyName(draft.levels, record.level) }}</span><span v-else-if="column.key === 'operations'">{{ grantOperationText(record.operations) }}</span><a-button v-else-if="column.key === 'edit'" type="link" size="small" :disabled="locked" @click="grantIndex = record.index">编辑</a-button></template>
          </a-table></div><AppPagination v-model:page="grantPage" :size="grantSize" :total="grantRows.length" variant="simple" unit="项授权" :empty="false" /></div>
        </a-tab-pane>
        <a-tab-pane key="resources" tab="资源保护">
          <div class="gov-resource">
            <aside class="gov-list"><div class="gov-list-toolbar"><a-input-search v-model:value="resourceSearch" placeholder="搜索已配置资源" allow-clear aria-label="搜索资源策略" /><a-button block :disabled="locked || draft.resources.length >= resources.length" @click="addResource">添加资源保护</a-button></div><div ref="resourceViewport" class="gov-resource-list"><button v-for="row in visibleResources.slice((resourcePage - 1) * resourceSize, resourcePage * resourceSize)" :key="row.resource" type="button" class="gov-resource-button" :class="{ selected: row.resource === selectedResource }" :aria-pressed="row.resource === selectedResource" :title="resourceName(row.resource)" @click="selectedResource = row.resource">{{ resourceTitle(row.resource) }}</button><p v-if="!visibleResources.length" class="gov-note">{{ draft.resources.length ? '没有符合条件的资源' : '尚未配置资源保护' }}</p></div><AppPagination v-model:page="resourcePage" :size="resourceSize" :total="visibleResources.length" variant="simple" unit="个资源" :empty="false" /></aside>
            <a-form v-if="current" layout="vertical" class="gov-card gov-resource-form"><div class="gov-sub-pills" role="tablist" aria-label="资源策略区域"><button v-for="sec in [{ value: 'definition', label: '资源保护' }, { value: 'dependencies', label: '依赖与降级' }]" :key="sec.value" type="button" role="tab" :aria-selected="resourceSection === sec.value" class="gov-sub-pill" :class="{ on: resourceSection === sec.value }" @click="resourceSection = sec.value">{{ sec.label }}</button></div><div v-show="resourceSection === 'definition'">
              <a-form-item label="已发布资源"><a-select :value="current.resource" show-search :filter-option="filterResourceOption" :disabled="locked" :options="resources.filter(r => r.value === current?.resource || !draft.resources.some(p => p.resource === r.value))" @change="selectCurrentResource" /></a-form-item>
              <div class="gov-fields">
                <a-form-item label="声明分类"><a-select v-model:value="current.classes" mode="multiple" max-tag-count="responsive" :disabled="locked" :options="options(draft.classes)" /></a-form-item>
                <a-form-item label="声明等级"><a-select v-model:value="current.level" allow-clear :disabled="locked" :options="options(draft.levels)" @clear="current.level = null" /></a-form-item>
                <a-form-item label="允许用途"><a-select v-model:value="current.purposes" mode="multiple" max-tag-count="responsive" :disabled="locked" :options="options(draft.purposes)" /></a-form-item>
                <a-form-item label="无明文授权时的返回值"><a-select v-model:value="current.mask" :disabled="locked" :options="[{ value: 'none', label: '原值' }, { value: 'null', label: '空值' }, { value: 'redact', label: '文字脱敏，其他类型为空值' }]" /></a-form-item>
              </div>
              </div><div v-show="resourceSection === 'dependencies'" class="gov-advanced">
                <a-form-item label="补充已确认依赖"><a-select v-model:value="current.dependencies" mode="multiple" max-tag-count="responsive" show-search :disabled="locked" :options="resources.filter(r => r.value !== current?.resource)" :filter-option="filterResourceOption" /></a-form-item>
                <a-form-item><a-checkbox v-model:checked="current.dependencies_complete" :disabled="locked">确认已补全本资源未解析依赖</a-checkbox></a-form-item>
                <a-form-item label="允许的降级规则"><a-select v-model:value="downgradeValue" allow-clear :disabled="locked" :options="draft.downgrades.map(r => ({ value: JSON.stringify(r), label: downgradeLabel(r) }))" /></a-form-item>
                <a-form-item label="依赖确认或降级依据"><a-textarea v-model:value="current.reason" :disabled="locked" :rows="3" :maxlength="512" /></a-form-item>
              </div>
              <a-button danger :disabled="locked" @click="removeResource">移除本资源策略</a-button>
            </a-form>
            <p v-else class="gov-empty">选择或添加资源策略</p>
          </div>
        </a-tab-pane>
        <a-tab-pane key="downgrades" tab="允许的降级">
          <div class="gov-paged-panel"><div class="gov-section"><span class="c-3">资源须单独选用规则并填写依据</span><a-button :disabled="locked" @click="addDowngrade">添加规则</a-button></div><div ref="downgradeViewport" class="gov-table-viewport">
          <div v-for="(rule, index) in draft.downgrades.slice((downgradePage - 1) * downgradeSize, downgradePage * downgradeSize)" :key="index" class="gov-card gov-fields gov-downgrade-row">
            <a-form-item label="原等级"><a-select v-model:value="rule.from_level" allow-clear :disabled="locked" :options="options(draft.levels)" @clear="rule.from_level = null" /></a-form-item>
            <a-form-item label="允许降至"><a-select v-model:value="rule.to_level" allow-clear :disabled="locked" :options="options(draft.levels)" @clear="rule.to_level = null" /></a-form-item>
            <a-form-item label="允许移除分类"><a-select v-model:value="rule.remove_classes" mode="multiple" max-tag-count="responsive" :disabled="locked" :options="options(draft.classes)" /></a-form-item>
            <a-button type="text" danger :disabled="locked" @click="draft.downgrades.splice((downgradePage - 1) * downgradeSize + index, 1)">移除</a-button>
          </div>
          <p v-if="!draft.downgrades.length" class="gov-empty">未允许任何降级</p></div><AppPagination v-model:page="downgradePage" :size="downgradeSize" :total="draft.downgrades.length" variant="simple" unit="项规则" :empty="false" /></div>
        </a-tab-pane>
        <a-tab-pane key="effective" tab="生效结果">
          <div class="gov-paged-panel">
          <div class="gov-effective-bar">
            <a-input-search v-model:value="effectiveSearch" placeholder="搜索资源" class="gov-search" />
            <a-button :disabled="!effectiveRows.length" @click="openDiagnosis(currentDiagnosis?.id)">策略生效模拟与依赖诊断</a-button>
          </div>
          <div ref="effectiveViewport" class="gov-table-viewport"><a-table size="small" table-layout="fixed" :data-source="effectiveRows.slice((effectivePage - 1) * effectiveSize, effectivePage * effectiveSize)" row-key="id" :pagination="false" :columns="fitColumns([{ title: '资源', key: 'resource', ellipsis: true }, { title: '分类', dataIndex: 'classes', key: 'classes', ellipsis: true }, { title: '等级', dataIndex: 'level', width: 100, ellipsis: true }, { title: '允许用途', key: 'purposes', ellipsis: true }, { title: '状态', key: 'state', width: 170 }, { title: '操作', key: 'op', width: 140 }])">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'resource'"><span :title="resourceName(record.id)">{{ resourceName(record.id) }}</span></template>
              <template v-else-if="column.key === 'classes'"><span :title="record.classes.join('、')">{{ record.classes.join('、') || '—' }}</span></template>
              <template v-else-if="column.key === 'purposes'"><span :title="record.purposes.join('、')">{{ record.purposes.join('、') || '无' }}</span></template>
              <template v-else-if="column.key === 'state'"><span :class="record.unresolved ? 'c-error' : 'c-2'" :title="record.unresolved ? '依赖未确认，拒绝访问' : '按角色用途校验'">{{ record.unresolved ? '依赖待确认' : '按角色用途校验' }}</span></template>
              <template v-else-if="column.key === 'op'"><button type="button" class="ui-text-btn" :aria-label="`查看${resourceName(record.id)}的依赖与决策诊断`" @click="openDiagnosis(record.id)">诊断</button></template>
            </template>
          </a-table></div><AppPagination v-model:page="effectivePage" :size="effectiveSize" :total="effectiveRows.length" variant="simple" unit="个资源" :empty="false" /></div>
        </a-tab-pane>
      </a-tabs>
    </a-spin>
    <footer v-if="dirty && document" class="gov-savebar"><span>当前策略的修改尚未保存</span><a-space><a-button :disabled="saving" @click="resetDraft">放弃修改</a-button><a-button type="primary" :disabled="locked" :loading="saving" @click="save">保存策略</a-button></a-space></footer>
    <a-drawer :open="grantIndex !== null" :title="currentGrant?.role ? '编辑角色授权' : '添加角色授权'" :width="'min(560px, 100vw)'" @close="grantIndex = null">
      <a-form v-if="currentGrant" layout="vertical" :disabled="locked">
        <a-form-item label="角色" required><a-select v-model:value="currentGrant.role" show-search option-filter-prop="label" :options="options(document?.roles ?? [])" /></a-form-item>
        <a-form-item label="数据用途"><a-select v-model:value="currentGrant.purposes" mode="multiple" max-tag-count="responsive" :options="options(draft.purposes)" /></a-form-item>
        <a-form-item label="允许的数据分类"><a-select v-model:value="currentGrant.classes" mode="multiple" max-tag-count="responsive" :options="options(draft.classes)" /></a-form-item>
        <a-form-item label="最高数据等级"><a-select v-model:value="currentGrant.level" allow-clear :options="options(draft.levels)" @clear="currentGrant.level = null" /></a-form-item>
        <a-form-item label="允许操作"><a-select v-model:value="currentGrant.operations" mode="multiple" max-tag-count="responsive" :options="operationOptions" /></a-form-item>
        <a-form-item label="明文权限"><a-checkbox v-model:checked="currentGrant.unmask">允许明文、筛选、聚合及外发</a-checkbox></a-form-item>
      </a-form>
      <template #footer><div class="gov-editor-footer"><a-button danger type="text" :disabled="locked" @click="removeGrant">移除授权</a-button><a-button type="primary" @click="grantIndex = null">完成</a-button></div><p class="gov-note">完成编辑后，在页面底部保存当前策略。</p></template>
    </a-drawer>
    <a-drawer v-model:open="diagnosisOpen" title="策略生效模拟与依赖诊断" :width="'min(720px, 100vw)'" :z-index="1000">
      <div class="gov-diag">
        <a-form layout="vertical" class="gov-diag-grid">
          <a-form-item label="诊断资源">
            <a-select v-model:value="diagnosisResource" show-search option-filter-prop="label" :options="diagnosisOptions" placeholder="选择受保护资源" />
          </a-form-item>
          <a-form-item label="核对角色">
            <a-select v-model:value="checkRole" allow-clear :options="options(document?.roles ?? [])" placeholder="选择角色" />
          </a-form-item>
          <a-form-item label="核对用途">
            <a-select v-model:value="checkPurpose" allow-clear :options="options(document?.definition.purposes ?? [])" placeholder="选择数据用途" />
          </a-form-item>
          <a-form-item label="操作">
            <a-select v-model:value="checkOperation" :options="operationOptions" />
          </a-form-item>
        </a-form>
        <p v-if="dirty" class="t-12 c-3 gov-diag-note">核对结果按已保存策略计算。</p>
        <a-alert v-if="checkError" type="error" :message="checkError" show-icon />
        <a-spin :spinning="checking">
          <div v-if="currentDiagnosis" class="gov-diag-body">
            <div v-if="decisions[currentDiagnosis.id]" class="gov-decision">
              <a-tag :color="decisions[currentDiagnosis.id].allowed ? 'green' : 'red'">{{ decisions[currentDiagnosis.id].allowed ? '用途策略允许' : '用途策略拒绝' }}</a-tag>
              <span>{{ decisions[currentDiagnosis.id].reason || `返回策略 ${decisions[currentDiagnosis.id].mask}` }}</span>
              <span class="t-12 c-3">页面、对象及行级权限仍独立校验</span>
            </div>
            <p v-else class="t-12 c-3 gov-diag-note">请选择核对角色与用途，以查看实时访问判决。</p>
            <a-descriptions :column="2" bordered size="small">
              <a-descriptions-item label="资源">{{ resourceName(currentDiagnosis.id) }}</a-descriptions-item>
              <a-descriptions-item label="状态"><a-tag :color="currentDiagnosis.unresolved ? 'red' : 'green'">{{ currentDiagnosis.unresolved ? '依赖未确认，拒绝访问' : '按角色用途校验' }}</a-tag></a-descriptions-item>
              <a-descriptions-item label="属性返回策略">{{ currentDiagnosis.mask }}</a-descriptions-item>
              <a-descriptions-item label="规则来源">{{ currentDiagnosis.declared ? '含本资源显式声明' : '由上游传播' }}</a-descriptions-item>
              <a-descriptions-item label="分类" :span="2">{{ currentDiagnosis.classes.join('、') || '—' }}</a-descriptions-item>
              <a-descriptions-item label="允许用途" :span="2">{{ currentDiagnosis.purposes.join('、') || '无' }}</a-descriptions-item>
            </a-descriptions>
            <div class="gov-deps">
              <span class="t-14 fw-600 c-1">上游依赖（{{ currentDiagnosis.dependencies.length }}）</span>
              <div v-if="currentDiagnosis.dependencies.length" class="gov-dep-list">
                <div v-for="depId in currentDiagnosis.dependencies" :key="depId" class="gov-dep-item">
                  <button v-if="effectiveRows.some(r => r.id === depId)" type="button" class="ui-text-btn" @click="diagnosisResource = depId">← {{ resourceName(depId) }}</button>
                  <span v-else class="c-2">← {{ resourceName(depId) }}</span>
                </div>
              </div>
              <span v-else class="t-12 c-3">无上游依赖</span>
            </div>
          </div>
          <a-empty v-else description="暂无受保护资源" />
        </a-spin>
      </div>
    </a-drawer>
  </section>
</template>

<style scoped>
.gov { display:flex; flex-direction:column; min-width:0; flex:1; min-height:0; }
.gov-tools { min-height:48px; padding:8px var(--detail-inline-padding); border-bottom:var(--border); flex-wrap:wrap; }
.gov-heading { display:flex; align-items:baseline; flex-wrap:wrap; gap:16px; }
.gov-dirty { color:var(--warning); font-size:var(--font-caption); }
.gov > :deep(.ant-spin-nested-loading),
.gov > :deep(.ant-spin-nested-loading > .ant-spin-container) { flex:1; min-height:0; display:flex; flex-direction:column; }
.gov-tabs { flex:1; min-height:0; }
.gov-tabs > :deep(.ant-tabs-nav) { flex:none; margin:0; padding:0 var(--detail-inline-padding); }
.gov-tabs > :deep(.ant-tabs-content-holder) { flex:1; min-width:0; min-height:0; padding:var(--detail-body-padding); }
.gov-tabs :deep(.ant-tabs-content) { height:100%; }
.gov-tabs :deep(.ant-tabs-tabpane) { height:100%; min-height:0; overflow:auto; overscroll-behavior:contain; }
.gov-paged-panel { display:flex; flex-direction:column; gap:var(--space-3); height:100%; min-height:0; }
.gov-sub-pills { display:flex; align-items:center; flex-wrap:wrap; gap:4px; }
.gov-sub-pill { height:28px; padding:0 10px; border:1px solid transparent; border-radius:var(--radius); background:transparent; color:var(--text-2); font:inherit; font-size:var(--font-caption); cursor:pointer; }
.gov-sub-pill:hover { color:var(--text-1); background:var(--surface-subtle); }
.gov-sub-pill.on { color:var(--brand-chip-text, var(--brand)); background:var(--brand-bg); border-color:color-mix(in srgb, var(--brand) 30%, transparent); font-weight:500; }
.gov-table-viewport { flex:1; min-width:0; min-height:0; }
.gov-tools,.gov-section { display:flex; align-items:center; justify-content:space-between; gap:16px; }
.gov-section { margin-bottom:16px; }.gov-section h3 { margin:0; font-size:var(--font-section); font-weight:var(--fw-strong); }
.gov-vocab { display:flex; flex-direction:column; max-width:840px; }
.gov-card { min-width:0; margin-bottom:var(--space-4); }
.gov-vocab .gov-card { border-bottom:var(--border); padding:0 0 var(--space-4); }
.gov-empty { margin:0; padding:32px 16px; color:var(--g8); text-align:center; }
.gov-vocab .gov-empty { text-align:left; padding:12px 0; }
.gov-vocab-row,.gov-vocab-labels { display:grid; grid-template-columns:minmax(0,1fr) 64px; gap:12px; align-items:center; margin-bottom:12px; }
.gov-levels .gov-vocab-row,.gov-levels .gov-vocab-labels { grid-template-columns:32px minmax(0,1fr) 64px; }
.gov-vocab-labels { font-size:var(--font-caption); color:var(--text-3); }
.gov-vocab-row .ant-input { min-width:0; }
.gov-fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 24px; }
.gov-fields .ant-select,.gov-resource-form .ant-select { width:100%; }
.gov-resource { display:grid; grid-template-columns:240px minmax(0,1fr); gap:24px; min-height:0; height:100%; }
.gov-list { display:flex; flex-direction:column; min-width:0; min-height:0; border-right:var(--border); padding-right:16px; }
.gov-list-toolbar { display:grid; gap:12px; padding-bottom:12px; }
.gov-resource-list { min-height:0; flex:1; overflow:auto; }
.gov-resource-form { max-width:880px; overflow:auto; padding-right:8px; }
.gov-resource-button { min-height:40px; width:100%; padding:10px 12px; font:inherit; text-align:left; border:0; border-radius:5px; background:transparent; color:inherit; cursor:pointer; margin-bottom:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.gov-resource-button.selected { background:var(--brand-bg); color:var(--g10); font-weight:var(--fw-strong); }
.gov-resource-button:focus-visible { outline:2px solid var(--brand); outline-offset:-2px; }
.gov-note { margin:0; color:var(--text-3); font-size:var(--font-caption); line-height:1.7; }
.gov-advanced { margin:4px 0 20px; border-top:var(--border); border-bottom:var(--border); padding:12px 0; }
.gov-advanced summary { cursor:pointer; color:var(--text-2); margin-bottom:12px; }
.gov-savebar { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; padding:12px var(--detail-inline-padding); border-top:var(--border); background:var(--surface-subtle); }
.gov-editor-footer { display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:8px; }
.gov-effective-bar { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; margin-bottom:16px; }
.gov-search { width:min(280px, 100%); }
.gov-diag { display:flex; flex-direction:column; gap:16px; }
.gov-diag-grid { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:0 16px; }
.gov-diag-grid :deep(.ant-form-item) { margin-bottom:12px; }
.gov-diag-note { margin:0; }
.gov-diag-body { display:flex; flex-direction:column; gap:16px; }
.gov-decision { display:flex; flex-wrap:wrap; align-items:center; gap:8px; padding:12px; background:var(--g2); border:var(--border); border-radius:var(--radius); }
.gov-deps { display:flex; flex-direction:column; gap:8px; }
.gov-dep-list { display:flex; flex-direction:column; gap:6px; padding:12px; border:var(--border); border-radius:var(--radius); background:var(--g2); }
.gov-dep-item { overflow-wrap:anywhere; }
@media (max-width: 640px) { .gov-diag-grid { grid-template-columns:1fr; } }
@media(max-width:1100px) { .gov-fields { grid-template-columns:1fr; }.gov-resource { grid-template-columns:200px minmax(0,1fr); gap:16px; } }
@media(max-width:760px) { .gov-resource { grid-template-columns:minmax(0,1fr); height:auto; }.gov-list { max-height:220px; border-right:0; border-bottom:var(--border); padding:0 0 12px; }.gov-resource-form { overflow:visible; }.gov-vocab-row,.gov-vocab-labels { gap:8px; } }
</style>
