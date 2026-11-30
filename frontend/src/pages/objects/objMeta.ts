/**
 * 对象元数据适配层（backend/docs/backend/generic-object-explorer.md）：对象搜索 / 对象详情 / 工作台只认这里的形状，
 * 不在页面里写死某个行业的对象、字段、筛选项。
 *
 * 真模式类型列表、元数据和属性只读静态 API，错误直接抛出；显式 mock 模式才读本地定义。
 * - 类型列表：静态 GET /object-types（已发布、未隐藏，完整分页）
 * - 元数据：静态 GET /object-types/{id}/meta + /properties（完整分页）
 * - 分面：静态 GET /object-types/{id}/facets → 调用方兜底（真接口用 qa 搜索结果里的过渡分面，演示用 objRows 本地算）
 * - 关系读已加载的静态定义；真模式未接入动作候选返回 []，建议问句和指标仅取后台返回。
 *
 * 默认标志 [推断]，与后台 explore_api.flags 一致：主键和标题可搜索；enum / boolean / 时间和非主键的维度字符串可筛选；
 * 数值和时间可排序。listed / visibility / format / unit 静态还没有，默认规则见 metaFromProps。
 */
import { apiClient, currentApiContext, isBackendDown, type PageResult } from '@/api/http';
import { loadStatic } from '@/api/static';
import { LINK_OBJECTS, LINKS, type Cardinality } from '@/mock/links';
import { OBJECT_PROPS, objectMeta, type ObjProp } from '@/mock/objectProps';
import { ACTION_TYPES } from '@/mock/actionEvent';
import { METRICS } from '@/mock/metrics';
import { fmtInt, fmtMoney } from '@/mock/format';
import { formatDateTime } from '@/utils/dateTime';

const staticApi = apiClient('static');
const objectApi = apiClient('qa');
const realMetadata = () => objectApi.isReal() || staticApi.isReal();

export type Visibility = 'prominent' | 'normal' | 'hidden';
export interface PropMeta {
  key: string; name: string; dataType: string; group: string; desc: string;
  searchable: boolean; filterable: boolean; sortable: boolean; listed: boolean; order: number; visibility: Visibility;
  /** money（两位小数千分位）/ int / number / date / datetime / text */
  format: string; unit: string; pk: boolean; title: boolean; sensitive: boolean;
}
export interface TypeBrief { id: string; name: string; group: string }
export interface MetricVariantMeta { code: string; label: string; default?: boolean }
export interface MetricMeta { id: string; name: string; unit: string | null; variants: MetricVariantMeta[] }
export interface TypeMeta extends TypeBrief {
  titleProp: string; pkProp: string; properties: PropMeta[]; sampleQuestions: string[];
  /** 相关指标（静态 meta.metrics；mock 兜底按指标维度推 [推断]）；variants 给工作台口径 */
  metrics: MetricMeta[]; kwPlaceholder?: string; hasData?: boolean; scopeQuestions?: string[];
}
export type FacetMeta =
  | { key: string; kind: 'enum'; values: { value: string; count: number }[] }
  | { key: string; kind: 'range'; min: string | number | null; max: string | number | null };
export type FilterVal = string[] | { min?: string | number | null; max?: string | number | null };
export type Filters = Record<string, FilterVal>;

const NUMERIC = new Set(['decimal', 'integer', 'int']);
const TIME = new Set(['date', 'timestamp']);
export const isNumeric = (p: PropMeta) => NUMERIC.has(p.dataType);
/** 长文本（static long_text）：详情页单独成区，不进列表默认列、不筛选/排序（generic-object-explorer.md §3） */
export const isLongText = (p: PropMeta) => p.dataType === 'long_text';
export const isRange = (p: PropMeta) => NUMERIC.has(p.dataType) || TIME.has(p.dataType);
/** 列表里默认最多几列（标题列之外）[推断] */
const MAX_LISTED = 7;

