<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import AppPagination from '@/components/AppPagination.vue';
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { DEFAULT_PAGE_SIZE } from '@/composables/useAdaptivePageSize';
import { useReadonly } from '@/composables/useReadonly';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { isReal } from '@/api/config';
import { paginate } from '@/mock';
import { FUNCTIONS, FN_PENDING, fnSignature, type OntFunction } from '@/mock/functions';
import { createDefinitionCode, functionCodeName } from '@/utils/definitionCode';
import { typeLabel } from '@/utils/typeLabels';
import RealFunctions from './RealFunctions.vue';

const realMode = isReal('static');
const route = useRoute();
const router = useRouter();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const { readonly, reason } = useReadonly();

// 本页新建与编辑叠加在示例数据上
const createdFns = ref<OntFunction[]>([]);
const patches = ref<Record<string, Partial<OntFunction>>>({});
const fns = computed(() => [...createdFns.value, ...FUNCTIONS].map((f) => ({ ...f, ...patches.value[f.id] })));

// 第 1 级目录筛选与分页
const kw = ref('');
const statusF = ref<string>('全部');
const listRows = computed(() => fns.value.filter((f) =>
  (statusF.value === '全部' || f.status === statusF.value)
  && (!kw.value || `${f.name} ${f.title}`.toLowerCase().includes(kw.value.trim().toLowerCase()))));
const LSIZE = ref(DEFAULT_PAGE_SIZE);
const lpage = ref(1);
watch([kw, statusF, LSIZE], () => { lpage.value = 1; });
const listPaged = computed(() => paginate(listRows.value, { page: lpage.value, size: LSIZE.value }));

// 三级导航状态：默认目录页，不自动重定向选中首项
const selected = computed(() => q('fn'));
const fn = computed(() => fns.value.find((f) => f.id === selected.value));
const isNew = computed(() => q('form') === 'new');
const formOpen = computed(() => q('form') === 'edit' || isNew.value);
const debugOpen = computed(() => !!selected.value && (q('sub') === 'debug' || q('tab') === 'test'));
const tab = computed({
  get: () => (['io', 'references'].includes(q('tab')) ? q('tab') : 'def'),
  set: (v: string) => setQuery({ tab: v === 'def' ? undefined : v }),
});

const pending = computed(() => (fn.value ? FN_PENDING[fn.value.id] : undefined));
const statusTone = (status?: string): StatusTone => (status === '已发布' ? 'normal' : status === '草稿' ? 'draft' : 'warning');
const bump = (v: string) => { const p = v.replace(/^v/, '').split('.').map(Number); p[2] += 1; return `v${p.join('.')}`; };
const nowStr = '2026-10-25 16:58';

function updateFunction(target: OntFunction, extra: Partial<OntFunction>) {
  patches.value[target.id] = { ...patches.value[target.id], ...extra, version: bump(target.version), updatedAt: nowStr };
}

// 第 3 级 B：测试运行
const testInput = ref('');
const testOut = ref<{ text: string; ms: number; at: string } | null>(null);
const runCount = ref(0);
const running = ref(false);
function resetTest() {
  if (!fn.value) { testInput.value = '{}'; testOut.value = null; return; }
  testInput.value = JSON.stringify(fn.value.sampleIn, null, 2);
  testOut.value = null;
}
watch(() => fn.value?.id, () => { resetTest(); }, { immediate: true });

function runTest() {
  if (!fn.value) return;
  try { JSON.parse(testInput.value); } catch { message.error('输入不是合法的 JSON'); return; }
  const currentFn = fn.value;
  running.value = true;
  setTimeout(() => {
    running.value = false;
    runCount.value += 1;
    const base = Math.max(3, currentFn.avgMs || 26);
    const now = new Date();
    const hh = (n: number) => String(n).padStart(2, '0');
    testOut.value = {
      text: JSON.stringify(currentFn.sampleOut, null, 2),
      ms: Math.round(base * (0.8 + ((runCount.value * 37) % 40) / 100)),
      at: `${hh(now.getHours())}:${hh(now.getMinutes())}:${hh(now.getSeconds())}`,
    };
  }, 400);
}

