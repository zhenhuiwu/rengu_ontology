// Exercise the actual selected-run readers/timer without HTTP, external receipts or action writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { ref, reactive, computed } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'Actions.vue';
const source = readFileSync(new URL('../src/pages/ops/Actions.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(source, { filename });
assert.deepEqual(errors, []);
const script = compileScript(descriptor, { id: 'selected-action' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: 'selected-action', compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const names = ['loadList', 'loadDetail', 'scheduleDetailPoll'];
const methods = tree.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name?.text)).map(node => node.getText(tree)).join('\n');
const selectedId = ref('ACT-new'), remote = reactive({ items: [], total: 1, counts: {}, detail: { id: 'ACT-new', status: '执行中', extRef: null } });
const current = computed(() => remote.detail?.id === selectedId.value ? remote.detail : undefined);
const timers = new Map(), reads = [];
let timerId = 0, context = '8', serverDetail = { id: 'ACT-new', status: '已对账', extRef: 'OFFICE-test' };
const exports = {};
const js = ts.transpileModule(`let listSeq=0, detailSeq=0, mounted=true, listRequest, detailRequest, detailPoll;\n${methods}\nexport { ${names.join(',')}, }; export function unmount(){mounted=false;clearTimeout(detailPoll);}`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
runInNewContext(js, { exports, selectedId, remote, current, live: ref(true), listLoading: ref(false),
  tab: ref('pending'), status: ref('全部'), actionName: ref('全部'), system: ref('全部'), searchKw: ref(''), pq: { page: ref(1), size: ref(10) },
  AbortController, dynamicContextKey: () => context, toRec: x => x, readFail: error => { throw error; },
  listActionRuns: async () => ({ items: [], total: 0, counts: {}, page: 1 }),
  getActionRun: async id => { reads.push(id); return serverDetail; },
  clearTimeout: id => timers.delete(id), setTimeout: fn => { timers.set(++timerId, fn); return timerId; },
});
await exports.loadList();
assert.equal(remote.items.length, 0);
assert.equal(current.value.status, '已对账');
assert.equal(current.value.extRef, 'OFFICE-test');
assert.deepEqual(reads, ['ACT-new']);
remote.detail = { id: 'ACT-new', status: '执行中' };
exports.scheduleDetailPoll();
assert.equal(timers.size, 1);
const [id, tick] = timers.entries().next().value; timers.delete(id); await tick();
assert.equal(current.value.status, '已对账');
assert.equal(timers.size, 0);
remote.detail = { id: 'ACT-new', status: '结果未知' };
exports.scheduleDetailPoll(); assert.equal(timers.size, 0, 'old unknown runs do not automatically query external results');
for (const dispatchPhase of ['queued', 'claimed']) {
  remote.detail = { id: 'ACT-new', status: '结果未知', dispatchPhase };
  exports.scheduleDetailPoll();
  assert.equal(timers.size, 1, `real queued/claimed contract: unknown + ${dispatchPhase} polls run detail`);
  const [timer, tick] = timers.entries().next().value; timers.delete(timer); await tick();
  assert.equal(current.value.status, '已对账');
  assert.equal(timers.size, 0);
}
remote.detail.status = '执行中'; exports.scheduleDetailPoll();
const stale = [...timers.values()][0], count = reads.length; context = '9'; await stale();
assert.equal(reads.length, count);
context = '8'; exports.scheduleDetailPoll(); exports.unmount();
assert.equal(timers.size, 0);
console.log('Selected action detail refresh, execution-only polling, scope isolation and SFC compilation passed.');
