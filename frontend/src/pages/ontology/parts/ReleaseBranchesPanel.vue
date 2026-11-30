<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import FormModal from '@/components/layout/FormModal.vue';
import DefinitionValueEditor from '@/components/DefinitionValueEditor.vue';
import DeliveryError from '@/components/DeliveryError.vue';
import ReleaseGatePanel from './ReleaseGatePanel.vue';
import { validationDetails } from '@/api/deliveryErrors';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import type { BranchReleaseReview } from '@/api/static';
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
const route = useRoute();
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
const compare = ref<Comparison & { choices: BranchReleaseReview['choices'] }>();
const choices = ref<BranchReleaseReview['choices']>({});
const mergeGate = ref<InstanceType<typeof ReleaseGatePanel> | null>(null);
function setChoice(key: string, field: string, value: unknown) {
  if (value === 'ours' || value === 'theirs') {
    choices.value[key] = { ...choices.value[key], [field]: value };
  }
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
const savedDraft = computed(() => branch.value?.changes[branchKey.value] || branch.value?.base[branchKey.value]?.draft);
const draftDirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(savedDraft.value));
const gateReview = computed<BranchReleaseReview | undefined>(() => {
  const current = branch.value, reviewed = compare.value;
  if (readonly.value || current?.state !== 'open' || !reviewed || reviewed.conflicts.length || draftDirty.value) return;
  return { branchId: current.id, lockVersion: current.lockVersion, choices: reviewed.choices, reviewDigest: reviewed.reviewDigest };
});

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
    compare.value = undefined;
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
watch([scope,()=>route.query.gateBranch],async([,id],_,invalidate)=>{
  if(typeof id!=='string' || !api.isReal())return;
  const controller=new AbortController();invalidate(()=>controller.abort());
  try{
    const item=await api.get<Branch>('/delivery/branches/'+encodeURIComponent(id),{signal:controller.signal});
    if(controller.signal.aborted)return;
    chooseBranch(item);
    if(item.state==='open' && !readonly.value)await compareBranch();
  }catch(e){if(!controller.signal.aborted)showError(e);}
},{immediate:true});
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
  if (!branch.value || readonly.value || !draftDirty.value) return;
  const current = branch.value, key = scope(), target = branchKey.value;
  await run(async () => {
    const saved = await api.put<Branch>(`/delivery/branches/${current.id}`, {
      lockVersion: current.lockVersion,
      key: target,
      patch: draft.value,
    });
    if (key !== scope() || branch.value !== current) return;
    branch.value = saved;
    draft.value = copy(savedDraft.value);
    compare.value = undefined;
    await load();
    message.success('已保存到分支');
  });
}
async function compareBranch() {
  if (!branch.value || readonly.value || draftDirty.value) return;
  const current = branch.value, key = scope(), reviewedChoices = copy(choices.value);
  compare.value = undefined;
  await run(async () => {
    const result = await api.post<Comparison>(`/delivery/branches/${current.id}/compare`, {
      lockVersion: current.lockVersion,
      choices: reviewedChoices,
    });
    if (key === scope() && branch.value === current) compare.value = { ...result, choices: reviewedChoices };
  });
}
async function mergeBranch() {
  const reviewed = gateReview.value;
  if (!reviewed || !mergeGate.value?.canProceed) return;
  const key = scope();
  await run(async () => {
    const { branchId, ...body } = reviewed;
    let merged: Branch;
    try {
      merged = await api.post<Branch>(`/delivery/branches/${branchId}/merge`, body);
    } catch (e) {
      if (key === scope() && isApiError(e) && e.status === 409) void mergeGate.value?.refresh();
      throw e;
    }
    if (key !== scope() || branch.value?.id !== branchId) return;
    branch.value = merged;
    compare.value = undefined;
    await load();
    message.success('已合并到当前本体');
  });
}
async function deleteBranch(item: Branch) {
  if (readonly.value || item.state === 'merged') return;
  const key = scope();
  await run(async () => {
    await api.delete(`/delivery/branches/${item.id}`, {
      query: { lockVersion: item.lockVersion },
    });
    if (key !== scope()) return;
    if (branch.value?.id === item.id) {
      branch.value = undefined;
      compare.value = undefined;
    }
    await load();
    message.success(`已删除分支「${item.name}」`);
  });
}

const canCreate = computed(() => !readonly.value && api.isReal());
const columns = [
  { title: '分支名称', dataIndex: 'name', key: 'name', ellipsis: true },
  { title: '状态', key: 'state', width: 140 },
  { title: '操作', key: 'open', width: 160 },
];
defineExpose({ loading, canCreate, load, openCreate });
</script>

