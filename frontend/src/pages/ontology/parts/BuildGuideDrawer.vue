<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { apiClient, currentApiContext, isApiError, type RequestOptions } from '@/api/http';
import { isStaticReal } from '@/api/static';
import { getDatasourceMeta } from '@/api/datasources';
import type { CurrentVersionDto } from '@/api/releases';
import { metricStatus, objectStatus, sourceStatus, syncStatus, type GuideStatus, type GuidePage, type GuideObject, type GuideSource, type GuideReadiness, type GuideSync } from './buildGuideState';

const open = defineModel<boolean>('open', { default: false });
const router = useRouter();
interface Step { title: string; purpose: string; paths: { label: string; path: string; currentOnly?: boolean }[]; state: string; detail: string }
const definitions: Omit<Step, 'state' | 'detail'>[] = [
  { title: '数据连接', purpose: '登记只读连接，手动测试连通性并查看可内省的库表。', paths: [{ label: '连接与库表', path: '/build/data/connections', currentOnly: true }] },
  { title: '对象映射与读取授权', purpose: '从真实表导入主子对象与关系，或补全手工对象的主键、来源列；在连接库表配置读取授权。', paths: [{ label: '对象定义与映射', path: '/build/ontology/object-types' }, { label: '库表读取授权', path: '/build/data/connections?tab=tables', currentOnly: true }, { label: '对象关系', path: '/build/ontology/link-types' }] },
  { title: '同步与读取就绪', purpose: 'Elasticsearch 按授权直接读取；已支持的同步来源完成镜像或 CDC，本地表配置受控绑定。核对实际对象读取。', paths: [{ label: '同步诊断与读取检查', path: '/build/data/connections?tab=sync', currentOnly: true }] },
  { title: '指标、维度与知识', purpose: '维度关联真实属性，知识解释业务含义；指标口径的保存、执行映射检查和真实计算结果分别核对。', paths: [{ label: '指标口径', path: '/build/ontology/metrics' }, { label: '维度与字典', path: '/build/ontology/dimensions' }, { label: '业务知识', path: '/build/ontology/glossary' }] },
  { title: '函数（可选）', purpose: '登记纯计算函数；远程函数选择获准的计算目标。', paths: [{ label: '函数', path: '/build/ontology/functions', currentOnly: true }] },
  { title: '动作、外部接口与事件（可选）', purpose: '动作绑定目标与参数；外部系统配置目录、映射及动作授权，事件配置载荷和真实订阅通道。', paths: [{ label: '动作类型', path: '/build/ontology/action-types' }, { label: '外部系统与接口', path: '/build/data/external', currentOnly: true }, { label: '事件类型', path: '/build/ontology/event-types' }] },
  { title: '规则与生命周期（可选）', purpose: '明确触发、条件、执行身份和状态迁移；保存定义不代表已经触发或执行。', paths: [{ label: '规则', path: '/build/ontology/rules', currentOnly: true }, { label: '对象生命周期', path: '/build/ontology/object-types?tab=lifecycle' }] },
  { title: '智能助手验证', purpose: '先验证对象明细、关系与已知聚合，再核对维度说法和知识依据；按需确认一个新动作并跟踪同一执行记录。', paths: [{ label: '进入智能助手', path: '/use/qa/workbench', currentOnly: true }, { label: '动作执行记录', path: '/use/ops/actions?tab=records', currentOnly: true }] },
  { title: '完整本体快照', purpose: '定义保存后立即生效；正式发布对完整本体校验并记录快照，用于历史只读核对。', paths: [{ label: '校验与正式发布', path: '/build/ontology/releases' }] },
];
const steps = ref<Step[]>(definitions.map(s => ({ ...s, state: '未加载', detail: '' })));
const loading = ref(false), syncLoading = ref(false), sources = ref<GuideSource[]>([]), sourceTotal = ref(0), sourceId = ref<string>();
const historical = computed(() => !!currentApiContext().ver);
const ctxKey = () => JSON.stringify(currentApiContext());
let seq = 0, syncSeq = 0, request: AbortController | undefined, syncRequest: AbortController | undefined;
const historyRuntime = (): GuideStatus => ({ state: '历史不评估运行', detail: '所选快照不提供此项历史运行证据；没有读取当前连接、函数或运行状态。请返回当前工作版本后验证。' });
const errorStatus = (error: unknown): GuideStatus => ({ state: isApiError(error) && error.status === 403 ? '无权限' : '未能检查', detail: error instanceof Error ? error.message : String(error) });
function options(signal: AbortSignal): RequestOptions {
  const ctx = currentApiContext();
  return { signal, readonlyParams: false, query: { ver: ctx.ver, previewAs: ctx.previewAs }, headers: { 'X-Ontology-Id': ctx.ontologyId ?? '' } };
}
async function loadSync() {
  const my = ++syncSeq, key = ctxKey(), id = sourceId.value;
  syncRequest?.abort(); syncLoading.value = false;
  if (!open.value || !isStaticReal() || historical.value) return;
  if (!id) { Object.assign(steps.value[2], { state: '待选择连接', detail: '先登记数据连接，再选择连接查看其前20个外部同步对象。未检查不代表可读。' }); return; }
  const source = sources.value.find(row => row.id === id);
  steps.value[2].paths = source?.type === 'Elasticsearch' ? [{ label: '索引读取授权', path: '/build/data/connections?tab=tables', currentOnly: true }] : definitions[2].paths;
  if (source?.type === 'Elasticsearch') {
    Object.assign(steps.value[2], { state: '原生读取 · 待验证', detail: '在索引中配置对象映射与字段读取授权，随后到智能助手验证直接读取；无需建立镜像或启用 CDC。' });
    return;
  }
  if (source?.type && !['MySQL', '达梦 DM8'].includes(source.type)) {
    Object.assign(steps.value[2], { state: '需核对本地绑定', detail: `所选连接类型为 ${source.type}，这里不调用 MySQL/达梦外部镜像诊断。本应用 PostgreSQL 表须在库表读取授权中配置受控绑定；其他来源需先落地受支持的镜像。完成后到智能助手验证真实读取。` });
    return;
  }
  syncRequest = new AbortController(); syncLoading.value = true;
  Object.assign(steps.value[2], { state: '检查元数据中', detail: '仅读取所选连接当前页的绑定与镜像元数据。' });
  try {
    const readOptions = options(syncRequest.signal);
    const data = await apiClient('data').get<GuidePage<GuideSync>>(`/datasources/${encodeURIComponent(id)}/sync-status`, { ...readOptions, query: { ...readOptions.query, page: 1, size: 20 } });
    if (my === syncSeq && key === ctxKey() && open.value && id === sourceId.value) Object.assign(steps.value[2], syncStatus(data));
  } catch (error) { if (my === syncSeq && key === ctxKey() && open.value && (error as Error)?.name !== 'AbortError') Object.assign(steps.value[2], errorStatus(error)); }
  finally { if (my === syncSeq) syncLoading.value = false; }
}
async function load() {
  const my = ++seq, key = ctxKey();
  request?.abort(); syncRequest?.abort(); ++syncSeq; syncLoading.value = false;
  steps.value = definitions.map(s => ({ ...s, state: isStaticReal() ? '加载中' : '演示模式', detail: isStaticReal() ? '' : '此模式不检查真实接口。' }));
  sources.value = []; sourceTotal.value = 0;
  if (!open.value || !isStaticReal()) { loading.value = false; return; }
  request = new AbortController(); const readOptions = options(request.signal), history = historical.value;
  loading.value = true;
  const page = <T,>(module: 'static' | 'action' | 'dynamic' | 'data' | 'integration', path: string, size = 1) => apiClient(module).get<GuidePage<T>>(path, { ...readOptions, query: { ...readOptions.query, page: 1, size } });
  const registered = (n: number, text: string, next: string): GuideStatus => ({ state: n ? '已登记 · 待验证' : '按需配置', detail: `${n} ${text}；${next}` });
  const results = await Promise.allSettled([
    history ? Promise.resolve(historyRuntime()) : Promise.all([page<GuideSource>('data', '/datasources', 20), getDatasourceMeta()]).then(([data, metadata]) => { if (my === seq && key === ctxKey() && open.value) { sources.value = data.items.filter(source=>metadata.types.some(type=>type===source.type)); sourceTotal.value = data.total; } return sourceStatus(data); }),
    page<GuideObject>('static', '/object-types', 20).then(data => objectStatus(data)),
    Promise.resolve(history ? historyRuntime() : { state: '待选择连接', detail: '连接元数据加载后选择连接；不会自动探测源或启动同步。' }),
    Promise.all([page<{ id: string }>('static', '/metrics', 20), page('static', '/dimensions'), page('static', '/knowledge')]).then(async ([metrics, dims, knowledge]) => {
      const readiness = !history && metrics.items.length ? await apiClient('static').get<GuideReadiness>('/metrics/trial-readiness', { ...readOptions, query: { ...readOptions.query, ids: metrics.items.map(m => m.id).join(',') } }) : undefined;
      const result = metricStatus(metrics, readiness);
      return { ...result, state: history ? '历史定义 · 未验运行' : result.state, detail: `${result.detail} ${dims.total} 个维度/码表、${knowledge.total} 条知识；请核对真实属性来源、取值与说法。${history ? '未借当前映射检查历史指标。' : ''}` };
    }),
    history ? Promise.resolve(historyRuntime()) : page('static', '/functions').then(data => registered(data.total, '个函数', '到函数页核对固定版本和真实测试结果；本步骤不调用函数。')),
    Promise.all([page('action', '/action-types'), page('action', '/event-types'), history ? Promise.resolve(null) : page('integration', '/ext-systems')]).then(([actions, events, systems]) => ({ state: history ? '历史定义 · 未验通道' : '待验证执行通道', detail: `${actions.total} 个动作、${events.total} 个事件${systems ? `、${systems.total} 个外部系统` : ''}；${history ? '未借当前外部系统或投递状态。' : '目录数量不代表目标可写或订阅通道可投递；请核对对象绑定、外部目录、固定版本授权及一次新执行的最终回执。'}` })),
    history ? Promise.resolve(historyRuntime()) : page('dynamic', '/rules').then(data => registered(data.total, '条规则', '在规则页核对触发和启用状态，生命周期在对象页核对。未运行规则，不把定义数量当作命中证据。')),
    Promise.resolve({ state: history ? '历史不执行' : '需人工验证', detail: history ? '历史快照只读；返回当前工作版本后进行真实问数或动作验证。' : '引导不读取或运行会话。请用已知数据核对对象数量、关联和指标结果；知识回答需显示登记依据，动作以同一run最终状态和回执为准。' }),
    history ? Promise.resolve({ state: '正式历史快照', detail: `正在查看 ${currentApiContext().ver}；保存修订和当前运行状态不会作为此快照的通过证据。` }) : apiClient('versioning').get<CurrentVersionDto>('/releases/current', readOptions).then(data => ({ state: data.formalCurrent || data.formalRelease ? '有正式快照' : '尚未正式发布', detail: `工作修订 ${data.current ?? '尚无保存修订'}；最近正式发布 ${data.formalCurrent ?? data.formalRelease?.ver ?? '无'}。保存立即生效；如需完整快照，在发布页检查完整本体后正式发布。` })),
  ]);
  if (my !== seq || key !== ctxKey() || !open.value) return;
  results.forEach((result, i) => Object.assign(steps.value[i], result.status === 'fulfilled' ? result.value : errorStatus(result.reason)));
  if (!history) { if (!sources.value.some(source => source.id === sourceId.value)) sourceId.value = sources.value[0]?.id; void loadSync(); }
  loading.value = false;
}
watch(() => [open.value, ctxKey()], () => { void load(); });
watch(sourceId, () => { if (!loading.value) void loadSync(); }, { flush: 'sync' });
onBeforeUnmount(() => { ++seq; ++syncSeq; request?.abort(); syncRequest?.abort(); });
function go(path: string) {
  const ctx = currentApiContext(); open.value = false;
  const [pathname, query] = path.split('?');
  void router.push({ path: pathname, query: { ...Object.fromEntries(new URLSearchParams(query ?? '')), ontology: ctx.ontologyId ?? undefined, ver: ctx.ver || undefined, ...(pathname === '/build/data/connections' && sourceId.value ? { ds: sourceId.value } : {}) } });
}
</script>

