/**
 * Wave 5 指标体系 API 客户端（匹配 backend/app/modules/static/metric_systems.py）：
 * - /api/ontology/v1/metric-containers（容器 CRUD）
 * - /api/ontology/v1/metric-relations（指标关系 + 公式自动提取）
 * - /api/ontology/v1/metric-container-links（跨容器关联）
 * - /api/qa/v1/metric-systems:evaluate（批量求值 + 权限交集脱敏）
 * - /api/qa/v1/metric-systems:recommend（结构化指标体系推荐）
 */
import { apiClient } from './http';

const ontologyApi = apiClient('static');
const qaApi = apiClient('qa');

export type MetricGraphMode = 'tree' | 'network' | 'container_map';
export type MetricRelationKind =
  | 'decomposes_into'
  | 'drives'
  | 'constrains'
  | 'derived_from'
  | 'decomposes'
  | 'correlates'
  | 'references';
export type MetricPolarity = 'positive' | 'negative' | 'neutral';
export type ContainerLinkKind =
  | 'upstream_supply'
  | 'risk_propagation'
  | 'cost_allocation'
  | 'goal_alignment'
  | 'derived_bridge'
  | 'drives'
  | 'constrains'
  | 'feeds'
  | 'rolls_up'
  | 'custom';

export interface MetricNodeDto {
  drill?: import('./metricsQuery').MetricDrillTarget;
  code: string;
  api?: string;
  name: string;
  group?: string;
  unit?: string;
  version?: string;
  formula?: string;
  value?: number | null;
  prev?: number | null;
  momPct?: number | null;
  tone?: 'success' | 'warning' | 'error' | 'default';
  denied?: boolean;
  access?: 'allowed' | 'denied';
  live?: boolean;
  evaluatedAt?: string | null;
  error?: string | null;
  recommended?: boolean;
  objectType?: string;
  suggestedFormula?: string;
}

export interface MetricRelationDto {
  id?: number;
  code: string;
  from: string;
  to: string;
  relationKind: MetricRelationKind;
  operator?: string;
  polarity?: MetricPolarity;
  weight?: number | null;
  expressionNote?: string;
  autoDerived?: boolean;
  recommended?: boolean;
}

export interface MetricContainerDto {
  id?: number;
  code: string;
  name: string;
  description?: string;
  owner?: string;
  boundObjectTypes?: string[];
  headlineMetricCodes?: string[];
  metricCodes: string[];
  defaultLayout?: 'tree' | 'network';
  position?: Record<string, unknown>;
  status?: string;
  recommended?: boolean;
}

export interface MetricContainerEvalDto extends MetricContainerDto {
  health?: 'success' | 'warning' | 'error' | 'default';
  headlines?: MetricNodeDto[];
  metricCount?: number;
  virtual?: boolean;
}

export interface ContainerBridgeMetricDto {
  fromMetric: string;
  fromMetricName: string;
  toMetric: string;
  toMetricName: string;
  relationKind: MetricRelationKind;
  polarity?: MetricPolarity;
  operator?: string;
}

export interface MetricContainerLinkDto {
  id?: number;
  code: string;
  fromContainer: string;
  toContainer: string;
  linkKind: ContainerLinkKind;
  label?: string;
  description?: string;
  polarity?: MetricPolarity;
  explicit?: boolean;
  recommended?: boolean;
  bridges?: ContainerBridgeMetricDto[];
}

export interface MetricContainersResponse {
  containers: MetricContainerDto[];
  relations: MetricRelationDto[];
  containerLinks: MetricContainerLinkDto[];
}

export interface CreateMetricContainerIn {
  code?: string;
  name: string;
  description?: string;
  owner?: string;
  boundObjectTypes?: string[];
  headlineMetricCodes?: string[];
  metricCodes?: string[];
  defaultLayout?: 'tree' | 'network';
  position?: Record<string, unknown>;
}

export interface CreateMetricRelationIn {
  fromMetricCode: string;
  toMetricCode: string;
  relationKind: 'decomposes_into' | 'drives' | 'constrains' | 'derived_from';
  operator?: string;
  polarity?: MetricPolarity;
  weight?: number | null;
  expressionNote?: string;
}

export interface CreateContainerLinkIn {
  fromContainerCode: string;
  toContainerCode: string;
  linkKind: 'upstream_supply' | 'risk_propagation' | 'cost_allocation' | 'goal_alignment' | 'custom';
  label?: string;
  description?: string;
  polarity?: MetricPolarity;
}

export type MetricEvalPeriod = '7d' | '30d' | 'quarter' | 'all' | string;

export interface UpdateMetricContainerIn {
  name?: string;
  description?: string;
  owner?: string;
  boundObjectTypes?: string[];
  headlineMetricCodes?: string[];
  metricCodes?: string[];
  defaultLayout?: 'tree' | 'network';
  position?: Record<string, unknown>;
}

export interface UpdateMetricRelationIn {
  fromMetricCode?: string;
  toMetricCode?: string;
  relationKind?: 'decomposes_into' | 'drives' | 'constrains' | 'derived_from';
  operator?: string;
  polarity?: MetricPolarity;
  weight?: number | null;
  expressionNote?: string;
}

export interface UpdateContainerLinkIn {
  fromContainerCode?: string;
  toContainerCode?: string;
  linkKind?: 'upstream_supply' | 'risk_propagation' | 'cost_allocation' | 'goal_alignment' | 'custom';
  label?: string;
  description?: string;
  polarity?: MetricPolarity;
}

