import { apiClient, type PageResult } from './http';

const api = apiClient('static'), qa = apiClient('qa');
const enc = encodeURIComponent;
export const PROPERTY_TYPES = [{ value: 'string', label: '文本' }, { value: 'number', label: '数值' }, { value: 'boolean', label: '布尔' }, { value: 'date', label: '日期' }, { value: 'datetime', label: '日期时间' }, { value: 'json', label: '结构化数据' }, { value: 'array', label: '数组' }];
export interface SharedProperty { id: string; name: string; type: string; unit: string; description: string; lockVersion: number }
export interface InterfaceProperty extends SharedProperty { required: boolean }
export interface ConcreteProperty { api: string; name: string; type: string; unit?: string; sensitive?: boolean; visibility?: string }
export interface Implementation { objectType: string; mapping: Record<string, string>; name?: string; properties?: ConcreteProperty[] }
export interface InterfaceDefinition { id: string; name: string; description: string; lockVersion: number; parents: string[]; properties: { propertyId: string; required: boolean }[]; resolvedProperties: InterfaceProperty[]; implementations: Implementation[]; ownImplementations: Implementation[] }
export interface InterfaceCondition { propertyId: string; op: string; value: string | number | boolean | null }
export interface InterfaceRule { id: string; name: string; description: string; logic: '且' | '或'; conditions: InterfaceCondition[]; trigger: { kind: '手动' | '定时' | '事件'; cron?: string; timezone?: string; catchupMinutes?: number; events?: Record<string, string>; notification?: { recipientUserId: string } }; output: '告警' | '通知'; level: '高' | '中' | '低'; dedupe?: string; cooldown?: string; enabled: boolean; bindings?: Record<string, { actionTypeId?: string; autoStage?: Partial<import('@/mock/rules').AutoStage> }>; compiledRules?: { objectType: string; ruleId: string; name: string }[] }
export const listSharedProperties = (page: number, size: number, kw = '') => api.get<PageResult<SharedProperty>>('/shared-properties', { query: { page, size, kw } });
export const saveSharedProperty = (body: Partial<SharedProperty>, edit: boolean) => { const {id,...fields}=body; return edit ? api.put<SharedProperty>(`/shared-properties/${enc(id!)}`, fields) : api.post<SharedProperty>('/shared-properties', body); };
export const deleteSharedProperty = (row: SharedProperty) => api.delete(`/shared-properties/${enc(row.id)}`, { query: { lockVersion: row.lockVersion } });
export const listInterfaces = (page: number, size: number, kw = '') => api.get<PageResult<InterfaceDefinition>>('/object-interfaces', { query: { page, size, kw } });
export const getInterface = (id: string) => api.get<InterfaceDefinition>(`/object-interfaces/${enc(id)}`);
export const saveInterface = (body: Partial<InterfaceDefinition>, edit: boolean) => { const {id,...fields}=body; return edit ? api.put<InterfaceDefinition>(`/object-interfaces/${enc(id!)}`, fields) : api.post<InterfaceDefinition>('/object-interfaces', body); };
export const deleteInterface = (row: InterfaceDefinition) => api.delete(`/object-interfaces/${enc(row.id)}`, { query: { lockVersion: row.lockVersion } });
export const saveImplementations = (row: InterfaceDefinition, implementations: Implementation[]) => api.put<InterfaceDefinition>(`/object-interfaces/${enc(row.id)}/implementations`, { lockVersion: row.lockVersion, implementations: implementations.map(({ objectType, mapping }) => ({ objectType, mapping })) });
export const listInterfaceRules = (id: string) => api.get<{ items: InterfaceRule[]; interfaceLockVersion: number }>(`/object-interfaces/${enc(id)}/rules`);
export const saveInterfaceRule = (id: string, rule: InterfaceRule, version: number, edit: boolean) => edit ? api.put(`/object-interfaces/${enc(id)}/rules/${enc(rule.id)}`, { ...rule, interfaceLockVersion: version }) : api.post(`/object-interfaces/${enc(id)}/rules`, { ...rule, interfaceLockVersion: version });
export const deleteInterfaceRule = (id: string, ruleId: string, version: number) => api.delete(`/object-interfaces/${enc(id)}/rules/${enc(ruleId)}`, { query: { interfaceLockVersion: version } });
export interface InterfaceDataRow { objectType: string; id: string; values: Record<string, unknown> }
export interface InterfaceFilterGroup { logic: 'and'|'or'; items: (InterfaceCondition|InterfaceFilterGroup)[] }
export interface InterfaceAggregate { id: string; op: 'count'|'sum'|'avg'|'min'|'max'; propertyId?: string }
export interface InterfaceQueryOptions { where?: InterfaceFilterGroup; sort?: {propertyId:string;direction:'asc'|'desc'}[]; groupBy?: string[]; aggregates?: InterfaceAggregate[] }
const conditionOp = (op:string)=>({'=':'eq','!=':'ne','>':'gt','>=':'gte','<':'lt','<=':'lte'} as Record<string,string>)[op] || op;
function queryGroup(group:InterfaceFilterGroup):unknown{return {...group,items:group.items.map(item=>'items' in item?queryGroup(item):{...item,op:conditionOp(item.op)})};}
export const queryInterface = (id:string,page:number,size:number,options:InterfaceQueryOptions) => qa.post<PageResult<InterfaceDataRow> & {grouped:boolean;columns:{key:string;title:string;type:string;filterable?:boolean;sortable?:boolean}[]}>(`/interfaces/${enc(id)}/search`,{page,size,...options,...(options.where?{where:queryGroup(options.where)}:{})});
export const searchInterface = (id: string, page: number, size: number, filters: InterfaceCondition[]) => qa.post<PageResult<InterfaceDataRow> & { columns: { key: string; title: string; type: string; filterable?: boolean }[] }>(`/interfaces/${enc(id)}/search`, { page, size, filters:filters.map(c=>({...c,op:({'=':'eq','!=':'ne','>':'gt','>=':'gte','<':'lt','<=':'lte'} as Record<string,string>)[c.op] || c.op})) });
/** Complete metadata choices only; visible lists always use the paged endpoints above. */
export async function interfaceChoices<T>(path: string): Promise<T[]> {
  const items: T[] = [];
  for (let page = 1; ; page++) {
    const result = await api.get<PageResult<T>>(path, { query: { page, size: 200 } });
    items.push(...result.items);
    if (!result.items.length || items.length >= result.total) return items;
  }
}
export function canonicalPropertyType(type: string) {
  if(type.trim().endsWith('[]'))return 'array';
  const key = type.toLowerCase().split('(',1)[0].trim();
  if (['string', 'text', 'long_text', 'varchar', 'char', 'keyword', '字符串', '文本', '枚举', 'enum'].includes(key)) return 'string';
  if (['number', 'integer', 'int', 'int32', 'int64', 'bigint', 'smallint', 'long', 'short', 'byte', 'float', 'float32', 'float64', 'double', 'double precision', 'decimal', 'numeric', 'real', 'money', 'percent', '数值', '数字', '整数', '小数', '金额', '百分比'].includes(key)) return 'number';
  if (['boolean', 'bool', '布尔'].includes(key)) return 'boolean';
  if (['datetime', 'timestamp', 'timestamptz', 'timestamp with time zone', 'timestamp without time zone', '日期时间', '时间戳'].includes(key)) return 'datetime';
  if (['date', '日期'].includes(key)) return 'date';
  if (['json', 'jsonb', 'object', '对象', '结构化数据'].includes(key)) return 'json';
  if (['array', 'list', '数组', '列表', '枚举列表'].includes(key)) return 'array';
  return key;
}
export const propertyTypeLabel = (type: string) => PROPERTY_TYPES.find(t => t.value === canonicalPropertyType(type))?.label ?? type;
