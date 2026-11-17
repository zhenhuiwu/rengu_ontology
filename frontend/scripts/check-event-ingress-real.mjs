// Execute the actual event drawer resolver with real pending/unknown-latency API data.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileTemplate } from '@vue/compiler-sfc';
const tick = () => new Promise(setImmediate);
let real = true;
const event = { id: 'producer-actual', typeId: 'actual_type', at: '2026-10-26 10:00:00',
  objId: 'actual-object', objLabel: 'actual-object', summary: '已接收，投递器未配置', outcome: '待投递',
  subscribers: 0, dedupKey: 'actual-key', latencyMs: null, ingestedAt: '2026-10-26 10:00:01',
  source: 'actual-source', traceId: 'actual-trace', ontologyVersion: 'v2026.10.5' };
const outcomeExports = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/utils/eventOutcome.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: outcomeExports });
assert.equal(outcomeExports.eventOutcomeText({outcome:'已投递',subscribers:0,summary:'无订阅方，无需投递'}),'无需投递');
assert.equal(outcomeExports.eventOutcomeText({outcome:'已投递',subscribers:1,summary:'已完成'}),'已投递');
assert.equal(outcomeExports.eventOutcomeText({outcome:'待投递',subscribers:0,summary:'等待处理'}),'待投递');
const dependencies = {
  '@/utils/eventOutcome': outcomeExports,
  '@/utils/dateTime': (() => { const exports = {}; runInNewContext(ts.transpileModule(readFileSync(new URL('../src/utils/dateTime.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports }); return exports; })(),
  vue, '@/api/action': { actionApi: { isReal: () => real }, dynamicApi: { isReal: () => true },
    getEvent: async () => event, eventTypes: () => [{ id: 'actual_type', name: '实际类型' }] },
  '@/api/http': { currentApiContext: () => ({ demoAs: 'actual-user' }) },
  '@/api/fallback': { backend: { down: false }, fallBackIfDown: () => false },
  '@/mock/dynamic': { RULES: {}, ALERTS: [] },
  '@/mock/actionEvent': { eventById: () => { throw new Error('real event must never consult mock'); } },
};
const source = readFileSync(new URL('../src/components/actionEventResolvers.ts', import.meta.url), 'utf8');
const result = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const exports = {};
runInNewContext(result, { exports, require: key => { assert.ok(key in dependencies, key); return dependencies[key]; } });
const resolve = exports.ACTION_EVENT_RESOLVERS.event;
assert.equal(resolve(event.id).status.text, '加载中');
await tick();
const view = resolve(event.id);
assert.equal(view.status.text, '待投递');
assert.equal(view.status.color, 'warning');
assert.ok(view.fields.some(f => f.label === '处理延迟' && f.value.includes('未知')));
assert.ok(view.fields.some(f => f.label === '本体版本' && f.value === event.ontologyVersion));
assert.ok(view.fields.some(f => f.label === '生产来源' && f.value === event.source));
assert.equal(view.timeline.length, 1);
assert.equal(view.timeline[0].status, 'warn');
assert.ok(!view.timeline.some(t => /已投递|重试成功|回执成功/.test(t.text)));
const page = readFileSync(new URL('../src/pages/ontology/EventTypes.vue', import.meta.url), 'utf8');
assert.ok(page.includes("s?.p95 ?? null"));
assert.ok(page.includes("record.latencyMs == null ? '未知'"));
assert.ok(page.includes("...(real ? ['待投递'] : [])"));
const { descriptor } = parse(page);
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'EventTypes.vue', id: 'event-ingress' }).errors, []);
assert.match(descriptor.template.content, /<CatalogPage/);
assert.match(descriptor.template.content, /<DetailPage/);
assert.match(descriptor.template.content, /<SubPage/);
const deliverySection = descriptor.template.content.slice(descriptor.template.content.indexOf("tab === 'delivery'"), descriptor.template.content.indexOf('</DetailPage>'));
assert.doesNotMatch(deliverySection, /最近事件|订阅方|recentTop/, 'delivery tab hides subscriber and recent-event summaries');
assert.match(descriptor.template.content, /tab === 'subs'/);
assert.match(descriptor.template.content, /runsView === 'recent'/);
const ast = ts.createSourceFile('event.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const loadRt = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'loadRt').getText();
assert.doesNotMatch(loadRt, /listEvents/, 'overview does not fetch hidden recent events');
assert.match(loadRt, /getEventStats/);
console.log('Real event pending state, unknown latency, actual ingress metadata and no fabricated delivery checks passed.');
