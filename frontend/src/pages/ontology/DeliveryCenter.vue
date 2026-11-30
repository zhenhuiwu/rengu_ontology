<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { message } from "ant-design-vue";
import AppPagination from "@/components/AppPagination.vue";
import Disclosure from "@/components/Disclosure.vue";
import CatalogPage from "@/components/layout/CatalogPage.vue";
import FormModal from "@/components/layout/FormModal.vue";
import { apiClient, currentApiContext, isApiError } from "@/api/http";
import { useReadonly } from "@/composables/useReadonly";
import { usePreviewStore } from "@/stores/preview";
import DefinitionValueEditor from "@/components/DefinitionValueEditor.vue";
import DeliveryBindingEditor from "@/components/DeliveryBindingEditor.vue";
import DeliveryAssetBinding from "@/components/DeliveryAssetBinding.vue";
import DeliveryObjectBinding from "@/components/DeliveryObjectBinding.vue";
import DeliveryError from "@/components/DeliveryError.vue";
import { validationDetails } from "@/api/deliveryErrors";
import {
  getInstallRevision,
  deliveryTargets, type DeliveryTargets, type Requirement, type BindingChoice,
  preflightInstallRevision,
  reviseInstallMapping,
  type Install,
  type InstallRevision,
  type Manifest,
  type Mapping,
  type Preflight,
} from "@/api/delivery";

interface CatalogItem {
  key: string;
  target: string;
  id: string;
  name: string;
  api: string;
}

const api = apiClient("static");
const preview = usePreviewStore();
const useReadonlyState = useReadonly();
const readonly = computed(
  () =>
    useReadonlyState.readonly.value || preview.level("releases") !== "manage",
);

const catalog = ref<CatalogItem[]>([]);
type InstallRow = Install & { pollStopped?: boolean };
const installs = ref<InstallRow[]>([]);
const mirrorStates = {queued:'同步已排队', running:'正在同步', validating:'核验镜像中', paused:'同步已暂停'};
const errorDetails = ref<string[]>([]);
const error = ref("");
const mockNotice = ref("");
const busy = ref(false);
const loading = ref(false);
const total = ref(0);
const page = ref(1);
const size = ref(15);

const selected = ref<string[]>([]);
const name = ref("");
const dialog = ref<"" | "export" | "exported" | "import" | "package" | "receipts">("");
const paste = ref("");
const exported = ref("");
const receiptItem = ref<Install>();
const targets = ref<DeliveryTargets>();
const invalidInputs = ref<Record<string, boolean>>({});
const inputInvalid = computed(() => Object.values(invalidInputs.value).some(Boolean));
const isApplication = computed(() => manifest.value?.format === 'rengu.definition-package.v2');
const generatedId = (target: string) => ['condition','collection','workshop','evalQuestion','evalGate'].includes(target) ||
  (isApplication.value && ['rule','function','knowledge'].includes(target));
let targetRequest: Promise<DeliveryTargets> | undefined;

const manifest = ref<Manifest>();
const revision = ref<InstallRevision>();
const reviewedCompleted = ref(false);
const mapping = ref<Record<string, Mapping>>({});
const preflight = ref<Preflight>();