/** ObjProp（静态 /properties 或 mock）→ PropMeta，默认标志 [推断] */
export function metaFromProps(props: ObjProp[]): PropMeta[] {
  const out = props.map((p, i): PropMeta => {
    const dt = p.type;
    const unit = /单位[:：]\s*([^\s，。；,;）)]+)/.exec(p.desc ?? '')?.[1] ?? '';
    const hidden = p.group === '其他' && !p.pk && !p.title;
    return {
      key: p.api, name: p.name, dataType: dt, group: p.group || '其他', desc: p.desc ?? '',
      searchable: !!(p.pk || p.title),
      filterable: dt === 'enum' || dt === 'boolean' || TIME.has(dt) || (dt === 'string' && !!p.dim && !p.pk),
      sortable: NUMERIC.has(dt) || TIME.has(dt),
      listed: false, order: i, visibility: p.pk || p.title ? 'prominent' : hidden ? 'hidden' : 'normal',
      format: dt === 'decimal' ? (unit === '元' ? 'money' : 'number') : dt === 'integer' ? 'int' : dt === 'date' ? 'date' : dt === 'timestamp' ? 'datetime' : 'text',
      unit, pk: !!p.pk, title: !!p.title, sensitive: !!p.sensitive,
    };
  });
  // 默认列 [推断]：主键 + 最多 3 个枚举/布尔 + 2 个数值 + 1 个时间，余下用维度字符串补到 MAX_LISTED
  const cand = out.filter((p) => p.visibility !== 'hidden' && !p.sensitive && !p.title && p.dataType !== 'json' && p.dataType !== 'long_text');
  const quota: [(p: PropMeta) => boolean, number][] = [
    [(p) => p.pk, 1], [(p) => p.dataType === 'enum' || p.dataType === 'boolean', 3], [isNumeric, 2],
    [(p) => TIME.has(p.dataType), 1], [(p) => p.filterable, MAX_LISTED],
  ];
  const picked = new Set<PropMeta>();
  quota.forEach(([ok, n]) => cand.filter((p) => ok(p) && !picked.has(p)).slice(0, n).forEach((p) => { if (picked.size < MAX_LISTED) picked.add(p); }));
  picked.forEach((p) => { p.listed = true; });
  return out;
}

function withTitle(t: TypeBrief, props: PropMeta[], sample: string[], extra: Partial<TypeMeta> = {}): TypeMeta {
  const pk = extra.pkProp || props.find((p) => p.pk)?.key || props[0]?.key || 'id';
  const title = extra.titleProp || props.find((p) => p.title)?.key || pk;
  return { ...extra, metrics: extra.metrics ?? (realMetadata() ? [] : mockMetrics(t)), ...t, properties: props, titleProp: title, pkProp: pk, sampleQuestions: sample };
}
/** mock 兜底：维度里包含本类型的已发布指标 [推断]，没有口径变体 */
const mockMetrics = (t: TypeBrief): MetricMeta[] =>
  METRICS.filter((m) => m.status === '已发布' && m.dims.includes(t.name)).map((m) => ({ id: m.id, name: m.name, unit: m.unit, variants: [] }));

const mockTypes = (): TypeBrief[] => LINK_OBJECTS.filter((o) => !o.draft).map(({ id, name, group }) => ({ id, name, group }));
const sampleOf = (t: TypeBrief) => objectMeta(t.id, t.name, t.group).qs.map((q) => q.q);

export function metaContextKey(): string {
  const { ontologyId, demoAs, previewAs, ver } = currentApiContext();
  return JSON.stringify([staticApi.isReal(), objectApi.isReal(), ontologyId, demoAs, previewAs, ver]);
}
function contextOptions() {
  const { ontologyId, demoAs, previewAs, ver } = currentApiContext();
  const headers: Record<string, string> = { 'X-Demo-As': demoAs ?? '', 'X-Ontology-Id': ontologyId ?? '' };
  return { readonlyParams: false, query: { previewAs, ver }, headers };
}
/** 已发布、未隐藏的对象类型（按分组顺序保持接口给的顺序）。静态 hidden 标志还没有，[推断] 全部视为不隐藏 */
export async function readPublishedTypes(): Promise<TypeBrief[]> {
  if (!realMetadata()) return mockTypes();
  const opts = contextOptions();
  const api = objectApi.isReal() ? objectApi : staticApi;
  const rows: (TypeBrief & { status?: string; hidden?: boolean })[] = [];
  for (let page = 1; ; page++) {
    const r = await api.get<PageResult<TypeBrief & { status?: string; hidden?: boolean }>>('/object-types', { ...opts, query: { ...opts.query, page, size: 200 } });
    rows.push(...r.items);
    if (!r.items.length || typeof r.total !== 'number' || rows.length >= r.total) break;
  }
  return rows.filter((t) => (!t.status || t.status === '已发布') && !t.hidden).map(({ id, name, group }) => ({ id, name, group }));
}

const typesCache = new Map<string, Promise<TypeBrief[]>>();
export function listTypes(): Promise<TypeBrief[]> {
  const key = metaContextKey();
  if (!typesCache.has(key)) {
    typesCache.set(key, readPublishedTypes().catch((e) => { typesCache.delete(key); throw e; }));
  }
  return typesCache.get(key)!;
}
export const groupTypes = (ts: TypeBrief[]) => {
  const g = new Map<string, TypeBrief[]>();
  ts.forEach((t) => g.set(t.group, [...(g.get(t.group) ?? []), t]));
  return [...g].map(([label, items]) => ({ label, options: items.map((t) => ({ value: t.id, label: t.name })) }));
};

