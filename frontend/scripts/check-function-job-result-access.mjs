// Render only the job result section in memory. No API, browser or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createSSRApp, defineComponent, h } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'FunctionJobs.vue';
const source = readFileSync(new URL('../src/pages/functions/FunctionJobs.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(source, { filename });
assert.deepEqual(errors, []);
const script = compileScript(descriptor, { id: filename });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: filename, compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
const section = descriptor.template.content.match(/<a-alert v-if="job\.resultUnavailable"[\s\S]*?<\/template>/)?.[0];
assert.ok(section, 'exercise the actual result availability section');
const Result = defineComponent({
  props: ['job'], template: section,
  components: { AAlert: defineComponent({ props: ['message', 'description'], setup: props => () => h('aside', [props.message, props.description]) }) },
});
const render = job => renderToString(createSSRApp(Result, { job }));
const notice = '当前授权或历史合同不允许读取此结果';
const denied = { status: 'succeeded', result: null, resultUnavailable: notice };
const deniedHtml = await render(denied);
assert.ok(deniedHtml.includes(notice));
assert.ok(deniedHtml.includes('结果暂不可读取'));
assert.ok(!deniedHtml.includes('计算结果') && !deniedHtml.includes('<pre>'), 'denial cannot appear as an actual null output');
assert.equal(denied.status, 'succeeded', 'availability does not rewrite the factual task status');
assert.ok(!(await render({ ...denied, result: 'PRIVATE_OUTPUT' })).includes('PRIVATE_OUTPUT'), 'a protected result is never rendered');
const legacyHtml = await render({ status: 'succeeded', result: { score: 1 } });
assert.ok(legacyHtml.includes('计算结果') && legacyHtml.includes('score'), 'older backends without the field keep their result display');
const nullHtml = await render({ status: 'succeeded', result: null, resultUnavailable: null });
assert.ok(nullHtml.includes('<pre>null</pre>'), 'an authorized null result remains a valid output');
assert.ok(!(await render({ status: 'running', result: null })).includes('计算结果'));
console.log('function job protected, legacy and authorized-null result rendering passed');
