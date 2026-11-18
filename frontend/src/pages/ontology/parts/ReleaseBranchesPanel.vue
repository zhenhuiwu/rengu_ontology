<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import SubPage from '@/components/layout/SubPage.vue';
import DefinitionValueEditor from '@/components/DefinitionValueEditor.vue';
import DeliveryError from '@/components/DeliveryError.vue';
import { validationDetails } from '@/api/deliveryErrors';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { usePreviewStore } from '@/stores/preview';

interface CatalogItem {
  key: string;
  target: string;
  id: string;
  name: string;
  api: string;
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
  changes: Record<string, { current: DefinitionNode; draft: Record<string, unknown>; fields: string[] }>;
  conflicts: Conflict[];
  reviewDigest: string;
}

const api = apiClient('static');
const preview = usePreviewStore();
const useReadonlyState = useReadonly();
const readonly = computed(() => useReadonlyState.readonly.value || preview.level('releases') !== 'manage');

const catalog = ref<CatalogItem[]>([]);
const branches = ref<Branch[]>([]);
const loading = ref(false);
const busy = ref(false);
const error = ref('');
const errorDetails = ref<string[]>([]);
const mockNotice = ref('');
const page = ref(1);
const size = ref(15);
const total = ref(0);

const createOpen = ref(false);
const name = ref('');
const selected = ref<string[]>([]);

const branch = ref<Branch>();
const branchKey = ref('');
const draft = ref<Record<string, unknown>>();
const compare = ref<Comparison>();
const choices = ref<Record<string, Record<string, string>>>({});
function setChoice(key: string, field: string, value: unknown) {
  choices.value[key] = { ...choices.value[key], [field]: String(value) };
}
let epoch = 0;

