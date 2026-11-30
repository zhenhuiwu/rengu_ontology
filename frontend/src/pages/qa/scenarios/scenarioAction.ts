import type { ActionWhatIfFormSchema, ActionWhatIfParamField } from '@/api/overview';
import { isWorkshopReference } from '../pages/workshopReference';

export const isNumeric = (type: string) => ['整数', '金额', '百分比', '小数', '数值'].includes(type);
export const isList = (type: string) => type === '枚举列表' || type.startsWith('对象引用列表');
export const isEnum = (field: ActionWhatIfParamField) => ['枚举', '枚举列表'].includes(field.type) || field.options.length > 0;
const empty = (value: unknown) => value == null || value === '' || (Array.isArray(value) && !value.length);

function typedValue(field: ActionWhatIfParamField, value: unknown): unknown {
  if (empty(value)) return;
  if (field.type === '布尔') {
    if (value === true || value === 'true' || value === '是') return true;
    if (value === false || value === 'false' || value === '否') return false;
    throw new Error(`请选择${field.name}`);
  }
  if (isNumeric(field.type)) {
    const number = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : NaN;
    if (!Number.isFinite(number) || (field.type === '整数' && !Number.isSafeInteger(number))) {
      throw new Error(`${field.name}需要有效${field.type === '整数' ? '整数' : '数值'}`);
    }
    return number;
  }
  if (isList(field.type)) {
    if (!Array.isArray(value) || value.some(item => typeof item !== 'string' || !item)) {
      throw new Error(`请选择${field.name}`);
    }
    return [...value];
  }
  if (typeof value !== 'string') throw new Error(`${field.name}格式不正确`);
  return value;
}

export function scenarioActionDefaults(form: ActionWhatIfFormSchema) {
  const values: Record<string, unknown> = {};
  for (const field of form.params) {
    if (!field.defaultValue?.trim() || field.defaultValue.trim() === '—' || isWorkshopReference(field.type)) continue;
    try {
      const raw = isList(field.type) ? JSON.parse(field.defaultValue) : field.defaultValue;
      const value = typedValue(field, raw);
      if (!empty(value) && (!isEnum(field) || (Array.isArray(value) ? value : [value]).every(item => field.options.includes(String(item))))) {
        values[field.api] = value;
      }
    } catch {
      // A descriptive default such as “当前登录用户” is displayed by the published action, not sent as a value.
    }
  }
  return values;
}

export function scenarioActionPayload(form: ActionWhatIfFormSchema, objectId?: string, values: Record<string, unknown> = {}) {
  if (form.targetObjectType && !form.createOnly && !objectId?.trim()) throw new Error('请选择目标对象');
  const params: Record<string, unknown> = {};
  const known = new Set(form.params.map(field => field.api));
  if (Object.keys(values).some(key => !known.has(key))) throw new Error('动作参数已变更，请重新选择动作');
  for (const field of form.params) {
    const value = typedValue(field, values[field.api]);
    if (empty(value)) {
      if (field.required) throw new Error(`请填写${field.name}`);
      continue;
    }
    if (isEnum(field) && (Array.isArray(value) ? value : [value]).some(item => !field.options.includes(String(item)))) {
      throw new Error(`请选择${field.name}的已发布选项`);
    }
    params[field.api] = value;
  }
  return { actionId: form.actionId, actionVersion: form.version == null ? undefined : String(form.version),
    objectId: form.createOnly ? '__new__' : (objectId?.trim() || null), params };
}
