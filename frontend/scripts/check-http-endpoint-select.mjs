// Pure SFC promise checks; no HTTP, model or database calls.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import postcss from 'postcss';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
const filename='HttpEndpointSelect.vue';
const {descriptor}=parse(fs.readFileSync(new URL('../src/pages/ontology/parts/HttpEndpointSelect.vue',import.meta.url),'utf8'),{filename});
assert.match(descriptor.template.content, /:disabled="disabled \|\| !modelValue.sysId \|\| loading"/);
const compiled=compileScript(descriptor,{id:filename});
assert.deepEqual(compileTemplate({id:filename,filename,source:descriptor.template.content,compilerOptions:{bindingMetadata:compiled.bindings}}).errors,[]);
const props=vue.reactive({modelValue:{sysId:'A',httpEndpointId:'old',endpoint:'POST /old',idemKey:'run.id',httpMapping:{request:[{target:'id',source:'objId'}]}}});
const context=vue.reactive({ontologyId:'10'}), emissions=[], errors=[];
let unmount, nextFetch=async()=>({endpoints:[{id:'new',name:'new',purpose:'action',method:'POST',path:'/new',httpMapping:null},{id:'health',purpose:'probe'}]});
const exports={};
vm.runInNewContext(ts.transpileModule(descriptor.scriptSetup.content+'\nexports.load=loadEndpoints;exports.choose=choose;exports.endpoints=endpoints;exports.loading=loading;', {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{
  exports,defineProps:()=>props,defineEmits:()=>(...args)=>emissions.push(args),require:name=>{
    if(name==='vue')return {...vue,watch(){},onBeforeUnmount:fn=>{unmount=fn;}};
    if(name==='ant-design-vue')return {message:{error:text=>errors.push(text)}};
    if(name==='@/api/http')return {currentApiContext:()=>context,isApiError:()=>false};
    if(name==='@/api/integration')return {getExtSystem:async()=>({endpoint:'http://127.0.0.1:8768'}),getHttpEndpoints:()=>nextFetch()};
    throw Error(name);
  },
});
await exports.load();
assert.deepEqual(Array.from(exports.endpoints.value,x=>x.id),['new']);
assert.equal(emissions.length,0,'refresh does not overwrite saved/unsaved selection and mappings');
assert.equal(props.modelValue.httpEndpointId,'old');
exports.choose('new');
assert.equal(emissions.at(-1)[1].endpoint,'POST /new');
assert.equal(emissions.at(-1)[1].idemKey,'run.id');
nextFetch=async()=>{throw Error('directory unavailable');};
await exports.load();assert.match(errors.at(-1),/directory unavailable/);
assert.equal(props.modelValue.httpEndpointId,'old');
const deferred=()=>{let resolve;const promise=new Promise(ok=>{resolve=ok;});return {promise,resolve};};
const old=deferred();nextFetch=()=>old.promise;
const oldLoad=exports.load();await new Promise(setImmediate);
props.modelValue.sysId='B';nextFetch=async()=>({endpoints:[{id:'B',purpose:'action'}]});await exports.load();
old.resolve({endpoints:[{id:'A',purpose:'action'}]});await oldLoad;
assert.deepEqual(Array.from(exports.endpoints.value,x=>x.id),['B'],'late system A never replaces B');
const previousOntology=deferred();nextFetch=()=>previousOntology.promise;
const contextLoad=exports.load();await new Promise(setImmediate);context.ontologyId='11';
previousOntology.resolve({endpoints:[{id:'foreign',purpose:'action'}]});await contextLoad;
assert.equal(exports.endpoints.value.length,0,'a changed ontology rejects an old response even before its watcher runs');
const closed=deferred();nextFetch=()=>closed.promise;
const closedLoad=exports.load();await new Promise(setImmediate);unmount();closed.resolve({endpoints:[{id:'closed',purpose:'action'}]});await closedLoad;
assert.equal(exports.endpoints.value.length,0,'unmounted form rejects late endpoint data');
console.log('HTTP endpoint refresh: preserve inputs, reload failure, system/ontology races and unmount checks passed.');

const mappingFile = '../src/pages/ontology/ActionHttpMappingEditor.vue';
const { descriptor: mappingDescriptor, errors: mappingErrors } = parse(fs.readFileSync(new URL(mappingFile, import.meta.url), 'utf8'), { filename: mappingFile });
assert.deepEqual(mappingErrors, []);
const mappingScript = compileScript(mappingDescriptor, { id: 'http-mapping' });
assert.deepEqual(compileTemplate({ id: 'http-mapping', filename: mappingFile, source: mappingDescriptor.template.content,
  compilerOptions: { bindingMetadata: mappingScript.bindings, expressionPlugins: ['typescript'] } }).errors, []);
const styles = postcss.parse(mappingDescriptor.styles[0].content);
const declaration = (selector, property) => {
  let value;
  styles.walkRules(selector, rule => rule.walkDecls(property, item => { value = item.value; }));
  return value;
};
assert.equal(declaration('.row', 'flex-wrap'), 'wrap', 'request fields wrap at their actual container width');
assert.equal(declaration('.request-target', 'flex'), '1 1 200px');
assert.equal(declaration('.request-source', 'flex'), '1 1 180px');
assert.equal(declaration('.fixed-value', 'flex'), '2 1 280px');
assert.equal(declaration('.fixed-type', 'flex'), '0 0 96px');
assert.doesNotMatch(mappingDescriptor.styles[0].content, /width:\s*210px/);
assert.doesNotMatch(mappingDescriptor.template.content, /<p class="hint">/);
assert.match(mappingDescriptor.template.content, /<InfoTip text="响应字段名/);
assert.match(mappingDescriptor.template.content, /v-if="lifecycleIssue"/);

{
  const path = '../src/pages/data/ExternalSystems.vue';
  const { descriptor: host, errors } = parse(fs.readFileSync(new URL(path, import.meta.url), 'utf8'), { filename: path });
  assert.deepEqual(errors, []);
  const script = compileScript(host, { id: path });
  assert.deepEqual(compileTemplate({ id: path, filename: path, source: host.template.content,
    compilerOptions: { bindingMetadata: script.bindings, expressionPlugins: ['typescript'] } }).errors, []);
  const modal = host.template.content.match(/<a-modal[^>]*:open="!!endpointEdit"[^>]*>/)?.[0];
  assert.ok(modal, `${path} retains its existing modal`);
  assert.match(modal, /:body-style="[^"]*maxHeight: '(?:65|72)vh', overflowY: 'auto'/, 'only the modal body scrolls');
}
{
  const path = '../src/pages/ontology/ActionTypes.vue';
  const { descriptor: host, errors } = parse(fs.readFileSync(new URL(path, import.meta.url), 'utf8'), { filename: path });
  assert.deepEqual(errors, []);
  const script = compileScript(host, { id: path });
  assert.deepEqual(compileTemplate({ id: path, filename: path, source: host.template.content,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  assert.match(host.template.content, /<FormModal/);
  assert.match(host.template.content, /<HttpEndpointSelect/);
  assert.match(host.template.content, /<ActionHttpMappingEditor/);
  assert.doesNotMatch(host.template.content, /v-model:open="editor\.open"|min\(900px/);
}

const mappingProps = vue.reactive({ modelValue: {
  request: [{ target: 'device_id', source: 'objId' }],
  response: { status: 'status', receiptId: 'receipt', reason: '', code: '', success: 'SUCCESS', failed: 'FAILED', unknown: 'UNKNOWN' },
}, params: [], objectFields: [] });
const mappingMethods = {};
const noRead = () => { throw Error('mapping layout checks cannot make a business read'); };
vm.runInNewContext(ts.transpileModule(mappingDescriptor.scriptSetup.content + '\nexports.validate=validate;exports.selectSource=selectSource;exports.setFixedType=setFixedType;', {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, {
  exports: mappingMethods, defineProps: () => mappingProps, defineExpose() {},
  defineEmits: () => (name, value) => { assert.equal(name, 'update:modelValue'); mappingProps.modelValue = value; },
  require: name => {
    if (name === 'vue') return { ...vue, watch() {}, onBeforeUnmount() {} };
    if (name.endsWith('.vue')) return {};
    if (name === '@/api/definitionForms') return { definitionChoices: noRead, definitionProperties: noRead, definitionContext: () => ({ key: 'memory' }) };
    if (name === '@/api/dynamic') return { getLifecycle: noRead };
    throw Error(name);
  },
});
assert.equal(mappingMethods.validate(), true);
const fixedRow = mappingProps.modelValue.request[0];
mappingMethods.selectSource(fixedRow, '__fixed');
assert.equal(fixedRow.source, undefined); assert.equal(fixedRow.value, '');
for (const [type, expected] of [['number', 0], ['boolean', false], ['null', null], ['string', '']]) {
  mappingMethods.setFixedType(fixedRow, type);
  assert.equal(fixedRow.value, expected); assert.equal(mappingMethods.validate(), true);
}
for (const value of [Number.MAX_SAFE_INTEGER + 1, Infinity, 'x'.repeat(513)]) {
  fixedRow.value = value; assert.equal(mappingMethods.validate(), false);
}
mappingMethods.selectSource(fixedRow, 'objId');
assert.equal(Object.hasOwn(fixedRow, 'value'), false); assert.equal(fixedRow.source, 'objId');
for (const size of [13, 32, 33]) {
  mappingProps.modelValue.request = Array.from({ length: size }, (_, index) => ({ target: `field_${index}`, source: 'objId' }));
  assert.equal(mappingMethods.validate(), size <= 32);
}
mappingProps.modelValue.request = [{ target: 'device_id', source: 'objId' }];
mappingProps.modelValue.response.receiptId = '';
assert.equal(mappingMethods.validate(), false, 'a receipt field remains mandatory');
mappingProps.modelValue.response.receiptId = 'receipt';
mappingProps.modelValue.lifecycle = { objectType: 'device', lifecycleVersion: 1, to: { value: 'ready' }, concurrency: { mode: 'state' } };
assert.equal(mappingMethods.validate(), false, 'unresolved lifecycle contracts still block saving');
console.log('HTTP mapping layout and hosts passed: container wrapping, compact typed values, scrolling modal bodies, SFCs and unchanged request/receipt/lifecycle validation.');
