// Actual settlement handler with deferred confirmations/requests; no HTTP or database calls.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, ref } from 'vue';
const source=fs.readFileSync(new URL('../src/pages/ontology/EventTypes.vue',import.meta.url),'utf8').split('/* 无订阅历史状态核对 */')[1].split('/* 载荷字段 */')[0];
const cur=ref({id:'ActionOutcomeUnknown',name:'动作结果未知'}),readonly=ref(false),ready=ref(true),dirty=ref(false);
const app={workspace:{role:'owner'}},calls=[],messages=[],refresh=[];
let key='10',approve=async()=>true,respond=async()=>({settled:1,hasMore:false});
const deferred=()=>{let resolve,reject;const promise=new Promise((ok,no)=>{resolve=ok;reject=no;});return {promise,resolve,reject};};
const exports={};
vm.runInNewContext(ts.transpileModule(source+'\nexports.settle=settleInert;exports.busy=inertBusy;', {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{
  exports,ref,computed,real:true,readonly,ready,cur,dirty,app,mounted:true,actionContextKey:()=>key,
  confirm:{ask:()=>approve()},settleInertEvents:id=>{calls.push(id);return respond();},
  message:{success:text=>messages.push(text),error:text=>messages.push(text)},apiMsg:e=>e.message,
  loadRt:async id=>refresh.push(['summary',id]),loadRecent:async force=>refresh.push(['page',force]),
});
await exports.settle();assert.deepEqual(calls,['ActionOutcomeUnknown']);assert.equal(refresh.length,2);
approve=async()=>false;await exports.settle();assert.equal(calls.length,1,'cancel never sends');
const confirmation=deferred();approve=()=>confirmation.promise;const changing=exports.settle();key='11';confirmation.resolve(true);await changing;
assert.equal(calls.length,1,'switching ontologies during confirmation never writes to the new context');
key='10';approve=async()=>true;respond=async()=>{throw Error('unavailable');};await exports.settle();assert.match(messages.at(-1),/unavailable/);
assert.equal(exports.busy.value,false);
const pending=deferred();respond=()=>pending.promise;const previousCount=messages.length,previousRefresh=refresh.length;
const late=exports.settle();await new Promise(setImmediate);cur.value={id:'Other',name:'其他'};pending.resolve({settled:200,hasMore:true});await late;
assert.equal(messages.length,previousCount);assert.equal(refresh.length,previousRefresh,'late success does not replace another event list');
const sent=calls.length;readonly.value=true;await exports.settle();assert.equal(calls.length,sent);
readonly.value=false;app.workspace.role='viewer';await exports.settle();assert.equal(calls.length,sent);
console.log('Inert event settlement: explicit confirmation, readonly/owner guards, late-response isolation and single-batch refresh passed.');
