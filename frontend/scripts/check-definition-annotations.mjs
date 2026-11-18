// Edited form logic in memory only. No application mount, HTTP, database or computation.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const files = ['functions/RealFunctions.vue', 'ontology/parts/RuleDefinitionEditor.vue', 'ontology/Rules.vue'];
let script;
for (const file of files) {
  const filename = file.split('/').at(-1);
  const source = readFileSync(new URL(`../src/pages/${file}`, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source, { filename });
  assert.deepEqual(errors, []);
  const compiled = compileScript(descriptor, { id: filename });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: filename,
    compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
  if (filename === 'RealFunctions.vue') script = descriptor.scriptSetup.content;
}

const ast = ts.createSourceFile('RealFunctions.ts', script, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
const names = new Set(['sourceForm', 'applyMetadataDraft', 'save']);
const statements = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.has(node.name?.text)
  || ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration => ['blankLlmSpec', 'blankForm', 'form'].includes(declaration.name.getText(ast))));
assert.equal(statements.length, 6);
const output = ts.transpileModule(`${statements.map(node => node.getText(ast)).join('\n')}\nexports.api = { form, sourceForm, applyMetadataDraft, save };`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const original = { name: 'calc', title: '计算', desc: '函数说明', timeoutS: 5, code: 'def calc(x: int, y: int) -> int:\n    return x + y',
  inputs: [{ name: 'x', desc: '原x' }, { name: 'y', desc: '原y' }], output: { desc: '原输出' },
  sampleIn: { x: 1, y: 2 }, sampleOut: 3, lockVersion: 7 };
const state = { exports: {}, reactive: value => value, saving: { value: false }, readonly: { value: false },
  formContext: { value: 'ctx' }, context: () => 'ctx', isNew: { value: false }, fn: { value: original },
  selectedTarget: { value: undefined }, formTab: { value: 'basic' }, createDefinitionCode: (prefix, separator = '_') => `${prefix}${separator}${'0'.repeat(16)}`,
  message: { warning: () => assert.fail('unexpected warning') },
  saveError: { value: '' }, fail: error => error.message, intent: {}, intentContext: {}, persisted: [],
};
state.persist = async value => state.persisted.push(value);
runInNewContext(output, state);
const api = state.exports.api;
Object.assign(api.form, api.sourceForm(original));
api.applyMetadataDraft({ inputDescriptions: [{ name: 'x', desc: '新x' }, { name: 'password', desc: '文本参数' }], outputDescription: '', sampleOut: null });
assert.equal(api.form.inputDescriptions.find(row => row.name === 'y').desc, '原y');
await api.save();
const saved = state.persisted[0].body;
assert.deepEqual(JSON.parse(JSON.stringify(saved.inputDescriptions)), [{ name: 'x', desc: '新x' }, { name: 'password', desc: '文本参数' }]);
assert.deepEqual(JSON.parse(JSON.stringify(saved.sampleIn)), original.sampleIn);
assert.equal(saved.outputDescription, '');
assert.equal(saved.sampleOut, null);
api.form.sampleIn = '[]';
await api.save();
assert.equal(state.persisted.length, 1);
assert.match(state.saveError.value, /示例输入须为 JSON 对象/);
api.form.sampleIn = '{}'; api.form.inputDescriptions = [{ name: 'x', desc: 3 }];
await api.save();
assert.equal(state.persisted.length, 1);
assert.match(state.saveError.value, /参数说明/);
assert.equal(api.form.inputDescriptions[0].desc, 3);
api.form.inputDescriptions = [{ name: 'x', desc: '一' }, { name: 'x', desc: '二' }];
await api.save();
assert.equal(state.persisted.length, 1);
assert.match(state.saveError.value, /参数名不能重复/);
Object.assign(api.form, api.sourceForm(original));
api.form.inputDescriptions.splice(0, 1);
await api.save();
assert.deepEqual(JSON.parse(JSON.stringify(state.persisted[1].body.inputDescriptions)), [{ name: 'x', desc: '' }]);
Object.assign(api.form, api.sourceForm(original));
api.form.inputDescriptions[1].desc = '';
await api.save();
assert.deepEqual(JSON.parse(JSON.stringify(state.persisted[2].body.inputDescriptions)), [{ name: 'y', desc: '' }]);
api.form.inputDescriptions.push({ name: '', desc: '' });
await api.save();
assert.equal(state.persisted.length, 3);
assert.match(state.saveError.value, /参数说明须填写参数名称/);
assert.equal(api.form.inputDescriptions.at(-1).name, '');
assert.equal(original.inputs[1].desc, '原y', 'editing description rows must not mutate the loaded baseline');
const formSource = readFileSync(new URL('../src/pages/functions/RealFunctions.vue', import.meta.url), 'utf8');
assert.ok(!formSource.includes('参数说明（JSON'));
assert.ok(formSource.includes('v-model:value="param.name"'));
assert.ok(formSource.includes('v-model:value="param.desc"'));
assert.ok(formSource.includes('参数说明'));
assert.ok(formSource.includes('示例输入（JSON 对象）'));
assert.ok(formSource.includes('示例输出（JSON）'));
assert.ok(!formSource.includes('default-active-key'));
console.log('Definition annotation forms, metadata prefill, unchanged parameter preservation and JSON validation passed.');
