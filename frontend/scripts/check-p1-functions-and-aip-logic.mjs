// Controlled SFC & VM checks for Phase P1 (Functions on Objects + AIP Logic + Function-backed Actions). No HTTP/DB/LLM.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

for (const path of [
  'pages/functions/FunctionSdkHelper.vue',
  'pages/functions/FunctionLlmEditor.vue',
  'pages/functions/RealFunctions.vue',
  'pages/ontology/parts/ActionExecutionEditor.vue',
]) {
  const raw = readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(raw, { filename: path });
  assert.deepEqual(errors, [], path);
  const script = compileScript(descriptor, { id: path });
  const tpl = compileTemplate({
    source: descriptor.template.content,
    filename: path,
    id: path,
    compilerOptions: { bindingMetadata: script.bindings, expressionPlugins: ['typescript'] },
  });
  assert.deepEqual(tpl.errors, [], path);
}

// Verify FunctionLlmEditor visual schema + ontology context binding roundtrip
const llmEditorSfc = parse(readFileSync(new URL('../src/pages/functions/FunctionLlmEditor.vue', import.meta.url), 'utf8')).descriptor;
const llmEditorJs = ts.transpileModule(
  `${llmEditorSfc.scriptSetup.content}\nexport { inputRows, outputMode, outputRows, addInputRow, addOutputRow, addContextBinding, updateBinding, appendVariable, variableTokens };`,
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } },
).outputText;

const specModel = vue.ref({
  modelUsage: 'qa',
  temperature: 0,
  systemPrompt: '系统规则',
  inputSchema: { type: 'object', properties: { asset_id: { type: 'string', description: '设备编号' } }, required: ['asset_id'], additionalProperties: false },
  outputSchema: { type: 'object', properties: { level: { type: 'string', enum: ['高', '中', '低'], description: '风险等级' } }, required: ['level'], additionalProperties: false },
  contextBindings: [],
});
const promptModel = vue.ref('评估设备状态');
const llmState = {};
const llmScope = vue.effectScope();
llmScope.run(() =>
  runInNewContext(llmEditorJs, {
    exports: llmState,
    defineProps: () => ({ disabled: false }),
    defineModel: name => (name === 'spec' ? specModel : promptModel),
    require: name => {
      if (name === 'vue') return { ...vue, onMounted() {} };
      if (name === '@/api/http') return { apiClient: () => ({ get: async () => ({ items: [] }) }), currentApiContext: () => ({ ontologyId: '1' }) };
      throw new Error(`Unexpected import ${name}`);
    },
  }),
);
await vue.nextTick();
assert.equal(llmState.inputRows.value[0].name, 'asset_id');
assert.equal(llmState.outputRows.value[0].enumText, '高, 中, 低');
llmState.addContextBinding();
llmState.updateBinding(0, { key: 'asset', kind: 'object', objectType: 'Asset', idParam: 'asset_id' });
await vue.nextTick();
assert.ok(llmState.variableTokens.value.includes('{{asset_id}}'));
assert.ok(llmState.variableTokens.value.includes('{{context.asset}}'));
llmState.appendVariable('{{context.asset}}');
assert.match(promptModel.value, /\{\{context\.asset\}\}/);
llmScope.stop();

// Verify ActionExecutionEditor supports Function-backed Actions (`op === '函数'`)
const actionExecSfc = parse(readFileSync(new URL('../src/pages/ontology/parts/ActionExecutionEditor.vue', import.meta.url), 'utf8')).descriptor;
const actionExecJs = ts.transpileModule(
  `${actionExecSfc.scriptSetup.content}\nexport { isFunction, functionSource, validate, sync };`,
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } },
).outputText;
const editModel = vue.ref({ op: '函数', obj: '*', field: '' });
let exposedEditor;
const execScope = vue.effectScope();
const execExports = {};
execScope.run(() =>
  runInNewContext(actionExecJs, {
    exports: execExports,
    defineProps: () => ({
      section: 'edits',
      action: { id: 'ACT-1', targetKind: 'Asset', targetApi: 'asset', target: '设备' },
      params: [{ api: 'asset_id', name: '设备编号', type: '对象引用 · Asset', required: true }],
      disabled: false,
    }),
    defineModel: () => editModel,
    defineExpose: val => { exposedEditor = val; },
    require: name => {
      if (name === 'vue') return { ...vue, onMounted: fn => fn() };
      if (name.endsWith('.vue')) return {};
      if (name === '@/api/action') {
        return {
          actionContextKey: () => 'ctx-1',
          getActionExecutionOptions: async () => ({
            objects: [{ id: 'Asset', name: '设备', api: 'asset', properties: [{ api: 'status', name: '状态', type: 'str' }] }],
            relations: [],
            functions: [{ id: 'FN-001', name: '计算派单编辑', version: 'v1.0.0', current: true, inputs: [{ name: 'asset_id', type: 'str' }] }],
            events: [],
            targets: [],
          }),
        };
      }
      throw new Error(`Unexpected import ${name}`);
    },
  }),
);
await new Promise(setImmediate);
assert.equal(execExports.isFunction.value, true);
assert.equal(exposedEditor.validate(), false, 'unbound function edit must fail validation');
execExports.functionSource.value = { function: 'FN-001', version: 'v1.0.0', inputs: { asset_id: { param: 'asset_id' } } };
await vue.nextTick();
assert.equal(exposedEditor.validate(), true, 'valid function-backed edit passes validation');
assert.deepEqual(JSON.parse(editModel.value.field), {
  function: 'FN-001',
  version: 'v1.0.0',
  inputs: { asset_id: { param: 'asset_id' } },
});
execScope.stop();

console.log('P1 Functions on Objects SDK helper, AIP Logic editor, and Function-backed Action checks passed.');
