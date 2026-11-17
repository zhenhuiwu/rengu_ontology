// Execute the real workspace/template handlers with controlled HTTP replies.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

function handlers(file, names, context) {
  const raw = readFileSync(new URL(`../src/pages/${file}.vue`, import.meta.url), 'utf8');
  const { descriptor } = parse(raw);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  const ast = ts.createSourceFile('page.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const selected = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name.text));
  assert.equal(selected.length, names.length);
  const source = selected.map(node => node.getText(ast)).join('\n');
  const sandbox = { Error, ...context };
  runInNewContext(ts.transpileModule(`${source}\nObject.assign(exports,{${names.join(',')}});`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, sandbox);
  return sandbox;
}

const ref = vue.ref, template = { id: 'T1', name: 'Saved', scene: 'Inspection', desc: '', lockVersion: 7,
  canManage: true, cards: [{ key: 'C1', title: 'One' }, { key: 'C2', title: 'Two' }] };
const calls = [], page = {};
let failure = true, scope = 'scope1';
const state = { exports: page, readonly: ref(false), templateBusy: ref(false), templateEditing: ref(null),
  templateError: ref(''), templateRevision: 0, templateContext: '', templateForm: vue.reactive({}),
  pageContextKey: () => scope, errText: error => error.message, loadTpls: async () => calls.push('reload'),
  message: { success() {} }, pagesApi: { templateAccess: item => item, updateTemplate: async (id, body) => {
    calls.push({ id, body }); if (failure) throw Error('409 conflict');
  } } };
handlers('qa/MyPages', ['editTemplate', 'moveTemplateCard', 'saveTemplate'], state);
page.editTemplate(template); state.templateForm.name = 'Edited'; page.moveTemplateCard(1, -1);
await page.saveTemplate(); assert.equal(state.templateEditing.value.id, 'T1'); assert.match(state.templateError.value, /409/);
failure = false; await page.saveTemplate();
const saved = calls.filter(call => typeof call === 'object').at(-1);
assert.equal(saved.body.lockVersion, 7); assert.equal(saved.body.name, 'Edited');
assert.deepEqual(Array.from(saved.body.cards, card => card.key), ['C2', 'C1']);
assert.equal(state.templateEditing.value, null);
page.editTemplate(template); scope = 'scope2'; const before = calls.length; await page.saveTemplate();
assert.equal(calls.length, before, 'changed workspace cannot save the old template');

const workspacePage = {}, writes = [];
const ws = { id: 8, code: 'legacy code', name: 'Before', description: 'd', domain: '', role: 'owner', lockVersion: 4 };
const workspaceState = { exports: workspacePage, editing: ref(null), creating: ref(false), open: ref(false), editRevision: 0,
  form: vue.reactive({}), initialForm: ref(''), editorIdentity: () => 'owner', app: { workspace: ws, workspaceEpoch: 1 },
  load: async () => {}, enter: () => assert.fail('editing must retain the current workspace'),
  message: { error: value => assert.fail(value), success() {} },
  updateWorkspace: async (id, body) => { writes.push({ id, body }); return { ...ws, ...body, lockVersion: 5 }; },
  createWorkspace: () => assert.fail('editing must not create another workspace'),
};
handlers('Workspaces', ['startEdit', 'create'], workspaceState);
workspacePage.startEdit(ws); workspaceState.form.name = 'After'; await workspacePage.create();
assert.equal(writes[0].body.lockVersion, 4); assert.equal(writes[0].body.code, undefined);
assert.equal(workspaceState.app.workspace.name, 'After'); assert.equal(workspaceState.app.workspaceEpoch, 2);

let finishDiscard;
const discardPage = {}, discardState = { exports: discardPage, creating: ref(false), open: ref(true), editRevision: 0,
  guardForm: async close => { await new Promise(resolve => { finishDiscard = resolve; }); close(); } };
const discardVm = handlers('Workspaces', ['closeForm'], discardState);
discardPage.closeForm(); discardVm.editRevision++;
finishDiscard(); await new Promise(setImmediate);
assert.equal(discardState.open.value, true, 'an old discard prompt cannot close a new editor');

// A confirmation or DELETE response from a page already left must not affect the new page.
let acceptDelete, finishDelete;
const deletes = [], deleteEvents = [], deleting = {};
const deleteState = { exports: deleting, readonly: ref(false), templateBusy: ref(false), templateRevision: 0,
  pageContextKey: () => 'same-workspace', q: () => 'T1', setQuery: async () => deleteEvents.push('route'),
  tpaged: ref({ total: 1 }), tq: { page: ref(1), size: ref(10) },
  loadTpls: async () => deleteEvents.push('reload'), errText: String,
  confirm: { ask: () => new Promise(resolve => { acceptDelete = resolve; }) },
  message: { success: () => deleteEvents.push('success'), error: () => deleteEvents.push('error') },
  pagesApi: { templateAccess: item => item, deleteTemplate: async (...args) => {
    deletes.push(args); await new Promise(resolve => { finishDelete = resolve; });
  } } };
const deleteVm = handlers('qa/MyPages', ['removeTemplate'], deleteState);
const obsoleteConfirmation = deleting.removeTemplate(template);
deleteVm.templateRevision++; acceptDelete(true); await new Promise(setImmediate);
assert.equal(deletes.length, 0, 'leaving before confirmation prevents dispatch');
await obsoleteConfirmation;
const obsoleteResponse = deleting.removeTemplate(template);
acceptDelete(true); await new Promise(setImmediate);
assert.equal(deletes.length, 1);
deleteVm.templateRevision++; finishDelete(); await obsoleteResponse;
assert.deepEqual(deleteEvents, [], 'leaving after dispatch prevents route changes and notifications');

const paging = {}, pageNumber = ref(3);
handlers('qa/MyPages', ['loadTpls'], { exports: paging, tseq: 0, live: {}, qaWriteReal: ref(true),
  tab: ref('templates'), tkw: ref('filter'), sceneF: ref(''), tq: { page: pageNumber, size: ref(10) },
  pagesApi: { listTemplates: async () => ({ items: [], total: 11, page: 3, size: 10 }) },
  qaFallBackIfDown: () => false, errText: String, message: { error: value => assert.fail(value) } });
await paging.loadTpls();
assert.equal(pageNumber.value, 2, 'an edited or removed last-page match must return to a valid page');

let identity = 'first-account', finishList;
const accountPage = {}, accountRows = ref([]);
handlers('Workspaces', ['load'], { exports: accountPage, seq: 0, request: undefined, loadedIdentity: '',
  AbortController, editorIdentity: () => identity, currentApiContext: () => ({}), items: accountRows,
  total: ref(0), canCreate: ref(false), loading: ref(false), error: ref(''),
  pq: { page: ref(1), size: ref(10) }, listWorkspaces: () => new Promise(resolve => { finishList = resolve; }) });
const firstAccountRead = accountPage.load(); identity = 'second-account';
finishList({ items: [{ id: 8, name: 'Private first account workspace' }], total: 1, canCreate: true });
await firstAccountRead;
assert.equal(accountRows.value.length, 0, 'an old authenticated account response must be discarded');
const workspaceSource = readFileSync(new URL('../src/pages/Workspaces.vue', import.meta.url), 'utf8');
assert.doesNotMatch(workspaceSource, /ws-code|ws-current|ws-toolbar|ws-total|全部本体|我的权限|WorkspaceMembers|<a-dropdown|<DefinitionCodeInput/);
assert.match(workspaceSource, /code: createDefinitionCode\('ontology', '-'\)/);
assert.match(workspaceSource, /<EditOutlined/);
assert.match(workspaceSource, /<PlayCircleOutlined/);
assert.match(workspaceSource, /<DeleteOutlined/);
assert.match(workspaceSource, /class="ws-viewport"/);
assert.match(workspaceSource, /\.ws-table \{ flex: 0 1 auto/);
assert.match(workspaceSource, /\.ant-table-thead, \.ws-pager, \.ant-alert/);
const governanceSource = readFileSync(new URL('../src/pages/admin/Governance.vue', import.meta.url), 'utf8');
assert.match(governanceSource, /code: createDefinitionCode\(key\)/);
assert.doesNotMatch(governanceSource, /v-model:value="item.code"/);
console.log('Maintenance forms passed: stable identity, versions, card order, failure preservation and scope checks.');
