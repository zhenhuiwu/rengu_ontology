<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { message } from "ant-design-vue";
import AppPagination from "@/components/AppPagination.vue";
import { apiClient, currentApiContext, isApiError } from "@/api/http";
import { useReadonly } from "@/composables/useReadonly";
import { usePreviewStore } from "@/stores/preview";
import DefinitionValueEditor from "@/components/DefinitionValueEditor.vue";
import DeliveryBindingEditor from "@/components/DeliveryBindingEditor.vue";
import DeliveryError from "@/components/DeliveryError.vue";
import { validationDetails } from "@/api/deliveryErrors";
import {
  getInstallRevision,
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
const installs = ref<Install[]>([]);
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
const dialog = ref<"" | "export" | "package">("");

const manifest = ref<Manifest>();
const revision = ref<InstallRevision>();
const reviewedCompleted = ref(false);
const mapping = ref<Record<string, Mapping>>({});
const preflight = ref<Preflight>();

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
    const [metadata, list] = await Promise.all([
      api.get<{ items: CatalogItem[] }>("/delivery/catalog"),
      api.get<{ items: Install[]; total: number }>(
        "/delivery/packages/installs",
        {
          query: { page: page.value, size: size.value },
        },
      ),
    ]);
    if (generation !== epoch) return;
    catalog.value = metadata.items;
    total.value = list.total;
    installs.value = list.items;
  } catch (e) {
    if (generation === epoch) showError(e);
  } finally {
    if (generation === epoch) loading.value = false;
  }
}

