import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const read = file => readFileSync(new URL(`../src/${file}`,import.meta.url),'utf8');
const compile = source => ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText;
const textHelpers={}, timeHelpers={}, goalHelpers={};
runInNewContext(compile(read('pages/qa/replyText.ts')),{exports:textHelpers});
runInNewContext(compile(read('utils/dateTime.ts')),{exports:timeHelpers});
runInNewContext(compile(read('pages/qa/goalReply.ts')),{exports:goalHelpers,require:name=>name==='@/utils/dateTime'?timeHelpers:{}});
const inline=textHelpers.replyInline('**数量**为`0`，见[说明](https://example.com/doc)。');
assert.equal(inline[0].kind,'strong');
assert.equal(inline.find(part=>part.kind==='code').text,'0');
assert.equal(inline.find(part=>part.kind==='link').href,'https://example.com/doc');
for(const unsafe of ['javascript:alert(1)','data:text/html,attack','//example.com/path']) {
  assert.equal(textHelpers.replyInline(`[内容](${unsafe})`).some(part=>part.kind==='link'),false);
}
const raw='<img src=x onerror=alert(1)>';
assert.equal(textHelpers.replyInline(raw)[0].text,raw);
const blocks=textHelpers.replyBlocks('结论第一行\n补充第二行\n\n## 依据\n- 设备1\n- 设备2\n\n```html\n'+raw+'\n```');
assert.equal(blocks[0].text,'结论第一行\n补充第二行');
assert.equal(blocks[1].kind,'heading');
assert.equal(blocks[2].items.length,2);
assert.equal(blocks[3].text,raw);
assert.equal(textHelpers.replyBlocks('3. 第三项\n5. 第五项')[0].items[1].ordinal,5);
assert.equal(textHelpers.replyBlocks('  - 嵌套层级保留缩进')[0].text,'  - 嵌套层级保留缩进');
assert.equal(textHelpers.replyBlocks('```\n未结束的代码')[0].text,'未结束的代码');
const example={state:'completed',goalRuntime:{deliverable:'business',phase:'achieved'},conclusion:{
  aiExplanation:'已确认资产位置缺失指标为零。\n办公资产位置缺失数量为0。\n核验时间为2026-11-15 14:49:27。',
  acceptance:{status:'satisfied',observedAt:'2026-11-15T06:49:27+00:00'},
}};
const reading=goalHelpers.goalReading(example);
assert.equal(reading.lead,'已确认资产位置缺失指标为零。');
assert.equal(reading.body,'办公资产位置缺失数量为0。');
assert.equal(reading.verifiedAt,'2026-11-15 14:49:27');
example.conclusion.aiExplanation='原文中提到核验时间为刚刚。';
assert.equal(goalHelpers.goalReading(example).lead,example.conclusion.aiExplanation);
assert.equal(goalHelpers.goalReading(example).verifiedAt,'');
example.conclusion.aiExplanation='已确认资产位置缺失指标为零。\n办公资产位置缺失数量为0。\n核验时间为2026-11-15 14:49:27。';
example.conclusion.acceptance={status:'satisfied',kind:'condition',actual:true,expected:true,observedAt:'2026-11-15T06:49:27+00:00',evidence:{
  kind:'metric',operator:'eq',expected:0,complete:true,conditionName:'资产位置缺失指标为零',
  fact:{label:'办公资产位置缺失数量',value:'0',unit:'台',status:'observed',complete:true},
  facts:{only:{value:'0'}},
}};
assert.equal(goalHelpers.goalReading(example).lead,'办公资产位置缺失数量为 0 台。');
assert.equal(goalHelpers.goalReading(example).body,'');
assert.equal(goalHelpers.goalReading(example).verifiedAt,'2026-11-15 14:49:27');
example.conclusion.acceptance.evidence.operator='lt';
assert.equal(goalHelpers.goalReading(example).lead,'已确认资产位置缺失指标为零。','a threshold or other predicate keeps its full condition context');
example.conclusion.acceptance.evidence.operator='eq';
example.conclusion.aiExplanation='已确认资产位置缺失指标为零。\n办公资产位置缺失数量为0。\n这条额外说明必须保留。';
assert.match(goalHelpers.goalReading(example).body,/这条额外说明必须保留/);
example.goalRuntime.deliverable='report';
example.conclusion.aiExplanation='请保留完整解释。\n核验时间为2026-11-15 14:49:27。';
assert.equal(goalHelpers.goalReading(example).body,example.conclusion.aiExplanation);
assert.equal(goalHelpers.goalReading(example).verifiedAt,'');
for(const file of ['QaReplyText','QaGoalReply','QaConversation','QaUnifiedWorkbench','QaComposer']) {
  const source=read(`pages/qa/components/${file}.vue`), {descriptor}=parse(source);
  const script=compileScript(descriptor,{id:file});
  assert.deepEqual(compileTemplate({source:descriptor.template.content,filename:file,id:file,compilerOptions:{bindingMetadata:script.bindings}}).errors,[]);
  assert.equal(source.includes('v-html'),false);
}
const goalSource=read('pages/qa/components/QaGoalReply.vue');
assert.match(goalSource,/font-size: var\(--font-body, 13px\)/);
assert.match(goalSource,/goal-reply-answer[^}]+font-weight: 400/);
assert.match(goalSource,/<time v-if="reading.verifiedAt"/);
console.log('Reply reading passed: compact type, safe text formatting, complete content and exact evidence-time metadata.');
