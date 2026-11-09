// In-memory frontend checks only. No HTTP, backend imports or business operations.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const calls = [];
const api = Object.fromEntries(['get', 'post', 'put'].map(method => [method, async (...args) => {
  calls.push([method, ...args]);
  return {};
}]));
const source = readFileSync(new URL('../src/api/delivery.ts', import.meta.url), 'utf8');
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const exports = {};
runInNewContext(code, { exports, require: () => ({ apiClient: () => api }) });
await exports.getInstallRevision('PKG/a');
await exports.preflightInstallRevision('PKG/a', 4, { b: { targetId: 'fixed' } });
await exports.reviseInstallMapping('PKG/a', 4, { b: { targetId: 'fixed' } }, 'reviewed', ['a']);
assert.equal(calls[0][1], '/delivery/packages/installs/PKG%2Fa');
assert.equal(calls[1][1], '/delivery/packages/installs/PKG%2Fa/preflight');
assert.equal(calls[2][0], 'put');
assert.equal(calls[2][1], '/delivery/packages/installs/PKG%2Fa/mapping');
assert.deepEqual(JSON.parse(JSON.stringify(calls[2][2])), {
  lockVersion: 4, mapping: { b: { targetId: 'fixed' } }, reviewDigest: 'reviewed', reviewedCompletedKeys: ['a'],
});

const filename = 'DeliveryCenter.vue';
const view = readFileSync(new URL('../src/pages/ontology/DeliveryCenter.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(view, { filename });
assert.deepEqual(errors, []);
const script = compileScript(descriptor, { id: 'delivery-revision' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: 'delivery-revision',
  compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
assert.ok(view.includes('revision?.receipts[String(key)]'));
assert.ok(view.includes('reviewedCompletedKeys') || view.includes('reviewedCompleted.value'));
assert.ok(view.includes("record.state === 'failed'"));
assert.ok(view.includes('已核对上述已保存成果'));
console.log('Delivery revision SFC, original-install endpoints and explicit baseline review checks passed.');
