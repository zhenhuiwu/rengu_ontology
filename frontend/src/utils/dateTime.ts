const shanghai = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

/** Display only: naive timestamps retain their wall clock; dates and other values retain their precision. */
export function formatDateTime(value: unknown): string {
  const text = value == null ? '' : String(value);
  const dateParts = (_whole: string, year: string, month: string, day: string) => `${year}-${month.padStart(2, '0')}-${day.padStart(2, '0')}`;
  let normalized = text.replace(/^(\d{4})([/.-])(\d{1,2})\2(\d{1,2})(?=$|[T ])/, (_whole, year, _separator, month, day) => dateParts(_whole, year, month, day))
    .replace(/^(\d{4})年(\d{1,2})月(\d{1,2})日(?=$|[T ]|\d{1,2}时)/, dateParts);
  normalized = normalized.replace(/^(\d{4}-\d{2}-\d{2}) ?(\d{1,2})时(\d{1,2})分(?:(\d{1,2})(\.\d+)?秒)?(Z|[+-]\d{2}:?\d{2})?$/, (_whole, date, hour, minute, second, fraction, offset) => `${date} ${hour.padStart(2, '0')}:${minute.padStart(2, '0')}:${(second ?? '00').padStart(2, '0')}${fraction ?? ''}${offset ?? ''}`);
  if (/^\d{4}-\d{2}-\d{2}$/.test(normalized)) {
    const date = new Date(`${normalized}T00:00:00Z`);
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === normalized ? normalized : text;
  }
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/.exec(normalized);
  if (!match) return text;
  const wall = `${match[1]}T${match[2]}:${match[3]}:${match[4] ?? '00'}`;
  const checked = new Date(`${wall}Z`);
  if (!Number.isFinite(checked.getTime()) || checked.toISOString().slice(0, 19) !== wall) return text;
  if (!match[5]) return wall.replace('T', ' ');
  const offset = match[5].replace(/^([+-]\d{2})(\d{2})$/, '$1:$2');
  const instant = new Date(`${wall}${offset}`);
  if (!Number.isFinite(instant.getTime())) return text;
  const parts = Object.fromEntries(shanghai.formatToParts(instant).map(part => [part.type, part.value]));
  return `${parts.year.padStart(4, '0')}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

/** Known text columns remain text, even when an identifier happens to resemble a timestamp. */
export function formatTableValue(value: unknown, type?: string): unknown {
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value !== 'string') return value;
  const temporal = ['date', 'datetime', 'timestamp', 'timestamptz', '日期', '日期时间'].includes((type ?? '').toLowerCase());
  return temporal || (!type && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$/.test(value)) ? formatDateTime(value) : value;
}
