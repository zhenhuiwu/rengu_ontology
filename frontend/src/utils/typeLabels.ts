/** 属性、参数、载荷字段的数据类型在界面上统一显示中文。未知值原样显示。 */
const TYPE_LABELS: Record<string, string> = {
  string: '文本',
  text: '文本',
  varchar: '文本',
  long_text: '长文本',
  longtext: '长文本',
  int: '整数',
  integer: '整数',
  long: '整数',
  bigint: '整数',
  decimal: '小数',
  number: '小数',
  numeric: '小数',
  float: '小数',
  double: '小数',
  money: '金额',
  date: '日期',
  datetime: '日期时间',
  timestamp: '日期时间',
  time: '时间',
  boolean: '是/否',
  bool: '是/否',
  enum: '枚举选项',
  json: '结构数据',
  object: '对象',
  array: '列表',
  reference: '对象引用',
  ref: '对象引用',
};

export function typeLabel(value?: string | null): string {
  if (!value) return '—';
  return TYPE_LABELS[value.trim().toLowerCase()] ?? value;
}

/** 新建属性时可选的类型（值为后端使用的内部值）。 */
export const PROPERTY_TYPE_OPTIONS = ['string', 'long_text', 'int', 'decimal', 'date', 'timestamp', 'boolean', 'enum']
  .map(value => ({ value, label: typeLabel(value) }));
