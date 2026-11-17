// Run: node scripts/check-quality-integration.mjs. Execute the real SFC with HTTP boundary stubs.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileTemplate } from '@vue/compiler-sfc';
const context = vue.reactive({ demoAs: 'admin', ver: '' });
const route = vue.reactive({ query: {} });
const readonly = vue.ref(false);
const pending = [];
let failure;
let creates = 0; const updates=[], retires=[];
let runs = 0;
const messages = [];
const meta = { objects: [{ key: 'order', name: 'Order', kinds: ['新鲜度'] }] };
const demo = { id: 'DEMO', kind: '新鲜度', result: '通过', history: [], typeKey: 'order', lastRun: '' };
const tableColumns = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/tableColumns.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, { exports: tableColumns });
const imports = {
  vue: { ...vue, watch() {} }, 'vue-router': { useRoute: () => route, useRouter: () => ({ replace() {} }) },
  'ant-design-vue': { message: { success: (x) => messages.push(x), error: (x) => messages.push(x) } },
  '@/stores/confirm': { useConfirmStore: () => ({ ask: async () => true }) },
  '@/composables/useUnsavedGuard': { useUnsavedGuard() {}, confirmDiscard: async () => true },
  '@/composables/useDrawer': { useDrawer: () => ({}) },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly }) },
  '@/composables/usePagedQuery': { usePagedQuery: () => ({ page: vue.ref(1), size: vue.ref(15) }) },
  '@/composables/useAdaptivePageSize': { useAdaptivePageSize: () => ({ size: vue.ref(10) }) },
  '@/api/static': { fetchCurrentAfterWrite: async()=>({lockVersion:4}) },
  '@/tableColumns': tableColumns,
  '@/api/http': { currentApiContext: () => context },
  '@/mock': { paginate: (items) => ({ items, total: items.length }) },
  '@/mock/quality': { QUALITY_CHECKS: [demo], Q_OBJECT_TYPES: [], DATA_CUTOFF: 'DEMO DATE' },
  '@/api/quality': {
    isQualityReal: () => true, fetchQualityMeta: async () => meta,
    fetchQualityChecks: () => { if (failure) return Promise.reject(failure); let resolve; const p = new Promise((r) => { resolve = r; }); pending.push(resolve); return p; },
    fetchQualityRuns: async () => ({ items: [{ id: 'RUN', result: '失败' }], total: 1 }),
    updateQualityCheck:async(id,body)=>{updates.push({id,body});throw Error('409 VERSION_CONFLICT');},
    retireQualityCheck:async(id,body)=>{retires.push({id,body});throw Error('409 VERSION_CONFLICT');},
    createQualityCheck: async () => { creates++; throw new Error('422 invalid threshold'); },
    runQualityCheck: async () => { runs++; return { completed: true }; }, runAllQualityChecks: async () => { runs++; return { completed: true }; },
  },
};
const filename = new URL('../src/pages/data/DataQuality.vue', import.meta.url);
const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename: filename.pathname });
assert.deepEqual(errors, []);
const template = descriptor.template.content;
assert.deepEqual(compileTemplate({ source: template, filename: filename.pathname, id: 'quality-integration', compilerOptions: { expressionPlugins: ['typescript'] } }).errors, []);
const summary = template.match(/<div class="dq-sum">([\s\S]*?)\n    <\/div>/)?.[1];
assert.ok(summary, 'the summary remains a distinct section');
assert.equal([...summary.matchAll(/class="panel dq-kpi"/g)].length, 3, 'only active, passed and failed counts are KPI cards');
for (const value of ['totalCount', 'passedCount', 'failedCount']) assert.match(summary, new RegExp(`\\{\\{ ${value} \\}\\}`));
assert.equal([...summary.matchAll(/class="t-kpi\b/g)].length, 3);
assert.doesNotMatch(summary, /dataCutoff|lastRun|t-24/);
const header = template.match(/<Teleport defer to="#page-extra">([\s\S]*?)<\/Teleport>/)?.[1];
assert.match(header, /检查概况/);
const snapshot = template.match(/<a-drawer :open="summaryOpen"[\s\S]*?<\/a-drawer>/)?.[0];
assert.match(snapshot, /检测数据快照 \{\{ dataCutoff \}\}/);
assert.match(snapshot, /最近运行 \{\{ lastRun \|\| '—' \}\}/);
const source = descriptor.scriptSetup.content;
const { outputText } = ts.transpileModule(`${source}\nexport { loadList, loadHistory, state, checks, totalCount, selected, hist, runNow, openNew, nc, ncOpen, saveNew, openEdit, editingCheck, deleteCheck };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } });
const page = {};
runInNewContext(outputText, { exports: page, require: (key) => key in imports ? imports[key] : key.endsWith('.vue') ? {} : (() => { throw Error(key); })() });
assert.equal(page.checks.value.length, 0, 'real mode never starts with demo checks');
const old = page.loadList(); context.demoAs = 'viewer'; const current = page.loadList();
const result = (id) => ({ items: [{ ...demo, id }], total: 1, dataCutoff: 'REAL', summary: { total: 1, passed: 0, failed: 1, unrun: 0, lastRun: 'REAL' } });
pending[1](result('REAL')); await current;
pending[0](result('OLD')); await old;
assert.equal(page.checks.value[0].id, 'REAL');
await page.loadHistory(); assert.equal(page.hist.value.items[0].id, 'RUN');
context.ver = 'v2';
assert.equal(page.checks.value.length, 0); assert.equal(page.totalCount.value, 0); assert.equal(page.hist.value.items.length, 0);
failure = new Error('403 FORBIDDEN'); await page.loadList();
assert.equal(page.checks.value.length, 0); assert.match(page.state.error, /403/);
failure = new Error('Network down'); await page.loadList();
assert.equal(page.checks.value.length, 0, 'unavailable backend must not return demo health');
readonly.value = true; await page.runNow(true); assert.equal(runs, 0);
readonly.value = false; failure=undefined; const formLoad=page.loadList(); pending.at(-1)(result('REAL')); await formLoad; page.openNew(); page.nc.name = 'Preserve my input'; page.nc.threshold = 'bad'; await page.saveNew();
assert.equal(creates, 1); assert.equal(page.ncOpen.value, true); assert.equal(page.nc.name, 'Preserve my input');
assert.ok(messages.some((x) => x.includes('422')));

const stored={...demo,id:'QC-DB',name:'Published name',threshold:'≤ 1 小时',schedule:'手动',hasPublished:true,pending:{crId:'CR-DB',lockVersion:7,status:'草稿',isNew:false,definition:{name:'Saved draft',typeKey:'order',kind:'新鲜度',threshold:'≤ 2 小时',schedule:'手动'}}};
page.openEdit(stored);assert.equal(page.nc.name,'Saved draft','editor restores persisted CR data');page.nc.name='Unsaved user input';await page.saveNew();assert.equal(updates.length,1);assert.equal(updates[0].body.lockVersion,4,'a direct save uses the current working lock');assert.equal(updates[0].body.crId,undefined);assert.equal(page.nc.name,'Unsaved user input');assert.equal(page.ncOpen.value,true);assert.equal(stored.threshold,'≤ 1 小时','a failed save cannot mutate the live runtime definition');
await page.deleteCheck(stored);assert.equal(retires[0].body.lockVersion,4);assert.equal(stored.retired,undefined,'a failed retirement cannot retire locally');
page.state.items=[{...stored,hasPublished:false}];page.state.key=JSON.stringify([JSON.stringify(context),undefined,undefined,'全部',1,15]);const beforeRuns=runs;await page.runNow(false);assert.equal(runs,beforeRuns,'unpublished new drafts cannot run');

const oldTotal=page.state.total;const waitingPage=page.loadList();assert.equal(page.state.total,oldTotal,'same-context quality paging retains total');pending.at(-1)(result('REAL'));await waitingPage;
console.log('Quality integration checks passed (three KPIs, header timestamps, no demo fallback, stale identities/versions, history, readonly writes, failed save preservation and current locks).');
