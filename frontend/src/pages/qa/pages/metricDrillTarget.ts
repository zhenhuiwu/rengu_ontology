import type { MetricDrillColumn, MetricDrillTarget, MetricRowKey } from '@/api/metricsQuery';

export function metricDrillTarget(
  descriptor: MetricDrillColumn | undefined,
  row: Record<string, unknown>,
): MetricDrillTarget | undefined {
  if (!descriptor?.metricId) return;
  const { metricId, query, executionId, dateKey, objectKey } = descriptor;
  const rawKey = row.metricDrillKey;
  const key = rawKey && typeof rawKey === 'object' ? rawKey as Partial<MetricRowKey> : undefined;
  const date = key?.date ?? descriptor.date ?? (dateKey ? row[dateKey] : undefined);
  if (typeof date !== 'string') return;
  const objectCode = key?.objectCode ?? descriptor.objectCode ?? (objectKey ? row[objectKey] : undefined);
  if (objectKey && objectCode == null) return;
  if (objectCode != null && typeof objectCode !== 'string' && (typeof objectCode !== 'number' || !Number.isFinite(objectCode))) return;

  const dimensions: [string, NonNullable<MetricRowKey['dimensions']>[string]][] = [];
  const values = key?.dimensions ? Object.entries(key.dimensions) :
    Object.entries(descriptor.dimensions ?? {}).map(([id, column]): [string, unknown] => [id, row[column]]);
  for (const [id, value] of values) {
    if (value === null || typeof value === 'string' || typeof value === 'boolean' ||
        (typeof value === 'number' && Number.isFinite(value))) {
      dimensions.push([id, value]);
    } else return;
  }
  return { metricId, query, executionId, row: { date, dimensions: Object.fromEntries(dimensions),
    ...(objectCode == null ? {} : { objectCode: String(objectCode) }) } };
}
