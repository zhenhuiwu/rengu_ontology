import type { RuleMapping } from '@/mock/rules';

export function ruleMappingSources(eventFields: { api: string; name: string }[] = []): string[] {
  return [...new Set(['告警.对象', '告警.ID', '命中.对象', '规则.命中说明', '固定值',
    ...eventFields.flatMap(field => [`事件.${field.api}`, `事件.${field.name}`])])];
}
export function validMappingSource(source: string, sources: string[]): boolean {
  return !source || sources.includes(source) || source.startsWith('固定值：');
}
export function mappingSourceOptions(current: string, sources: string[]) {
  return [...new Set([current, ...sources].filter(Boolean))].map(value => ({
    value, label: validMappingSource(value, sources) ? value : `${value}（当前触发不可用）`,
    disabled: !validMappingSource(value, sources),
  }));
}

export const numericLiteral = (type: string) => ['整数', '金额', '百分比', '小数', '数值'].includes(type);
export function initialLiteral(type: string): string | number | boolean {
  return type === '布尔' ? false : numericLiteral(type) ? 0 : '';
}
export function validLiteral(mapping: RuleMapping, type: string): boolean {
  if (mapping.from !== '固定值') return true;
  const value = mapping.value;
  if (type === '布尔') return typeof value === 'boolean';
  if (numericLiteral(type)) return typeof value === 'number' && Number.isFinite(value) && (type !== '整数' || Number.isInteger(value));
  if (type === '枚举列表' || type.startsWith('对象引用列表 ·')) return false;
  return typeof value === 'string';
}
export function mappingText(mapping: RuleMapping): string {
  return mapping.from === '固定值' && Object.prototype.hasOwnProperty.call(mapping, 'value') ? `固定值：${JSON.stringify(mapping.value)}` : mapping.from;
}
