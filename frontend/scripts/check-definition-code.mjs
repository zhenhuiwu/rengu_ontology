import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { webcrypto } from 'node:crypto';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/utils/definitionCode.ts', import.meta.url), 'utf8');
const exports = {};
runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText,
  { exports, crypto: webcrypto });
const { createDefinitionCode, isGeneratedCode, functionCodeName } = exports;
const codes = new Set();
for (const prefix of ['object', 'relation', 'metric', 'dimension', 'action', 'event', 'field', 'level', 'param', 'interface', 'shared', 'flow', 'endpoint', 'fn']) {
  for (let i = 0; i < 100; i++) {
    const code = createDefinitionCode(prefix);
    assert.match(code, /^[a-z][a-z0-9_]{0,47}$/);
    assert.ok(isGeneratedCode(code));
    assert.ok(!codes.has(code));
    codes.add(code);
  }
}
assert.match(createDefinitionCode('ontology', '-'), /^[a-z][a-z0-9-]{1,62}$/);
assert.equal(isGeneratedCode('EvalProject'), false);
assert.equal(isGeneratedCode('custom_metric'), false);
assert.equal(isGeneratedCode(''), false);
assert.equal(functionCodeName('def calculate(value: int) -> int:\n    return value + 1'), 'calculate');
assert.equal(functionCodeName('def first():\n    return 1\ndef second():\n    return 2'), undefined);
assert.equal(functionCodeName('invalid input'), undefined);
console.log('Definition codes: valid formats, independent allocations, custom IDs and function-name extraction passed.');