// 第 3 级 A：新建 / 编辑子界面（保存直接生效，不弹二次确认弹窗）
interface Form { name: string; title: string; desc: string; timeoutS: number; code: string }
const form = reactive<Form>({ name: '', title: '', desc: '', timeoutS: 5, code: '' });
const formInit = ref('');
const formDirty = computed(() => formOpen.value && JSON.stringify(form) !== formInit.value);
const guard = useUnsavedGuard(formDirty);
watch([formOpen, isNew, () => fn.value?.id], () => {
  if (!formOpen.value) return;
  if (isNew.value) {
    Object.assign(form, { name: createDefinitionCode('fn'), title: '', desc: '', timeoutS: 5, code: '' });
  } else if (fn.value) {
    Object.assign(form, { name: fn.value.name, title: fn.value.title, desc: fn.value.desc, timeoutS: fn.value.timeoutS, code: fn.value.code });
  }
  formInit.value = JSON.stringify(form);
}, { immediate: true });

const closeForm = async () => {
  if (formDirty.value && !(await confirmDiscard())) return;
  await setQuery({ form: undefined });
};
watch(() => form.code, code => {
  const name = functionCodeName(code);
  if (isNew.value && name) form.name = name;
});

function save() {
  if (readonly.value) return;
  if (!form.title.trim()) { message.warning('请填写中文名'); return; }
  if (isNew.value) {
    if (!form.name.trim()) { message.warning('请填写调用标识'); return; }
    const newId = `FN-CUSTOM-${Date.now().toString(36).toUpperCase()}`;
    createdFns.value.unshift({
      id: newId,
      name: form.name.trim(),
      title: form.title.trim(),
      runtime: 'Python 3.11',
      version: 'v0.1.0',
      status: '草稿',
      owner: '当前用户',
      updatedAt: nowStr,
      timeoutS: form.timeoutS,
      desc: form.desc.trim(),
      inputs: [],
      output: { name: 'result', type: 'json', desc: '返回值' },
      usedBy: [],
      sampleIn: {},
      sampleOut: {},
      avgMs: 0,
      calls7d: 0,
      code: form.code,
    });
    formInit.value = JSON.stringify(form);
    void setQuery({ fn: newId, form: undefined, tab: undefined, sub: undefined });
    message.success(`已新建函数：${form.title.trim()}`);
    return;
  }
  if (!fn.value) return;
  updateFunction(fn.value, { title: form.title, desc: form.desc, timeoutS: form.timeoutS, code: form.code });
  formInit.value = JSON.stringify(form);
  void setQuery({ form: undefined });
  message.success('函数修改已保存');
}

const select = (id: string) => guard(() => setQuery({ fn: id, form: undefined, tab: undefined, sub: undefined }));
const toCatalog = () => guard(() => setQuery({ fn: undefined, form: undefined, tab: undefined, sub: undefined }));

const catalogColumns = [
  { title: '函数名称', key: 'title', ellipsis: true },
  { title: '运行环境', dataIndex: 'runtime', width: 150 },
  { title: '返回值类型', key: 'output', width: 160 },
  { title: '被引用', key: 'usedBy', width: 110, align: 'right' as const },
  { title: '状态', key: 'status', width: 120 },
];
const customCatalogRow = (record: OntFunction) => ({ onClick: () => select(record.id), class: 'fn-click-row' });

const headerFacts = computed(() => fn.value ? [
  ['运行环境', fn.value.runtime],
  ['超时', `${fn.value.timeoutS} 秒`],
  ['近 7 天调用', `${fn.value.calls7d.toLocaleString('zh-CN')} 次`],
  ['平均耗时', fn.value.avgMs ? `${fn.value.avgMs} ms` : '—'],
  ['版本', fn.value.version],
  ['更新时间', fn.value.updatedAt],
] : []);

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'def', label: '定义' },
  { key: 'io', label: '输入输出', count: fn.value?.inputs.length || undefined },
  { key: 'references', label: '引用', count: fn.value?.usedBy.length || undefined },
]);