const metaCache = new Map<string, Promise<TypeMeta | null>>();
/** 某类型的元数据；类型不存在返回 null */
export function loadMeta(id: string, withLinks = true): Promise<TypeMeta | null> {
  const key = JSON.stringify([metaContextKey(), id, withLinks]);
  const opts = contextOptions();
  if (!metaCache.has(key)) {
    metaCache.set(key, (async () => {
      const t = (await listTypes()).find((x) => x.id === id);
      if (!t) return null;
      // 真实关系加载失败同样阻止展示，避免把旧缓存当成当前定义。
      if (withLinks && !objectApi.isReal()) await loadStatic(['links']);
      if (realMetadata()) {
        type RawMeta = { titleProp: string | null; pkProp?: string | null; kwPlaceholder?: string; hasData?: boolean; properties: (Partial<PropMeta> & { key: string })[]; sampleQuestions?: (string | null)[]; scopeQuestions?: string[]; metrics?: MetricMeta[] };
        const api = objectApi.isReal() ? objectApi : staticApi;
        const [m, sp] = await Promise.all([api.get<RawMeta>(`/object-types/${encodeURIComponent(id)}/meta`, opts), objectApi.isReal() ? Promise.resolve([] as ObjProp[]) : staticProps(id, opts)]);
        const base = new Map(metaFromProps(sp).map((p) => [p.key, p]));
        const props = m.properties.map((p, i) => {
          const b = base.get(p.key) ?? metaFromProps([{ api: p.key, name: p.name ?? p.key, type: p.dataType ?? 'string', group: '其他', source: '', desc: '' }])[0];
          const q = Object.fromEntries(Object.entries(p).filter(([, v]) => v !== null && v !== undefined)) as Partial<PropMeta>;
          return { ...b, order: i, ...q, pk: b.pk || p.key === m.pkProp, title: b.title || p.key === m.titleProp } as PropMeta;
        });
        const qs = (m.sampleQuestions ?? []).filter((x): x is string => !!x);
        return withTitle(t, props.sort((a, b) => a.order - b.order), qs, {
          titleProp: m.titleProp ?? undefined, pkProp: m.pkProp ?? undefined, kwPlaceholder: m.kwPlaceholder, hasData: m.hasData,
          scopeQuestions: m.scopeQuestions ?? [],
          metrics: (m.metrics ?? []).map((x) => ({ ...x, variants: x.variants ?? [] })),
        });
      }
      return withTitle(t, metaFromProps(OBJECT_PROPS[id] ?? []), sampleOf(t));
    })().catch((e) => { metaCache.delete(key); throw e; }));
  }
  return metaCache.get(key)!;
}
/** 完整属性表补充分组/说明/敏感标志；失败不能用默认标记掩盖。 */
async function staticProps(id: string, opts: ReturnType<typeof contextOptions>): Promise<ObjProp[]> {
  const rows: ObjProp[] = [];
  for (let page = 1; ; page++) {
    const r = await staticApi.get<PageResult<ObjProp>>(`/object-types/${encodeURIComponent(id)}/properties`, { ...opts, query: { ...opts.query, page, size: 200 } });
    rows.push(...r.items);
    if (!r.items.length || typeof r.total !== 'number' || rows.length >= r.total) return rows;
  }
}

/** 静态 /facets（按其他已选筛选联动，不带关键词）；仅后台不可达时返回 null，业务错误交给页面提示 */
export async function loadStaticFacets(id: string, filters: Filters): Promise<FacetMeta[] | null> {
  if (!staticApi.isReal()) return null;
  try {
    const r = await staticApi.get<(FacetMeta & { hasData?: boolean; order?: number })[]>(`/object-types/${encodeURIComponent(id)}/facets`, { query: Object.keys(filters).length ? { filters: JSON.stringify(filters) } : {} });
    return r.filter((f) => f.hasData !== false).sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
  } catch (e) { if (isBackendDown(e)) return null; throw e; }
}

/** 从本类型出发的关系（已发布）：label 用本侧看到的名字（正向 name / 反向 reverse） */
export interface LinkMeta { id: string; label: string; other: string; thisProp: string; otherProp: string; many: boolean }
export function linksOf(id: string): LinkMeta[] {
  const many = (c: Cardinality, fwd: boolean) => (fwd ? c === '1 : N' || c === 'N : M' : c === 'N : 1' || c === 'N : M');
  return LINKS.filter((l) => l.status === '已发布' && !l.via && (l.from === id || l.to === id)).map((l) => l.from === id
    ? { id: l.id, label: l.name, other: l.to, thisProp: l.fromProp, otherProp: l.toProp, many: many(l.card, true) }
    : { id: l.id, label: l.reverse, other: l.from, thisProp: l.toProp, otherProp: l.fromProp, many: many(l.card, false) });
}
/** 作用对象是本类型的已发布动作（target_kind / target 名称匹配） */
export function actionsOf(t: TypeBrief) {
  if (staticApi.isReal()) return [];
  return ACTION_TYPES.filter((a) => a.status === '已发布' && (a.targetKind === t.id || a.target === t.name))
    .map((a) => ({ id: a.id, name: a.name, desc: a.desc, approval: a.approval }));
}
/** 相关指标（只给名称、单位和口径变体，不编造数值） */
export const metricsOf = (t: TypeMeta): MetricMeta[] => t.metrics;

