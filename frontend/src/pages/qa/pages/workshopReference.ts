export const isWorkshopReference = (type: string) => /^(对象引用(?:列表)?(?:\s*·|$)|reference$|ref$)/i.test(type);

type ReferenceTarget = { id: string; api: string; name: string };

export function workshopReferenceTarget(type: string, objects: readonly ReferenceTarget[] = []) {
  const declared = type.match(/^对象引用(?:列表)?\s*·\s*(.+)$/)?.[1]?.trim();
  if (!declared) return undefined;
  const matches = objects.filter(object => object.id === declared || object.api === declared || object.name === declared);
  return matches.length === 1 ? matches[0] : undefined;
}