const kindNames: Record<string, string> = {
  object: '对象',
  relation: '关系',
  metric: '指标',
  dimension: '维度与字典',
  function: '函数',
  action: '动作',
  event: '事件',
  rule: '规则',
  knowledge: '业务知识',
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
const copy = <T,>(value: T): T => (value === undefined ? value : JSON.parse(JSON.stringify(value)));

function clearError() {
  error.value = '';
  errorDetails.value = [];
}
function showError(value: unknown) {
  if (isApiError(value) && value.code === 'MOCK_ONLY') {
    mockNotice.value = '当前为前端演示模式，定义分支功能需连接静态本体后端接口后使用。';
    clearError();
    return;
  }
  error.value = value instanceof Error ? value.message : String(value);
  errorDetails.value = isApiError(value) ? validationDetails(value.details) : [];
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
  mockNotice.value = '';
  if (!api.isReal()) {
    catalog.value = [];
    branches.value = [];
    total.value = 0;
    loading.value = false;
    mockNotice.value = '当前为前端演示模式，定义分支功能需连接静态本体后端接口后使用。';
    return;
  }
  try {
    const [metadata, list] = await Promise.all([
      api.get<{ items: CatalogItem[] }>('/delivery/catalog'),
      api.get<{ items: Branch[]; total: number }>('/delivery/branches', {
        query: { page: page.value, size: size.value },
      }),
    ]);
    if (generation !== epoch) return;
    catalog.value = metadata.items;
    branches.value = list.items;
    total.value = list.total;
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
    createOpen.value = false;
    branch.value = undefined;
    selected.value = [];
    void load();
  },
  { immediate: true },
);
watch([page, size], () => {
  if (api.isReal()) void load();
});

function openCreate() {
  name.value = '';
  selected.value = [];
  clearError();
  createOpen.value = true;
}
function chooseBranch(item: Branch) {
  clearError();
  branch.value = item;
  branchKey.value = Object.keys(item.base)[0] || '';
  draft.value = copy(item.changes[branchKey.value] || item.base[branchKey.value]?.draft);
  compare.value = undefined;
  choices.value = {};
}
watch(branchKey, () => {
  draft.value = branch.value
    ? copy(branch.value.changes[branchKey.value] || branch.value.base[branchKey.value]?.draft)
    : undefined;
});
watch(
  draft,
  () => {
    compare.value = undefined;
  },
  { deep: true },
);

async function createBranch() {
  await run(async () => {
    const item = await api.post<Branch>('/delivery/branches', {
      name: name.value,
      keys: selected.value,
    });
    createOpen.value = false;
    await load();
    chooseBranch(item);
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
    message.success('已保存到分支');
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
    message.success('已合并到当前本体');
  });
}
</script>

<template>
  <div v-if="!branch" class="rb-panel">
    <div class="rb-toolbar">
      <div class="rb-title-wrap">
        <span class="t-16 fw-600 c-1">定义分支</span>
        <span class="t-12 c-3">分支修改独立保存，合并前对比基线、分支与当前主线。</span>
      </div>
      <div class="rb-tools">
        <a-button :loading="loading" @click="load">刷新</a-button>
        <a-button type="primary" :disabled="readonly || !api.isReal()" @click="openCreate">创建分支</a-button>
      </div>
    </div>

    <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="rb-alert" />
    <DeliveryError v-else-if="!createOpen && !branch && error" :message="error" :details="errorDetails" class="rb-alert" @close="clearError" />

    <div class="rb-table paged-scroll">
      <a-table
        row-key="id"
        size="middle"
        :data-source="branches"
        :loading="loading"
        :pagination="false"
        :columns="[
          { title: '分支名称', dataIndex: 'name', key: 'name' },
          { title: '状态', key: 'state', width: 140 },
          { title: '操作', key: 'open', width: 140 },
        ]"
        :locale="{ emptyText: mockNotice ? '前端演示模式下暂无远程分支数据' : '暂无定义分支' }"
      >
        <template #bodyCell="{ column, record }">
          <a-tag v-if="column.key === 'state'" :color="record.state === 'merged' ? 'green' : 'blue'">
            {{ record.state === 'merged' ? '已合并' : '编辑中' }}
          </a-tag>
          <button v-else-if="column.key === 'open'" type="button" class="ui-text-btn" @click="chooseBranch(record)">
            打开分支
          </button>
        </template>
      </a-table>
    </div>

    <div class="rb-footer">
      <AppPagination v-model:page="page" v-model:size="size" :total="total" :empty="false" unit="个分支" />
    </div>
  </div>

  <a-modal
    :open="createOpen"
    title="创建定义分支"
    :width="'min(540px, 94vw)'"
    :body-style="{ maxHeight: '72vh', overflowY: 'auto' }"
    :closable="!busy"
    :mask-closable="false"
    :keyboard="!busy"
    :cancel-button-props="{ disabled: busy }"
    :confirm-loading="busy"
    :ok-button-props="{ disabled: !name.trim() || !selected.length || readonly }"
    @ok="createBranch"
    @cancel="!busy && (createOpen = false)"
  >
    <DeliveryError v-if="error" :message="error" :details="errorDetails" class="rb-mb" @close="clearError" />
    <a-form layout="vertical" :disabled="busy">
      <a-form-item label="分支名称" required>
        <a-input v-model:value="name" :maxlength="120" placeholder="例如 feat-member-metrics" />
      </a-form-item>
      <a-form-item label="包含定义" required>
        <a-select
          v-model:value="selected"
          mode="multiple"
          show-search
          :options="options"
          option-filter-prop="label"
          :max-tag-count="6"
          placeholder="选择纳入分支的定义"
        />
      </a-form-item>
    </a-form>
  </a-modal>

  <SubPage
    v-if="branch"
    :readonly="true"
    :title="branch ? `定义分支 · ${branch.name}` : '定义分支'"
    back-label="定义分支"
    @back="!busy && (branch = undefined)"
  >
    <div class="rb-sub-wrap">
      <DeliveryError v-if="error" :message="error" :details="errorDetails" class="rb-mb" @close="clearError" />
      <div v-if="branch" class="rb-layout">
      <a-select
        v-model:value="branchKey"
        :options="Object.keys(branch.base).map((key) => ({ value: key, label: key }))"
      />
      <a-alert v-if="branch.state === 'merged'" message="分支已合并" type="success" show-icon />
      <DefinitionValueEditor
        v-if="draft"
        v-model="draft"
        :disabled="readonly || branch.state === 'merged' || busy"
      />
      <a-space v-if="branch.state !== 'merged'">
        <a-button :disabled="readonly || busy" @click="saveBranch">保存分支修改</a-button>
        <a-button :disabled="readonly || busy" @click="compareBranch">比较主线</a-button>
        <a-button
          type="primary"
          :disabled="readonly || busy || !compare || compare.conflicts.length > 0"
          @click="mergeBranch"
        >
          合并到主线
        </a-button>
      </a-space>
      <template v-if="compare">
        <div class="t-16 fw-600 c-1">合并差异</div>
        <template v-for="(change, key) in compare.changes" :key="String(key)">
          <div v-if="change.fields.length" class="rb-diff-card">
            <div class="t-14 fw-600 c-1">{{ key }}</div>
            <div v-for="field in change.fields" :key="field" class="rb-diff-row">
              <span class="t-14 c-2">{{ field }}</span>
              <div>
                <div class="t-12 c-3 rb-diff-label">当前主线</div>
                <DefinitionValueEditor :model-value="change.current.draft[field]" disabled />
              </div>
              <div>
                <div class="t-12 c-3 rb-diff-label">合并结果</div>
                <DefinitionValueEditor :model-value="change.draft[field]" disabled />
              </div>
            </div>
          </div>
        </template>
        <div v-for="conflict in compare.conflicts" :key="conflict.key + conflict.field" class="rb-diff-card">
          <div class="t-14 fw-600 c-1">{{ conflict.key }} · {{ conflict.field }}</div>
          <div class="rb-conflict-values">
            <div>
              <div class="t-12 c-3 rb-diff-label">当前主线</div>
              <DefinitionValueEditor :model-value="conflict.theirs" disabled />
            </div>
            <div>
              <div class="t-12 c-3 rb-diff-label">分支修改</div>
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
            @change="setChoice(conflict.key, conflict.field, $event)"
          />
        </div>
        <a-button v-if="compare.conflicts.length" @click="compareBranch">应用冲突选择并重新比较</a-button>
      </template>
    </div>
    </div>
  </SubPage>
</template>

<style scoped>
.rb-panel { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.rb-toolbar { flex: none; padding: 14px 20px; display: flex; align-items: center; justify-content: space-between; gap: 16px; border-bottom: var(--border); flex-wrap: wrap; }
.rb-title-wrap { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
.rb-tools { display: flex; align-items: center; gap: 10px; }
.rb-alert { flex: none; margin: 14px 20px 0; }
.rb-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; padding: 0 20px; }
.rb-footer { flex: none; padding: 10px 20px; border-top: var(--border); }
.rb-mb { margin-bottom: 12px; }
.rb-layout { display: grid; gap: 16px; min-width: 0; }
.rb-diff-card { border: var(--border); border-radius: var(--radius); padding: 14px; display: grid; gap: 10px; }
.rb-conflict-values { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.rb-diff-label { margin-bottom: 6px; }
.rb-diff-row { display: grid; grid-template-columns: 120px minmax(0, 1fr) minmax(0, 1fr); gap: 12px; border-top: var(--border); padding-top: 12px; }
.rb-sub-wrap { padding: var(--detail-body-padding); }
@media (max-width: 900px) {
  .rb-conflict-values, .rb-diff-row { grid-template-columns: minmax(0, 1fr); }
}
</style>