<template>
  <a-drawer v-model:open="open" title="构建引导" :width="'min(760px, 100vw)'">
    <a-alert type="info" :message="historical ? '当前查看正式历史快照，只读。运行步骤不借用当前状态。' : '定义保存后立即生效；正式发布记录完整本体快照。下方区分登记、元数据检查与真实业务验证。'" show-icon />
    <a-spin :spinning="loading"><ol class="build-steps"><li v-for="(step, i) in steps" :key="step.title">
      <div class="build-step-head"><span class="t-16 fw-600">{{ i + 1 }}. {{ step.title }}</span><a-tag>{{ step.state }}</a-tag></div>
      <p class="t-14 c-2">{{ step.purpose }}</p>
      <div v-if="i === 2 && !historical && sources.length" class="build-source"><label for="build-guide-source" class="t-12 c-3">已加载 {{ sources.length }} 项可用连接，登记总数 {{ sourceTotal }} 项；选择后仅检查其前20个外部同步对象</label><a-select id="build-guide-source" v-model:value="sourceId" :options="sources.map(source => ({ value: source.id, label: source.name }))" :loading="syncLoading" :disabled="loading" /></div>
      <p class="t-12 c-3" role="status">{{ step.detail }}</p>
      <a-space wrap><a-button v-for="link in step.paths" :key="link.path" size="small" :disabled="historical && !!link.currentOnly" @click="go(link.path)">{{ link.label }}</a-button></a-space>
    </li></ol></a-spin>
    <template #footer><a-button :loading="loading || syncLoading" @click="load">刷新登记与元数据</a-button></template>
  </a-drawer>
</template>

<style scoped>
.build-steps { list-style: none; padding: 0; margin: 16px 0 0; }
.build-steps li { padding: 16px 0; border-bottom: 1px solid var(--g5); }
.build-step-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; }
.build-step-head .ant-tag { flex-shrink: 0; margin: 0; }
.build-steps p { margin: 8px 0; line-height: 1.6; overflow-wrap: anywhere; }
.build-source { display: grid; gap: 8px; margin: 12px 0; }
.build-source .ant-select { width: 100%; }
</style>
