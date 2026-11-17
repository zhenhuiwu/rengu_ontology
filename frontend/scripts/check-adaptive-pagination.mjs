import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
import vm from 'node:vm';
import { ref, watch, effectScope } from 'vue';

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
const mounted = [], cleanup = [], pending = [];
const sandbox = { exports: {}, ResizeObserver: class { observe() {} disconnect() {} },
  setTimeout: fn => (pending.push(fn), pending.length), clearTimeout() {},
  require: name => { assert.equal(name, 'vue'); return { ref, watch, onMounted: fn => mounted.push(fn), onUpdated() {}, onBeforeUnmount: fn => cleanup.push(fn) }; } };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS } }).outputText, sandbox);
const container = ref(null), scope = effectScope();
const adaptive = scope.run(() => sandbox.exports.useAdaptivePageSize({ container, rowHeight: 80, rowSelector: '.row', reserve: 48 }));
assert.equal(adaptive.ready.value, false);
mounted.forEach(fn => fn()); adaptive.measure();
assert.equal(adaptive.ready.value, false, 'a hidden/unmounted container is not a measured page');
container.value = { clientHeight: 800, querySelectorAll: () => [], querySelector: () => null }; adaptive.measure();
assert.equal(adaptive.ready.value, true); assert.equal(adaptive.size.value, 9);
adaptive.mode.value = 20; assert.equal(adaptive.size.value, 9, 'fixed rows must fit the allocated viewport');
container.value.clientHeight = 1200; adaptive.measure();
assert.equal(adaptive.size.value, 14, 'fixed selection also remeasures when the viewport grows');
container.value.clientHeight = 200; adaptive.measure();
assert.equal(adaptive.size.value, 1, 'a short viewport can display fewer than the preferred minimum');
container.value = {
  clientHeight: 800,
  querySelectorAll: () => [0, 1, 2].map(index => ({ getBoundingClientRect: () => ({ top: index * 40, height: 40 }) })),
  querySelector: () => null,
};
adaptive.measure();
assert.equal(adaptive.size.value, 18, 'real rows replace an oversized pre-render estimate so available rows are filled');
cleanup.forEach(fn => fn()); container.value.clientHeight = 1200; adaptive.measure();
assert.equal(adaptive.size.value, 18, 'disposed measurements do not change the selected size'); scope.stop();
console.log('Adaptive page capacity: OK');