function setMappingMode(key: unknown, value: unknown) {
  mapping.value[String(key)] = { mode: typeof value === "string" ? value : undefined };
  preflight.value = undefined;
  for (const path of Object.keys(invalidInputs.value)) if (path.startsWith(String(key) + '/')) delete invalidInputs.value[path];
}
function setMappingTarget(key: unknown, value: unknown) {
  mapping.value[String(key)] = {
    ...mapping.value[String(key)],
    targetId: typeof value === "string" ? value : "",
    effectTargets: undefined,
  };
  preflight.value = undefined;
}
function setMappingNewName(key: unknown, value: unknown) {
  mapping.value[String(key)] = {
    ...mapping.value[String(key)],
    newName: typeof value === "string" ? value : "",
  };
  preflight.value = undefined;
}
function setMappingEffectTargets(key: unknown, value: Record<string, string>) {
  mapping.value[String(key)] = { ...mapping.value[String(key)], effectTargets: value };
  preflight.value = undefined;
}
function setMappingBinding(key: unknown, value: Mapping["binding"]) {
  mapping.value[String(key)] = { ...mapping.value[String(key)], binding: value };
  preflight.value = undefined;
}
const needsConnection = (items: Requirement[]) => items.some(item => ['externalSystem','remoteFunction'].includes(item.kind));
const sourceRequirement = (items: Requirement[]) => items.find(r => r.kind === 'dataBinding');
function setObjectBinding(key: string, value: Mapping["objectBinding"]) {
  mapping.value[key] = {...mapping.value[key], objectBinding: value};
  preflight.value = undefined;
}
function assetValue(key: string, slot: string, value: unknown, invalid: boolean) {
  const values = {...mapping.value[key]?.assetBindings};
  if (value === undefined) delete values[slot]; else values[slot] = value;
  mapping.value[key] = {...mapping.value[key], assetBindings: values};
  invalidInputs.value[key + '/' + slot] = invalid;
  preflight.value = undefined;
}
function choices(key?: string): BindingChoice[] {
  const values = key ? targets.value?.[key] : undefined;
  return Array.isArray(values) ? values.filter(v => v && typeof v.label === 'string' && v.value != null)
    .map(v => ({...v, label:v.label, value:String(v.value)})) : [];
}
function targetObject(requirement: Requirement) {
  const nodes = manifest.value?.nodes || {};
  const action = nodes['action/' + requirement.actionId];
  const type = requirement.objectType || String(action?.draft.targetKind || '');
  const objectKey = Object.keys(nodes).find(key => nodes[key].target === 'object' &&
    [nodes[key].id, nodes[key].draft.api, nodes[key].draft.name].includes(type));
  return objectKey ? revision.value?.receipts[objectKey]?.targetId || mapping.value[objectKey]?.targetId || nodes[objectKey].id : type;
}
function receiptLink(key: string, id: string, version?: string | null) {
  const kind = key.split('/')[0];
  const locations: Record<string, [string, Record<string,string>]> = {
    object: ['/build/ontology/object-types',{type:id}], relation:['/build/ontology/link-types',{link:id}],
    action: ['/build/ontology/action-types',{action:id}], event:['/build/ontology/event-types',{event:id}],
    function: ['/build/ontology/functions',{fn:id}], metric:['/build/ontology/metrics',{metric:id}],
    dimension: ['/build/ontology/dimensions',{dim:id}], dictionary:['/build/ontology/dimensions',{dim:id}],
    knowledge: ['/build/ontology/glossary',{k:id}],
    workshop: ['/use/qa/pages', {workshop: id}], rule: ['/build/ontology/rules', {rule: id}],
    automation: ['/build/ontology/rules', {mode:'list', sub:'automation', automation: id}],
    condition: ['/build/ontology/conditions', {cond:id}], collection: ['/build/ontology/collections', {col:id}],
    evalQuestion: ['/build/ontology/qa-tuning', {tab:'eval', ev:'questions', question:id}],
    evalGate: ['/build/ontology/qa-tuning', {tab:'eval', gate:'config'}],
    businessBaseline: ['/build/ontology/qa-tuning', {tab:'baseline', baseline:id, ...(version ? {baselineVersion:version} : {})}],
  };
  const location = locations[kind];
  return location && {path:location[0],query:{...location[1], ontology:currentApiContext().ontologyId}};
}
function bindingStatus(binding: NonNullable<Install['receipts'][string]['dataBinding']>) {
  if (binding.mode !== 'mirror') return ['数据绑定就绪', binding.table].filter(Boolean).join(' · ');
  const states: Record<string,string> = {queued:'同步已排队', running:'正在同步', needsSync:'等待同步',
    succeeded:binding.complete ? '同步完成' : '已完成部分同步', failed:'同步失败', paused:'同步已暂停'};
  return ['安装时', states[binding.status] || binding.status,
    binding.processed != null ? `${binding.processed} 条` : '', binding.runId].filter(Boolean).join(' · ');
}

let epoch = 0;
let loadSequence = 0;
onBeforeUnmount(() => { epoch++; });

const kindNames: Record<string, string> = {
  object: "对象",
  relation: "关系",
  metric: "指标",
  dimension: "维度与字典",
  function: "函数",
  action: "动作",
  event: "事件",
  rule: "规则",
  knowledge: "业务知识",
  collection: "对象集合", workshop: "Workshop 操作页", condition: "业务条件", automation: "Saga 流程",
  evalQuestion: "评测题目", evalGate: "评测门槛",
  businessBaseline: "业务验收基线",
};
const options = computed(() =>
  catalog.value.map((x) => ({
    value: x.key,
    label: `${kindNames[x.target] || x.target} · ${x.name} (${x.id})`,
  })),
);
const scope = () => {
  const c = currentApiContext();
  return `${c.ontologyId}|${c.demoAs}|${c.ver}|${c.previewAs}`;
};
const copy = <T,>(value: T): T =>
  value === undefined ? value : JSON.parse(JSON.stringify(value));

