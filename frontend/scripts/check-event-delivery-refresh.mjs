// Actual list, drawer handler and event resolver. Controlled promises; no HTTP, model or DB.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
const context = vue.reactive({ ontologyId: '8', demoAs: 'admin', ver: '', previewAs: '' });
const key = () => JSON.stringify(context);
const events = [], deliveries = [], emitted = [];
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
const api = { actionApi: { isReal: () => true }, dynamicApi: { isReal: () => true }, actionContextKey: key,
  eventTypes: () => [{ id: 'fixture', name: 'Fixture event' }],
  getEvent: id => { const d = deferred(); events.push({ id, key: key(), ...d }); return d.promise; },
  getEventDeliveries: (id, page) => { const d = deferred(); deliveries.push({ id, page, ...d }); return d.promise; } };
function load(name, deps, expose = '', globals = {}) {
  const path = `../src/components/${name}`;
  let source = readFileSync(new URL(path, import.meta.url), 'utf8');
  if (name.endsWith('.vue')) {
    const { descriptor, errors } = parse(source, { filename: name }); assert.deepEqual(errors, []);
    const script = compileScript(descriptor, { id: name });
    assert.deepEqual(compileTemplate({ id: name, filename: name, source: descriptor.template.content,
      compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
    source = descriptor.scriptSetup.content;
  }
  source = source.replaceAll('import.meta.env.DEV', 'false');
  const exports = {};
  runInNewContext(ts.transpileModule(`${source}\n${expose}`, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText,
  { exports, ...globals, require: dep => dep.endsWith('.vue') ? {} : (assert.ok(dep in deps, dep), deps[dep]) });
  return exports;
}
const resolver = load('actionEventResolvers.ts', { vue, '@/api/action': api, '@/api/http': { currentApiContext: () => context },
  '@/utils/dateTime': load('../utils/dateTime.ts', {}),
  '@/utils/eventOutcome': load('../utils/eventOutcome.ts', {}),
  '@/api/fallback': { backend: { down: false }, fallBackIfDown: () => false }, '@/mock/dynamic': {}, '@/mock/actionEvent': {} });
const resolve = id => resolver.ACTION_EVENT_RESOLVERS.event(id);
const event = (id, outcome) => ({ id, typeId: 'fixture', at: '2026-11-05 12:00:00', objLabel: 'Fixture', summary: outcome,
  dedupKey: id, outcome, latencyMs: 4 });
resolve('A'); const initial = events.at(-1);
const target = vue.reactive({ target: { kind: 'event', id: 'A' }, level: 1 });
const drawerScope = vue.effectScope(); let drawer;
drawerScope.run(() => { drawer = load('DrawerPanel.vue', {
  vue: { ...vue, provide() {} }, '@/api/action': api, './actionEventResolvers': resolver,
  './objectRegistry': { resolveObject: (_kind, id) => resolve(id) }, '@ant-design/icons-vue': {}, 'ant-design-vue': {},
  '@/composables/useDrawer': { useDrawer: () => ({}) }, '@/stores/confirm': { useConfirmStore: () => ({}) },
  '@/mock/paginate': { paginate: items => ({ items, total: items.length }) }, '@/mock': {}, '@/api/config': { anyReal: () => true },
}, 'export { refreshEvent, view };', { defineProps: () => target }); });
const listProps = vue.reactive({ eventId: 'A' });
const listScope = vue.effectScope(); let list;
listScope.run(() => { list = load('EventDeliveries.vue', { vue, '@/api/action': api, './deliveryPresentation': {} },
  'export { load, rows };', { defineProps: () => listProps,
    defineEmits: () => (name, id) => { emitted.push({ name, id }); drawer.refreshEvent(id); } }); });
async function tick() { for (let i = 0; i < 5; i++) await Promise.resolve(); await vue.nextTick(); }
const result = { items: [{ id: 'D1', state: 'delivered' }], page: 1, total: 25, size: 10 };
deliveries.at(-1).resolve(result); await tick();
assert.equal(emitted.at(-1).id, 'A'); assert.equal(events.length, 2, 'success must refetch authoritative event DTO');
events.at(-1).resolve(event('A', '部分投递')); await tick();
initial.resolve(event('A', '待投递')); await tick();
assert.equal(drawer.view.value.status.text, '部分投递', 'partial page items never determine whole-event status');
assert.equal(drawer.view.value.fields.find(f => f.label === '载荷摘要').value, '部分投递');
assert.equal(drawer.view.value.timeline[0].desc, '部分投递', 'title, fields and timeline share one fresh DTO');
drawer.refreshEvent('A'); const switched = events.at(-1);
target.target = { kind: 'event', id: 'B' }; target.target = { kind: 'event', id: 'A' };
switched.resolve(event('A', 'STALE SELECTION')); await tick(); assert.equal(resolve('A').status.text, '部分投递');
drawer.refreshEvent('A'); const scoped = events.at(-1); context.ontologyId = '9'; context.ontologyId = '8';
scoped.resolve(event('A', 'STALE ONTOLOGY')); await tick(); assert.equal(resolve('A').status.text, '部分投递');
drawer.refreshEvent('A'); const unmounted = events.at(-1); drawerScope.stop();
unmounted.resolve(event('A', 'STALE UNMOUNT')); await tick(); assert.equal(resolve('A').status.text, '部分投递');
const pending = list.load(), oldList = deliveries.at(-1), count = emitted.length;
listScope.stop(); oldList.resolve(result); await pending; assert.equal(emitted.length, count, 'unmounted child cannot refresh parent');
console.log('Event delivery refresh passed: authoritative DTO/cache, coherent header/fields/timeline, partial-page isolation, selection/context/unmount fencing and SFC compile (offline).');
