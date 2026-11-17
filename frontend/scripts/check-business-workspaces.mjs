import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const read = file => readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8');
const files = [
  'pages/office/OfficeMaintenance.vue',
  'pages/qa/BusinessGoals.vue',
  'pages/qa/components/GoalDetail.vue',
  'pages/qa/components/GoalComposer.vue',
  'pages/qa/components/GoalTriggers.vue',
];
for (const file of files) {
  const { descriptor } = parse(read(file));
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
}
function methods(file, names, state) {
  const { descriptor } = parse(read(file));
  const ast = ts.createSourceFile(file, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const selected = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name.text));
  assert.equal(selected.length, names.length);
  const context = { ...state, exports: {}, structuredClone };
  runInNewContext(ts.transpileModule(selected.map(node => node.getText(ast)).join('\n')
    + `\nObject.assign(exports,{${names.join(',')}});`, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText, context);
  return context;
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
}
async function settle() { for (let i = 0; i < 8; i++) await Promise.resolve(); }

const goalsFile = files[1];
const task = id => ({ id, state: 'completed', goal: id });
function goalHarness() {
  const detailCalls = [], reads = [];
  const state = {
    epoch: 0, refreshSeq: 0, alive: true, timer: null,
    state: vue.ref(null), rows: vue.ref([]), total: vue.ref(0), page: vue.ref(1),
    selected: vue.ref(task('A')), connectionError: vue.ref(''), error: vue.ref(''), tab: vue.ref('goals'),
    route: { query: {} }, clearTimeout() {}, setTimeout() { return 1; },
    fail: error => error.message,
    goals: {
      status: async () => ({ ready: true, enabled: true }),
      list: async () => { reads.push('list'); return { items: [task('A'), task('B')], total: 2 }; },
      detail: id => { const request = deferred(); detailCalls.push({ id, ...request }); return request.promise; },
    },
  };
  return { vm: methods(goalsFile, ['refresh', 'openGoal'], state), detailCalls, reads };
}
const racing = goalHarness();
const first = racing.vm.exports.refresh(); await settle();
assert.equal(racing.detailCalls[0].id, 'A');
racing.vm.selected.value = task('B');
const second = racing.vm.exports.refresh(); await settle();
racing.detailCalls[1].resolve(task('B')); await second;
racing.detailCalls[0].resolve(task('A')); await first;
assert.equal(racing.vm.selected.value.id, 'B', 'late detail must not reverse the selected item');
const errors = goalHarness();
const old = errors.vm.exports.refresh(); await settle();
errors.vm.selected.value = task('B');
const latest = errors.vm.exports.refresh(); await settle();
errors.detailCalls[1].resolve(task('B')); await latest;
errors.detailCalls[0].reject(Error('private obsolete failure')); await old;
assert.equal(errors.vm.connectionError.value, '', 'an obsolete failure cannot replace newer progress');
const paused = goalHarness();
paused.vm.selected.value = null;
paused.vm.goals.status = async () => ({ ready: true, enabled: false });
await paused.vm.exports.refresh();
assert.equal(paused.reads.length, 1, 'disabled execution still permits owned history reads');
assert.equal(paused.vm.rows.value.length, 2);
const changingSpace = goalHarness();
const opening = changingSpace.vm.exports.openGoal('B');
changingSpace.vm.epoch++;
changingSpace.detailCalls[0].resolve(task('B')); await opening;
assert.equal(changingSpace.vm.selected.value.id, 'A', 'old-space detail cannot enter the current workspace');

const beginState = {
  editing: vue.ref(null), key: vue.ref(''), draft: vue.ref(null), draftBaseline: vue.ref(''), open: vue.ref(false),
  crypto: { randomUUID: () => 'same-ui-opening' }, toRaw: vue.toRaw,
};
const beginning = methods(goalsFile, ['begin'], beginState);
beginning.exports.begin({ id: 'A', goal: 'Adjust printer', goalRuntime: {
  mode: 'auto', authorization: 'approved_plan', deliverable: 'business', scope: [], deadline: '2026-11-20',
} });
assert.equal(beginning.draft.value.mode, 'plan', 'editing an approved plan retains approval semantics');
assert.equal(beginning.open.value, true);

const officeFile = files[0];
let searched;
const opener = methods(officeFile, ['openGoalComposer'], {
  blocked: vue.ref(false), canWrite: vue.ref(false), goal: vue.reactive({ mode: 'plan', assetIds: [] }),
  goalBaseline: vue.ref(''), goalOpen: vue.ref(false), loadGoalAssets: q => { searched = q; },
});
opener.exports.openGoalComposer();
assert.equal(opener.goalOpen.value, true, 'users without Auto write rights retain the Plan entry point');
assert.equal(searched, '');
const assetCalls = [];
const assets = methods(officeFile, ['loadGoalAssets'], {
  epoch: 0, goalAssetSeq: 0, alive: true, goalAssetsLoading: vue.ref(false),
  goalAssetChoices: vue.ref([{ id: 'keep', name: 'Chosen device' }]), goal: vue.reactive({ assetIds: ['keep'] }),
  goalAssetsQuery: vue.ref(''), goalAssetsPage: vue.ref(1), goalAssetsTotal: vue.ref(0), error: vue.ref(''),
  err: error => error.message,
  office: { assets: (q, page) => { const request = deferred(); assetCalls.push({ q, page, ...request }); return request.promise; } },
});
const oldAssets = assets.exports.loadGoalAssets('old');
const currentAssets = assets.exports.loadGoalAssets('new');
assetCalls[1].resolve({ items: [{ id: 'new', name: 'New device' }], total: 1 }); await currentAssets;
assetCalls[0].resolve({ items: [{ id: 'old', name: 'Old private device' }], total: 50 }); await oldAssets;
assert.deepEqual([...assets.goalAssetChoices.value].map(row => row.id), ['keep', 'new']);
assert.equal(assets.goalAssetsQuery.value, 'new');
assert.equal(assets.goalAssetsTotal.value, 1);

const officeSource = read(officeFile);
for (const tab of ['维修工单', '设备台账', '事项进展']) assert.ok(officeSource.includes(`tab="${tab}"`));
assert.match(officeSource, /class="office-ticket-detail"/);
assert.match(officeSource, /getCheckboxProps/);
assert.match(officeSource, /按名称搜索设备/);
for (const operation of ['start_repair', 'report_repair', 'accept_repair', 'reject_repair', 'cancel_ticket']) assert.ok(officeSource.includes(operation));
const detail = read(files[2]);
assert.match(detail, /class="goal-result"/);
assert.match(detail, /<summary>验收与依据/);
assert.match(detail, /control\('approve'\)/);
assert.match(detail, /runtime\.plan\.steps/);
console.log('Business workspaces passed: structured panes, source-safe selection, history reads, Plan compatibility and device discovery.');
