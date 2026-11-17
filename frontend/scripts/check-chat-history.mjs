import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const raw = readFileSync(new URL('../src/pages/qa/components/QaUnifiedHistory.vue', import.meta.url), 'utf8');
const { descriptor } = parse(raw);
const script = compileScript(descriptor, { id: 'history' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'history', id: 'history',
  compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
const ast = ts.createSourceFile('history.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const selected = ast.statements.filter(node => ts.isFunctionDeclaration(node) && node.name.text === 'act'
  || ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration => ['states', 'itemKey'].includes(declaration.name.getText(ast))));
const events = [];
const state = { props: { disabled: false, canDelete: true }, menuId: { value: 'open' },
  emit: (...args) => events.push(args), exports: {} };
runInNewContext(ts.transpileModule(selected.map(node => node.getText(ast)).join('\n')
  + '\nObject.assign(exports,{act,states,itemKey});', { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText, state);
const session = { kind: 'session', id: 'S1' }, legacy = { kind: 'tasklegacy', id: 'T1' };
assert.equal(state.exports.itemKey(session), 'session:S1');
assert.equal(state.exports.states.completed, undefined);
assert.equal(state.exports.states.cancelled, '已取消');
state.exports.act('rename', legacy);
assert.equal(events.length, 0);
state.exports.act('rename', session);
assert.equal(events.at(-1)[0], 'rename');
state.exports.act('delete', legacy);
assert.equal(events.at(-1)[0], 'delete');
state.props.disabled = true;
state.exports.act('delete', session);
state.props.disabled = false;
state.props.canDelete = false;
state.exports.act('rename', session);
assert.equal(events.length, 2, 'busy and permission guards must block both menu actions');
assert.match(raw, /history-row:focus-within/);
assert.match(raw, /act\('rename', item\)/);
assert.match(raw, /text-overflow: ellipsis/);
assert.match(raw, /white-space: nowrap/);
assert.doesNotMatch(raw, /<time|history-meta|-webkit-line-clamp|<a-dropdown/);
for (const file of ['router.py', 'workbench_service.py']) {
  const source = readFileSync(new URL(`../../backend/app/modules/qa/${file}`, import.meta.url), 'utf8');
  assert.doesNotMatch(source, /\.title\s*=\s*(?:question|body\.message)\[/, 'a question cannot replace the user-controlled session name');
}
const sessionSource = readFileSync(new URL('../src/pages/qa/useQaSession.ts', import.meta.url), 'utf8');
assert.doesNotMatch(sessionSource, /\.title\s*=\s*q\.slice/);
for (const file of ['qa/BusinessGoals.vue', 'office/OfficeMaintenance.vue']) {
  const source = readFileSync(new URL(`../src/pages/${file}`, import.meta.url), 'utf8');
  assert.doesNotMatch(source, /line-clamp:\s*2/);
}
console.log('Chat history passed: compact template, action guards, stable keys, terminal-state labels and keyboard discovery.');
