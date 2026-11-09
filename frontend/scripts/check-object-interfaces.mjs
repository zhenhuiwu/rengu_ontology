// In-memory contracts and delayed requests only: no server, database or business writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const calls=[], exported={};
const client=Object.fromEntries(['get','post','put','delete'].map(method=>[method,async(...args)=>{calls.push({method,args});return {items:[],total:0,page:1,size:10};}]));
const apiSource=readFileSync(new URL('../src/api/interfaces.ts',import.meta.url),'utf8');
runInNewContext(ts.transpileModule(apiSource,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{exports:exported,require:()=>({apiClient:()=>client})});
await exported.saveSharedProperty({id:'temperature',name:'温度',type:'number',unit:'℃',lockVersion:3},true);
assert.equal(calls.at(-1).args[0],'/shared-properties/temperature');
assert.equal(calls.at(-1).args[1].id,undefined);
assert.equal(calls.at(-1).args[1].lockVersion,3);
await exported.saveInterface({id:'sensor',name:'传感器',properties:[{propertyId:'temperature',required:true}],lockVersion:4},true);
assert.equal(calls.at(-1).args[1].id,undefined);
assert.equal(calls.at(-1).args[1].implementations,undefined,'ordinary edits must preserve implementations');
await exported.saveImplementations({id:'sensor',lockVersion:5},[{objectType:'Device',mapping:{temperature:'temp'},name:'设备',properties:[{api:'temp'}]}]);
assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1).args[1])),{lockVersion:5,implementations:[{objectType:'Device',mapping:{temperature:'temp'}}]});
await exported.searchInterface('sensor',2,20,[{propertyId:'temperature',op:'>=',value:12.5},{propertyId:'active',op:'=',value:false}]);
assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1).args[1])),{page:2,size:20,filters:[{propertyId:'temperature',op:'gte',value:12.5},{propertyId:'active',op:'eq',value:false}]});
for(const [value,expected] of [['decimal(10,2)','number'],['金额','number'],['枚举','string'],['timestamp with time zone','datetime'],['int[]','array']])assert.equal(exported.canonicalPropertyType(value),expected);
client.get=async(path,options)=>({items:options.query.page===1?['a']:['b'],total:2,page:options.query.page,size:200});
assert.deepEqual(Array.from(await exported.interfaceChoices('/shared-properties')),['a','b']);