<template>
  <div class="rb-panel">
    <a-alert v-if="mockNotice" type="info" show-icon :message="mockNotice" class="rb-alert" />
    <DeliveryError v-else-if="!createOpen && !branch && error" :message="error" :details="errorDetails" class="rb-alert" @close="clearError" />

    <div class="rb-table paged-scroll">
      <a-table
        row-key="id"
        size="small"
        table-layout="fixed"
        :data-source="branches"
        :loading="loading"
        :pagination="false"
        :columns="columns"
        :locale="{ emptyText: mockNotice ? '前端演示模式下暂无远程分支数据' : '暂无定义分支' }"
      >
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'name'" class="rb-name" :title="record.name">{{ record.name }}</span>
          <a-badge
            v-else-if="column.key === 'state'"
            :status="record.state === 'merged' ? 'success' : 'processing'"
            :text="record.state === 'merged' ? '已合并' : '编辑中'"
          />
          <a-space v-else-if="column.key === 'open'" :size="12">
            <a-button
              type="link"
              size="small"
              class="rb-action-btn"
              @click="chooseBranch(record)"
            >
              打开分支
            </a-button>
            <a-popconfirm
              v-if="!readonly && record.state !== 'merged'"
              title="确认删除该未合并分支？分支内未合并修改将丢失。"
              ok-text="确认删除"
              cancel-text="取消"
              @confirm="deleteBranch(record)"
            >
              <a-button
                type="link"
                danger
                size="small"
                class="rb-action-btn"
                :disabled="busy"
              >
                删除
              </a-button>
            </a-popconfirm>
          </a-space>
        </template>
      </a-table>
    </div>

    <footer class="rb-footer">
      <AppPagination v-model:page="page" v-model:size="size" :total="total" :empty="false" unit="个分支" />
    </footer>
  </div>

  <a-modal
    :open="createOpen"
    centered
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

  <FormModal
    :open="!!branch"
    size="wide"
    :readonly="true"
    :saving="busy"
    :title="branch ? `定义分支 · ${branch.name}` : '定义分支'"
    @cancel="!busy && (branch = undefined)"
  >
    <div class="rb-modal-wrap">
      <DeliveryError v-if="error" :message="error" :details="errorDetails" class="rb-mb" @close="clearError" />
      <div v-if="branch" class="rb-layout">
      <a-select
        v-model:value="branchKey"
        :disabled="busy"
        :options="Object.keys(branch.base).map((key) => ({ value: key, label: key }))"
      />
      <a-alert v-if="branch.state === 'merged'" message="分支已合并" type="success" show-icon />
      <DefinitionValueEditor
        v-if="draft"
        v-model="draft"
        :disabled="readonly || branch.state === 'merged' || busy"
      />
      <a-space v-if="branch.state !== 'merged'">
        <a-button :disabled="readonly || busy || !draftDirty" @click="saveBranch">保存分支修改</a-button>
        <a-button :disabled="readonly || busy || draftDirty" @click="compareBranch">比较主线</a-button>
        <a-button
          type="primary"
          :disabled="busy || !gateReview || !mergeGate?.canProceed"
          @click="mergeBranch"
        >
          合并到主线
        </a-button>
      </a-space>
      <ReleaseGatePanel v-if="gateReview" :key="gateReview.reviewDigest" ref="mergeGate" :branch="gateReview" :disabled="busy" />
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
            :disabled="readonly || busy"
            placeholder="选择保留哪一方"
            :options="[
              { value: 'ours', label: '保留分支修改' },
              { value: 'theirs', label: '保留当前主线' },
            ]"
            @change="setChoice(conflict.key, conflict.field, $event)"
          />
        </div>
        <a-button v-if="compare.conflicts.length" :disabled="readonly || busy" @click="compareBranch">应用冲突选择并重新比较</a-button>
      </template>
    </div>
    </div>
  </FormModal>
</template>

<style scoped>
.rb-panel { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.rb-alert { flex: none; margin: 12px 24px 0; }
.rb-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.rb-table :deep(.ant-table-thead > tr > th) { padding: 10px 16px; }
.rb-table :deep(.ant-table-tbody > tr > td) { padding: 11px 16px; font-size: var(--font-body); }
.rb-table :deep(.ant-table-thead > tr > th:first-child),
.rb-table :deep(.ant-table-tbody > tr > td:first-child) { padding-left: 24px; }
.rb-table :deep(.ant-table-thead > tr > th:last-child),
.rb-table :deep(.ant-table-tbody > tr > td:last-child) { padding-right: 24px; }
.rb-name { color: var(--text-1); font-weight: 500; }
.rb-action-btn { padding: 0; height: auto; font-size: var(--font-body); line-height: inherit; }
.rb-footer { flex: none; padding: 6px 24px; border-top: 1px solid var(--divider-subtle); }
.rb-mb { margin-bottom: 12px; }
.rb-modal-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.rb-layout { display: grid; gap: 16px; min-width: 0; }
.rb-diff-card { border: 1px solid var(--divider-subtle); border-radius: var(--radius); padding: 14px; display: grid; gap: 10px; background: var(--surface-subtle); }
.rb-conflict-values { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.rb-diff-label { margin-bottom: 6px; }
.rb-diff-row { display: grid; grid-template-columns: 120px minmax(0, 1fr) minmax(0, 1fr); gap: 12px; border-top: 1px solid var(--divider-subtle); padding-top: 12px; }
@media (max-width: 900px) {
  .rb-alert { margin: 12px 16px 0; }
  .rb-table :deep(.ant-table-thead > tr > th:first-child),
  .rb-table :deep(.ant-table-tbody > tr > td:first-child) { padding-left: 16px; }
  .rb-table :deep(.ant-table-thead > tr > th:last-child),
  .rb-table :deep(.ant-table-tbody > tr > td:last-child) { padding-right: 16px; }
  .rb-footer { padding: 6px 16px; }
  .rb-conflict-values, .rb-diff-row { grid-template-columns: minmax(0, 1fr); }
}
</style>
