<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { message } from "ant-design-vue";
import {
  apiClient,
  currentApiContext,
  workspaceFetch,
  isApiError,
} from "@/api/http";
import { useReadonly } from "@/composables/useReadonly";
import { usePreviewStore } from "@/stores/preview";
import DefinitionValueEditor from "@/components/DefinitionValueEditor.vue";
import CollectionFilterEditor from "@/components/CollectionFilterEditor.vue";
import DeliveryBindingEditor from "@/components/DeliveryBindingEditor.vue";
import DeliveryError from "@/components/DeliveryError.vue";
import AutomationDrawer from "./parts/AutomationDrawer.vue";
import { validationDetails } from "@/api/deliveryErrors";
import { getInstallRevision, preflightInstallRevision, reviseInstallMapping,
  type Install, type InstallRevision, type Manifest, type Mapping, type Preflight } from "@/api/delivery";

interface CatalogItem {
  key: string;
  target: string;
  id: string;
  name: string;
  api: string;
}
interface CollectionDefinition {
  mode: string;
  query: {
    filters: Record<string, import("@/api/static").FacetFilterValue>;
    kw?: string;
  };
  ids: string[];
}
interface Collection {
  id: string;
  name: string;
  objectType: string;
  lockVersion: number;
  definition: CollectionDefinition;
}
interface DefinitionNode {
  target: string;
  id: string;
  draft: Record<string, unknown>;
}
interface Branch {
  id: string;
  name: string;
  state: string;
  lockVersion: number;
  base: Record<string, DefinitionNode>;
  changes: Record<string, Record<string, unknown>>;
}
interface Conflict {
  key: string;
  field: string;
  theirs: unknown;
  ours: unknown;
}
interface Comparison {
  changes: Record<
    string,
    {
      current: DefinitionNode;
      draft: Record<string, unknown>;
      fields: string[];
    }
  >;
  conflicts: Conflict[];
  reviewDigest: string;
}
interface QueryRows {
  items: { id: string; values: Record<string, unknown> }[];
  page: number;
  total: number;
}

const api = apiClient("static"),
  route = useRoute(),
  router = useRouter(),
  preview = usePreviewStore();
const readonly = computed(
  () =>
    useReadonlyState.readonly.value || preview.level("releases") !== "manage",
);
const useReadonlyState = useReadonly();
const tab = computed({
  get: () => String(route.query.tab || "collections"),
  set: (value) => router.replace({ query: { ...route.query, tab: value } }),
});
const catalog = ref<CatalogItem[]>([]),
  sets = ref<Collection[]>([]),
  branches = ref<Branch[]>([]),
  installs = ref<Install[]>([]);
const errorDetails = ref<string[]>([]);
const automationOpen=ref(false), automationCollection=ref<{id:string;name:string;version:number}>();
const error = ref(""),
  busy = ref(false),
  loading = ref(false),
  total = ref(0),
  page = ref(1),
  size = ref(15);
const selected = ref<string[]>([]),
  name = ref(""),
  dialog = ref(""),
  branch = ref<Branch>(),
  branchKey = ref(""),
  draft = ref<Record<string, unknown>>();
const compare = ref<Comparison>(),
  choices = ref<Record<string, Record<string, string>>>({});
const collection = ref<Collection>(),
  collectionForm = ref<
    CollectionDefinition & { name: string; objectType: string }
  >({
    name: "",
    objectType: "",
    mode: "dynamic",
    query: { filters: {} },
    ids: [],
  });
const idsText = ref(""),
  rows = ref<QueryRows>(),
  rowsPage = ref(1);
const manifest = ref<Manifest>(),
  revision = ref<InstallRevision>(),
  reviewedCompleted = ref(false),
  mapping = ref<Record<string, Mapping>>({}),
  preflight = ref<Preflight>();
let epoch = 0;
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
};
const options = computed(() =>
  catalog.value.map((x) => ({
    value: x.key,
    label: `${kindNames[x.target] || x.target} · ${x.name} (${x.id})`,
  })),
);
const objectOptions = computed(() =>
  catalog.value
    .filter((x) => x.target === "object")
    .map((x) => ({ value: x.id, label: x.name })),
);
const scope = () => {
  const c = currentApiContext();
  return `${c.ontologyId}|${c.demoAs}|${c.ver}|${c.previewAs}`;
};
const copy = <T,>(value: T): T =>
  value === undefined ? value : JSON.parse(JSON.stringify(value));
