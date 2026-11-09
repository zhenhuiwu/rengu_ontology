// Only the real form initialization block is exercised. No API, browser or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';

const source = readFileSync(new URL('../src/pages/functions/RealFunctions.vue', import.meta.url), 'utf8');
const start = source.indexOf("const formInit = ref('')"), end = source.indexOf('let assistantRequestId', start);
assert.ok(start > 0 && end > start);
const block = source.slice(start, end);
const scope = vue.effectScope(), state = {}, ctx = vue.reactive({ ontologyId: '14' });
const route = vue.reactive({ form: 'new' });
const blankForm = () => ({ name: '', title: '', code: '', runtimeMode: 'local' });
const form = vue.reactive(blankForm());
scope.run(() => runInNewContext(ts.transpileModule(`${block}\nexports.state={formContext,formInit,formDirty,saveError};`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, {
  exports: state, ...vue, form, blankForm, fn: vue.ref(), sourceForm: value => value,
  q: key => route[key], context: () => JSON.stringify(ctx), useUnsavedGuard: () => action => action(),
}));
assert.equal(state.state.formContext.value, JSON.stringify(ctx), 'direct form=new entry binds the initialized context immediately');
assert.equal(state.state.formInit.value, JSON.stringify(form));
assert.equal(state.state.formDirty.value, false);
form.title = '尚未保存的任务函数';
await vue.nextTick();
assert.equal(form.title, '尚未保存的任务函数', 'typing cannot rerun initialization');
assert.equal(state.state.formDirty.value, true);
ctx.ontologyId = '15';
await vue.nextTick();
assert.equal(form.title, '尚未保存的任务函数', 'switching ontology preserves the dirty draft');
assert.equal(state.state.formContext.value, JSON.stringify({ ontologyId: '14' }), 'a dirty draft remains bound to its original ontology');
assert.match(state.state.saveError.value, /已切换/);
scope.stop();
console.log('direct function form entry initialization and dirty ontology isolation passed');