function showError(value: unknown) {
  if (isApiError(value) && value.code === "MOCK_ONLY") {
    mockNotice.value = "当前为前端演示模式，依赖包导入导出需连接静态本体后端接口后使用。";
    clearError();
    return;
  }
  error.value = value instanceof Error ? value.message : String(value);
  errorDetails.value = isApiError(value)
    ? validationDetails(value.details)
    : [];
}
function clearError() {
  error.value = "";
  errorDetails.value = [];
}
function showInstallError(item: Install) {
  if (!item.error) return;
  error.value = item.error.message;
  errorDetails.value = validationDetails(item.error.details);
}
async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  const generation = epoch;
  busy.value = true;
  clearError();
  try {
    await fn();
  } catch (e) {
    if (generation === epoch) showError(e);
  } finally {
    if (generation === epoch) busy.value = false;
  }
}
async function load() {
  const generation = epoch;
  const sequence = ++loadSequence;
  loading.value = true;
  clearError();
  mockNotice.value = "";
  if (!api.isReal()) {
    catalog.value = [];
    installs.value = [];
    total.value = 0;
    loading.value = false;
    mockNotice.value = "当前为前端演示模式，依赖包导入导出需连接静态本体后端接口后使用。";
    return;
  }
  try {
    const [metadata, list, candidates] = await Promise.all([
      api.get<{ items: CatalogItem[] }>("/delivery/catalog", {query: {application: true}}),
      api.get<{ items: Install[]; total: number }>(
        "/delivery/packages/installs",
        {
          query: { page: page.value, size: size.value },
        },
      ),
      targetRequest ||= deliveryTargets().catch(e => { if (generation === epoch) targetRequest = undefined; throw e; }),
    ]);
    if (generation !== epoch || sequence !== loadSequence) return;
    catalog.value = metadata.items;
    targets.value = candidates;
    total.value = list.total;
    const prior = new Map(installs.value.map(item => [item.id, item]));
    installs.value = list.items.map(item => {
      const previous = prior.get(item.id);
      if (!item.waitingFor && item.state === 'pending' && previous?.waitingFor && previous.lockVersion === item.lockVersion)
        return {...item, waitingFor:previous.waitingFor, pollStopped:previous.pollStopped};
      return item;
    });
  } catch (e) {
    if (generation === epoch && sequence === loadSequence) showError(e);
  } finally {
    if (generation === epoch && sequence === loadSequence) loading.value = false;
  }
}

watch(
  scope,
  () => {
    epoch++;
    targetRequest = undefined;
    targets.value = undefined;
    catalog.value = []; installs.value = []; total.value = 0; receiptItem.value = undefined;
    invalidInputs.value = {};
    busy.value = false;
    page.value = 1;
    dialog.value = "";
    manifest.value = undefined;
    revision.value = undefined;
    mapping.value = {};
    preflight.value = undefined;
    selected.value = [];
    void load();
  },
  { immediate: true },
);
watch([page, size], () => {
  if (api.isReal()) void load();
});