function showError(value: unknown) {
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
  loading.value = true;
  clearError();
  try {
    const path =
      tab.value === "collections"
        ? "/collections"
        : tab.value === "branches"
          ? "/delivery/branches"
          : "/delivery/packages/installs";
    const [metadata, list] = await Promise.all([
      api.get<{ items: CatalogItem[] }>("/delivery/catalog"),
      tab.value === "sdk"
        ? Promise.resolve({ items: [], total: 0 })
        : api.get<{ items: (Collection | Branch | Install)[]; total: number }>(
            path,
            {
              query: { page: page.value, size: size.value },
            },
          ),
    ]);
    if (generation !== epoch) return;
    catalog.value = metadata.items;
    total.value = list.total;
    if (tab.value === "collections") sets.value = list.items as Collection[];
    else if (tab.value === "branches") branches.value = list.items as Branch[];
    else installs.value = list.items as Install[];
  } catch (e) {
    if (generation === epoch) showError(e);
  } finally {
    if (generation === epoch) loading.value = false;
  }
}
watch(
  [scope, tab],
  () => {
    epoch++;
    automationOpen.value=false;automationCollection.value=undefined;
    busy.value = false;
    page.value = 1;
    dialog.value = "";
    branch.value = undefined;
    manifest.value = undefined;
    revision.value = undefined;
    mapping.value = {};
    preflight.value = undefined;
    selected.value = [];
    void load();
  },
  { immediate: true },
);
watch([page, size], () => void load());
function chooseDefinitions(mode: string) {
  name.value = "";
  selected.value = [];
  dialog.value = mode;
}
function chooseBranch(item: Branch) {
  branch.value = item;
  branchKey.value = Object.keys(item.base)[0] || "";
  draft.value = copy(
    item.changes[branchKey.value] || item.base[branchKey.value]?.draft,
  );
  compare.value = undefined;
  choices.value = {};
  dialog.value = "branch";
}
watch(branchKey, () => {
  draft.value = branch.value
    ? copy(
        branch.value.changes[branchKey.value] ||
          branch.value.base[branchKey.value]?.draft,
      )
    : undefined;
});
watch(
  draft,
  () => {
    compare.value = undefined;
  },
  { deep: true },
);
async function saveSelection() {
  await run(async () => {
    if (dialog.value === "newBranch") {
      const item = await api.post<Branch>("/delivery/branches", {
        name: name.value,
        keys: selected.value,
      });
      dialog.value = "";
      await load();
      chooseBranch(item);
    } else {
      manifest.value = await api.post("/delivery/packages/export", {
        name: name.value,
        keys: selected.value,
      });
      download(
        JSON.stringify(manifest.value, null, 2),
        "ontology-package.json",
        "application/json",
      );
      dialog.value = "";
      message.success("依赖包已导出");
    }
  });
}
async function saveBranch() {
  if (!branch.value) return;
  const current = branch.value;
  await run(async () => {
    branch.value = await api.put(`/delivery/branches/${current.id}`, {
      lockVersion: current.lockVersion,
      key: branchKey.value,
      patch: draft.value,
    });
    compare.value = undefined;
    await load();
    message.success("已保存到分支");
  });
}
async function compareBranch() {
  if (!branch.value) return;
  const current = branch.value;
  await run(async () => {
    compare.value = await api.post(`/delivery/branches/${current.id}/compare`, {
      lockVersion: current.lockVersion,
      choices: choices.value,
    });
  });
}
async function mergeBranch() {
  if (!branch.value || !compare.value) return;
  const current = branch.value;
  const reviewed = compare.value;
  await run(async () => {
    branch.value = await api.post(`/delivery/branches/${current.id}/merge`, {
      lockVersion: current.lockVersion,
      choices: choices.value,
      reviewDigest: reviewed.reviewDigest,
    });
    compare.value = undefined;
    await load();
    message.success("已合并到当前本体");
  });
}
function editCollection(item?: Collection) {
  collection.value = item;
  collectionForm.value = item
    ? { name: item.name, objectType: item.objectType, ...copy(item.definition) }
    : {
        name: "",
        objectType: "",
        mode: "dynamic",
        query: { filters: {} },
        ids: [],
      };
  idsText.value = (collectionForm.value.ids || []).join("\n");
  dialog.value = "collection";
}
async function saveCollection() {
  await run(async () => {
    const body = {
      ...collectionForm.value,
      ids: idsText.value.split(/\s*[,\n]\s*/).filter(Boolean),
    };
    if (collection.value)
      await api.put(`/collections/${collection.value.id}`, {
        ...body,
        lockVersion: collection.value.lockVersion,
      });
    else await api.post("/collections", body);
    dialog.value = "";
    await load();
  });
}
async function querySet(item: Collection, number = 1) {
  await run(async () => {
    collection.value = item;
    rowsPage.value = number;
    rows.value = await api.post(`/collections/${item.id}/query`, {
      page: number,
      size: 15,
      withFacets: false,
    });
    dialog.value = "members";
  });
}
async function removeCollection(item: Collection) {
  await run(async () => {
    await api.delete(`/collections/${item.id}`, {
      query: { lockVersion: item.lockVersion },
    });
    await load();
  });
}
function download(value: string, filename: string, type: string) {
  const url = URL.createObjectURL(new Blob([value], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}
async function importFile(event: Event) {
  await run(async () => {
    const file = (event.target as HTMLInputElement).files?.[0];
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) throw new Error("依赖包不能超过8 MB");
    manifest.value = JSON.parse(await file.text());
    revision.value = undefined;
    mapping.value = {};
    preflight.value = undefined;
    dialog.value = "package";
  });
  (event.target as HTMLInputElement).value = "";
}
async function inspectPackage() {
  await run(async () => {
    const generation = epoch;
    const response = revision.value
      ? await preflightInstallRevision(revision.value.id, revision.value.lockVersion, mapping.value)
      : await api.post<Preflight>("/delivery/packages/preflight", {
      manifest: manifest.value,
      mapping: mapping.value,
    });
    if (generation !== epoch || dialog.value !== "package") return;
    reviewedCompleted.value = false;
    preflight.value = response;
  });
}
async function installPackage() {
  if (!preflight.value) return;
  const reviewed = preflight.value;
  await run(async () => {
    if (revision.value) {
      const generation = epoch;
      const keys = reviewedCompleted.value ? (reviewed.unverifiedReceipts || []).map(item => item.key) : [];
      const item = await reviseInstallMapping(revision.value.id, revision.value.lockVersion, mapping.value, reviewed.reviewDigest, keys);
      if (generation !== epoch) return;
      dialog.value = "";
      revision.value = undefined;
      await load();
      message.success(`已修订原迁移 ${item.id}，可继续未完成步骤`);
      return;
    }
    const item = await api.post<Install>("/delivery/packages/install", {
      manifest: manifest.value,
      mapping: mapping.value,
      reviewDigest: reviewed.reviewDigest,
    });
    dialog.value = "";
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
    preflight.value = undefined;
    dialog.value = "package";
  });
}
async function advance(item: Install) {
  await run(async () => {
    const value = await api.post<Install>(
      `/delivery/packages/installs/${item.id}/advance`,
      { lockVersion: item.lockVersion },
    );
    await load();
    if (value.error) {
      error.value = value.error.message;
      errorDetails.value = validationDetails(value.error.details);
    }
  });
}
async function sdk() {
  await run(async () => {
    const response = await workspaceFetch(
      "/api/ontology/v1/delivery/sdk/typescript",
    );
    if (!response.ok) {
      const body = await response.json();
      throw new Error(body.message || "下载失败");
    }
    download(await response.text(), "rengu-ontology-sdk.ts", "text/typescript");
  });
}
const invalidFilters = computed(() =>
  Object.values(
    collectionForm.value.query.filters as Record<string, unknown>,
  ).some(
    (value) =>
      value !== null &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      !Object.keys(value).length,
  ),
);
const rowColumns = computed(() => [
  { title: "对象编号", dataIndex: "id", width: 220 },
  ...Object.keys(rows.value?.items?.[0]?.values || {}).map((key) => ({
    title: key,
    key,
    dataIndex: ["values", key],
    ellipsis: true,
  })),
]);
</script>
<template>
  <div class="delivery-page">
    <div class="delivery-toolbar">
      <a-tabs v-model:active-key="tab">
        <a-tab-pane key="collections" tab="对象集合" />
        <a-tab-pane key="branches" tab="定义分支" />
        <a-tab-pane key="packages" tab="依赖包" />
        <a-tab-pane key="sdk" tab="类型化 SDK" />
      </a-tabs>
      <a-button :loading="loading" @click="load">刷新</a-button>
    </div>
    <DeliveryError
      v-if="!dialog"
      :message="error"
      :details="errorDetails"
      @close="clearError"
    />
    <a-spin :spinning="loading">
      <template v-if="tab === 'collections'">
        <div class="section-heading">
          <div>
            <h2>对象集合</h2>
            <p>
              保存对象筛选，或固定一组对象编号。每次读取按当前数据权限重新计算。
            </p>
          </div>
          <a-button
            type="primary"
            :disabled="readonly"
            @click="editCollection()"
            >新建集合</a-button
          >
        </div>
        <a-table
          :data-source="sets"
          row-key="id"
          :pagination="false"
          :columns="[
            { title: '名称', dataIndex: 'name' },
            { title: '对象类型', dataIndex: 'objectType' },
            { title: '成员方式', key: 'mode' },
            { title: '操作', key: 'actions', width: 340 },
          ]"
        >
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'mode'">{{
              record.definition.mode === "fixed" ? "固定成员" : "动态筛选"
            }}</template>
            <a-space v-if="column.key === 'actions'">
              <a-button type="link" @click="querySet(record)"
                >查看成员</a-button
              >
              <a-button type="link" :disabled="readonly" @click="automationCollection={id:record.id,name:record.name,version:record.lockVersion};automationOpen=true">批量流程</a-button>
              <a-button
                type="link"
                :disabled="readonly"
                @click="editCollection(record)"
                >编辑</a-button
              >
              <a-popconfirm
                title="删除集合定义？"
                @confirm="removeCollection(record)"
              >
                <a-button type="link" danger :disabled="readonly"
                  >删除</a-button
                >
              </a-popconfirm>
            </a-space>
          </template>
        </a-table>
      </template>
      <template v-else-if="tab === 'branches'">
        <div class="section-heading">
          <div>
            <h2>定义分支</h2>
            <p>
              分支修改独立保存。合并前比较基线、分支和当前主线，逐项处理冲突。
            </p>
          </div>
          <a-button
            type="primary"
            :disabled="readonly"
            @click="chooseDefinitions('newBranch')"
            >创建分支</a-button
          >
        </div>
        <a-table
          :data-source="branches"
          row-key="id"
          :pagination="false"
          :columns="[
            { title: '分支名称', dataIndex: 'name' },
            { title: '状态', key: 'state', width: 120 },
            { title: '操作', key: 'open', width: 120 },
          ]"
        >
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'state'">
              <a-tag>{{
                record.state === "merged" ? "已合并" : "编辑中"
              }}</a-tag>
            </template>
            <a-button
              v-if="column.key === 'open'"
              type="link"
              @click="chooseBranch(record)"
              >打开分支</a-button
            >
          </template>
        </a-table>
      </template>
      <template v-else-if="tab === 'packages'">
        <div class="section-heading">
          <div>
            <h2>依赖包迁移</h2>
            <p>导出定义及其依赖，预检目标映射，再按保存回执逐步安装。</p>
          </div>
          <a-space>
            <a-button :disabled="readonly" @click="chooseDefinitions('export')"
              >导出依赖包</a-button
            >
            <label class="upload-button">
              <input
                type="file"
                accept=".json,application/json"
                :disabled="readonly"
                @change="importFile"
              />导入依赖包</label
            >
          </a-space>
        </div>
        <a-table
          :data-source="installs"
          row-key="id"
          :pagination="false"
          :columns="[
            { title: '依赖包', dataIndex: 'name' },
            { title: '进度', key: 'progress' },
            { title: '最近错误', key: 'error' },
            { title: '操作', key: 'advance', width: 240 },
          ]"
        >
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'progress'"
              >{{
                record.state === "complete"
                  ? "已完成"
                  : record.state === "failed"
                    ? "待修复"
                    : "待继续"
              }}
              · {{ Object.keys(record.receipts).length }} 项已保存</span
            >
            <span v-if="column.key === 'error'">
              {{ record.error?.message || "—" }}
              <a-button
                v-if="
                  record.error && validationDetails(record.error.details).length
                "
                type="link"
                @click="showInstallError(record)"
                >查看详情</a-button
              >
            </span>
            <a-space v-if="column.key === 'advance'" wrap>
            <a-button
              v-if="record.state !== 'complete'"
              :disabled="readonly || busy || record.state === 'complete'"
              @click="advance(record)"
              >{{
                record.state === "failed" ? "重试当前步骤" : "执行下一步"
              }}</a-button
            >
            <a-button v-if="record.state === 'failed'" :disabled="readonly || busy" @click="editInstall(record)">修订映射</a-button>
            </a-space>
          </template>
        </a-table>
      </template>
      <a-card v-else class="sdk-card">
        <h2>当前本体的 TypeScript SDK</h2>
        <p>
          包含可见对象属性、筛选类型、动作参数，以及携带本体范围、用途和幂等键的客户端。
        </p>
        <div class="sdk-example">
          <code
            >const client = new OntologyClient(apiBase, ontologyId,
            apiKey);</code
          >
          <code
            >const result = await client.query(objectType, { page: 1, size: 20
            });</code
          >
        </div>
        <a-button type="primary" :loading="busy" @click="sdk"
          >下载 SDK</a-button
        >
      </a-card>
    </a-spin>
    <a-pagination
      v-if="tab !== 'sdk' && total > 0"
      v-model:current="page"
      v-model:page-size="size"
      :total="total"
      show-size-changer
      :page-size-options="['10', '15', '25', '50']"
    />
    <a-modal
      :open="['newBranch', 'export'].includes(dialog)"
      :title="dialog === 'newBranch' ? '创建定义分支' : '导出依赖包'"
      :confirm-loading="busy"
      :ok-button-props="{
        disabled: !name.trim() || !selected.length || readonly,
      }"
      @ok="saveSelection"
      @cancel="dialog = ''"
    >
      <DeliveryError
        :message="error"
        :details="errorDetails"
        @close="clearError"
      />
      <a-form layout="vertical">
        <a-form-item label="名称">
          <a-input v-model:value="name" :maxlength="120" />
        </a-form-item>
        <a-form-item label="选择定义">
          <a-select
            v-model:value="selected"
            mode="multiple"
            show-search
            :options="options"
            option-filter-prop="label"
            :max-tag-count="6"
          />
        </a-form-item>
      </a-form>
    </a-modal>
    <a-modal
      :open="dialog === 'collection'"
      title="对象集合"
      :width="860"
      :confirm-loading="busy"
      :ok-button-props="{
        disabled:
          readonly ||
          !collectionForm.name.trim() ||
          !collectionForm.objectType ||
          invalidFilters,
      }"
      @ok="saveCollection"
      @cancel="dialog = ''"
    >
      <DeliveryError
        :message="error"
        :details="errorDetails"
        @close="clearError"
      />
      <a-form layout="vertical">
        <a-form-item label="集合名称">
          <a-input v-model:value="collectionForm.name" :maxlength="120" />
        </a-form-item>
        <a-form-item label="对象类型">
          <a-select
            v-model:value="collectionForm.objectType"
            :options="objectOptions"
            show-search
            option-filter-prop="label"
            @change="collectionForm.query.filters = {}"
          />
        </a-form-item>
        <a-form-item label="成员方式">
          <a-radio-group v-model:value="collectionForm.mode">
            <a-radio-button value="dynamic">动态筛选</a-radio-button>
            <a-radio-button value="fixed">固定编号</a-radio-button>
          </a-radio-group>
        </a-form-item>
        <a-form-item
          v-if="collectionForm.mode === 'fixed'"
          label="对象编号，每行一个"
        >
          <a-textarea v-model:value="idsText" :rows="5" />
        </a-form-item>
        <a-form-item label="筛选条件">
          <CollectionFilterEditor
            v-model="collectionForm.query.filters"
            :object-type="collectionForm.objectType"
          />
        </a-form-item>
        <a-form-item label="关键词">
          <a-input v-model:value="collectionForm.query.kw" />
        </a-form-item>
      </a-form>
    </a-modal>
    <a-modal
      :open="dialog === 'members'"
      :title="collection?.name"
      :width="1200"
      :footer="null"
      @cancel="dialog = ''"
    >
      <DeliveryError
        :message="error"
        :details="errorDetails"
        @close="clearError"
      />
      <a-table
        :data-source="rows?.items || []"
        row-key="id"
        :columns="rowColumns"
        :pagination="false"
        :scroll="{ x: 900 }"
      />
      <a-pagination
        :current="rows?.page || 1"
        :page-size="15"
        :total="rows?.total || 0"
        @change="collection && querySet(collection, $event)"
      />
    </a-modal>
    <a-drawer
      :open="dialog === 'branch'"
      :title="branch?.name"
      :width="'min(1440px, 92vw)'"
      @close="dialog = ''"
    >
      <DeliveryError
        :message="error"
        :details="errorDetails"
        @close="clearError"
      />
      <div v-if="branch" class="branch-layout">
        <a-select
          v-model:value="branchKey"
          :options="
            Object.keys(branch.base).map((key) => ({ value: key, label: key }))
          "
        />
        <a-alert
          v-if="branch.state === 'merged'"
          message="分支已合并"
          type="success"
        />
        <DefinitionValueEditor
          v-if="draft"
          v-model="draft"
          :disabled="readonly || branch.state === 'merged' || busy"
        />
        <a-space v-if="branch.state !== 'merged'">
          <a-button :disabled="readonly || busy" @click="saveBranch"
            >保存分支修改</a-button
          >
          <a-button :disabled="readonly || busy" @click="compareBranch"
            >比较主线</a-button
          >
          <a-button
            type="primary"
            :disabled="
              readonly || busy || !compare || compare.conflicts.length > 0
            "
            @click="mergeBranch"
            >合并到主线</a-button
          >
        </a-space>
        <template v-if="compare">
          <h3>合并差异</h3>
          <template v-for="(change, key) in compare.changes" :key="String(key)">
            <div v-if="change.fields.length" class="diff-card">
              <strong>{{ key }}</strong>
              <div v-for="field in change.fields" :key="field" class="diff-row">
                <span>{{ field }}</span>
                <div>
                  <small>当前主线</small>
                  <DefinitionValueEditor
                    :model-value="change.current.draft[field]"
                    disabled
                  />
                </div>
                <div>
                  <small>合并结果</small>
                  <DefinitionValueEditor
                    :model-value="change.draft[field]"
                    disabled
                  />
                </div>
              </div>
            </div>
          </template>
          <div
            v-for="conflict in compare.conflicts"
            :key="conflict.key + conflict.field"
            class="diff-card"
          >
            <strong>{{ conflict.key }} · {{ conflict.field }}</strong>
            <div class="conflict-values">
              <div>
                <small>当前主线</small>
                <DefinitionValueEditor
                  :model-value="conflict.theirs"
                  disabled
                />
              </div>
              <div>
                <small>分支修改</small>
                <DefinitionValueEditor :model-value="conflict.ours" disabled />
              </div>
            </div>
            <a-select
              :value="choices[conflict.key]?.[conflict.field]"
              placeholder="选择保留哪一方"
              :options="[
                { value: 'ours', label: '保留分支修改' },
                { value: 'theirs', label: '保留当前主线' },
              ]"
              @change="
                (value: string) => {
                  choices[conflict.key] = {
                    ...choices[conflict.key],
                    [conflict.field]: String(value),
                  };
                }
              "
            />
          </div>
          <a-button v-if="compare.conflicts.length" @click="compareBranch"
            >应用冲突选择并重新比较</a-button
          >
        </template>
      </div>
    </a-drawer>
    <a-drawer
      :open="dialog === 'package'"
      :title="revision ? '修订原迁移映射' : '依赖包预检'"
      :width="'min(1280px, 92vw)'"
      @close="dialog = ''"
    >
      <DeliveryError
        :message="error"
        :details="errorDetails"
        @close="clearError"
      />
      <template v-if="manifest">
        <h2>{{ manifest.name }}</h2>
        <a-alert v-if="revision" type="info" show-icon :message="`原迁移 ${revision.id} · ${Object.keys(revision.receipts).length} 项已保存。重新预检后继续未完成步骤。`" />
        <div
          v-for="(node, key) in manifest.nodes"
          :key="String(key)"
          class="mapping-row"
        >
          <div>
            <strong>{{ node.draft.name || node.draft.title || key }}</strong>
            <small>{{ key }}</small>
          </div>
          <div v-if="revision?.receipts[String(key)]" class="completed-mapping">
            <a-tag color="success">已保存</a-tag>
            <span>{{ revision.receipts[String(key)].targetId }} · {{ revision.receipts[String(key)].definitionDigest ? '保存依据已固定' : '旧回执待核对' }}</span>
          </div>
          <template v-else>
          <label
            >处理方式<a-select
              :value="mapping[String(key)]?.mode || 'new'"
              :options="[
                { value: 'new', label: '新建' },
                { value: 'reuse', label: '复用已有定义' },
                { value: 'update', label: '更新已有定义' },
              ]"
              @change="
                (value: string) => {
                  mapping[String(key)] = { mode: value };
                  preflight = undefined;
                }
              "
            />
          </label>
          <label
            >目标编号或定义<a-input
              v-if="
                !mapping[String(key)]?.mode ||
                mapping[String(key)]?.mode === 'new'
              "
              :value="mapping[String(key)]?.targetId || node.id"
              placeholder="新编号"
              @update:value="
                (value: string) => {
                  mapping[String(key)] = {
                    ...mapping[String(key)],
                    targetId: value,
                    effectTargets: undefined,
                  };
                  preflight = undefined;
                }
              "
            />
            <a-select
              v-else
              show-search
              :options="
                catalog
                  .filter((x) => x.target === node.target)
                  .map((x) => ({ value: x.id, label: x.name + ' · ' + x.id }))
              "
              :value="mapping[String(key)]?.targetId"
              placeholder="目标定义"
              @change="
                (value: string) => {
                  mapping[String(key)] = {
                    ...mapping[String(key)],
                    targetId: value,
                    effectTargets: undefined,
                  };
                  preflight = undefined;
                }
              "
            />
          </label>
          <label
            v-if="
              node.target === 'function' &&
              (!mapping[String(key)]?.mode ||
                mapping[String(key)]?.mode === 'new')
            "
            class="function-name"
            >目标函数名<a-input
              v-if="
                node.target === 'function' &&
                (!mapping[String(key)]?.mode ||
                  mapping[String(key)]?.mode === 'new')
              "
              :value="mapping[String(key)]?.newName || node.draft.name"
              placeholder="函数名"
              @update:value="
                (value: string) => {
                  mapping[String(key)] = {
                    ...mapping[String(key)],
                    newName: value,
                  };
                  preflight = undefined;
                }
              "
            />
          </label>
          <template v-if="node.requirements?.length && mapping[String(key)]?.mode !== 'reuse'">
            <a-tag
              v-for="requirement in node.requirements"
              :key="requirement.kind"
              >{{
                requirement.kind === "dataBinding"
                  ? "目标需配置数据绑定"
                  : requirement.kind === "externalSystem"
                    ? "需绑定目标外部系统"
                    : "需绑定远程函数"
              }}</a-tag
            >
            <DeliveryBindingEditor
              v-if="
                mapping[String(key)]?.mode !== 'reuse' &&
                node.requirements.some(
                  (item: { kind: string }) => item.kind !== 'dataBinding',
                )
              "
              :requirements="node.requirements"
              :target-id="mapping[String(key)]?.targetId || node.id"
              :effect-targets="mapping[String(key)]?.effectTargets"
              @update:effect-targets="
                (value) => {
                  mapping[String(key)] = {
                    ...mapping[String(key)],
                    effectTargets: value,
                  };
                  preflight = undefined;
                }
              "
              :runtime-mode="
                typeof node.draft.runtimeMode === 'string'
                  ? node.draft.runtimeMode
                  : undefined
              "
              :model-value="mapping[String(key)]?.binding"
              @update:model-value="
                (value) => {
                  mapping[String(key)] = {
                    ...mapping[String(key)],
                    binding: value,
                  };
                  preflight = undefined;
                }
              "
            />
          </template>
          </template>
        </div>
        <a-space>
          <a-button :loading="busy" @click="inspectPackage">执行预检</a-button>
          <a-button
            type="primary"
            :disabled="readonly || busy || !preflight || preflight.blocked || (!!preflight.unverifiedReceipts?.length && !reviewedCompleted)"
            @click="installPackage"
            >{{ revision ? '保存原任务映射' : '保存迁移任务' }}</a-button
          >
        </a-space>
        <div v-if="preflight" class="preflight-results">
          <a-alert
            :type="preflight.blocked ? 'warning' : 'success'"
            :message="preflight.blocked ? '仍有映射问题' : '预检通过'"
          />
          <div v-for="item in preflight.rows" :key="item.key">
            <strong>{{ item.key }}</strong>
            <span>{{ item.problem || (item.completed ? '已保存目标核对通过' : '可安装') }}</span>
          </div>
        </div>
        <section v-if="preflight?.unverifiedReceipts?.length" class="baseline-review">
          <a-alert type="warning" show-icon message="旧回执缺少可恢复的历史基线，请核对已保存成果的当前定义并确认后续依赖基线。" />
          <details v-for="item in preflight.unverifiedReceipts" :key="item.key">
            <summary>{{ item.key }} · {{ item.targetId }}</summary>
            <p>原保存回执</p><DefinitionValueEditor :model-value="item.receipt" disabled />
            <p>当前目标定义 · {{ item.currentVersion || '定义摘要' }}</p><DefinitionValueEditor :model-value="item.current" disabled />
            <small>当前摘要 {{ item.currentDigest }}</small>
          </details>
          <a-checkbox v-model:checked="reviewedCompleted" :disabled="readonly || busy">已核对上述已保存成果，确认以所示当前定义作为后续依赖基线</a-checkbox>
        </section>
      </template>
    </a-drawer>
    <AutomationDrawer v-model:open="automationOpen" :collection-target="automationCollection" />
  </div>
