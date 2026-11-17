import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileTemplate } from '@vue/compiler-sfc';

const compilerOptions = { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 };
const source = readFileSync(new URL('../src/pages/qa/components/QaScopeDialog.vue', import.meta.url), 'utf8');
const { descriptor } = parse(source);
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'QaScopeDialog.vue', id: 'scope' }).errors, []);
assert.match(source, /GoalScopePicker/);
assert.doesNotMatch(descriptor.template.content, /GoalCriterion|预算|验收条件|objectType/);
const script = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { save, refresh, scope, blocked, needsRefresh, error };`, { compilerOptions }).outputText;
function harness(api = {}) {
  const task = {
    id: 'goal-1', version: 7, goalRevision: 1, goal: '按原标准办理维修', state: 'waiting_input',
    goalRuntime: {
      domain: 'office-maintenance', mode: 'auto', authorization: 'approved_plan', deliverable: 'business',
      scope: [], acceptance: { kind: 'object', objectType: 'asset', objectId: 'A', field: 'status', expected: 'done' },
      officeRequirement: { outcome: 'closed', assignee: 'person-1' }, deadline: '2026-11-20T00:00:00Z',
    },
  };
  const props = vue.reactive({ task, disabled: false });
  const context = vue.reactive({ ontologyId: '23' }), app = vue.reactive({ workspaceEpoch: 1 });
  const open = vue.ref(false), events = [], calls = [], exports = {}, effects = vue.effectScope();
  const originals = {
    vue: { ...vue, onBeforeUnmount() {} },
    '@/api/http': { currentApiContext: () => ({ ...context }), isApiError: error => typeof error.status === 'number' },
    '@/api/goals': {
      revise: async (task, body) => { calls.push(['revise', task.version, body]); return { ...task, version: task.version + 1 }; },
      detail: async id => { calls.push(['detail', id]); return { ...task, version: 8 }; },
      ...api,
    },
    '@/stores/app': { useAppStore: () => app }, '@/stores/auth': { useAuthStore: () => ({ user: { code: 'user-1' } }) },
  };
  effects.run(() => runInNewContext(script, {
    exports, structuredClone, defineModel: () => open, defineProps: () => props,
    defineEmits: () => (...args) => events.push(args), require: name => name.endsWith('.vue') ? {} : originals[name],
  }));
  const show = async () => { open.value = true; await vue.nextTick(); };
  return { ...exports, open, show, props, context, app, events, calls, effects };
}
const h = harness();
await h.show();
assert.equal(h.blocked.value, true, 'a concrete object selection is required');
h.scope.value = [{ objectType: 'office.asset', objectIds: ['A'] }];
await h.save();
assert.equal(h.calls.length, 1);
const body = h.calls[0][2];
assert.equal(h.calls[0][1], 7);
assert.equal(body.mode, 'plan', 'changing a previously approved scope requires fresh approval');
assert.equal(body.goal, h.props.task.goal);
assert.equal(body.deadline, h.props.task.goalRuntime.deadline);
assert.deepEqual(body.acceptance, vue.toRaw(h.props.task.goalRuntime.acceptance));
assert.deepEqual(body.officeRequirement, vue.toRaw(h.props.task.goalRuntime.officeRequirement));
assert.equal(h.events[0][0], 'update');
assert.equal(h.open.value, false);

const stale = harness();
await stale.show();
stale.scope.value = [{ objectType: 'office.asset', objectIds: ['A'] }];
stale.props.task.version++;
await stale.save();
assert.equal(stale.calls.length, 0, 'an updated original task cannot be rebound without review');
await stale.refresh();
assert.deepEqual(stale.calls, [['detail', 'goal-1']]);

let release;
const pending = new Promise(resolve => { release = resolve; });
const switching = harness({ revise: () => pending });
await switching.show();
switching.scope.value = [{ objectType: 'office.asset', objectIds: ['A'] }];
const saving = switching.save();
await switching.save();
switching.context.ontologyId = '24';
await vue.nextTick();
release({ ...switching.props.task, version: 8 });
await saving;
assert.equal(switching.events.length, 0);
assert.equal(switching.open.value, false);

let attempts = 0;
const uncertain = harness({ revise: async () => { attempts++; throw new Error('network failure'); } });
await uncertain.show();
uncertain.scope.value = [{ objectType: 'office.asset', objectIds: ['A'] }];
await uncertain.save();
assert.equal(uncertain.needsRefresh.value, true);
await uncertain.save();
assert.equal(attempts, 1, 'an uncertain revision is read back before another submission');
await uncertain.refresh();
assert.deepEqual(uncertain.calls, [['detail', 'goal-1']]);
for (const instance of [h, stale, switching, uncertain]) instance.effects.stop();
const pickerSource = readFileSync(new URL('../src/pages/qa/components/GoalScopePicker.vue', import.meta.url), 'utf8');
const picker = parse(pickerSource).descriptor;
assert.deepEqual(compileTemplate({ source: picker.template.content, filename: 'GoalScopePicker.vue', id: 'picker' }).errors, []);
const pickerScript = ts.transpileModule(`${picker.scriptSetup.content}\nexport { type as selectedType, chosen, add, officeSelection };`, { compilerOptions }).outputText;
async function pickerHarness(compact) {
  const exports = {}, calls = [], model = vue.ref([]), effects = vue.effectScope();
  effects.run(() => runInNewContext(pickerScript, {
    exports, defineModel: () => model, defineProps: () => ({ office: true, compact }),
    require: name => name === 'vue' ? vue : name === '@/api/goals' ? {
      scopeOptions: async (...args) => { calls.push(args); return { items: [{ id: 'A', name: '会议室打印机' }], nextPage: null }; },
    } : name === '@/api/office' ? {
      assets: async (...args) => { calls.push(['office.asset', ...args]); return { items: [{ id: 'A', name: '会议室打印机' }], size: 20, total: 1 }; },
    } : {},
  }));
  await vue.nextTick();
  return { ...exports, calls, model, effects };
}
const compactPicker = await pickerHarness(true);
assert.equal(compactPicker.selectedType.value[0], 'office.asset');
assert.equal(compactPicker.calls[0][0], 'office.asset');
compactPicker.model.value = [{ objectType: 'other-type', objectIds: ['B'] }];
compactPicker.officeSelection.value = ['A'];
assert.equal(compactPicker.model.value.find(row => row.objectType === 'office.asset').objectIds[0], 'A');
assert.equal(compactPicker.model.value.find(row => row.objectType === 'other-type').objectIds[0], 'B');
compactPicker.officeSelection.value = [];
assert.equal(compactPicker.model.value.some(row => row.objectType === 'office.asset'), false);
assert.equal(compactPicker.model.value[0].objectType, 'other-type');
const managementPicker = await pickerHarness(false);
assert.equal(managementPicker.selectedType.value.length, 0);
assert.equal(managementPicker.calls.length, 0, 'the existing management picker keeps its original type selection');
compactPicker.effects.stop(); managementPicker.effects.stop();
console.log('Scope binding preserves original task contracts, approval semantics, versions and context.');
