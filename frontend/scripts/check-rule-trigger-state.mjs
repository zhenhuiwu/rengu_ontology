// Render the actual trigger template and evaluate its workspace state; no HTTP or business writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { compileTemplate, parse } from '@vue/compiler-sfc';
import { renderToString } from '@vue/server-renderer';

const source = readFileSync(new URL('../src/pages/ontology/Rules.vue', import.meta.url), 'utf8');
const { descriptor } = parse(source);
const trigger = descriptor.template.content.split('<!-- 触发方式 -->')[1].split('<div v-else-if="tab === \'runs\'')[0];
const compiled = compileTemplate({ source: `<div v-if="false" />${trigger}`, filename: 'Rules.vue', id: 'rule-trigger' });
assert.deepEqual(compiled.errors, []);
const exports = {};
runInNewContext(ts.transpileModule(compiled.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports, require: name => { assert.equal(name, 'vue'); return vue; } });
const render = async (live, kind, ver = '') => {
  const app = vue.createSSRApp({ render: exports.render, setup: () => ({
    live, tab: 'trigger', rule: { trigger: { kind, cron: '0 8 * * *', text: '每天八点' } }, remote: { meta: {} },
    definitionEditable: false, updateDefinition() {}, isDraft: false, editTip: '',
    wiringMetaError: '', eventWiring: { type: 'warning', title: '缺少规则订阅接线' },
    eventWiringLink: ver ? undefined : '/events', currentApiContext: () => ({ ver }), wiringMetaLoading: false, refreshWiringMeta() {},
    evType: { name: '测试事件' }, fmtInt: String, hits7: 0,
  }) });
  app.component('RuleDefinitionEditor', { render: () => vue.h('div', '真实触发配置') });
  for (const name of ['a-alert', 'a-space', 'router-link', 'a-button', 'a-segmented', 'InfoTip', 'a-tooltip', 'a-descriptions', 'a-descriptions-item']) {
    app.component(name, { render() { return vue.h('div', this.$slots.default?.()); } });
  }
  return renderToString(app);
};
const scheduled = await render(true, '定时');
assert.equal(scheduled.split('真实触发配置').length - 1, 1);
assert.doesNotMatch(scheduled, /最晚延后 30 分钟|10 分钟，超时|不补跑/);
const event = await render(true, '事件');
assert.match(event, /配置该事件订阅方/);
assert.doesNotMatch(event, /修改触发方式/);
assert.match(await render(true, '定时', 'historical'), /真实触发配置/);
assert.doesNotMatch(await render(true, '事件', 'historical'), /配置该事件订阅方|刷新接线状态/);
assert.match(await render(false, '定时'), /最晚延后 30 分钟/);
assert.match(await render(false, '事件'), /测试事件/);

assert.doesNotMatch(descriptor.template.content, /v-if="executionPaused"/);
for (const name of ['qa/components/QaUnifiedWorkbench', 'qa/components/QaReadTaskPanel', 'qa/components/QaQualityGoals', 'office/OfficeMaintenance']) {
  const source = readFileSync(new URL(`../src/pages/${name}.vue`, import.meta.url), 'utf8');
  assert.doesNotMatch(source, /<a-alert\b[^>]*v-if="(?:paused|wb\.paused\.value|runtime\?\.paused \?\? app\.workspace\?\.workersPaused)"/);
}
const workspaces = readFileSync(new URL('../src/pages/Workspaces.vue', import.meta.url), 'utf8');
assert.match(workspaces, /record.workersPaused/);
console.log('Rule trigger rendering and workspace-only pause presentation checks passed.');
