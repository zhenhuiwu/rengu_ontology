// In-memory component regression: no backend, database, browser or service lifecycle.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'src/pages/ontology/parts/object/LifecycleContractEditor.vue';
const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
assert.deepEqual(errors, []);
const compiled = compileScript(descriptor, { id: 'lifecycle-contract' });
assert.deepEqual(compileTemplate({ filename, id: 'lifecycle-contract', source: descriptor.template.content,
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const source = ts.transpileModule(tree.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(tree)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
const scope = effectScope(), emitted = [];
const props = reactive({ kind: 'guard', value: '人工确认库存', stateField: 'phase',
  fields: [{ api: 'count', name: '库存', type: 'number' }, { api: 'phase', name: '阶段', type: 'string' },
    { api: 'secret', name: '敏感', sensitive: true }], params: [{ api: 'total', name: '总数' }] });
const context = { computed, ref, watch, defineProps: () => props,
  defineEmits: () => (name, value) => { emitted.push([name, value]); if (name === 'update:value') props.value = value; } };
vm.createContext(context);
scope.run(() => vm.runInContext(source + '\nthis.editor = { rows, note, legacy, choices, problem, add, convert };', context));
const e = context.editor;
assert.equal(e.legacy.value, true);
assert.equal(e.note.value, '人工确认库存');
assert.equal(emitted.filter(([name]) => name === 'update:value').length, 0, 'opening legacy text never converts silently');
e.convert(); await nextTick();
assert.equal(JSON.parse(props.value).note, '人工确认库存');
e.add(); await nextTick();
assert.ok(e.problem.value);
Object.assign(e.rows.value[0], { field: 'count', op: 'gte', type: 'number', value: 3 }); await nextTick();
assert.equal(e.problem.value, '');
assert.deepEqual(JSON.parse(props.value).all, [{ field: 'count', op: 'gte', value: 3 }]);
assert.equal(e.choices.value.some(p => p.value === 'secret'), false);
props.kind = 'effect'; props.value = ''; await nextTick();
e.add(); await nextTick();
Object.assign(e.rows.value[0], { field: 'count', source: 'param', param: 'total' }); await nextTick();
assert.equal(e.problem.value, '');
assert.deepEqual(JSON.parse(props.value).set, { count: { param: 'total' } });
assert.equal(e.choices.value.some(p => p.value === 'phase'), false, 'effects never assign the selected state again');
scope.stop();
console.log('Lifecycle contract editor: legacy preservation, typed conditions, actual parameter effects and SFC checks passed.');
