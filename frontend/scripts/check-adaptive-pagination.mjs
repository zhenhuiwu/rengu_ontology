import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
import vm from 'node:vm';
import { ref, watch, effectScope, nextTick } from 'vue';

const source = await readFile(new URL('../src/composables/useAdaptivePageSize.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } }).outputText
  .replace(/(['"])vue\1/, JSON.stringify(import.meta.resolve('vue')));
const { pageSizeForHeight } = await import(`data:text/javascript;base64,${Buffer.from(js).toString('base64')}`);

// Allocated panel heights after app chrome; reserve includes real tools and footer.
assert.equal(pageSizeForHeight(760, 30, 220), 18); // 1920 × 1080 sidebar
assert.equal(pageSizeForHeight(1120, 30, 220), 30); // 2560 × 1440 sidebar
assert.equal(pageSizeForHeight(480, 30, 220), 8); // Smaller window
assert.equal(pageSizeForHeight(620, 48, 56), 11); // Ordinary table
assert.equal(pageSizeForHeight(100, 30, 220), 5);
assert.equal(pageSizeForHeight(5000, 30), 50);
assert.equal(pageSizeForHeight(0, 30), 10);
assert.equal(pageSizeForHeight(900, 0), 10);
// 固定每页条数（重构计划 1.6）：默认 20，可选 20 / 50 / 100，区域内部滚动。
const sandbox = { exports: {},
  require: name => { assert.equal(name, 'vue'); return { ref, watch }; } };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS } }).outputText, sandbox);
assert.equal(sandbox.exports.DEFAULT_PAGE_SIZE, 20);
assert.deepEqual([...sandbox.exports.PAGE_SIZE_OPTIONS], [20, 50, 100]);
const classes = new Set();
const container = ref(null), scope = effectScope();
const changes = [];
const adaptive = scope.run(() => sandbox.exports.useAdaptivePageSize({ container, rowHeight: 80, onSizeChange: size => changes.push(size) }));
assert.equal(adaptive.ready.value, true, 'fixed sizes never wait for measurement');
assert.equal(adaptive.size.value, 20);
assert.equal(adaptive.mode.value, 20);
adaptive.mode.value = 50;
assert.equal(adaptive.size.value, 50, 'a chosen page size is applied as is');
assert.deepEqual(changes, [50]);
adaptive.measure();
assert.equal(adaptive.size.value, 50, 'measure keeps the chosen size regardless of height');
container.value = { classList: { add: name => classes.add(name), remove: name => classes.delete(name) } };
await nextTick();
assert.ok(classes.has('page-viewport'), 'the list region scrolls internally');
scope.stop();
const capped = effectScope().run(() => sandbox.exports.useAdaptivePageSize({ container: ref(null), rowHeight: 80, max: 10 }));
assert.equal(capped.size.value, 10, 'max still caps tall card lists');
capped.mode.value = 100;
assert.equal(capped.size.value, 10);
console.log('Fixed page size: OK');