/** 按属性格式显示值 */
export function fmtVal(p: PropMeta | undefined, v: unknown): string {
  if (v === null || v === undefined || v === '') return '--';
  if (typeof v === 'boolean') return v ? '是' : '否';
  if (!p) return String(v);
  if (p.format === 'money' && typeof v === 'number') return fmtMoney(v);
  if (p.format === 'int' && typeof v === 'number') return fmtInt(v);
  if (p.format === 'date') return formatDateTime(v).replace(/^(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2}$/, '$1');
  if (p.format === 'datetime' || p.dataType === 'timestamp') return formatDateTime(v);
  return String(v);
}
const AUTO_PROP_TOKENS: Record<string, string> = {
  po: '采购单', so: '销售单', pr: '请购单', wo: '工单', asn: '发货通知', grn: '收货单', sku: '商品编码',
  order: '订单', line: '行', item: '明细', id: '编号', code: '编码', no: '单号', num: '编号', seq: '序号',
  name: '名称', title: '标题', label: '标签', status: '状态', state: '状态', phase: '阶段',
  type: '类型', kind: '类别', category: '分类', group: '分组', level: '等级', severity: '严重度', priority: '优先级',
  qty: '数量', quantity: '数量', count: '数量', ordered: '订购', received: '已收', delivered: '已交',
  open: '未结', pending: '待处理', overdue: '逾期', delay: '延期', days: '天数',
  amount: '金额', price: '单价', cost: '成本', tax: '税额', rate: '比率', score: '评分', total: '合计', unit: '单位', currency: '币种',
  date: '日期', time: '时间', at: '时间', promised: '承诺交期', due: '到期', expected: '预计', actual: '实际',
  created: '创建', updated: '更新', closed: '关闭', submitted: '提交', approved: '审批',
  supplier: '供应商', vendor: '供应商', customer: '客户', material: '物料', product: '商品', part: '物料',
  warehouse: '仓库', store: '门店', plant: '工厂', region: '区域', city: '城市', dept: '部门',
  buyer: '采购员', owner: '负责人', manager: '负责人', assignee: '处理人', creator: '创建人', operator: '操作人',
  contact: '联系人', phone: '电话', mobile: '手机', email: '邮箱', address: '地址',
  followup: '跟进', expedite: '催办', ticket: '工单', alert: '告警',
  memo: '备忘', note: '备注', remark: '备注', reason: '原因', content: '内容', summary: '摘要',
  desc: '说明', description: '说明', source: '来源', target: '目标', ref: '关联单号',
  idem: '幂等', key: '键', submit: '提交', retry: '重试',
  version: '版本', active: '启用', is: '是否',
};
const AUTO_PROP_COMPOUNDS: Record<string, string> = {
  promised_date: '承诺交货日期',
  due_date: '到期日期',
  created_at: '创建时间',
  updated_at: '更新时间',
  closed_at: '关闭时间',
  po_line_id: '采购订单行号',
  po_no: '采购订单号',
  idem_key: '幂等键',
  submit_count: '提交次数',
  retry_count: '重试次数',
};
export function humanizePropName(apiKey: string, rawName: string): string {
  const raw = (rawName || '').trim();
  if (raw && /[\u4e00-\u9fff]/.test(raw)) return raw;
  const parts = (apiKey || '').replace(/-/g, '_').split('_').map((s) => s.toLowerCase()).filter(Boolean);
  if (!parts.length) return raw || apiKey;
  const defaultEn = parts.map((s) => s[0].toUpperCase() + s.slice(1)).join(' ');
  if (raw && raw.toLowerCase() !== defaultEn.toLowerCase() && raw.toLowerCase() !== apiKey.toLowerCase()) return raw;
  if (!parts.every((s) => s in AUTO_PROP_TOKENS)) return raw || apiKey;
  const joined = parts.join('_');
  return AUTO_PROP_COMPOUNDS[joined] ?? parts.map((s) => AUTO_PROP_TOKENS[s]).join('');
}
/** 列 / 字段标题：自动汉化无注释导入字段，并带单位（元 / ㎡ …） */
export const propLabel = (p: PropMeta) => {
  const label = humanizePropName(p.key, p.name);
  return p.unit && !label.includes(p.unit) ? `${label}（${p.unit}）` : label;
};