function openExport() {
  name.value = "";
  selected.value = [];
  clearError();
  dialog.value = "export";
}
function download(value: string, filename: string, type: string) {
  const url = URL.createObjectURL(new Blob([value], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function exportPackage() {
  await run(async () => {
    const generation = epoch;
    const result = await api.post<Manifest>("/delivery/packages/export", {
      name: name.value,
      keys: selected.value,
    });
    if (generation !== epoch) return;
    exported.value = JSON.stringify(result, null, 2);
    dialog.value = "exported";
    download(exported.value, "ontology-package.json", "application/json");
  });
}
async function copyExport() {
  try { await navigator.clipboard.writeText(exported.value); message.success('已复制依赖包 JSON'); }
  catch { document.querySelector<HTMLTextAreaElement>('#delivery-export-json')?.select(); message.info('已选中 JSON，可使用系统复制命令'); }
}
function openManifest(text: string) {
  if (new Blob([text]).size > 8 * 1024 * 1024) throw new Error("依赖包不能超过 8 MB");
  let value: Manifest;
  try { value = JSON.parse(text); } catch { throw new Error('依赖包 JSON 格式无效'); }
  if (!value?.nodes || typeof value.nodes !== 'object' || Array.isArray(value.nodes) ||
      !Object.values(value.nodes).length || Object.values(value.nodes).some(n => !n?.draft || !Array.isArray(n.requirements)))
    throw new Error('请导入包含定义节点的完整依赖包');
  manifest.value = value;
  revision.value = undefined;
  mapping.value = {};
  invalidInputs.value = {};
  preflight.value = undefined;
  dialog.value = 'package';
}
async function importFile(event: Event) {
  await run(async () => {
    const file = (event.target as HTMLInputElement).files?.[0];
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) throw new Error("依赖包不能超过 8 MB");
    const generation = epoch;
    const text = await file.text();
    if (generation === epoch) openManifest(text);
  });
  (event.target as HTMLInputElement).value = "";
}
async function inspectPackage() {
  if (inputInvalid.value) return;
  await run(async () => {
    const generation = epoch;
    const reviewedMapping = JSON.stringify(mapping.value);
    const response = revision.value
      ? await preflightInstallRevision(
          revision.value.id,
          revision.value.lockVersion,
          mapping.value,
        )
      : await api.post<Preflight>("/delivery/packages/preflight", {
          manifest: manifest.value,
          mapping: mapping.value,
        });
    if (generation !== epoch || dialog.value !== "package" || inputInvalid.value || reviewedMapping !== JSON.stringify(mapping.value)) return;
    reviewedCompleted.value = false;
    preflight.value = response;
  });
}
async function installPackage(all = false) {
  if (!preflight.value || inputInvalid.value) return;
  const reviewed = preflight.value;
  await run(async () => {
    if (revision.value) {
      const generation = epoch;
      const keys = reviewedCompleted.value
        ? (reviewed.unverifiedReceipts || []).map((item) => item.key)
        : [];
      const item = await reviseInstallMapping(
        revision.value.id,
        revision.value.lockVersion,
        mapping.value,
        reviewed.reviewDigest,
        keys,
      );
      if (generation !== epoch) return;
      dialog.value = "";
      revision.value = undefined;
      if (all) { await progressInstall(item, true); return; }
      await load();
      message.success(`已修订原迁移 ${item.id}，可继续未完成步骤`);
      return;
    }
    const generation = epoch;
    const item = await api.post<Install>("/delivery/packages/install", {
      manifest: manifest.value,
      mapping: mapping.value,
      reviewDigest: reviewed.reviewDigest,
    });
    if (generation !== epoch) return;
    dialog.value = "";
    if (all) { await progressInstall(item, true); return; }
    await load();
    message.success(`迁移已保存 ${item.id}，可逐步执行或稍后恢复`);
  });
}
async function editInstall(item: Install) {
  await run(async () => {
    const generation = epoch;
    const detail = await getInstallRevision(item.id);
    if (generation !== epoch) return;
    revision.value = detail;
    manifest.value = detail.manifest;
    mapping.value = copy(detail.mapping);
    invalidInputs.value = {};
    preflight.value = undefined;
    dialog.value = "package";
  });
}
async function progressInstall(initial: Install, all: boolean) {
  let item: InstallRow = initial;
  installs.value = [item, ...installs.value.filter(r => r.id !== item.id)];
  const generation = epoch;
  const initialScope = scope();
  const active = () => generation === epoch && initialScope === scope() && !readonly.value;
  let checkpoint = '', changedAt = 0, delay = 2000;
  do {
    if (!active()) return;
    const count = Object.keys(item.receipts).length;
    item = await api.post<Install>(`/delivery/packages/installs/${encodeURIComponent(item.id)}/advance`, {lockVersion:item.lockVersion});
    if (!active()) return;
    const wait = item.waitingFor;
    if (wait) {
      // Queue and running can alternate between batches. A new run, phase or row count is real progress.
      const next = JSON.stringify([wait.key, wait.runId, wait.processed, wait.status === 'validating']);
      if (checkpoint !== next) {
        checkpoint = next;
        changedAt = performance.now();
        delay = 2000;
      }
      item.pollStopped = all && performance.now() - changedAt >= 5 * 60_000;
    } else {
      checkpoint = '';
    }
    installs.value = [item, ...installs.value.filter(r => r.id !== item.id)];
    if (item.error || item.state === 'complete') break;
    if (wait) {
      if (!all || wait.status === 'paused' || item.pollStopped) return;
      await new Promise<void>(resolve => window.setTimeout(resolve, delay));
      if (!active()) return;
      delay = Math.min(delay * 2, 8000);
      continue;
    }
    if (Object.keys(item.receipts).length <= count) throw new Error('迁移回执未推进，请刷新记录后继续');
  } while (all);
  await load();
  if (generation !== epoch) return;
  if (item.error) showInstallError(item);
  else if (item.state === 'complete') { receiptItem.value = item; dialog.value = 'receipts'; }
}

const fileInput = ref<HTMLInputElement | null>(null);
async function triggerImport() {
  if (!readonly.value && api.isReal()) {
    const generation = epoch;
    targetRequest = undefined;
    await load();
    if (generation !== epoch || readonly.value) return;
    paste.value = '';
    dialog.value = 'import';
  }
}
const columns = [
  { title: "依赖包", dataIndex: "name", key: "name", ellipsis: true },
  { title: "状态", key: "state", width: 120 },
  { title: "进度", key: "progress", width: 140 },
  { title: "最近错误", key: "error", ellipsis: true },
  { title: "操作", key: "advance", width: 235 },
];
</script>

<template>
  <CatalogPage title="依赖包迁移" class="delivery-page">
    <template #actions>
      <a-button :loading="loading" @click="load">刷新</a-button>
      <a-button :disabled="readonly || !api.isReal()" @click="openExport">导出依赖包</a-button>
      <input
        ref="fileInput"
        type="file"
        accept=".json,application/json"
        class="dc-file-input"
        :disabled="readonly || !api.isReal()"
        @change="importFile"
      />
      <a-button type="primary" :disabled="readonly || !api.isReal()" @click="triggerImport">导入依赖包</a-button>
    </template>

    <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="delivery-alert" />
    <DeliveryError
      v-else-if="!dialog && error"
      :message="error"
      :details="errorDetails"
      class="delivery-alert"
      @close="clearError"
    />

    <div class="delivery-table">
      <a-table
        row-key="id"
        size="small"
        table-layout="fixed"
        :data-source="installs"
        :loading="loading"
        :pagination="false"
        :scroll="{ x: 860 }"
        :columns="columns"
        :locale="{ emptyText: mockNotice ? '前端演示模式下暂无迁移记录' : '暂无依赖包迁移记录' }"
      >
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'name'" class="dc-name" :title="record.name">{{ record.name }}</span>
          <a-badge v-else-if="column.key === 'state' && record.waitingFor && !record.error" status="processing"
            :text="mirrorStates[record.waitingFor.status as keyof typeof mirrorStates]" />
          <a-badge
            v-else-if="column.key === 'state'"
            :status="record.state === 'complete' ? 'success' : record.state === 'failed' ? 'error' : 'processing'"
            :text="record.state === 'complete' ? '已完成' : record.state === 'failed' ? '待修复' : '待继续'"
          />
          <span v-else-if="column.key === 'progress'" class="num c-2">
            {{ Object.keys(record.receipts).length }} 项已保存
            <small v-if="record.waitingFor" class="wait-detail">{{ record.waitingFor.label }} · {{ record.waitingFor.processed }} 条
              <template v-if="record.waitingFor.runId != null"> · 运行 {{ record.waitingFor.runId }}</template>
            </small>
            <small v-if="record.waitingFor?.status === 'paused'" class="wait-detail">恢复本体后台任务后，点击“安装剩余项”。</small>
            <small v-else-if="record.pollStopped" class="wait-detail">五分钟未收到同步进展。请到数据连接核对运行，再点击“安装剩余项”。</small>
          </span>
          <span v-else-if="column.key === 'error'" class="dc-err-cell">
            <span class="dc-err-text c-2" :title="record.error?.message || ''">{{ record.error?.message || '—' }}</span>
            <button
              v-if="record.error && validationDetails(record.error.details).length"
              type="button"
              class="ui-text-btn delivery-err-btn"
              @click="showInstallError(record)"
            >
              查看详情
            </button>
          </span>
          <span v-else-if="column.key === 'advance'" class="dc-ops">
            <a-button
              v-if="record.state !== 'complete'"
              type="link"
              size="small"
              class="dc-action-btn"
              :disabled="readonly || busy || record.state === 'complete'"
              @click="run(() => progressInstall(record, false))"
            >
              {{ record.state === 'failed' ? '重试当前步骤' : '执行下一步' }}
            </a-button>
            <a-button v-if="record.state !== 'complete'" type="link" size="small" class="dc-action-btn"
              :disabled="readonly || busy" @click="run(() => progressInstall(record, true))">安装剩余项</a-button>
            <a-button
              v-if="record.state === 'failed'"
              type="link"
              size="small"
              class="dc-action-btn"
              :disabled="readonly || busy"
              @click="editInstall(record)"
            >
              修订映射
            </a-button>
            <a-button v-if="Object.keys(record.receipts).length" type="link" size="small" class="dc-action-btn"
              @click="receiptItem = record; dialog = 'receipts'">查看回执</a-button>
          </span>
        </template>
      </a-table>
    </div>

    <template #footer>
      <AppPagination v-model:page="page" v-model:size="size" :total="total" :empty="false" unit="条迁移记录" />
    </template>
  </CatalogPage>

  <a-modal :open="dialog === 'exported'" title="已导出依赖包" :width="'min(760px, 94vw)'"
    :footer="null" @cancel="dialog = ''">
    <a-textarea id="delivery-export-json" :value="exported" readonly :auto-size="{minRows:8,maxRows:18}" />
    <a-space class="delivery-mt"><a-button @click="download(exported, 'ontology-package.json', 'application/json')">下载 JSON</a-button>
      <a-button type="primary" @click="copyExport">复制 JSON</a-button></a-space>
  </a-modal>
  <a-modal :open="dialog === 'import'" title="导入依赖包" :width="'min(720px, 94vw)'" :footer="null" @cancel="!busy && (dialog = '')">
    <DeliveryError v-if="error" :message="error" :details="errorDetails" @close="clearError" />
    <a-form layout="vertical"><a-form-item label="依赖包 JSON"><a-textarea v-model:value="paste"
      :auto-size="{minRows:7,maxRows:16}" placeholder="粘贴导出的完整 JSON" /></a-form-item></a-form>
    <a-space><a-button :disabled="busy" @click="fileInput?.click()">选择 JSON 文件</a-button>
      <a-button type="primary" :disabled="!paste.trim() || busy" @click="run(async () => openManifest(paste))">读取依赖包</a-button></a-space>
  </a-modal>
  <a-modal :open="dialog === 'receipts'" :title="receiptItem?.name + ' · 安装回执'" :footer="null" @cancel="dialog = ''">
    <div class="receipt-list"><div v-for="(receipt, key) in receiptItem?.receipts" :key="key" class="preflight-row">
      <span>{{ kindNames[String(key).split('/')[0]] || String(key).split('/')[0] }}<br/><small class="c-3">{{ key }}</small></span>
      <span class="receipt-target"><router-link v-if="receiptLink(String(key),receipt.targetId)" :to="receiptLink(String(key),receipt.targetId,receipt.definitionVersion)!">{{ receipt.name || receipt.targetId }}</router-link>
        <span v-else>{{ receipt.name || receipt.targetId }}</span>
        <small v-if="receipt.name" class="c-3">{{ receipt.targetId }}</small>
        <small v-if="receipt.dataBinding" class="c-3">{{ bindingStatus(receipt.dataBinding) }}</small>
        <small v-if="receipt.mirrorReady?.complete" class="c-2">镜像已就绪 · {{ receipt.mirrorReady.processed }} 条
          <template v-if="receipt.mirrorReady.runId != null"> · 运行 {{ receipt.mirrorReady.runId }}</template>
        </small>
      </span>
    </div></div>
  </a-modal>

  <a-modal
    :open="dialog === 'export'"
    centered
    title="导出依赖包"
    :width="'min(540px, 94vw)'"
    :body-style="{ maxHeight: '72vh', overflowY: 'auto' }"
    :closable="!busy"
    :mask-closable="false"
    :keyboard="!busy"
    :cancel-button-props="{ disabled: busy }"
    :confirm-loading="busy"
    :ok-button-props="{ disabled: !name.trim() || !selected.length || readonly }"
    @ok="exportPackage"
    @cancel="!busy && (dialog = '')"
  >
    <DeliveryError v-if="error" :message="error" :details="errorDetails" class="delivery-mb" @close="clearError" />
    <a-form layout="vertical" :disabled="busy">
      <a-form-item label="依赖包名称" required>
        <a-input v-model:value="name" :maxlength="120" placeholder="例如 retail-core-bundle" />
      </a-form-item>
      <a-form-item label="选择定义" required>
        <a-select
          v-model:value="selected"
          mode="multiple"
          show-search
          :options="options"
          option-filter-prop="label"
          :max-tag-count="6"
          placeholder="选择要导出的本体定义"
        />
      </a-form-item>
    </a-form>
  </a-modal>

  <FormModal
    :open="dialog === 'package'"
    size="wide"
    :readonly="true"
    :saving="busy"
    :destroy-on-close="true"
    :title="revision ? '修订原迁移映射' : '依赖包预检'"
    @cancel="!busy && (dialog = '')"
  >
    <div class="dc-modal-wrap">
      <DeliveryError v-if="error" :message="error" :details="errorDetails" class="delivery-mb" @close="clearError" />
    <template v-if="manifest">
      <div class="t-16 fw-600 c-1 delivery-mb">{{ manifest.name }}</div>
      <a-alert
        v-if="revision"
        type="info"
        show-icon
        class="delivery-mb"
        :message="`原迁移 ${revision.id} · ${Object.keys(revision.receipts).length} 项已保存。重新预检后继续未完成步骤。`"
      />
      <div v-for="(node, key) in manifest.nodes" :key="String(key)" class="mapping-row" :inert="busy">
        <div>
          <div class="t-14 fw-600 c-1">{{ node.draft.name || node.draft.title || node.draft.question || (node.target === 'evalGate' ? '发布质量门槛' : key) }}</div>
          <div class="t-12 c-3 mapping-sub">{{ kindNames[node.target] || node.target }} · {{ node.id }}</div>
        </div>
        <div v-if="revision?.receipts[String(key)]" class="completed-mapping">
          <a-tag color="success">已保存</a-tag>
          <span class="t-14 c-2">
            {{ revision.receipts[String(key)].targetId }} ·
            {{ revision.receipts[String(key)].definitionDigest ? '保存依据已固定' : '旧回执待核对' }}
          </span>
        </div>
        <template v-else>
          <label class="t-12 c-3">
            处理方式
            <a-select
              :value="mapping[String(key)]?.mode || 'new'"
              :options="[
                { value: 'new', label: '新建' },
                { value: 'reuse', label: '复用已有定义' },
                { value: 'update', label: '更新已有定义' },
              ]"
              @change="setMappingMode(key, $event)"
            />
          </label>
          <label v-if="!generatedId(node.target) || ['reuse', 'update'].includes(mapping[String(key)]?.mode || '')" class="t-12 c-3">
            目标编号或定义
            <a-input
              v-if="!mapping[String(key)]?.mode || mapping[String(key)]?.mode === 'new'"
              :value="mapping[String(key)]?.targetId || (manifest.format === 'rengu.definition-package.v2' && typeof node.draft.api === 'string' ? node.draft.api : node.id)"
              placeholder="新编号"
              @update:value="setMappingTarget(key, $event)"
            />
            <a-select
              v-else
              show-search
              option-filter-prop="label"
              :options="
                catalog
                  .filter((x) => x.target === node.target)
                  .map((x) => ({ value: x.id, label: x.name }))
              "
              :value="mapping[String(key)]?.targetId || (catalog.some(x => x.target === node.target && x.id === node.id) ? node.id : undefined)"
              placeholder="目标定义"
              @change="setMappingTarget(key, $event)"
            />
          </label>
          <label
            v-if="(node.target === 'function' && (!mapping[String(key)]?.mode || mapping[String(key)]?.mode === 'new')) ||
              (node.target === 'workshop' && mapping[String(key)]?.mode !== 'reuse')"
            class="function-name t-12 c-3"
          >
            {{ node.target === 'function' ? '目标函数名' : '目标操作页名称' }}
            <a-input
              :value="mapping[String(key)]?.newName || node.draft.name"
              :placeholder="node.target === 'function' ? '函数名' : '操作页名称'"
              @update:value="setMappingNewName(key, $event)"
            />
          </label>
          <div v-if="node.requirements?.length && mapping[String(key)]?.mode !== 'reuse'" class="mapping-reqs">
            <template v-if="sourceRequirement(node.requirements)">
              <DeliveryObjectBinding v-if="isApplication" :requirement="sourceRequirement(node.requirements)!" :draft="node.draft"
                :tables="choices('sourceTables')" :binding="mapping[String(key)]?.objectBinding"
                @change="setObjectBinding(String(key), $event)" />
              <span v-else class="c-3">目标需配置数据绑定</span>
            </template>
            <DeliveryAssetBinding v-for="slot in node.requirements.filter(r => r.kind === 'assetBinding' && r.key)"
              :key="String(key) + '/' + (mapping[String(key)]?.mode || 'new') + '/' + slot.key" :requirement="slot" :value="mapping[String(key)]?.assetBindings?.[slot.key!]"
              :options="choices(slot.choicesFrom)" :object-type="targetObject(slot)"
              @change="(v, invalid) => assetValue(String(key), slot.key!, v, invalid)" />
            <DeliveryBindingEditor
              v-if="needsConnection(node.requirements)"
              :targets="targets"
              :requirements="node.requirements"
              :target-id="mapping[String(key)]?.targetId || (manifest.format === 'rengu.definition-package.v2' && typeof node.draft.api === 'string' ? node.draft.api : node.id)"
              :effect-targets="mapping[String(key)]?.effectTargets"
              @update:effect-targets="setMappingEffectTargets(key, $event)"
              :runtime-mode="typeof node.draft.runtimeMode === 'string' ? node.draft.runtimeMode : undefined"
              :model-value="mapping[String(key)]?.binding"
              @update:model-value="setMappingBinding(key, $event)"
            />
          </div>
        </template>
      </div>
      <a-space class="delivery-mt" wrap>
        <a-button :loading="busy" :disabled="readonly || inputInvalid" @click="inspectPackage">执行预检</a-button>
        <template v-if="preflight && !preflight.blocked">
          <a-button :disabled="readonly || busy || inputInvalid || (!!preflight.unverifiedReceipts?.length && !reviewedCompleted)"
            @click="installPackage(false)">{{ revision ? '仅保存修订' : '仅保存任务' }}</a-button>
          <a-button type="primary" :disabled="readonly || busy || inputInvalid || (!!preflight.unverifiedReceipts?.length && !reviewedCompleted)"
            @click="installPackage(true)">安装全部剩余项</a-button>
        </template>
      </a-space>
      <div v-if="preflight" class="preflight-results">
        <a-alert
          :type="preflight.blocked ? 'warning' : 'success'"
          show-icon
          :message="preflight.blocked ? '仍有映射问题' : '预检通过'"
        />
        <div v-for="item in preflight.rows" :key="item.key" class="preflight-row">
          <span class="t-14 fw-600 c-1">{{ item.key }}</span>
          <span class="t-14 c-2">{{ item.problem || (item.completed ? '已保存目标核对通过' : '可安装') }}</span>
        </div>
      </div>
      <section v-if="preflight?.unverifiedReceipts?.length" class="baseline-review">
        <a-alert
          type="warning"
          show-icon
          message="旧回执缺少可恢复的历史基线，请核对已保存成果的当前定义并确认后续依赖基线。"
        />
        <Disclosure v-for="item in preflight.unverifiedReceipts" :key="item.key" :title="`${item.key} · ${item.targetId}`">
          <p class="t-12 c-3">原保存回执</p>
          <DefinitionValueEditor :model-value="item.receipt" disabled />
          <p class="t-12 c-3">当前目标定义 · {{ item.currentVersion || '定义摘要' }}</p>
          <DefinitionValueEditor :model-value="item.current" disabled />
          <div class="t-12 c-3 baseline-digest">当前摘要 {{ item.currentDigest }}</div>
        </Disclosure>
        <a-checkbox v-model:checked="reviewedCompleted" :disabled="readonly || busy">
          已核对上述已保存成果，确认以所示当前定义作为后续依赖基线
        </a-checkbox>
      </section>
    </template>
    </div>
  </FormModal>
</template>

<style scoped>
.delivery-page :deep(.cp-body) { display: flex; flex-direction: column; }
.delivery-page :deep(.cp-body > .delivery-table .ant-table-wrapper) { padding: 0; }
.dc-file-input { display: none; }
.delivery-alert { flex: none; margin: 12px 24px 0; }
.delivery-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.delivery-page :deep(.delivery-table .ant-table-thead > tr > th) { padding: 10px 16px; }
.delivery-page :deep(.delivery-table .ant-table-tbody > tr > td) { padding: 11px 16px; font-size: var(--font-body); }
.delivery-page :deep(.delivery-table .ant-table-thead > tr > th:first-child),
.delivery-page :deep(.delivery-table .ant-table-tbody > tr > td:first-child) { padding-left: 24px; }
.delivery-page :deep(.delivery-table .ant-table-thead > tr > th:last-child),
.delivery-page :deep(.delivery-table .ant-table-tbody > tr > td:last-child) { padding-right: 24px; }
.dc-name { color: var(--text-1); font-weight: 500; }
.dc-err-cell { display: inline-flex; align-items: center; gap: 8px; max-width: 100%; min-width: 0; }
.dc-err-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.delivery-err-btn { flex: none; font-size: var(--font-body); }
.dc-ops { display: inline-flex; align-items: center; gap: 12px; }
.dc-action-btn { padding: 0; height: auto; font-size: var(--font-body); line-height: inherit; }
.delivery-mb { margin-bottom: 12px; }
.delivery-mt { margin-top: 16px; }
.dc-modal-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.mapping-row {
  display: grid;
  grid-template-columns: minmax(220px, 1.5fr) 180px minmax(180px, 1fr);
  gap: 14px 16px;
  align-items: start;
  padding: 16px 0;
  border-bottom: 1px solid var(--divider-subtle);
}
.mapping-sub { margin-top: 4px; }
.mapping-row label { display: grid; gap: 6px; }
.mapping-row label :deep(.ant-select) { width: 100%; }
.mapping-row .function-name { grid-column: 2 / 4; }
.mapping-reqs { grid-column: 1 / -1; display: flex; flex-direction: column; gap: 10px; }
.receipt-list { max-height:65vh; overflow:auto; }
.wait-detail { display:block; margin-top:4px; color:var(--text-3); white-space:normal; overflow-wrap:anywhere; }
.receipt-target { display:grid; text-align:end; gap:2px; overflow-wrap:anywhere; }
.completed-mapping { grid-column: 1 / -1; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.baseline-review { display: grid; gap: 12px; margin-top: 16px; }
.baseline-digest { overflow-wrap: anywhere; }
.preflight-results { display: grid; gap: 10px; margin-top: 16px; }
.preflight-row { display: flex; justify-content: space-between; gap: 16px; padding: 6px 0; border-bottom: 1px solid var(--divider-subtle); }
.preflight-row:last-child { border-bottom: 0; }
@media (max-width: 1000px) {
  .mapping-row { grid-template-columns: 1fr; }
  .mapping-row .function-name { grid-column: 1; }
}
@media (max-width: 900px) {
  .delivery-alert { margin: 12px 16px 0; }
  .delivery-page :deep(.delivery-table .ant-table-thead > tr > th:first-child),
  .delivery-page :deep(.delivery-table .ant-table-tbody > tr > td:first-child) { padding-left: 16px; }
  .delivery-page :deep(.delivery-table .ant-table-thead > tr > th:last-child),
  .delivery-page :deep(.delivery-table .ant-table-tbody > tr > td:last-child) { padding-right: 16px; }
}
</style>