export interface EvaluateMetricSystemIn {
  mode: MetricGraphMode;
  rootMetricCode?: string | null;
  containerCodes?: string[] | null;
  period?: MetricEvalPeriod;
  filters?: Record<string, unknown>;
}

export interface MetricSystemEvalDto {
  mode: MetricGraphMode;
  rootMetricCode?: string | null;
  period?: MetricEvalPeriod;
  nodes: MetricNodeDto[];
  edges: MetricRelationDto[];
  containers: MetricContainerEvalDto[];
  containerLinks: MetricContainerLinkDto[];
}

export interface MetricSystemRecommendDto {
  goal: string;
  vizType: string;
  nodes: MetricNodeDto[];
  edges: MetricRelationDto[];
  containers: MetricContainerDto[];
  containerLinks: MetricContainerLinkDto[];
}

export const isMetricSystemsReal = () => ontologyApi.isReal() && qaApi.isReal();

export const listMetricContainers = (signal?: AbortSignal) =>
  ontologyApi.get<MetricContainersResponse>('/metric-containers', { signal });

export const createMetricContainer = (body: CreateMetricContainerIn) =>
  ontologyApi.post<{ id: number; code: string; name: string; metricCodes: string[] }>('/metric-containers', body);

export const updateMetricContainer = (code: string, body: UpdateMetricContainerIn) =>
  ontologyApi.put<{ id?: number; code: string; name: string; metricCodes?: string[] }>(
    `/metric-containers/${encodeURIComponent(code)}`,
    body,
  );

export const deleteMetricContainer = (code: string) =>
  ontologyApi.delete<{ deleted: boolean; code: string }>(`/metric-containers/${encodeURIComponent(code)}`);

export const listMetricRelations = async (signal?: AbortSignal): Promise<MetricRelationDto[]> => {
  const res = await ontologyApi.get<MetricRelationDto[] | { items?: MetricRelationDto[]; relations?: MetricRelationDto[] }>(
    '/metric-relations',
    { signal },
  );
  if (Array.isArray(res)) return res;
  return res.items ?? res.relations ?? [];
};

export const createMetricRelation = (body: CreateMetricRelationIn) =>
  ontologyApi.post<{ id: number; code: string; from: string; to: string; relationKind: string }>('/metric-relations', body);

export const updateMetricRelation = (code: string, body: UpdateMetricRelationIn) =>
  ontologyApi.put<MetricRelationDto>(`/metric-relations/${encodeURIComponent(code)}`, body);

export const deleteMetricRelation = (code: string) =>
  ontologyApi.delete<{ deleted: boolean; code: string }>(`/metric-relations/${encodeURIComponent(code)}`);

export const extractFormulaRelations = () =>
  ontologyApi.post<{ extractedCount: number }>('/metric-relations:extract-from-formulas', {});

export const listMetricContainerLinks = async (signal?: AbortSignal): Promise<MetricContainerLinkDto[]> => {
  const res = await ontologyApi.get<
    MetricContainerLinkDto[] | { items?: MetricContainerLinkDto[]; containerLinks?: MetricContainerLinkDto[] }
  >('/metric-container-links', { signal });
  if (Array.isArray(res)) return res;
  return res.items ?? res.containerLinks ?? [];
};

export const createContainerLink = (body: CreateContainerLinkIn) =>
  ontologyApi.post<{ id: number; code: string; fromContainer: string; toContainer: string; label: string }>('/metric-container-links', body);

export const updateMetricContainerLink = (code: string, body: UpdateContainerLinkIn) =>
  ontologyApi.put<MetricContainerLinkDto>(`/metric-container-links/${encodeURIComponent(code)}`, body);

export const deleteMetricContainerLink = (code: string) =>
  ontologyApi.delete<{ deleted: boolean; code: string }>(`/metric-container-links/${encodeURIComponent(code)}`);

export const evaluateMetricSystem = (body: EvaluateMetricSystemIn, signal?: AbortSignal) => {
  const payload: EvaluateMetricSystemIn = {
    mode: body.mode,
    ...(body.rootMetricCode !== undefined ? { rootMetricCode: body.rootMetricCode } : {}),
    ...(body.containerCodes !== undefined ? { containerCodes: body.containerCodes } : {}),
    ...(body.period ? { period: body.period } : {}),
    filters: body.filters ?? {},
  };
  return qaApi.post<MetricSystemEvalDto>('/metric-systems:evaluate', payload, { signal });
};

export const recommendMetricSystem = (goal = '', signal?: AbortSignal) =>
  qaApi.post<MetricSystemRecommendDto>('/metric-systems:recommend', { goal }, { signal });

export const RELATION_KIND_LABEL: Record<string, string> = {
  decomposes_into: '拆解',
  decomposes: '拆解',
  drives: '驱动',
  constrains: '制约',
  derived_from: '公式派生',
  correlates: '相关',
  references: '引用',
};

export const CONTAINER_LINK_LABEL: Record<string, string> = {
  upstream_supply: '上游供给',
  risk_propagation: '风险传导',
  cost_allocation: '成本分摊',
  goal_alignment: '目标对齐',
  derived_bridge: '跨容器传导',
  drives: '驱动',
  constrains: '制约',
  feeds: '数据供给',
  rolls_up: '汇总上报',
  custom: '自定义关联',
};
