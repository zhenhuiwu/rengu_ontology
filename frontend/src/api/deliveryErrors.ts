export function validationDetails(value: unknown): string[] {
  const lines: string[] = [];
  const clean = (value: unknown) =>
    typeof value === "string" &&
    value.length <= 300 &&
    !/[\r\n]|\b(select|insert|update|delete|password|token|secret)\b/i.test(
      value,
    )
      ? value
      : "";
  function visit(value: unknown, depth: number, allowed = false) {
    if (depth > 4 || lines.length >= 20 || !value || typeof value !== "object")
      return;
    if (Array.isArray(value)) {
      for (const entry of value.slice(0, 20)) visit(entry, depth + 1, allowed);
      return;
    }
    const record = value as Record<string, unknown>;
    const reason = clean(record.reason) || clean(record.message);
    if (reason && (allowed || clean(record.field) || clean(record.code))) {
      const context = [clean(record.code), clean(record.field)]
        .filter(Boolean)
        .join(" · ");
      lines.push(context ? `${context}：${reason}` : reason);
    }
    for (const key of ["validation", "checks", "fields", "errors", "details"])
      visit(record[key], depth + 1, true);
  }
  visit(value, 0);
  return lines;
}