const inputColumns = [
  { title: '参数名', dataIndex: 'name', width: 140 },
  { title: '类型', key: 'type', width: 220 },
  { title: '说明', dataIndex: 'desc' },
];
const refColumns = [
  { title: '引用方类型', dataIndex: 'kind', width: 120 },
  { title: '名称', dataIndex: 'name' },
];

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'copy', label: '复制调用标识', disabled: !fn.value?.name },
]);
async function copyIdentifier() {
  if (!fn.value?.name) return;
  try {
    await navigator.clipboard?.writeText(fn.value.name);
    message.success('已复制调用标识');
  } catch {
    message.info(`调用标识：${fn.value.name}`);
  }
}
function onMoreSelect(key: string) {
  if (key === 'copy') void copyIdentifier();
}
</script>

<template>
  <RealFunctions v-if="realMode" />
  <template v-else>
    <!-- 第 3 级 A：新建 / 编辑函数子界面 -->
    <SubPage v-if="formOpen" :title="isNew ? '新建函数' : `编辑函数 · ${fn?.title || fn?.name || selected}`"
      :back-label="isNew ? '返回函数列表' : '返回函数详情'" :dirty="formDirty" :can-save="!readonly && formDirty"
      :readonly="readonly" @back="closeForm" @cancel="closeForm" @save="save">
      <div class="fn-sub-wrap">
        <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
        <a-form layout="vertical" :model="form" :disabled="readonly" class="fn-form">
          <section class="fn-sub-section">
            <h3 class="fn-h3">基本信息</h3>
            <div class="fn-form-grid">
              <a-form-item label="中文名" required><a-input v-model:value="form.title" :maxlength="120" /></a-form-item>
              <a-form-item label="超时（秒）"><a-input-number v-model:value="form.timeoutS" :min="1" :max="60" /></a-form-item>
              <a-form-item label="说明" class="fn-form-wide"><a-textarea v-model:value="form.desc" :rows="2" /></a-form-item>
            </div>
            <Disclosure title="调用标识（高级）">
              <template #extra><span class="num">{{ form.name || '自动生成' }}</span></template>
              <a-form-item label="调用标识" class="fn-code-item">
                <DefinitionCodeInput v-model:value="form.name" :disabled="readonly || !isNew" />
              </a-form-item>
            </Disclosure>
          </section>

          <section class="fn-sub-section">
            <h3 class="fn-h3">代码实现</h3>
            <a-form-item label="函数代码"><a-textarea v-model:value="form.code" :rows="12" class="num" /></a-form-item>
            <p class="fn-muted">{{ isNew ? '新建后为草稿，测试通过并发布后才能被引用。' : '保存后更新函数定义。' }}</p>
          </section>
        </a-form>
      </div>
    </SubPage>

    <!-- 第 1 级：函数目录页 -->
    <CatalogPage v-else-if="!selected" title="函数">
      <template #filters>
        <a-select v-model:value="statusF" class="fn-sel" :options="['全部', '已发布', '草稿', '已停用'].map((v) => ({ value: v, label: v === '全部' ? '全部状态' : v }))" />
        <a-input-search v-model:value="kw" placeholder="搜索函数名称..." allow-clear class="fn-search-input" />
      </template>
      <template #actions>
        <a-tooltip :title="reason">
          <a-button type="primary" :disabled="readonly" @click="guard(() => setQuery({ form: 'new' }))">新建函数</a-button>
        </a-tooltip>
      </template>

      <a-table :columns="catalogColumns" :data-source="listPaged.items" :pagination="false" row-key="id" size="middle"
        :custom-row="customCatalogRow">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'title'"><span class="fn-row-title">{{ record.title || record.name }}</span></template>
          <template v-else-if="column.key === 'output'"><span>{{ record.output?.objType ? `对象 · ${record.output.objType}` : typeLabel(record.output?.type) }}</span></template>
          <template v-else-if="column.key === 'usedBy'"><span class="c-2">{{ record.usedBy.length ? `${record.usedBy.length} 处` : '未使用' }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(record.status)" :text="record.status" /></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="lpage" v-model:size="LSIZE" :total="listRows.length" unit="个" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 3 级 B：代码与调试子界面 -->
    <SubPage v-else-if="debugOpen" :title="`代码与调试 · ${fn?.title || fn?.name || selected}`" back-label="返回函数详情" readonly
      @back="setQuery({ sub: undefined, tab: undefined })">
      <div class="fn-debug-page">
        <a-empty v-if="!fn" description="未找到该函数" />
        <div v-else class="fn-debug-split">
          <section class="fn-debug-col">
            <div class="fn-sub-head">
              <h3 class="fn-h3">函数代码</h3>
              <a-button size="small" :disabled="readonly" @click="setQuery({ sub: undefined, tab: undefined, form: 'edit' })">编辑代码</a-button>
            </div>
            <pre class="fn-pre num">{{ fn.code || '—' }}</pre>
          </section>

          <section class="fn-debug-col">
            <div class="fn-sub-head">
              <h3 class="fn-h3">测试运行</h3>
              <div class="fn-test-actions">
                <a-button type="link" size="small" @click="resetTest">恢复示例</a-button>
                <a-button type="primary" :loading="running" @click="runTest">运行测试</a-button>
              </div>
            </div>
            <a-textarea v-model:value="testInput" class="fn-ta num" :rows="10" />
            <div class="fn-muted">在测试环境运行，不写入任何数据</div>

            <div class="fn-result-box">
              <div class="fn-sub-head">
                <span class="fn-result-title">{{ testOut ? '本次运行结果' : '示例输出' }}</span>
                <span v-if="testOut" class="fn-muted num">成功 · {{ testOut.ms }} ms · {{ testOut.at }}</span>
                <span v-else class="fn-muted">尚未运行</span>
              </div>
              <pre class="fn-pre fn-out num">{{ testOut ? testOut.text : JSON.stringify(fn.sampleOut, null, 2) }}</pre>
            </div>
          </section>
        </div>
      </div>
    </SubPage>

    <!-- 第 2 级：函数详情页 -->
    <DetailPage v-else v-model:tab="tab" :title="fn?.title || fn?.name || selected" back-label="函数" :tabs="detailTabs" @back="toCatalog">
      <template v-if="fn" #status>
        <span v-if="fn.desc" class="fn-title-desc" :title="fn.desc">{{ fn.desc }}</span>
        <StatusDot :tone="statusTone(fn.status)" :text="fn.status" />
      </template>

      <template v-if="fn" #actions>
        <a-button @click="setQuery({ sub: 'debug', tab: undefined })">代码与调试</a-button>
        <a-tooltip :title="reason">
          <a-button type="primary" :disabled="readonly" @click="setQuery({ form: 'edit' })">编辑函数</a-button>
        </a-tooltip>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="fn" #meta>
        <div v-if="pending" class="fn-pending">变更中：<router-link :to="{ path: '/build/ontology/releases', query: { cr: pending.cr } }">{{ pending.cr }}</router-link> · {{ pending.note }}</div>
        <div class="fn-fact-bar">
          <span v-for="[label, value] in headerFacts" :key="label" class="fn-fact-item">
            <span class="fn-fact-label">{{ label }}：</span><span class="fn-fact-val" :title="value">{{ value }}</span>
          </span>
        </div>
      </template>

      <a-empty v-if="!fn" description="未找到该函数" class="fn-empty" />
      <template v-else>
        <div v-if="tab === 'def'" class="fn-detail-pane">
          <section class="fn-sub-section">
            <h3 class="fn-h3">运行配置</h3>
            <dl class="fn-facts">
              <div><dt>运行环境</dt><dd>{{ fn.runtime }}</dd></div>
              <div><dt>超时</dt><dd class="num">{{ fn.timeoutS }} 秒</dd></div>
              <div><dt>平均耗时</dt><dd class="num">{{ fn.avgMs ? `${fn.avgMs} ms` : '—' }}</dd></div>
              <div><dt>近 7 天调用</dt><dd class="num">{{ fn.calls7d.toLocaleString('zh-CN') }} 次</dd></div>
            </dl>
          </section>

          <section class="fn-sub-section">
            <div class="fn-sub-head">
              <h3 class="fn-h3">代码</h3>
              <a-button @click="setQuery({ sub: 'debug', tab: undefined })">代码与调试</a-button>
            </div>
            <pre class="fn-pre num">{{ fn.code || '—' }}</pre>
          </section>

          <Disclosure title="开发者信息">
            <dl class="fn-facts">
              <div>
                <dt>调用标识</dt>
                <dd class="fn-code-cell"><code class="num">{{ fn.name }}</code><button type="button" class="ui-text-btn" @click="copyIdentifier()">复制</button></dd>
              </div>
              <div>
                <dt>调用签名</dt>
                <dd class="fn-code-cell"><code class="num">{{ fnSignature(fn) }}</code></dd>
              </div>
            </dl>
          </Disclosure>
        </div>

        <div v-else-if="tab === 'io'" class="fn-detail-pane">
          <section class="fn-sub-section">
            <h3 class="fn-h3">输入参数</h3>
            <a-table size="middle" row-key="name" :pagination="false" :data-source="fn.inputs" :columns="inputColumns" :locale="{ emptyText: '无需输入参数' }">
              <template #bodyCell="{ column, record }">
                <span v-if="column.key === 'type'">{{ record.objType ? `对象 · ${record.objType}` : typeLabel(record.type) }}</span>
              </template>
            </a-table>
          </section>

          <section class="fn-sub-section">
            <h3 class="fn-h3">返回值</h3>
            <dl class="fn-facts">
              <div><dt>返回类型</dt><dd>{{ fn.output.objType ? `对象 · ${fn.output.objType}` : typeLabel(fn.output.type) }}</dd></div>
              <div><dt>说明</dt><dd>{{ fn.output.desc || '—' }}</dd></div>
            </dl>
          </section>
        </div>

        <div v-else-if="tab === 'references'" class="fn-tab-pane">
          <a-table size="middle" row-key="name" :pagination="false" :data-source="fn.usedBy" :columns="refColumns" :locale="{ emptyText: '没有动作或规则使用这个函数' }" />
        </div>
      </template>
    </DetailPage>
  </template>
</template>

<style scoped>
.fn-sel { width: 130px; }
.fn-search-input { width: 220px; }
.fn-row-title { color: var(--text-1); font-weight: 500; }
:deep(.fn-click-row) { cursor: pointer; }
.fn-title-desc { min-width: 0; max-width: 440px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.fn-pending { margin-bottom: 4px; font-size: var(--font-secondary); color: var(--text-2); }
.fn-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.fn-fact-item { display: inline-flex; align-items: baseline; min-width: 0; max-width: 340px; }
.fn-fact-label { flex: none; color: var(--text-3); }
.fn-fact-val { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fn-empty { padding: 48px 0; }
.fn-tab-pane { flex: 1; min-height: 0; padding: 12px 24px; }
.fn-detail-pane, .fn-sub-wrap, .fn-debug-page { max-width: 1120px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 12px; }
.fn-sub-section { padding: 14px 0 18px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.fn-sub-section:first-child { padding-top: 4px; }
.fn-sub-section:last-child { border-bottom: 0; }
.fn-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.fn-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.fn-muted { color: var(--text-3); margin: 0; font-size: var(--font-secondary); }
.fn-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 24px; }
.fn-form-wide { grid-column: 1 / -1; }
.fn-form :deep(.ant-input-number) { width: 100%; }
.fn-code-item { max-width: 420px; margin-bottom: 0 !important; }
.fn-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.fn-facts > div { display: grid; grid-template-columns: 96px minmax(0, 1fr); gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.fn-facts dt { color: var(--text-3); }
.fn-facts dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fn-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.fn-pre { margin: 0; background: var(--g2); border: var(--border); border-radius: var(--radius); padding: 12px 14px; font-size: var(--font-secondary); white-space: pre-wrap; overflow-wrap: anywhere; overflow: auto; max-height: 360px; line-height: 1.55; }
.fn-debug-split { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 24px; align-items: start; }
.fn-debug-col { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.fn-test-actions { display: flex; align-items: center; gap: 8px; }
.fn-ta { resize: vertical; }
.fn-result-box { display: flex; flex-direction: column; gap: 8px; padding-top: 12px; border-top: 1px solid var(--line-subtle, var(--g4)); }
.fn-result-title { font-weight: 500; color: var(--text-1); }
.fn-out { max-height: 260px; }
@media (max-width: 900px) {
  .fn-title-desc { display: none; }
  .fn-form-grid, .fn-facts, .fn-debug-split { grid-template-columns: minmax(0, 1fr); }
  .fn-detail-pane, .fn-sub-wrap, .fn-debug-page { padding: 12px 16px 24px; }
}
</style>
