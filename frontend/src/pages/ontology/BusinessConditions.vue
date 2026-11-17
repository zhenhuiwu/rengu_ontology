<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { useAuthStore } from '@/stores/auth';
import { useAppStore } from '@/stores/app';
import { currentApiContext } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { formatDateTime } from '@/utils/dateTime';
import * as api from '@/api/conditions';
import * as goals from '@/api/goals';
import GoalResourcePicker from '@/pages/qa/components/GoalResourcePicker.vue';
import ConditionTree from './parts/ConditionTree.vue';
import ConditionFacts from './parts/ConditionFacts.vue';
const maintenanceOpen = ref(false);
const auth = useAuthStore(),
  app = useAppStore(),
  router = useRouter(),
  { readonly } = useReadonly();
const canManage = computed(
  () =>
    (app.workspace?.role === 'owner' || auth.user?.functionPermissions?.rules === 'manage') &&
    ['owner', 'editor'].includes(app.workspace?.role || '') &&
    !readonly.value,
);
const rows = ref<api.BusinessCondition[]>([]),
  next = ref<number | null>(null),
  search = ref(''),
  retired = ref(false),
  busy = ref(false),
  error = ref(''),
  loading = ref(false);
const detailLoading = ref(false);
const selected = ref<api.BusinessCondition | null>(null),
  history = ref<api.Observation[]>([]),
  result = ref<api.ConditionResult | null>(null);
const selectedTab = ref('verify');
const selectedReference = computed(() =>
  selected.value
    ? JSON.stringify({ v: 2, condition: { id: selected.value.id, version: selected.value.publishedVersion } })
    : '',
);
const objects = ref<{ id: string; name: string }[]>([]),
  nextObjects = ref<number | null>(null),
  objectQuery = ref(''),
  objectId = ref<string>();
const editOpen = ref(false),
  editing = ref<api.BusinessCondition | null>(null),
  types = ref<string[]>([]),
  fields = ref<api.Property[]>([]),
  refs = ref<api.BusinessCondition[]>([]),
  refCursor = ref<number | null>(null),
  preparing = ref(false),
  editError = ref(''),
  baseline = ref('');
const blank = (): api.ConditionDefinition => ({
  name: '',
  description: '',
  objectType: '',
  expression: { kind: 'all', children: [{ kind: 'field', op: 'eq', value: '' }] },
  freshnessSeconds: 300,
});
const draft = ref<api.ConditionDefinition>(blank()),
  draftKey = ref('');
const context = () => JSON.stringify([currentApiContext(), auth.user?.code]);
let epoch = 0,
  listSeq = 0,
  detailSeq = 0,
  objectSeq = 0,
  fieldsSeq = 0,
  alive = true;
