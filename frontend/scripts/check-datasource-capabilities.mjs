import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const read = path => readFileSync(new URL(`../src/${path}`,import.meta.url),'utf8');
const types = ['PostgreSQL','达梦 DM8','MySQL','Elasticsearch'];
const sources = [...types,'人大金仓 KingbaseES','ERP'].map((type,index)=>({id:`DS-${index}`,name:type,type}));
let availableTypes = [...types,'ERP','人大金仓 KingbaseES'], metadataFailure = false;
const requests = [], exports = {};
runInNewContext(ts.transpileModule(read('api/datasources.ts'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText,{
  exports,require:name=>name==='@/mock/datasources'?{DS_TYPES:types}:{
    currentApiContext:()=>({ontologyId:'23'}),apiClient:()=>({get:async(path,options)=>{
      requests.push({path,options});
      if(path==='/datasources/meta'){
        if(metadataFailure)throw Error('metadata unavailable');
        return {types:availableTypes,defaultPort:{},dmCompat:['Oracle','SQL Server'],kbModes:[],erpSystems:[]};
      }
      return {page:1,size:200,total:sources.length,items:sources};
    }}),
  },
});
assert.deepEqual(Array.from((await exports.getDatasourceMeta()).types),types);
assert.equal((await exports.listDatasources()).length,6,'history remains readable');
assert.deepEqual(Array.from(await exports.listSupportedDatasources(),row=>row.type),types);
assert.ok(requests.filter(r=>r.path==='/datasources').every(r=>r.options.headers['X-Ontology-Id']==='23'));
availableTypes=[];
assert.equal((await exports.listSupportedDatasources()).length,0,'an empty registry never becomes a static fallback');
metadataFailure=true;
await assert.rejects(exports.listSupportedDatasources(),/metadata unavailable/);

for(const file of ['pages/data/Connections.vue','pages/ontology/parts/ObjectImportDrawer.vue','pages/ontology/parts/DefinitionEditor.vue','pages/ontology/parts/BuildGuideDrawer.vue']){
  const {descriptor,errors}=parse(read(file));assert.deepEqual(errors,[]);
  const script=compileScript(descriptor,{id:file});
  assert.deepEqual(compileTemplate({source:descriptor.template.content,filename:file,id:file,compilerOptions:{bindingMetadata:script.bindings}}).errors,[]);
}
const connections=read('pages/data/Connections.vue');
assert.match(connections,/:options="typeOptions"/);
assert.match(connections,/form\.type === '达梦 DM8'" label="DM兼容模式/);
assert.equal(connections.includes('KB_MODES.map'),false);
assert.equal(connections.includes('ERP_SYSTEMS.map'),false);
assert.match(connections,/getDatasourceMeta/);
for(const file of ['pages/ontology/parts/ObjectImportDrawer.vue','pages/ontology/parts/DefinitionEditor.vue'])assert.match(read(file),/listSupportedDatasources\(\)/);
assert.match(read('pages/ontology/parts/BuildGuideDrawer.vue'),/metadata\.types\.some/);
assert.equal(read('pages/ontology/qa-tuning/CertTab.vue').includes('生成达梦 DM8、金仓 KES 的查询'),false);
const demo = {};
runInNewContext(ts.transpileModule(read('mock/datasources.ts'), {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText, {
  exports:demo, require:()=>({seeded:()=>()=>0.5}),
});
const propsAst=ts.createSourceFile('objectProps.ts',read('mock/objectProps.ts'),ts.ScriptTarget.Latest,true);
const dbProjection=propsAst.statements.filter(node=>ts.isVariableStatement(node)
  && node.declarationList.declarations.some(declaration=>['SOURCE_DB','dbOf'].includes(declaration.name.getText(propsAst))));
const projection={};
runInNewContext(ts.transpileModule(dbProjection.map(node=>node.getText(propsAst)).join('\n'), {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText, {
  exports:projection,DATASOURCES:demo.DATASOURCES,DS_TYPES:demo.DS_TYPES,
});
assert.equal(projection.dbOf('POS 交易库（华东）'),'PostgreSQL');
assert.equal(projection.dbOf('门店主数据'),'PostgreSQL');
assert.match(projection.dbOf('HR 人事库'),/达梦 DM8.*MySQL 兼容模式/);
assert.match(projection.dbOf('供应链 WMS 库'),/当前未支持/);
assert.match(projection.dbOf('用友 NC 采购'),/当前未支持/);
assert.equal(read('mock/objectProps.ts').includes('Oracle 19c'),false);
assert.equal(read('mock/objectProps.ts').includes('SQL Server 2019'),false);
console.log('Datasource capability checks passed: four advertised sources, retained history, metadata fail-closed, filtered pickers and real templates.');
