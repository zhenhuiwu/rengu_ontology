// Exercise real error formatting and save state with controlled promises; no HTTP.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';

const source = path => readFileSync(new URL('../src/' + path, import.meta.url), 'utf8');
const transpile = text => ts.transpileModule(text, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const action = ts.createSourceFile('action.ts', source('api/action.ts'), ts.ScriptTarget.Latest, true);
const formatter = action.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'crErrText').getText();
const errors = [], notices = [], context = { ontologyId: '8' };
class ApiError extends Error { constructor(message) { super(message); this.code = 'WRITEBACK_FAILED'; this.details = { private: 'DO_NOT_RENDER_DETAIL' }; } }
const format = runInNewContext(transpile(`(${formatter.replace('export ', '')})`), { Error, isApiError: error => error instanceof ApiError });
const exported = {};
runInNewContext(transpile(source('pages/ontology/useDraftEdits.ts')), {
  exports: exported, console, Error,
  require: name => ({
    vue, '@/api/http': { currentApiContext: () => context },
    'ant-design-vue': { message: { info: text => notices.push(text), success: text => notices.push(text), error: text => notices.push(text) }, Modal: { error: data => errors.push(data) } },
    'vue-router': { useRouter: () => ({}) },
    '@/composables/useUnsavedGuard': { useUnsavedGuard: () => callback => callback() },
    '@/stores/confirm': { useConfirmStore: () => ({}) },
  })[name] ?? (() => { throw Error('Unexpected dependency: ' + name); })(),
});
const scope = vue.effectScope();
let target = 'ActionExecuted', rejectWrite;
const cause = new ApiError('标准动作完成载荷仅允许执行器提供的六个字符串字段');
async function check(direct, delayed = false) {
  exported.resetDraftEdits();
  const edits = scope.run(() => exported.useDraftEdits({
    draft: vue.ref({ id: 'CR-1', changes: 0 }), isDraft: vue.ref(true), editTip: vue.ref(''),
    targetId: () => target, targetName: () => target, direct, readonly: vue.ref(false),
    writer: { on: () => true, errText: format, save: () => delayed ? new Promise((_resolve, reject) => { rejectWrite = reject; }) : Promise.reject(cause) },
  }));
  const section = edits.section('payload', () => [{ api: 'initiator', type: '字符串' }], row => row.api);
  section.update('initiator', { api: 'initiator', type: '整数' });
  const saving = edits.save();
  if (delayed) { context.ontologyId = '9'; rejectWrite(cause); }
  await saving;
  assert.equal(edits.dirty.value, true, 'rejected save must preserve the unsaved buffer');
  assert.equal(section.rows.value[0].data.type, '整数');
}
await check(true);
assert.equal(errors[0].title, '保存失败');
assert.match(errors[0].content, /标准动作完成载荷.*WRITEBACK_FAILED/);
assert(!errors[0].content.includes('DO_NOT_RENDER_DETAIL'));
await check(false);
assert.equal(errors[1].title, '保存草稿失败');
await check(true, true);
assert.equal(errors.length, 2, 'a late failure cannot open an error in another workspace');
assert.equal(notices.length, 0, 'save errors must use the persistent error dialog');
scope.stop();
console.log('Draft save error dialog passed: concrete AppError message, unchanged input, draft/direct paths, stale scope, no raw details.');