const fail = (e: unknown) => (e instanceof Error ? e.message : '请求未完成，请刷新核对');
const guard = useUnsavedGuard(
  computed(() => editOpen.value && JSON.stringify([draft.value, types.value]) !== baseline.value),
);
const labels: Record<string, string> = {
  true: '已满足',
  false: '未满足',
  unknown: '无法核验',
  conflict: '证据冲突',
};
async function load(more = false) {
  const seq = ++listSeq,
    revision = epoch;
  loading.value = true;
  error.value = '';
  try {
    const data = await api.list(search.value, more ? next.value || 0 : 0, undefined, retired.value);
    if (alive && seq === listSeq && revision === epoch) {
      rows.value = more ? [...rows.value, ...data.items] : data.items;
      next.value = data.nextAfter;
    }
  } catch (e) {
    if (alive && revision === epoch && seq === listSeq) error.value = fail(e);
  } finally {
    if (seq === listSeq) loading.value = false;
  }
}
async function choose(row: api.BusinessCondition, fromWrite = false) {
  if (busy.value && !fromWrite) return;
  const seq = ++detailSeq;
  objectSeq++;
  selected.value = row;
  selectedTab.value = 'verify';
  result.value = null;
  history.value = [];
  objects.value = [];
  nextObjects.value = null;
  objectId.value = undefined;
  objectQuery.value = '';
  error.value = '';
  detailLoading.value = true;
  try {
    const [log, data] = await Promise.all([api.observations(row.id), api.choices(row.id)]);
    if (seq === detailSeq && alive) {
      history.value = log.items;
      objects.value = data.items;
      nextObjects.value = data.nextPage;
    }
  } catch (e) {
    if (seq === detailSeq) error.value = fail(e);
  } finally {
    if (seq === detailSeq) detailLoading.value = false;
  }
}
async function choices(more = false) {
  if (!selected.value || busy.value) return;
  const row = selected.value;
  const selection = detailSeq;
  const seq = ++objectSeq;
  error.value = '';
  try {
    const data = await api.choices(row.id, objectQuery.value, more ? nextObjects.value || 1 : 1);
    if (alive && seq === objectSeq && selection === detailSeq) {
      objects.value = more ? [...objects.value, ...data.items] : data.items;
      nextObjects.value = data.nextPage;
    }
  } catch (e) {
    if (alive && seq === objectSeq && selection === detailSeq) error.value = fail(e);
  }
}
async function inspect() {
  if (!selected.value || !objectId.value || busy.value) return;
  const row = selected.value,
    revision = epoch;
  const selection = detailSeq;
  const id = objectId.value;
  busy.value = true;
  error.value = '';
  try {
    const value = await api.evaluate(row, id);
    if (alive && revision === epoch && selection === detailSeq) {
      result.value = value;
      const observations = await api.observations(row.id);
      if (alive && revision === epoch && selection === detailSeq) history.value = observations.items;
    }
  } catch (e) {
    if (revision === epoch) error.value = fail(e);
  } finally {
    if (revision === epoch) busy.value = false;
  }
}
async function fieldsForType() {
  const code = types.value[0],
    seq = ++fieldsSeq;
  fields.value = [];
  refs.value = [];
  refCursor.value = null;
  if (!code) {
    preparing.value = false;
    return;
  }
  preparing.value = true;
  editError.value = '';
  try {
    const accumulated: api.Property[] = [];
    let offset: number | null = 0;
    do {
      const page = await goals.definition('objects', code, 'properties', offset);
      if (!alive || seq !== fieldsSeq || !editOpen.value) return;
      accumulated.push(...(page.data as { value: api.Property }[]).map((r) => r.value));
      offset = page.nextOffset as number | null;
    } while (offset !== null);
    const choices = await api.list('', 0, code);
    if (alive && seq === fieldsSeq && editOpen.value) {
      fields.value = accumulated;
      refs.value = choices.items.filter((r) => r.id !== editing.value?.id);
      refCursor.value = choices.nextAfter;
    }
  } catch (e) {
    if (seq === fieldsSeq) editError.value = fail(e);
  } finally {
    if (seq === fieldsSeq) preparing.value = false;
  }
}
async function moreReferences() {
  const seq = fieldsSeq;
  try {
    const data = await api.list('', refCursor.value || 0, types.value[0]);
    if (alive && seq === fieldsSeq && editOpen.value) {
      refs.value.push(...data.items.filter((r) => r.id !== editing.value?.id));
      refCursor.value = data.nextAfter;
    }
  } catch (e) {
    if (alive && seq === fieldsSeq) editError.value = fail(e);
  }
}
function edit(row?: api.BusinessCondition) {
  draftKey.value = crypto.randomUUID();
  editing.value = row || null;
  draft.value = row ? JSON.parse(JSON.stringify(row.draft)) : blank();
  types.value = row ? [row.objectType] : [];
  editError.value = '';
  editOpen.value = true;
  baseline.value = JSON.stringify([draft.value, types.value]);
}
function closeEditor() {
  if (busy.value) return;
  void guard(() => {
    editOpen.value = false;
    fieldsSeq++;
    preparing.value = false;
  });
}
async function save() {
  if (busy.value || preparing.value) return;
  busy.value = true;
  editError.value = '';
  const revision = epoch;
  try {
    const row = await api.save(
      { ...draft.value, objectType: types.value[0] || '', expectedVersion: editing.value?.version },
      editing.value?.id,
      draftKey.value,
    );
    if (revision === epoch && alive) {
      editOpen.value = false;
      await load();
      if (!alive || revision !== epoch) return;
      await choose(row, true);
      message.success('草稿已保存，发布后供其他能力引用');
    }
  } catch (e) {
    if (revision === epoch) editError.value = fail(e);
  } finally {
    if (revision === epoch) busy.value = false;
  }
}
async function control(row: api.BusinessCondition, op: 'publish' | 'enable' | 'disable' | 'delete') {
  if (busy.value) return;
  const revision = epoch;
  busy.value = true;
  error.value = '';
  try {
    const updated = op === 'delete' ? await api.remove(row) : await api.control(row, op);
    if (revision === epoch && alive) {
      await load();
      if (!alive || revision !== epoch) return;
      await choose(updated, true);
      message.success(op === 'publish' ? '已发布新版本；原版本保留' : '状态已更新');
    }
  } catch (e) {
    if (revision === epoch) error.value = fail(e);
  } finally {
    if (revision === epoch) busy.value = false;
  }
}
async function copyReference() {
  if (!selected.value) return;
  try {
    await navigator.clipboard.writeText(
      JSON.stringify({
        v: 2,
        condition: { id: selected.value.id, version: selected.value.publishedVersion },
      }),
    );
    message.success('已复制固定版本引用，可粘贴到动作提交条件或规则表达式');
  } catch {
    error.value = '复制失败，请在详情中查看引用';
  }
}
watch(types, (value, previous) => {
  if (!editing.value && value[0] !== previous?.[0]) draft.value.expression = blank().expression;
  draft.value.objectType = value[0] || '';
  void fieldsForType();
});
watch(objectId, () => {
  result.value = null;
});
watch(retired, () => {
  detailSeq++;
  objectSeq++;
  selected.value = null;
  history.value = [];
  result.value = null;
  detailLoading.value = false;
  void load();
});
watch(
  context,
  () => {
    epoch++;
    maintenanceOpen.value = false;
    listSeq++;
    detailSeq++;
    objectSeq++;
    fieldsSeq++;
    rows.value = [];
    selected.value = null;
    history.value = [];
    result.value = null;
    objects.value = [];
    nextObjects.value = null;
    objectId.value = undefined;
    editOpen.value = false;
    busy.value = false;
    preparing.value = false;
    detailLoading.value = false;
    void load();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  alive = false;
  epoch++;
  listSeq++;
  detailSeq++;
  objectSeq++;
  fieldsSeq++;
});
</script>
<template>
  <a-drawer :open="maintenanceOpen" title="持续事实维护" :width="'min(880px, 100vw)'" :body-style="{ display: 'flex', flexDirection: 'column', minHeight: 0 }" @close="maintenanceOpen = false">
    <ConditionFacts v-if="maintenanceOpen" :condition-id="selected?.id" :disabled="!canManage" />
  </a-drawer>
  <section class="conditions-page">
    <header class="conditions-toolbar">
      <a-space>
        <a-button @click="maintenanceOpen = true">持续维护</a-button>
        <a-button
          @click="
            router.push({
              path: '/build/ontology/rules',
              query: { ontology: currentApiContext().ontologyId },
            })
          "
        >
          规则与自动化
        </a-button>
        <a-button type="primary" :disabled="!canManage || busy" @click="edit()">新建条件</a-button>
      </a-space>
    </header>
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <div class="condition-layout">
      <aside class="panel condition-list" aria-label="业务条件列表">
        <div class="condition-search">
          <a-input-search v-model:value="search" placeholder="搜索业务条件" @search="load()" />
          <a-checkbox v-model:checked="retired">已删除</a-checkbox>
          <a-button size="small" :loading="loading" @click="load()">刷新</a-button>
        </div>
        <div class="condition-options scroll-area">
        <button
          v-for="row in rows"
          :key="row.id"
          class="condition-option"
          :class="{ selected: selected?.id === row.id }"
          :disabled="busy"
          @click="choose(row)"
        >
          <strong>{{ row.name }}</strong>
          <span>
            {{
              row.retired
                ? '已删除'
                : !row.publishedVersion
                  ? '草稿'
                  : row.enabled
                    ? `已发布 · 版本 ${row.publishedVersion}`
                    : '已停用'
            }}
          </span>
        </button>
        <a-empty v-if="!loading && !rows.length" description="尚无业务条件" />
        </div>
        <a-button v-if="next" :loading="loading" @click="load(true)">加载更多条件</a-button>
      </aside>
      <article v-if="selected" class="panel condition-detail">
        <header>
          <div>
            <h3>{{ selected.name }}</h3>
            <p v-if="selected.draft.description">{{ selected.draft.description }}</p>
          </div>
        </header>
        <a-space wrap v-if="canManage && !selected.retired">
          <a-button :type="selected.publishedVersion ? 'primary' : 'default'" :disabled="busy" @click="edit(selected)">编辑草稿</a-button>
          <a-button :type="selected.publishedVersion ? 'default' : 'primary'" :disabled="busy" @click="control(selected, 'publish')">发布版本</a-button>
          <a-button
            v-if="selected.publishedVersion"
            :disabled="busy"
            @click="control(selected, selected.enabled ? 'disable' : 'enable')"
          >
            {{ selected.enabled ? '停用' : '启用' }}
          </a-button>
          <a-popconfirm
            title="删除后停止未来引用，保留原版本与观察记录？"
            @confirm="control(selected, 'delete')"
          >
            <a-button type="text" danger :disabled="busy">删除</a-button>
          </a-popconfirm>
        </a-space>
        <a-tabs v-model:active-key="selectedTab" class="condition-tabs">
        <a-tab-pane key="verify" tab="核验对象">
        <section class="condition-observe">
          <a-input-search
            v-model:value="objectQuery"
            :disabled="busy || detailLoading"
            placeholder="搜索实际对象"
            @search="choices()"
          />
          <a-select
            v-model:value="objectId"
            placeholder="选择需要核验的对象"
            :options="objects.map((o) => ({ value: o.id, label: o.name }))"
            :disabled="busy || detailLoading"
            aria-label="核验对象"
          />
          <a-button v-if="nextObjects" :disabled="busy" @click="choices(true)">加载更多对象</a-button>
          <a-button
            type="primary"
            :loading="busy"
            :disabled="
              !objectId || !selected.enabled || !selected.publishedVersion || selected.retired || readonly
            "
            @click="inspect"
          >
            重新核验
          </a-button>
          <div v-if="result" class="condition-result" role="status">
            <strong>{{ labels[result.truth] }}</strong>
            <span>读取于 {{ formatDateTime(result.observedAt) }}</span>
            <p v-if="result.reason">{{ result.reason }}</p>
            <dl>
              <template v-for="(fact, name) in result.facts" :key="name">
                <dt>{{ fact.label || name }}</dt>
                <dd>
                  {{
                    fact.status === 'unknown'
                      ? fact.reason
                      : typeof fact.value === 'boolean'
                        ? fact.value
                          ? '是'
                          : '否'
                        : fact.value === ''
                          ? '未填写'
                          : (fact.value ?? '空值')
                  }}
                </dd>
              </template>
            </dl>
            <details>
              <summary>推导与来源证据</summary>
              <pre>{{ JSON.stringify(result, null, 2) }}</pre>
            </details>
          </div>
        </section>
        </a-tab-pane>
        <a-tab-pane key="history" tab="观察记录">
        <section>
          <p class="condition-hint">历史记录保留当时依据，当前状态可在核验对象中重新读取。</p>
          <a-empty v-if="!history.length" description="还没有观察记录" />
          <div v-for="row in history" :key="row.id" class="observation">
            <span>{{ formatDateTime(row.observedAt) }} · 当时{{ labels[row.result.truth] }}</span>
            <a-tag :color="row.validity === 'observed' ? 'default' : 'warning'">
              {{
                row.validity === 'invalidated'
                  ? '依赖已变化'
                  : row.validity === 'expired'
                    ? '证据已过期'
                    : '当时观测'
              }}
            </a-tag>
            <p v-if="row.result.objectId">
              核验对象 {{ row.result.objectId }} · 条件版本 {{ row.result.version }}
            </p>
            <p v-if="row.reason">{{ row.reason }}</p>
          </div>
        </section>
        </a-tab-pane>
        <a-tab-pane key="definition" tab="条件定义">
        <a-descriptions :column="1" size="small" class="condition-definition">
          <a-descriptions-item label="适用对象">{{ selected.draft.objectType }}</a-descriptions-item>
          <a-descriptions-item label="已发布版本">{{ selected.publishedVersion || '尚未发布' }}</a-descriptions-item>
          <a-descriptions-item label="证据有效期">{{ selected.draft.freshnessSeconds }} 秒</a-descriptions-item>
        </a-descriptions>
        <a-button v-if="selected.publishedVersion && !selected.retired" @click="copyReference">
          复制固定版本引用
        </a-button>
        <details>
          <summary>定义与引用详情</summary>
          <p>{{ selected.id }} · 已发布版本 {{ selected.publishedVersion }}</p>
          <code v-if="selected.publishedVersion">{{ selectedReference }}</code>
          <pre>{{ JSON.stringify(selected.draft, null, 2) }}</pre>
        </details>
        </a-tab-pane>
        </a-tabs>
      </article>
      <a-empty v-else description="选择条件查看定义与事实证据" />
    </div>
    <a-modal
      :open="editOpen"
      :width="960"
      :title="editing ? '编辑业务条件' : '新建业务条件'"
      ok-text="保存草稿"
      :confirm-loading="busy"
      :mask-closable="false"
      :closable="!busy"
      :ok-button-props="{ disabled: !canManage || preparing || !draft.name.trim() || !types.length }"
      @ok="save"
      @cancel="closeEditor"
    >
      <a-alert v-if="editError" type="error" :message="editError" show-icon />
      <a-form layout="vertical" :disabled="busy">
        <a-form-item label="条件名称" required>
          <a-input v-model:value="draft.name" :maxlength="120" />
        </a-form-item>
        <a-form-item label="业务说明">
          <a-textarea v-model:value="draft.description" :maxlength="2000" />
        </a-form-item>
        <a-form-item label="适用对象类型" required>
          <GoalResourcePicker v-model="types" kind="objects" single :disabled="busy || !!editing" />
        </a-form-item>
        <a-form-item label="满足哪些条件" required>
          <a-spin :spinning="preparing">
            <ConditionTree
              v-model="draft.expression"
              :fields="fields"
              :references="refs"
              :object-type="types[0]"
              :disabled="busy || preparing"
            />
            <a-button v-if="refCursor" type="link" @click="moreReferences">加载更多可引用条件</a-button>
          </a-spin>
        </a-form-item>
        <a-form-item label="证据有效时长（秒）">
          <a-input-number v-model:value="draft.freshnessSeconds" :min="1" :max="86400" :precision="0" />
        </a-form-item>
        <p>保存草稿不会替换已发布版本。引用其他条件时固定版本；缺少事实不会当作条件不成立。</p>
      </a-form>
    </a-modal>
  </section>
