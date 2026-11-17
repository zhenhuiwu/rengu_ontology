// Run without a server/provider: actual conversation script + actual answer template.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { compileTemplate, parse } from '@vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

const filename = 'QaConversation.vue';
const { descriptor, errors } = parse(readFileSync(new URL('../src/pages/qa/components/QaConversation.vue', import.meta.url), 'utf8'), { filename });
assert.equal(errors.length, 0);
const defaultRange = '按已发布指标默认最近7天：2026-10-22 至 2026-10-28';
const turn = { id: 'T1', kind: 'answer', question: '验收订单实付金额汇总', answer: { card: 'table', text: `金额：123。${defaultRange}`, basis: { defaultRange }, table: { columns: [{ key: 'c0', title: '金额' }], items: [{ c0: 123 }] } } };
const detail = vue.ref({ scope: '', caliber: null, turns: [turn] });
const sent = [];
const session = { detail, isNew: vue.ref(false), activeTurns: vue.ref([]), activeId: vue.ref('S1'), draft: vue.ref(''), live: vue.ref(true), sending: vue.ref(false), loading: vue.ref(false), creating: vue.ref(false), updatingScope: vue.ref(false), streamStatus: vue.ref(''), send: text => sent.push(text) };
session.needsSync = vue.ref(false);
session.pendingQuestion = vue.ref(''); session.detailError = vue.ref('');
const output = {};
const emitted = [];
const imports = {
  vue: { ...vue, onMounted() {}, onBeforeUnmount() {}, watch() {} },
  'vue-router': { useRoute: () => ({ query: {} }) },
  '@ant-design/icons-vue': {}, '@/mock': {},
  'ant-design-vue': { message: {} }, '@/api/qa': {}, '@/pages/ops/localEffects': {},
  '@/api/http': { currentApiContext: () => ({ ontologyId: '8' }) },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly: vue.ref(false), reason: vue.ref('') }) },
  '../useQaSession': { useQaSession: () => session },
  '@/stores/app': { useAppStore: () => ({ user: { name: '测试人' } }) },
  '@/stores/auth': { useAuthStore: () => ({ user: { code: 'user-1', name: '测试人' } }) },
  '@/api/autoOntologyPlans': { buildFromAnswer: async () => ({}) },
};
runInNewContext(ts.transpileModule(`${descriptor.scriptSetup.content}\nObject.assign(exports,{chainMeta,canClarify,onClarify,chosenOf,isSupersededAction,suggestAction,parameterText,nextEvidencePage});`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, {
  exports: output, defineProps: () => ({ applied: false, tips: [] }), defineEmits: () => (...args) => emitted.push(args),
  require: name => { if (name in imports) return imports[name]; if (name.endsWith('.vue')) return {}; throw new Error(name); },
});
const answerTemplate = descriptor.template.content.match(/<template v-else-if="isChain\(t\)">([\s\S]*?)<\/template>/)[1];
const compiled = compileTemplate({ source: `<div>${answerTemplate}</div>`, filename, id: filename });
assert.equal(compiled.errors.length, 0);
const rendered = {};
runInNewContext(ts.transpileModule(compiled.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: rendered, require: () => vue });
async function html() {
  const app = vue.createSSRApp({ setup: () => ({ ...output, t: turn, activeId: session.activeId, chartRequests: {} }), render: rendered.render });
  app.component('ApartmentOutlined', { render: () => null });
  app.component('QaResultView', { render: () => null });
  return renderToString(app);
}
for (const scope of ['', '   ', null]) {
  detail.value.scope = scope;
  detail.value.caliber = null;
  assert.equal(output.chainMeta(turn), '');
  const markup = await html();
  assert.ok(!markup.includes('qa-b-meta') && !markup.includes('—') && !markup.includes('大区 ='));
  assert.ok(markup.includes(defaultRange), 'applied default time remains in the actual answer');
}
detail.value.scope = '华东';
detail.value.caliber = '不含税';
assert.equal(output.chainMeta(turn), '', 'old turns cannot borrow the current session scope');
turn.answer.basis.scope = '华南'; turn.answer.basis.sessionCaliber = '含税';
assert.equal(output.chainMeta(turn), '范围 = 华南、口径 = 含税');
assert.ok((await html()).includes('范围 = 华南、口径 = 含税'));
const pending = { id: 'T2', kind: 'answer', question: '上个月订单金额用折线图', answer: { card: 'clarify', clarify: { options: [{ label: '使用已支付订单的实际支付金额' }] } } };
detail.value.turns.push(pending);
session.needsSync.value = true;
output.onClarify(pending, pending.answer.clarify.options[0].label);
assert.equal(sent.length, 0, 'clarification cannot bypass a failed-history synchronization fence');
session.needsSync.value = false;
output.onClarify(pending, pending.answer.clarify.options[0].label);
assert.deepEqual(sent, ['使用已支付订单的实际支付金额'], 'the server receives the original option without losing the original question');

async function statusHtml(template, state) {
  const compiled = compileTemplate({ source: template, filename, id: `${filename}-status` });
  assert.equal(compiled.errors.length, 0);
  const rendered = {};
  runInNewContext(ts.transpileModule(compiled.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: rendered, require: () => vue });
  const app = vue.createSSRApp({ setup: () => state, render: rendered.render });
  app.component('AButton', { props: ['disabled'], setup: (props, { slots }) => () => vue.h('button', { disabled: props.disabled }, slots.default?.()) });
  app.component('ATooltip', { inheritAttrs: false, setup: (_, { slots }) => () => slots.default?.() });
  app.component('AAvatar', { setup: (_, { slots }) => () => vue.h('span', slots.default?.()) });
  app.component('ASpin', { render: () => null }); app.component('ApartmentOutlined', { render: () => null });
  return renderToString(app);
}
const failedDetailTemplate = descriptor.template.content.match(/<div v-if="live && detailError"[\s\S]*?<\/div>/)[0];
assert.ok((await statusHtml(failedDetailTemplate, { live: true, detailError: '会话加载失败：网络不可用', loading: false, loadDetail() {} })).includes('重新加载会话'));
const pendingTemplate = descriptor.template.content.match(/<div v-if="live && pendingQuestion" class="qa-u"[\s\S]*?<\/div>/)[0];
assert.ok((await statusHtml(pendingTemplate, { live: true, pendingQuestion: '正在提交的原问题', me: '测' })).includes('正在提交的原问题'));
const restoreTemplate = descriptor.template.content.match(/<div v-if="live && pendingQuestion && !sending && !needsSync"[\s\S]*?<\/div>/)[0];
const retainedQuestion = await statusHtml(restoreTemplate, { live: true, pendingQuestion: '失败的原问题', sending: false, needsSync: false, draft: '用户的新草稿', readonly: false, copyPendingQuestion() {}, restorePendingQuestion() {} });
assert.ok(retainedQuestion.includes('复制原问题') && retainedQuestion.includes('disabled') && retainedQuestion.includes('恢复到输入框'));
const waitingTemplate = descriptor.template.content.match(/<div v-if="live && sending"[\s\S]*?<\/div>/)[0];
assert.ok((await statusHtml(waitingTemplate, { live: true, sending: true, streamStatus: '', loading: false, needsSync: false, stopWaiting() {} })).includes('停止等待'));
detail.value.turns.push({ id: 'T3', kind: 'answer', question: sent[0], answer: { card: 'text', text: '已确认' } });
output.onClarify(pending, sent[0]); assert.equal(sent.length, 1, 'historical clarification cannot change the current topic');
assert.equal(output.chosenOf(pending), sent[0]);
const textTemplate = descriptor.template.content.match(/(<div v-if="t.answer.card === 'text'"[\s\S]*?)\s*<QaStoreAnswer/)[1];
const textCompiled = compileTemplate({ source: textTemplate, filename, id: `${filename}-text` });
assert.equal(textCompiled.errors.length, 0);
const textRender = {};
runInNewContext(ts.transpileModule(textCompiled.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: textRender, require: () => vue });
const textTurn = vue.reactive({ answer: { card: 'text', text: '本轮回答', sourceLabel: '本会话与模型知识' } });
async function textHtml() {
  const app = vue.createSSRApp({ setup: () => ({ t: textTurn }), render: textRender.render });
  app.component('ApartmentOutlined', { render: () => null });
  return renderToString(app);
}
assert.ok((await textHtml()).includes('来源：本会话与模型知识'));
delete textTurn.answer.sourceLabel;
assert.ok(!(await textHtml()).includes('来源：'), 'legacy text answers must not claim an unsaved source');
const oldAction = { id: 'A1', kind: 'answer', answer: { card: 'action', action: { canStage: true, runId: 'RUN-EXISTING' } } };
detail.value.turns.push(oldAction);
detail.value.turns.push({ id: 'CHAT-AFTER-ACTION', kind: 'answer', answer: { card: 'text', text: '解释一下参数' } });
assert.equal(output.isSupersededAction(oldAction), false, 'ordinary later chat cannot invalidate an action');
const revision = { id: 'A2', kind: 'answer', answer: { card: 'action', action: { revisesTurnId: 'A1', canStage: true } } };
detail.value.turns.push(revision);
assert.equal(output.isSupersededAction(oldAction), true, 'the streamed revision disables its original immediately');
output.suggestAction(oldAction); assert.equal(emitted.length, 0, 'superseded cards cannot emit suggest');
assert.equal(oldAction.answer.action.runId, 'RUN-EXISTING', 'supersession preserves the real execution record');
assert.equal(output.isSupersededAction(revision), false);
output.suggestAction(revision); assert.equal(emitted[0][2], 'A2');
detail.value.turns.pop(); oldAction.answer.action.supersededBy = 'A2';
assert.equal(output.isSupersededAction(oldAction), true, 'persisted supersession remains effective without the new card loaded');
const previewTemplate = descriptor.template.content.match(/<Disclosure v-if="live"[\s\S]*?<\/Disclosure>/)[0];
const previewCompiled = compileTemplate({ source: previewTemplate, filename, id: `${filename}-action-preview` });
assert.equal(previewCompiled.errors.length, 0);
const previewRender = {};
runInNewContext(ts.transpileModule(previewCompiled.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: previewRender, require: () => vue });
for (const amount of [40, 35, 30]) {
  const t = { answer: { action: { stage: { objKind: 'PltPlatform', objId: 'TARGET-1' }, params: { amount, nested: { unit: 'km' } } } } };
  const app = vue.createSSRApp({ setup: () => ({ t, live: true, parameterText: output.parameterText }), render: previewRender.render });
  app.component('Disclosure', { props: ['title', 'open', 'defaultOpen'], template: '<section :data-open="String(!!(open ?? defaultOpen))"><span>{{ title }}</span><div><slot /></div></section>' });
  const markup = await renderToString(app);
  assert.ok(markup.includes('查看目标和参数') && markup.includes('PltPlatform') && markup.includes('TARGET-1'));
  assert.ok(markup.includes(`<dd>${amount}</dd>`) && markup.includes('km'));
  assert.ok(markup.includes('data-open="false"'), 'the read-only preview starts collapsed');
}
assert.equal(emitted.length, 1, 'rendering previews never stages or emits a suggestion');
console.log('QA per-turn scope snapshots, default range, raw clarification and historical selection fences passed; provider calls: 0.');
