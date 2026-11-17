// Run: node scripts/check-function-nullable-input.mjs. Actual input conversion; no API or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const raw = readFileSync(new URL('../src/pages/functions/RealFunctions.vue', import.meta.url), 'utf8');
const functions = raw.slice(raw.indexOf('function editorKind('), raw.indexOf('function testState('));
const fn = { value: { inputs: [
  { name: 'missing', type: 'str | None' }, { name: 'empty', type: 'str | None' },
  { name: 'number', type: 'float | None' }, { name: 'boolean', type: 'bool | None' },
  { name: 'optional', type: 'int | None' }, { name: 'items', type: 'list[str]' },
], sampleIn: { missing: null, empty: '', number: 12.5, boolean: false, items: ['a'] } } };
const page = {}, fieldValues = { value: {} };
const output = ts.transpileModule(`${functions}\nexport { resetTest, localPayload, setField };`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
runInNewContext(output, { exports: page, fn, fieldValues, testInput: {}, remoteInput: {}, testOut: {}, testError: {} });
page.resetTest();
assert.equal(fieldValues.value.missing, 'null');
assert.equal(fieldValues.value.empty, '""');
assert.deepEqual(JSON.parse(JSON.stringify(page.localPayload())), fn.value.sampleIn);
page.setField('number', '0');
page.setField('missing', '"text"');
assert.equal(page.localPayload().number, 0);
assert.equal(page.localPayload().missing, 'text');
page.setField('number', '{broken');
assert.throws(() => page.localPayload(), /JSON/);
console.log('Function nullable inputs preserve null, empty text, scalar types, omission and validation.');