</template>
<style scoped>
.conditions-page {
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 12px;
  min-height: 0;
}
.conditions-page header {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: start;
}
.conditions-page .conditions-toolbar { justify-content: flex-end; }
.condition-detail > header > div { min-width: 0; }
.condition-detail > header h3 { overflow-wrap: anywhere; }
.conditions-page h3 {
  margin: 0;
  font-size: var(--font-section);
  font-weight: 500;
}
.conditions-page p {
  color: var(--text-3);
  line-height: 1.7;
}
.condition-layout {
  display: grid;
  grid-template-columns: 264px minmax(0, 1fr);
  gap: 12px;
  flex: 1;
  min-height: 0;
}
.condition-layout aside {
  padding: 12px;
  min-height: 0;
}
.condition-options { flex: 1; margin: 0 -4px; }
.condition-list > .ant-btn { flex: none; margin-top: 10px; }
.condition-tabs { flex: 1; min-height: 0; }
.condition-tabs :deep(.ant-tabs-content-holder) { overflow: auto; min-height: 0; }
.condition-definition { margin: 4px 0 16px; }
.condition-hint { margin: 0 0 12px; font-size: var(--font-caption); }
.condition-detail > header p { margin: 4px 0 0; font-size: var(--font-caption); }
.condition-detail > .ant-space { flex: none; }
.condition-detail > header { flex: none;
}
.condition-search {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  flex: none;
}
.condition-option {
  display: grid;
  gap: 4px;
  text-align: left;
  border: 0;
  background: transparent;
  color: var(--text-1);
  padding: 10px;
  width: 100%;
  border-radius: var(--radius-control);
  cursor: pointer;
}
.condition-option span {
  font-size: var(--font-caption);
  color: var(--text-3);
}
.condition-option.selected {
  background: var(--brand-bg);
}
.condition-option strong { font-size: var(--font-body); font-weight: 500; }
.condition-option:hover { background: var(--surface-subtle); }
.condition-option:focus-visible {
  outline: 2px solid var(--brand);
}
.condition-detail {
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  min-height: 0;
}
.condition-observe {
  display: grid;
  gap: 12px;
}
.condition-observe h4,
.condition-observe p {
  margin: 0;
}
.condition-observe > .ant-btn {
  justify-self: start;
}
.condition-result {
  padding: 14px 16px;
  border: var(--border);
  border-radius: var(--radius);
  display: grid;
  gap: 10px;
  background: var(--surface-subtle);
}
.condition-result dl {
  display: grid;
  grid-template-columns: minmax(120px, 1fr) 2fr;
  gap: 8px;
  margin: 0;
}
.condition-result dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.observation {
  padding: 12px 0;
  border-bottom: var(--border);
}
.observation .ant-tag {
  margin-left: 12px;
}
.conditions-page pre {
  max-height: 360px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: var(--fs-12);
}
.conditions-page summary {
  cursor: pointer;
  color: var(--text-3);
}
@media (max-width: 900px) {
  .condition-layout {
    grid-template-columns: 1fr;
    overflow: auto;
  }
  .condition-layout aside { max-height: 260px; }
  .condition-detail { min-height: 420px; }
  .condition-tabs :deep(.ant-tabs-content-holder) { overflow: visible; }
  .conditions-page header {
    flex-wrap: wrap;
  }
}
</style>
