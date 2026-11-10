/** Only allocate for new definitions. Names and existing references never change the code. */
export function createDefinitionCode(prefix: string, separator = '_'): string {
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  return `${prefix}${separator}${Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')}`;
}

export function isGeneratedCode(value: string): boolean {
  return /^[a-z]+[_-][0-9a-f]{16}$/.test(value);
}

// Source validation stays on the server; this only fills the new function's identifier.
export function functionCodeName(source: string): string | undefined {
  const definitions = [...source.matchAll(/^def\s+([a-z][a-z0-9_]*)\s*\(/gm)];
  return definitions.length === 1 ? definitions[0][1] : undefined;
}
