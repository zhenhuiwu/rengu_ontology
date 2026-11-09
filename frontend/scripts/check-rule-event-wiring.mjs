// Pure wiring evaluation and delayed metadata reads; no HTTP, event writes, CDC or rule execution.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { computed, ref, reactive } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const exports = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/pages/ontology/parts/ruleEventWiring.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports });
const rule = { id: 'R-002', objKind: 'OfficeDevice', trigger: { eventId: 'Changed', enabled: true } };
const event = subscriptions => ({ id: 'Changed', objKind: 'OfficeDevice', subscriptions });
const target = { name: 'office followup', kind: '规则', ruleId: 'R-002', status: '启用' };
assert.equal(exports.ruleEventWiring(rule, event([{ ...target, ruleId: 'R-001' }])).title, '缺少规则订阅接线');
assert.equal(exports.ruleEventWiring(rule, event([{ ...target, kind: '通知' }])).title, '缺少规则订阅接线');
assert.equal(exports.ruleEventWiring(rule, event([{ ...target, status: '停用' }])).title, '对应规则订阅未启用');
assert.equal(exports.ruleEventWiring(rule, event([target])), null, 'configured subscriptions render no explanatory banner');
assert.equal(exports.ruleEventWiring(rule, event([target, { ...target, name: 'duplicate' }])).title, '存在多条规则订阅');
assert.equal(exports.ruleEventWiring(rule, undefined).title, '无法确认事件接线');
assert.equal(exports.ruleEventWiring(rule, event(undefined)).title, '订阅信息尚未取得');
assert.equal(exports.ruleEventWiring(rule, event([target]), true), null);
assert.equal(exports.ruleEventWiring({ ...rule, trigger: { ...rule.trigger, enabled: false } }, event([target])).title, '规则触发未启用');
for (const name of ['Rules', 'parts/RuleDefinitionEditor', 'parts/RuleScheduleRuns', 'parts/interfaces/InterfaceRules']) {
  const filename = `${name}.vue`, source = readFileSync(new URL(`../src/pages/ontology/${filename}`, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source, { filename }); assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: name });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: name, compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
}
const source = readFileSync(new URL('../src/pages/ontology/Rules.vue', import.meta.url), 'utf8');
assert.doesNotMatch(source, /订阅保存后立即生效|以上仅核对|eventWiring\.detail|只读取当前身份可见/);
assert.match(source, /v-if="wiringMetaError \|\| eventWiring"/);
const editorSource = readFileSync(new URL('../src/pages/ontology/parts/RuleDefinitionEditor.vue', import.meta.url), 'utf8');
assert.doesNotMatch(editorSource, /请查看下方接线状态|需后台调度|trigger-note/);
const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const tree = ts.createSourceFile('Rules.ts', script, ts.ScriptTarget.Latest, true);
const method = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'refreshWiringMeta');
const remote = reactive({ meta: null }), pending = [], scope = { key: '8' };
const state = { wiringMetaLoading: ref(false), wiringMetaError: ref(''), wiringMetaKey: ref('') };
const loader = {};
runInNewContext(ts.transpileModule(`let mounted=true, wiringMetaSeq=0; ${method.getText(tree)}; export {refreshWiringMeta};`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, {
  exports: loader, remote, ...state, dynamicContextKey: () => scope.key,
  getRulesMeta: () => new Promise(resolve => pending.push(resolve)), crErrText: String, readFail: error => { throw error; },
});
const old = loader.refreshWiringMeta(); scope.key = '9'; const fresh = loader.refreshWiringMeta();
pending[1]({ scope: '9' }); await fresh; pending[0]({ scope: '8' }); await old;
assert.equal(remote.meta.scope, '9'); assert.equal(state.wiringMetaKey.value, '9');
assert.ok(source.includes('event: wiringEvent.value.id, tab: \'subs\''));
const summaryNames = new Set(['actSystem', 'actIdemKey']);
const summarySource = tree.statements.filter(node => ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration => summaryNames.has(declaration.name.getText(tree)))).map(node => node.getText(tree)).join('\n');
const summary = {}, summaryRule = ref({ actionTypeId: 'submit_fixture_ticket' }), actType = ref({ id: 'submit_fixture_ticket' });
const actionSummaryReady = ref(false), actionSummaryError = ref('');
runInNewContext(ts.transpileModule(`${summarySource}; export {actSystem,actIdemKey};`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: summary, computed, rule: summaryRule, actType, actionSummaryReady, actionSummaryError });
assert.equal(summary.actSystem.value, '正在读取动作配置');
assert.equal(summary.actIdemKey.value, '正在读取动作配置');
actionSummaryError.value = 'metadata unavailable'; assert.equal(summary.actSystem.value, '未取得动作详情');
actType.value = { id: 'submit_fixture_ticket', sysId: 'EXT-N02', system: '办公工单模拟系统', idemKey: 'Idempotency-Key' }; actionSummaryReady.value = true;
assert.equal(summary.actSystem.value, '办公工单模拟系统'); assert.equal(summary.actIdemKey.value, 'Idempotency-Key');
actType.value = { id: 'internal', sysId: null }; assert.equal(summary.actSystem.value, '本体（无外部写回）');
assert.equal(summary.actIdemKey.value, '详情未提供幂等键配置');
const interfaceSource = parse(readFileSync(new URL('../src/pages/ontology/parts/interfaces/InterfaceRules.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
const interfaceTree = ts.createSourceFile('InterfaceRules.ts', interfaceSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
const outputMethod = interfaceTree.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'output');
const outputExports = {}, interfaceForm = ref({ output: '告警', bindings: { Order: { autoStage: { enabled: true, actionTypeId: 'keep-binding' } } } });
runInNewContext(ts.transpileModule(`${outputMethod.getText(interfaceTree)}; export {output};`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: outputExports, form: interfaceForm });
outputExports.output('通知');
assert.equal(interfaceForm.value.output, '通知');
assert.equal(interfaceForm.value.bindings.Order.autoStage.enabled, false);
assert.equal(interfaceForm.value.bindings.Order.autoStage.actionTypeId, 'keep-binding');
console.log('Rule/event wiring, incomplete metadata, historical isolation, stale reads and SFC checks passed.');