const conditionSource=readFileSync(new URL('../src/pages/ontology/parts/interfaces/InterfaceConditions.vue',import.meta.url),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const conditionTree=ts.createSourceFile('InterfaceConditions.ts',conditionSource,ts.ScriptTarget.Latest,true);
const selectedNames=new Set(['property','ruleDate','operators']);
const conditionMethods=conditionTree.statements.filter(n=>ts.isFunctionDeclaration(n) && n.name?.text==='changeProperty' || ts.isVariableStatement(n) && n.declarationList.declarations.some(d=>selectedNames.has(d.name.getText(conditionTree)))).map(n=>n.getText(conditionTree)).join('\n');
const props={rule:true,properties:[{id:'created',type:'datetime'},{id:'score',type:'number'}]},conditions={};
runInNewContext(ts.transpileModule(`${conditionMethods};export {changeProperty,operators};`,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{exports:conditions,props});
const condition={};conditions.changeProperty(condition,'created');assert.equal(condition.value,'');
assert.ok(conditions.operators('created').some(v=>v.value==='>'),'date rules use typed comparisons');
props.rule=false;conditions.changeProperty(condition,'created');assert.equal(condition.value,'');assert.ok(conditions.operators('created').some(v=>v.value==='>'));
conditions.changeProperty(condition,'score');assert.equal(condition.value,0);

// Execute the template's model assignments against the same filtered computed model.
const filterScript=readFileSync(new URL('../src/pages/ontology/parts/interfaces/InterfaceFilterTree.vue',import.meta.url),'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const filterTree=ts.createSourceFile('filter.ts',filterScript,ts.ScriptTarget.Latest,true);
const modelStatement=filterTree.statements.find(n=>ts.isVariableStatement(n)&&n.declarationList.declarations.some(d=>d.name.getText(filterTree)==='conditions')).getText(filterTree);
const nested={logic:'or',items:[{propertyId:'score',op:'=',value:3}]};
const group=ref({logic:'and',items:[nested]}), model={};
runInNewContext(ts.transpileModule(`${modelStatement};export {conditions};`,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{exports:model,group,computed});
const conditionTemplate=readFileSync(new URL('../src/pages/ontology/parts/interfaces/InterfaceConditions.vue',import.meta.url),'utf8');
const modelContext={i:0,get rows(){return model.conditions.value;},set rows(value){model.conditions.value=value;}};
for(const marker of ['rows = [...rows','rows = rows.filter']){
  const expression=[...conditionTemplate.matchAll(/@click="([^"]+)"/g)].map(m=>m[1]).find(v=>v.startsWith(marker));
  assert.ok(expression);
  runInNewContext(expression,modelContext);
  assert.equal(group.value.items.filter(i=>!('items' in i)).length,marker.includes('[...')?1:0);
  assert.equal(group.value.items.filter(i=>'items' in i).length,1,'adding/removing leaves preserves nested groups');
}

const components=['ObjectInterfaces','parts/interfaces/InterfaceMappings','parts/interfaces/InterfaceRules','parts/interfaces/InterfaceData','parts/interfaces/InterfaceConditions','Rules'];
for(const name of components){
  const filename=`${name}.vue`,source=readFileSync(new URL(`../src/pages/ontology/${filename}`,import.meta.url),'utf8');
  const {descriptor,errors}=parse(source,{filename});assert.deepEqual(errors,[]);
  const script=compileScript(descriptor,{id:name});
  const compiled=compileTemplate({source:descriptor.template.content,filename,id:name,compilerOptions:{bindingMetadata:script.bindings}});
  assert.deepEqual(compiled.errors,[],filename);
  const syntax=ts.transpileModule(script.content,{reportDiagnostics:true,compilerOptions:{target:ts.ScriptTarget.ES2020,module:ts.ModuleKind.ESNext}});
  assert.deepEqual(syntax.diagnostics?.filter(d=>d.category===ts.DiagnosticCategory.Error),[],filename);
}
const pageSource=readFileSync(new URL('../src/pages/ontology/ObjectInterfaces.vue',import.meta.url),'utf8');
assert.ok(pageSource.includes('<a-tab-pane key="properties" tab="属性"/>') && pageSource.includes('<a-tab-pane key="implementations" tab="实现对象"/>'), 'interface tabs have plain labels without counts');
const script=pageSource.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const tree=ts.createSourceFile('ObjectInterfaces.ts',script,ts.ScriptTarget.Latest,true);
const loadList=tree.statements.find(n=>ts.isFunctionDeclaration(n) && n.name?.text==='loadList').getText(tree);
const state={key:'one',pending:[]},methods={};
const refs={loading:ref(false),error:ref(''),mode:ref('interfaces'),page:ref(1),kw:ref(''),total:ref(0),firstId:ref(''),interfaces:ref([]),properties:ref([]),adaptive:{size:ref(10)}};
runInNewContext(ts.transpileModule(`let listSequence=0;${loadList};export {loadList};`,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{exports:methods,...refs,staticContextKey:()=>state.key,listInterfaces:()=>new Promise(resolve=>state.pending.push(resolve))});
const old=methods.loadList();state.key='two';const fresh=methods.loadList();
state.pending[1]({items:[{id:'new'}],total:1,page:1,size:10});await fresh;
state.pending[0]({items:[{id:'old'}],total:9,page:1,size:10});await old;
assert.equal(refs.interfaces.value[0].id,'new');assert.equal(refs.total.value,1);assert.equal(refs.firstId.value,'new');

const dataSource = readFileSync(new URL('../src/pages/ontology/parts/interfaces/InterfaceData.vue', import.meta.url), 'utf8');
const dataScript = dataSource.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const dataTree = ts.createSourceFile('InterfaceData.ts', dataScript, ts.ScriptTarget.Latest, true);
const dataNames = new Set(['load', 'reload', 'apply']);
const dataStatements = dataTree.statements.filter(node =>
  ts.isFunctionDeclaration(node) && dataNames.has(node.name?.text)
  || ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration => declaration.name.getText(dataTree) === 'key')
  || ts.isExpressionStatement(node) && ts.isCallExpression(node.expression) && node.expression.expression.getText(dataTree) === 'watch'
).map(node => node.getText(dataTree)).join('\n');
const dataProps = reactive({ definition: { id: 'first', lockVersion: 1 } });
const workspace = ref('one'), purpose = ref('operations'), dataRequests = [], dataMethods = {};
const dataRefs = {
  rows: ref([]), total: ref(0), page: ref(1), busy: ref(false), error: ref(''), filterOpen: ref(false),
  query: ref({}), draft: ref({logic:'and',items:[]}), resultColumns: ref([]), grouped:ref(false), groupBy:ref([]), aggregates:ref([]), valid:ref(true), adaptive: { size: ref(10) },
};
const dataScope = effectScope();
dataScope.run(() => runInNewContext(ts.transpileModule(`let sequence = 0;${dataStatements};export {apply};`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, {
  exports: dataMethods, ...dataRefs, props: dataProps, watch,
  staticContextKey: () => workspace.value,
  currentApiContext: () => ({ dataPurpose: purpose.value }),
  queryInterface: (id, page, size, query) => new Promise(resolve => dataRequests.push({ id, page, size, query, resolve })),
}));
dataRefs.query.value = {where:{logic:'and',items:[{ propertyId: 'old', op: '=', value: 1 }]}};
dataRefs.draft.value = dataRefs.query.value.where;
dataRefs.resultColumns.value = [{key:'old'}];
dataRefs.filterOpen.value = true;
dataRefs.rows.value = [{ id: 'old' }];
dataRefs.page.value = 2;
dataProps.definition.id = 'second';
assert.equal(dataRefs.page.value, 1);
for (const name of ['resultColumns', 'rows','groupBy','aggregates']) assert.equal(dataRefs[name].value.length, 0, `${name} resets synchronously`);
assert.equal(Object.keys(dataRefs.query.value).length,0);
assert.equal(dataRefs.draft.value.items.length,0);
assert.equal(dataRefs.filterOpen.value, false);
await nextTick();
assert.equal(dataRequests.length, 2, 'switch and page reset issue one fresh request');
assert.equal(dataRequests[1].id, 'second');
const response = id => ({ items: [{ id }], total: 1, columns: [{ key: 'score', filterable: true }] });
dataRequests[1].resolve(response('fresh')); await Promise.resolve();
dataRequests[0].resolve(response('stale')); await Promise.resolve();
assert.equal(dataRefs.rows.value[0].id, 'fresh');
dataRefs.filterOpen.value = true;
dataRefs.query.value = {where:{logic:'and',items:[{ propertyId: 'score', op: '>', value: 2 }]}};
purpose.value = 'analysis';
assert.equal(dataRefs.rows.value.length, 0);
assert.equal(Object.keys(dataRefs.query.value).length, 0);
assert.equal(dataRefs.filterOpen.value, false);
await nextTick();
assert.equal(dataRequests.length, 3, 'data purpose changes reload the authorized rows');
workspace.value = 'two';
await nextTick();
dataRequests[3].resolve(response('current workspace')); await Promise.resolve();
dataRequests[2].resolve(response('old purpose')); await Promise.resolve();
assert.equal(dataRefs.rows.value[0].id, 'current workspace');
dataRefs.page.value = 2; await nextTick();
dataRefs.draft.value = {logic:'and',items:[{ propertyId: 'score', op: '>=', value: 3 }]};
const beforeApply = dataRequests.length;
dataMethods.apply(); await nextTick();
assert.equal(dataRequests.length, beforeApply + 1, 'applying from page two sends one request');
assert.equal(dataRequests.at(-1).page, 1);
assert.equal(dataRequests.at(-1).query.where.items[0].value, 3);
dataMethods.apply(); await nextTick();
assert.equal(dataRequests.length, beforeApply + 2, 'applying on page one sends one request');
dataScope.stop();
assert.match(dataSource, /v-else-if="column.key==='__objectId'">\{\{record.id\}\}/);
assert.ok(pageSource.includes('>必须映射</a-checkbox>'));
assert.ok(readFileSync(new URL('../src/pages/ontology/parts/interfaces/InterfaceRules.vue', import.meta.url), 'utf8').includes('同时停用对应对象规则并断开触发接线，保留运行历史。'));
console.log('Interface contracts, Vue components, context/purpose isolation, one-request filtering and object-ID rendering checks passed.');