watch(
  scope,
  () => {
    epoch++;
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
  URL.revokeObjectURL(url);
}
async function exportPackage() {
  await run(async () => {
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
  });
}
async function importFile(event: Event) {
  await run(async () => {
    const file = (event.target as HTMLInputElement).files?.[0];
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) throw new Error("依赖包不能超过 8 MB");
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
      ? await preflightInstallRevision(
          revision.value.id,
          revision.value.lockVersion,
          mapping.value,
        )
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
</script>

<template>
  <section class="panel delivery-page">
    <div class="panel-head delivery-head">
      <div class="delivery-title-wrap">
        <span class="t-16 fw-600 c-1">依赖包迁移</span>
        <span class="t-12 c-3">导出定义及其依赖，预检目标映射，并按保存回执逐步安装。</span>
      </div>
      <div class="delivery-tools">
        <a-button :loading="loading" @click="load">刷新</a-button>
        <a-button :disabled="readonly || !api.isReal()" @click="openExport">导出依赖包</a-button>
        <label class="upload-button" :class="{ disabled: readonly || !api.isReal() }">
          <input
            type="file"
            accept=".json,application/json"
            :disabled="readonly || !api.isReal()"
            @change="importFile"
          />
          导入依赖包
        </label>
      </div>
    </div>

    <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="delivery-alert" />
    <DeliveryError
      v-else-if="!dialog && error"
      :message="error"
      :details="errorDetails"
      class="delivery-alert"
      @close="clearError"
    />

    <div class="delivery-table paged-scroll">
      <a-table
        row-key="id"
        size="middle"
        :data-source="installs"
        :loading="loading"
        :pagination="false"
        :scroll="{ x: 860 }"
        :columns="[
          { title: '依赖包', dataIndex: 'name', key: 'name' },
          { title: '进度', key: 'progress', width: 220 },
          { title: '最近错误', key: 'error' },
          { title: '操作', key: 'advance', width: 240 },
        ]"
        :locale="{ emptyText: mockNotice ? '前端演示模式下暂无迁移记录' : '暂无依赖包迁移记录' }"
      >
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'progress'">
            {{
              record.state === 'complete'
                ? '已完成'
                : record.state === 'failed'
                  ? '待修复'
                  : '待继续'
            }}
            · {{ Object.keys(record.receipts).length }} 项已保存
          </span>
          <span v-else-if="column.key === 'error'">
            {{ record.error?.message || '—' }}
            <button
              v-if="record.error && validationDetails(record.error.details).length"
              type="button"
              class="ui-text-btn delivery-err-btn"
              @click="showInstallError(record)"
            >
              查看详情
            </button>
          </span>
          <a-space v-else-if="column.key === 'advance'" wrap>
            <a-button
              v-if="record.state !== 'complete'"
              size="small"
              :disabled="readonly || busy || record.state === 'complete'"
              @click="advance(record)"
            >
              {{ record.state === 'failed' ? '重试当前步骤' : '执行下一步' }}
            </a-button>
            <a-button
              v-if="record.state === 'failed'"
              size="small"
              :disabled="readonly || busy"
              @click="editInstall(record)"
            >
              修订映射
            </a-button>
          </a-space>
        </template>
      </a-table>
    </div>

    <div class="delivery-footer">
      <AppPagination v-model:page="page" v-model:size="size" :total="total" :empty="false" unit="条迁移记录" />
    </div>
  </section>

  <a-modal
    :open="dialog === 'export'"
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

  <a-drawer
    :open="dialog === 'package'"
    :title="revision ? '修订原迁移映射' : '依赖包预检'"
    :width="'min(1200px, 100vw)'"
    :closable="!busy"
    :mask-closable="!busy"
    :keyboard="!busy"
    @close="!busy && (dialog = '')"
  >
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
      <div v-for="(node, key) in manifest.nodes" :key="String(key)" class="mapping-row">
        <div>
          <div class="t-14 fw-600 c-1">{{ node.draft.name || node.draft.title || key }}</div>
          <div class="t-12 c-3 mapping-sub">{{ key }}</div>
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
              @change="
                (value: string) => {
                  mapping[String(key)] = { mode: value };
                  preflight = undefined;
                }
              "
            />
          </label>
          <label class="t-12 c-3">
            目标编号或定义
            <a-input
              v-if="!mapping[String(key)]?.mode || mapping[String(key)]?.mode === 'new'"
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
              option-filter-prop="label"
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
            v-if="node.target === 'function' && (!mapping[String(key)]?.mode || mapping[String(key)]?.mode === 'new')"
            class="function-name t-12 c-3"
          >
            目标函数名
            <a-input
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
            <a-tag v-for="requirement in node.requirements" :key="requirement.kind">
              {{
                requirement.kind === 'dataBinding'
                  ? '目标需配置数据绑定'
                  : requirement.kind === 'externalSystem'
                    ? '需绑定目标外部系统'
                    : '需绑定远程函数'
              }}
            </a-tag>
            <DeliveryBindingEditor
              v-if="node.requirements.some((item: { kind: string }) => item.kind !== 'dataBinding')"
              :requirements="node.requirements"
              :target-id="mapping[String(key)]?.targetId || node.id"
              :effect-targets="mapping[String(key)]?.effectTargets"
              @update:effect-targets="
                (value) => {
                  mapping[String(key)] = { ...mapping[String(key)], effectTargets: value };
                  preflight = undefined;
                }
              "
              :runtime-mode="typeof node.draft.runtimeMode === 'string' ? node.draft.runtimeMode : undefined"
              :model-value="mapping[String(key)]?.binding"
              @update:model-value="
                (value) => {
                  mapping[String(key)] = { ...mapping[String(key)], binding: value };
                  preflight = undefined;
                }
              "
            />
          </template>
        </template>
      </div>
      <a-space class="delivery-mt">
        <a-button :loading="busy" @click="inspectPackage">执行预检</a-button>
        <a-button
          type="primary"
          :disabled="readonly || busy || !preflight || preflight.blocked || (!!preflight.unverifiedReceipts?.length && !reviewedCompleted)"
          @click="installPackage"
        >
          {{ revision ? '保存原任务映射' : '保存迁移任务' }}
        </a-button>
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
        <details v-for="item in preflight.unverifiedReceipts" :key="item.key">
          <summary class="t-14 c-1">{{ item.key }} · {{ item.targetId }}</summary>
          <p class="t-12 c-3">原保存回执</p>
          <DefinitionValueEditor :model-value="item.receipt" disabled />
          <p class="t-12 c-3">当前目标定义 · {{ item.currentVersion || '定义摘要' }}</p>
          <DefinitionValueEditor :model-value="item.current" disabled />
          <div class="t-12 c-3 baseline-digest">当前摘要 {{ item.currentDigest }}</div>
        </details>
        <a-checkbox v-model:checked="reviewedCompleted" :disabled="readonly || busy">
          已核对上述已保存成果，确认以所示当前定义作为后续依赖基线
        </a-checkbox>
      </section>
    </template>
  </a-drawer>
</template>

<style scoped>
.delivery-page { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.delivery-head { flex-wrap: wrap; padding: 12px 20px; }
.delivery-title-wrap { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
.delivery-tools { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.delivery-alert { flex: none; margin: 14px 20px 0; }
.delivery-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; padding: 0 20px; }
.delivery-footer { flex: none; padding: 10px 20px; border-top: var(--border); }
.delivery-err-btn { margin-left: 8px; }
.delivery-mb { margin-bottom: 12px; }
.delivery-mt { margin-top: 16px; }
.upload-button {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  height: 32px;
  padding: 0 15px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--g1);
  color: var(--g10);
  font-size: var(--fs-14);
}
.upload-button.disabled { cursor: not-allowed; opacity: 0.55; color: var(--g8); }
.upload-button input { display: none; }
.mapping-row {
  display: grid;
  grid-template-columns: minmax(220px, 1.5fr) 180px minmax(180px, 1fr);
  gap: 16px;
  align-items: start;
  padding: 18px 0;
  border-bottom: var(--border);
}
.mapping-sub { margin-top: 4px; }
.mapping-row label { display: grid; gap: 6px; }
.mapping-row label :deep(.ant-select) { width: 100%; }
.mapping-row .function-name { grid-column: 2 / 4; }
.completed-mapping { grid-column: 1 / -1; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.baseline-review { display: grid; gap: 12px; margin-top: 20px; }
.baseline-digest { overflow-wrap: anywhere; }
.baseline-review summary { cursor: pointer; }
.preflight-results { display: grid; gap: 12px; margin-top: 20px; }
.preflight-row { display: flex; justify-content: space-between; gap: 16px; }
@media (max-width: 1000px) {
  .mapping-row { grid-template-columns: 1fr; }
  .mapping-row .function-name { grid-column: 1; }
}
</style>
