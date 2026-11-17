// Exercise the actual connection-test handler with separate detail/list rows; no network.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse } from '@vue/compiler-sfc';
const source = readFileSync(new URL('../src/pages/data/Connections.vue', import.meta.url), 'utf8');
const script = parse(source).descriptor.scriptSetup.content;
const datasourceApi = readFileSync(new URL('../src/api/datasources.ts', import.meta.url), 'utf8');
const refreshDeclaration = ts.createSourceFile('datasources.ts', datasourceApi, ts.ScriptTarget.Latest, true).statements
  .find(node => ts.isVariableStatement(node) && node.declarationList.declarations.some(item => item.name.getText() === 'refreshDatasourceTables')).getText();
const refreshApi = {}, refreshCalls = [];
runInNewContext(ts.transpileModule(refreshDeclaration, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, {
  exports: refreshApi, path: id => `/datasources/${id}`, api: { post: (...args) => refreshCalls.push(args) },
});
refreshApi.refreshDatasourceTables('ES');
refreshApi.refreshDatasourceTables('DB', ['app']);
assert.equal(refreshCalls[0][0], '/datasources/ES/tables:refresh');
assert.equal(refreshCalls[0][1], undefined, 'ES has no schema selection; omit body instead of sending an invalid empty array');
assert.equal(JSON.stringify(refreshCalls[1][1]), JSON.stringify({ schemas: ['app'] }));
assert.match(script, /await refreshDatasourceTables\(id\);/);
const fn = ts.createSourceFile('connection.ts', script, ts.ScriptTarget.Latest, true).statements
  .find((node) => ts.isFunctionDeclaration(node) && node.name.text === 'testConn').getText();
const list = vue.ref([{ id: 'WF', status: '未测试' }]), detail = { id: 'WF', type:'PostgreSQL', status: '未测试' };
const testing = vue.ref(false), readonly = vue.ref(false), real = vue.ref(true), selected = vue.ref(detail);
let context = 'scope2', finish;
let test = async () => ({ ok: true, ms: 41, msg: '连接成功' });
const exports = {};
runInNewContext(ts.transpileModule(`${fn}\nexports.run=testConn;`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, {
  exports, list, testing, readonly, real, selected, listSeq: 1, contextKey: () => context, supportsType:type=>type==='PostgreSQL',
  testDatasource: (...args) => test(...args), getDatasource: async () => ({ id: 'WF', status: '正常' }),
  loadTables: async () => {}, message: { success() {}, error() {} }, apiFail: () => { throw Error('unexpected failure'); },
});
await exports.run(detail);
assert.equal(detail.status, '正常'); assert.equal(list.value[0].status, '正常');
list.value[0].status = '未测试'; detail.status = '未测试';
test = () => new Promise((resolve) => { finish = resolve; });
const pending = exports.run(detail); context = 'other-scope'; finish({ ok: true, ms: 1, msg: '连接成功' }); await pending;
assert.equal(detail.status, '未测试'); assert.equal(list.value[0].status, '未测试');
console.log('Connection detail/sidebar state and stale-context checks passed.');

assert.equal(source.includes('不再要求配置同步方式'), false);
assert.match(source, /label="同步方式"/);
assert.match(source, /form\.type === '达梦 DM8' \|\| form\.type === 'MySQL'/);
assert.match(source, /请先编辑数据源，将同步方式保存为“实时（CDC）”/);

function deferred() { let resolve, reject; const promise = new Promise((ok, bad) => { resolve = ok; reject = bad; }); return { promise, resolve, reject }; }
function row(over = {}) {
  const sync = { mode: '手动', cron: '-', cronText: '-', window: '全天', cursorField: 'updated_at', nextRun: null, ...(over.sync || {}) };
  return { id: 'DS-1', name: '源', type: '达梦 DM8', host: '10.0.0.1', port: 5236, database: 'APP', user: 'dbuser', ssl: false, owner: '负责人', status: '未测试', lastTest: null, objectTypes: [], runs: [], tableCount: 0, createdAt: '2026-10-25', compatMode: 'Oracle', ...over, sync };
}
const api = vue.reactive({ ontologyId: '8', demoAs: 'u', ver: '', previewAs: '', dataPurpose: null });
const query = vue.reactive({});
const app = vue.reactive({ workspace: { id: 8, role: 'owner', code: 'w', name: '空间', description: '', domain: '', isDefault: true } });
const details = new Map(), creates = [], updates = [], workspaceCalls = [], cdcOps = [], warnings = [];
const successMessages = [];
let connectionTest = async () => ({ ok:true,ms:1 });
const pageReadonly = vue.ref(false);
let updateError = null;
const connectorMetadata = { types:['PostgreSQL','达梦 DM8','MySQL','Elasticsearch'], defaultPort:{PostgreSQL:5432,'达梦 DM8':5236,MySQL:3306,Elasticsearch:9200}, dmCompat:['Oracle','SQL Server'], kbModes:[],erpSystems:[] };
let metadataRequest = async () => connectorMetadata;
const page = {};
const timers = new Set();
const scope = vue.effectScope();
async function settle() { for (let i = 0; i < 8; i += 1) { await vue.nextTick(); await Promise.resolve(); } }
function fill(type) { page.form.name = '库'; page.form.host = '10.0.0.8'; page.form.user = 'app'; page.form.password = 'pw'; page.form.database = type === '达梦 DM8' ? '' : 'appdb'; }
const pageJs = ts.transpileModule(`${script}\nObject.assign(exports,{form,save,writeBody,formTest,mirrorModeOptions,roleError,workspaceRole,syncModeHelp,cdcDetail,cdcStates,cdcAction,connectorMeta,supportedTypes,metadataReady,connectionLocked,metadataMaintenance,typeOptions,loadConnectorMeta,metaError,tab});`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
try {
  scope.run(() => runInNewContext(pageJs, {
    exports: page, console, Promise, URL, Blob, Error,
    window: { setInterval(fn, ms) { const id = setInterval(fn, ms); timers.add(id); return id; }, clearInterval(id) { timers.delete(id); clearInterval(id); } },
    document: { hidden: true },
    require: (name) => {
      if (name === 'vue') return vue;
      if (name === 'vue-router') return { useRoute: () => ({ query }), useRouter: () => ({ replace(next) { const incoming = next?.query ?? {}; for (const key of Object.keys(query)) delete query[key]; for (const [key, value] of Object.entries(incoming)) if (value !== undefined) query[key] = value; } }) };
      if (name === 'ant-design-vue') return { message: { warning(text) { warnings.push(text); }, error(text) { warnings.push(text); }, success(text) { successMessages.push(text); } } };
      if (name === '@/api/http') return { currentApiContext: () => ({ ontologyId: api.ontologyId, demoAs: api.demoAs, ver: api.ver, previewAs: api.previewAs, dataPurpose: api.dataPurpose }), isApiError: (e) => !!(e && e.apiError) };
      if (name === '@/api/workspaces') return { currentWorkspace: (id) => { const task = deferred(); workspaceCalls.push({ id, ...task }); return task.promise; } };
      if (name === '@/stores/app') return { useAppStore: () => app };
      if (name === '@/stores/auth') return { useAuthStore: () => ({ user: { name: '管理员', account: 'admin' } }) };
      if (name === '@/tableColumns') return { fitColumns: columns => columns };
      if (name === '@/stores/confirm') return { useConfirmStore: () => ({ ask: async () => false }) };
      if (name === '@/composables/useReadonly') return { useReadonly: () => ({ readonly: pageReadonly, reason: vue.ref('') }) };
      if (name === '@/composables/useUnsavedGuard') return { useUnsavedGuard() {}, confirmDiscard: async () => true };
      if (name === '@/mock') return { paginate: (items) => ({ items, total: items.length }), fmtInt: (n) => String(n), EMPTY: '—' };
      if (name === '@/utils/dateTime') return { formatDateTime: (value) => value };
      if (name === '@/api/objectImport') return { fetchDatasourceMappings: async () => [] };
      if (name === '@/mock/datasources') return { DATASOURCES: [], DS_TYPES: connectorMetadata.types, DS_DEFAULT_PORT: { ...connectorMetadata.defaultPort,'人大金仓 KingbaseES':54321, ERP:443 }, DM_COMPAT: ['Oracle'], dsTables: () => [] };
      if (name === '@/api/datasources') return {
        getDatasourceMeta:()=>metadataRequest(),
        isDataReal: () => true, queryDatasources: async () => ({ items: [], total: 0, page: 1 }), queryDsTables: async () => ({ items: [], total: 0, page: 1 }), queryDsRuns: async () => ({ items: [], total: 0, page: 1 }),
        getDatasource: async (id) => details.get(id) || row({ id, type: 'PostgreSQL', port: 5432 }),
        createDatasource: async (body) => { creates.push(body); const item = row({ id: `DS-N${creates.length}`, name: body.name, type: body.type, host: body.host, port: body.port, database: body.database, user: body.user, ssl: body.ssl, owner: body.owner, sync: { mode: body.mode, cron: body.cron } }); details.set(item.id, item); return item; },
        updateDatasource: async (id, body) => { updates.push({ id, body }); if (updateError) throw updateError; const item = row({ ...(details.get(id) || {}), id, name: body.name, owner: body.owner, type: body.type, sync: { mode: body.mode, cron: body.cron } }); details.set(id, item); return item; },
        deleteDatasource: async () => {}, testDatasource: async () => ({ ok: true, ms: 1 }), testDatasourceParams: () => connectionTest(), listDatasourceSchemas: async () => ({ items: [] }), refreshDatasourceTables: async () => {}, getObjectMirror: async () => ({}), listObjectMirrorRuns: async () => ({ items: [], total: 0, page: 1 }), getMirrorScheduler: async () => ({ active: false, lastHeartbeat: null, error: null }),
        getObjectCdc: async (...args) => { cdcOps.push(args); }, probeObjectCdc: async (...args) => { cdcOps.push(args); }, planObjectCdc: async (...args) => { cdcOps.push(args); }, installObjectCdc: async (...args) => { cdcOps.push(args); }, enableObjectCdc: async (...args) => { cdcOps.push(args); }, pauseObjectCdc: async (...args) => { cdcOps.push(args); }, resumeObjectCdc: async (...args) => { cdcOps.push(args); }, consumeObjectCdcOnce: async (...args) => { cdcOps.push(args); },
      };
      if (name.endsWith('.vue')) return {};
      throw Error(`Missing connection dependency ${name}`);
    },
  }));
  pageReadonly.value = true;
  query.form = 'new'; await settle();
  page.form.type = 'MySQL'; await settle();
  fill('MySQL'); page.save(); await settle();
  assert.equal(creates.length, 0, 'readonly still blocks manual save');
  pageReadonly.value = false; query.form = undefined; await settle();
  assert.equal(workspaceCalls.length, 0, 'cached workspace role is reused');
  query.form = 'new'; await settle();
  page.form.type = 'Elasticsearch'; await settle();
  assert.equal(page.form.port, 9200); assert.equal(page.form.database, '*');
  assert.equal(page.form.ssl, false, 'new ES connections use HTTP until TLS is enabled explicitly');
  assert.equal(page.form.mode, '手动'); assert.equal(page.form.cron, '-');
  fill('Elasticsearch'); page.form.database = 'logs-*'; page.form.mode = '实时（CDC）'; page.form.cron = '0 * * * *';
  page.save(); await settle();
  assert.equal(creates.at(-1).type, 'Elasticsearch'); assert.equal(creates.at(-1).database, 'logs-*');
  assert.equal(creates.at(-1).mode, '手动'); assert.equal(creates.at(-1).cron, '-');
  assert.equal(cdcOps.length, 0, 'native ES connection never enables CDC or schedules a mirror');
  for (const type of ['达梦 DM8', 'MySQL']) {
    query.form = 'new'; await settle();
    page.form.type = type; await settle();
    assert.equal(page.form.mode, '手动', type);
    assert.equal(page.form.cron, '-', type);
    assert.equal(page.form.owner, '管理员');
    page.form.name = '改名前'; page.form.owner = '改负责人'; await settle();
    assert.equal(page.form.mode, '手动', type);
    fill(type); page.save(); await settle();
    assert.equal(creates.at(-1).type, type);
    assert.equal(creates.at(-1).mode, '手动');
  }
  for (const type of ['达梦 DM8', 'MySQL']) {
    query.form = 'new'; await settle();
    page.form.type = type; await settle();
    page.form.mode = '定时全量'; await settle();
    assert.equal(page.form.cron, '0 * * * *', type);
    page.form.name = '另一名称'; page.form.owner = '另一负责人'; await settle();
    assert.equal(page.form.mode, '定时全量', type);
    assert.equal(page.form.cron, '0 * * * *', type);
    fill(type);
    for (const bad of ['* * *', '0 * * * * *', 'not-a-cron']) {
      page.form.cron = bad; warnings.length = 0; const before = creates.length;
      page.save(); await settle();
      assert.equal(creates.length, before, `${type} ${bad}`);
      assert.match(warnings.at(-1), /五段/);
    }
    page.form.cron = '*/15 * * * *'; page.save(); await settle();
    assert.equal(creates.at(-1).mode, '定时全量');
    assert.equal(creates.at(-1).cron, '*/15 * * * *');
    assert.equal(cdcOps.length, 0, 'saving a schedule does not install CDC');
  }
  for (const [type, cron] of [['达梦 DM8', '0 9 * * MON-FRI'], ['MySQL', '0 0 1 JAN *']]) {
    query.form = 'new'; await settle();
    page.form.type = type; await settle();
    page.form.mode = '定时全量'; await settle();
    page.form.cron = cron; await settle();
    assert.equal(page.form.cron, cron, type);
    fill(type); page.save(); await settle();
    assert.equal(creates.at(-1).mode, '定时全量');
    assert.equal(creates.at(-1).cron, cron);
  }
  details.set('DS-CRON', row({ id: 'DS-CRON', type: '达梦 DM8', port: 5236, sync: { mode: '定时全量', cron: '0 * * * *' } }));
  query.ds = 'DS-CRON'; await settle(); query.form = 'edit'; await settle();
  page.form.cron = '0 9 * * MON-FRI';
  updateError = { apiError: true, message: '422 MIRROR_SCHEDULE_INVALID', code: 'MIRROR_SCHEDULE_INVALID' };
  warnings.length = 0; page.save(); await settle();
  assert.equal(query.form, 'edit');
  assert.equal(page.form.cron, '0 9 * * MON-FRI');
  assert.equal(updates.at(-1).body.cron, '0 9 * * MON-FRI');
  assert.match(warnings.at(-1), /422 MIRROR_SCHEDULE_INVALID/);
  updateError = null; query.form = undefined; await settle();
  query.form = 'new'; await settle();
  page.form.type = '达梦 DM8'; await settle();
  page.form.mode = '实时（CDC）'; fill('达梦 DM8'); page.form.cron = '-'; page.save(); await settle();
  assert.equal(creates.at(-1).mode, '实时（CDC）');
  assert.equal(cdcOps.length, 0, 'saving CDC mode does not probe, install, or enable CDC');
  for (const [id, type, port] of [['DS-DM', '达梦 DM8', 5236], ['DS-MY', 'MySQL', 3306]]) {
    details.set(id, row({ id, type, port, sync: { mode: '定时增量', cron: '0 2 * * *' } }));
    query.ds = id; await settle(); query.form = 'edit'; await settle();
    assert.equal(page.form.mode, '定时增量', type);
    assert.equal(page.form.cron, '0 2 * * *', type);
    assert.equal(page.mirrorModeOptions.value[0].value, '定时增量');
    assert.equal(page.mirrorModeOptions.value[0].disabled, true);
    assert.match(page.syncModeHelp.value, /请改选/);
    page.form.name = '新名称'; page.form.owner = '新负责人'; await settle();
    assert.equal(page.form.mode, '定时增量', type);
    assert.equal(page.writeBody().mode, '定时增量');
    assert.equal(page.writeBody().password, '');
    warnings.length = 0; const before = updates.length;
    page.save(); await settle();
    assert.equal(updates.length, before, type);
    assert.match(warnings.at(-1), /已停用/);
    assert.equal(query.form, 'edit');
  }
  details.set('DS-CDC', row({ id: 'DS-CDC', type: 'MySQL', port: 3306, sync: { mode: '实时（CDC）', cron: '-' } }));
  query.ds = 'DS-CDC'; await settle(); query.form = 'edit'; await settle();
  assert.equal(page.form.mode, '实时（CDC）');
  page.form.name = '只改名称'; page.form.owner = '只改负责人'; await settle();
  assert.equal(page.form.mode, '实时（CDC）');
  updateError = { apiError: true, message: '403 FORBIDDEN', code: 'FORBIDDEN' }; warnings.length = 0; page.save(); await settle();
  assert.equal(query.form, 'edit');
  assert.match(warnings.at(-1), /403 FORBIDDEN/);
  assert.equal(cdcOps.length, 0);
  updateError = null; query.form = undefined; await settle();
  assert.equal(workspaceCalls.length, 0, 'owner and editor cache must not call currentWorkspace');
  app.workspace = { id: 40, role: 'editor', code: 'w', name: '空间', description: '', domain: '', isDefault: false };
  api.ontologyId = '40'; query.form = 'new'; await settle();
  assert.equal(workspaceCalls.length, 0);
  page.form.type = 'MySQL'; await settle();
  assert.equal(page.form.owner, '管理员');
  assert.equal(!!page.mirrorModeOptions.value.find((item) => item.value === '手动').disabled, false);
  assert.equal(page.mirrorModeOptions.value.find((item) => item.value === '实时（CDC）').disabled, true);
  fill('MySQL'); page.form.mode = '实时（CDC）'; warnings.length = 0; const blocked = creates.length;
  page.save(); await settle();
  assert.equal(creates.length, blocked);
  assert.match(warnings.at(-1), /所有者/);
  page.form.mode = '手动'; page.save(); await settle();
  assert.equal(creates.at(-1).mode, '手动');
  app.workspace = null; api.ontologyId = '30'; query.form = 'new'; await settle();
  assert.equal(workspaceCalls.at(-1).id, '30');
  workspaceCalls.at(-1).resolve({ id: 30, role: 'editor' }); await settle();
  assert.equal(page.workspaceRole.value, 'editor');
  page.form.type = '达梦 DM8'; await settle();
  assert.equal(page.form.mode, '手动');
  assert.equal(page.mirrorModeOptions.value.find((item) => item.value === '定时全量').disabled, true);
  fill('达梦 DM8'); page.form.mode = '定时全量'; warnings.length = 0; const editorCreates = creates.length;
  page.save(); await settle();
  assert.equal(creates.length, editorCreates);
  assert.match(warnings.at(-1), /所有者/);
  page.form.mode = '手动'; page.save(); await settle();
  assert.equal(creates.at(-1).mode, '手动');
  app.workspace = null; api.ontologyId = '21'; query.form = 'new'; await settle();
  const firstRole = workspaceCalls.at(-1); assert.equal(firstRole.id, '21');
  api.demoAs = 'other-user'; await settle();
  const secondRole = workspaceCalls.at(-1); assert.notEqual(secondRole, firstRole); assert.equal(secondRole.id, '21');
  firstRole.resolve({ id: 21, role: 'owner' }); await settle();
  assert.notEqual(page.workspaceRole.value, 'owner');
  secondRole.resolve({ id: 99, role: 'owner' }); await settle();
  assert.notEqual(page.workspaceRole.value, 'owner');
  assert.equal(page.mirrorModeOptions.value.find((item) => item.value === '定时全量').disabled, true);
  api.ontologyId = '22'; await settle();
  const failedRole = workspaceCalls.at(-1); assert.equal(failedRole.id, '22');
  failedRole.reject(Error('权限读取失败')); await settle();
  assert.match(page.roleError.value, /权限读取失败/);
  assert.match(page.syncModeHelp.value, /权限读取失败/);
  assert.equal(page.mirrorModeOptions.value.find((item) => item.value === '实时（CDC）').disabled, true);
  assert.equal(!!page.mirrorModeOptions.value.find((item) => item.value === '手动').disabled, false);
  page.form.type = 'MySQL'; await settle(); fill('MySQL'); page.form.mode = '实时（CDC）';
  warnings.length = 0; const failedCreates = creates.length; page.save(); await settle();
  assert.equal(creates.length, failedCreates);
  assert.match(warnings.at(-1), /权限读取失败/);
  page.form.mode = '手动'; page.save(); await settle();
  assert.equal(creates.at(-1).mode, '手动');
  query.form = undefined; await settle();
  const closedCalls = workspaceCalls.length; api.ontologyId = '23'; await settle();
  assert.equal(workspaceCalls.length, closedCalls, 'role is read only while the form is open');
  api.ontologyId = '50'; query.form = 'new'; await settle();
  const lateRole = workspaceCalls.at(-1); query.form = undefined; await settle();
  lateRole.resolve({ id: 50, role: 'owner' }); await settle();
  assert.notEqual(page.workspaceRole.value, 'owner');
  assert.equal(cdcOps.length, 0);
  app.workspace = { id: 50, role: 'owner', workersPaused: true };
  page.cdcDetail.value = 'PAUSED'; page.cdcStates.value = { PAUSED: { supported: true, version: 1 } };
  warnings.length = 0;
  for (const action of ['enable', 'resume', 'reinitialize', 'consume']) await page.cdcAction(action);
  assert.equal(cdcOps.length, 0, 'paused workspaces cannot enable or advance CDC through another entry');
  assert.equal(warnings.length, 4); assert.ok(warnings.every(text => text.includes('本体后台任务已暂停')));

  app.workspace.workersPaused = false;
  query.form='new';await settle();fill('PostgreSQL');
  const delayedTest=deferred();connectionTest=()=>delayedTest.promise;
  const successfulBefore=successMessages.length, staleFormTest=page.formTest();
  page.form.host='edited-during-test.example';delayedTest.resolve({ok:true,ms:1});await staleFormTest;
  assert.equal(successMessages.length,successfulBefore,'a completed test cannot label changed or replaced connection parameters as usable');
  connectionTest=async()=>({ok:true,ms:1});
  for (const kind of ['PostgreSQL','Elasticsearch']) {
    query.form='new';await settle();page.form.type=kind;await settle();
    assert.equal(page.form.mode,'手动');
    page.form.mode='实时（CDC）';page.form.cron='0 * * * *';
    assert.equal(page.writeBody().mode,'手动');assert.equal(page.writeBody().cron,'-');
  }
  const originalLegacy = row({id:'DS-ERP',type:'ERP',port:443,host:'old.example',database:'APP',user:'legacy-user',
    compatMode:undefined,databaseMode:undefined,erpSystem:undefined,appId:undefined,sync:{mode:'定时增量',cron:'0 * * * *'}});
  details.set(originalLegacy.id,originalLegacy);
  query.ds=originalLegacy.id;query.form='edit';await settle();
  assert.equal(page.connectionLocked.value,true);assert.equal(page.metadataMaintenance.value,true);
  assert.equal(page.typeOptions.value.find(option=>option.value==='ERP').disabled,true);
  page.form.name='历史资料新名称';page.form.owner='新负责人';
  page.form.host='must-not-save.example';page.form.password='must-not-save';page.form.ssl=true;page.form.mode='实时（CDC）';
  const maintenance=page.writeBody();
  for (const field of ['type','host','port','database','user','compatMode','databaseMode','erpSystem','appId','ssl'])
    assert.equal(maintenance[field],originalLegacy[field],`historical ${field} remains its exact saved value`);
  assert.equal(maintenance.mode,originalLegacy.sync.mode);assert.equal(maintenance.cron,originalLegacy.sync.cron);assert.equal(maintenance.password,'');
  assert.equal(maintenance.name,'历史资料新名称');assert.equal(maintenance.owner,'新负责人');
  page.save();await settle();assert.equal(updates.at(-1).body.host,'old.example');
  query.form='edit';await settle();page.form.type='PostgreSQL';await settle();fill('PostgreSQL');page.form.password='';
  const beforeConversion=updates.length;page.save();await settle();assert.equal(updates.length,beforeConversion);assert.match(warnings.at(-1),/需要填写密码/);
  page.form.password='new-fake-password';page.save();await settle();assert.equal(updates.at(-1).body.type,'PostgreSQL');assert.equal(updates.at(-1).body.databaseMode,undefined);
  for (const kind of ['PostgreSQL','Elasticsearch','人大金仓 KingbaseES','ERP']) {
    const id='NO-SYNC-'+kind;details.set(id,row({id,type:kind}));query.ds=id;query.form=undefined;await settle();query.tab='sync';await settle();
    assert.equal(page.tab.value,'params');assert.equal(query.tab,undefined,`${kind} cannot retain a hidden sync route`);
  }
  metadataRequest=async()=>{throw Error('类型元数据不可用');};await page.loadConnectorMeta();
  assert.equal(page.metadataReady.value,false);assert.equal(page.supportedTypes.value.length,0);assert.match(page.metaError.value,/元数据不可用/);
  query.form='new';await settle();fill('PostgreSQL');const beforeUnavailable=creates.length;page.save();await settle();assert.equal(creates.length,beforeUnavailable);
  assert.equal(page.typeOptions.value.length,0,'metadata failure never falls back to static choices');
  const delayedMetadata=deferred();metadataRequest=()=>delayedMetadata.promise;const oldMetadata=page.loadConnectorMeta();
  metadataRequest=async()=>connectorMetadata;api.demoAs='latest-user';await settle();
  delayedMetadata.resolve({...connectorMetadata,types:['ERP']});await oldMetadata;
  assert.deepEqual(Array.from(page.supportedTypes.value),connectorMetadata.types,'late metadata cannot cross the current identity');
  const leavingMetadata=deferred();metadataRequest=()=>leavingMetadata.promise;const metadataAfterUnmount=page.loadConnectorMeta();
  scope.stop();leavingMetadata.resolve(connectorMetadata);await metadataAfterUnmount;
  assert.equal(page.connectorMeta.value,null,'unmounted metadata result is discarded');
} finally { scope.stop(); for (const id of timers) clearInterval(id); }
console.log('Connection sync mode, cron, legacy value, and owner gate checks passed.');