</template>
<style scoped>
.delivery-page {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding: 20px;
}
.delivery-toolbar,
.section-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 24px;
}
.delivery-toolbar .ant-tabs {
  flex: 1;
  min-width: 0;
}
.section-heading {
  margin-bottom: 24px;
}
.section-heading h2,
.sdk-card h2 {
  font-size: var(--fs-16);
  margin: 0 0 6px;
}
.section-heading p,
.sdk-card p {
  margin: 0;
  color: var(--g8);
}
.delivery-page > .ant-pagination {
  align-self: flex-end;
}
.upload-button {
  cursor: pointer;
  display: inline-block;
  padding: 5px 16px;
  border: var(--border);
  border-radius: var(--radius);
}
.upload-button input {
  display: none;
}
.branch-layout {
  display: grid;
  gap: 20px;
  min-width: 0;
}
.diff-card {
  border: var(--border);
  border-radius: var(--radius);
  padding: 16px;
  margin: 12px 0;
}
.conflict-values {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
  margin: 12px 0;
}
.diff-row small,
.conflict-values small {
  display: block;
  color: var(--g8);
  margin-bottom: 8px;
}
.diff-row {
  display: grid;
  grid-template-columns: 120px minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
  border-top: var(--border);
  padding-top: 12px;
  margin-top: 12px;
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 260px;
  overflow: auto;
  font-size: var(--fs-12);
}
.mapping-row {
  display: grid;
  grid-template-columns: minmax(220px, 1.5fr) 180px minmax(180px, 1fr);
  gap: 16px;
  align-items: start;
  padding: 20px 0;
  border-bottom: var(--border);
}
.mapping-row label {
  display: grid;
  gap: 6px;
  font-size: var(--fs-12);
  color: var(--g8);
}
.mapping-row label .ant-select {
  width: 100%;
}
.mapping-row .function-name {
  grid-column: 2 / 4;
}
.completed-mapping { grid-column: 1 / -1; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.baseline-review { display: grid; gap: 12px; margin-top: 20px; }
.baseline-review small { overflow-wrap: anywhere; }
.baseline-review summary { cursor: pointer; }
.mapping-row small {
  display: block;
  color: var(--g8);
  margin-top: 6px;
}
.mapping-row > .definition-values {
  grid-column: 1/-1;
}
.preflight-results {
  display: grid;
  gap: 12px;
  margin-top: 20px;
}
.preflight-results > div {
  display: flex;
  justify-content: space-between;
  gap: 16px;
}
.sdk-card {
  max-width: 1000px;
}
.sdk-example {
  display: grid;
  gap: 12px;
  padding: 24px 0 32px;
  font-size: var(--fs-14);
}
@media (max-width: 1000px) {
  .mapping-row {
    grid-template-columns: 1fr;
  }
  .section-heading {
    align-items: start;
    flex-wrap: wrap;
  }
}
</style>
