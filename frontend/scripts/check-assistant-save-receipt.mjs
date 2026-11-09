// Actual assistant setup, controlled save/metadata promises; no model, HTTP or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'src/components/BuildAssistant.vue';
const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
assert.deepEqual(errors, []);
const compiled = compileScript(descriptor, { id: 'assistant-receipt' });
assert.deepEqual(compileTemplate({ filename, id: 'assistant-receipt', source: descriptor.template.content,
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const source = ts.transpileModule(tree.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(tree)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); };
function harness(storage = {}) {
  const scope = effectScope(), cleanup = [], writes = [], refreshes = [], events = [], generations = [], lookups = [];
  const app = reactive({ ontologyId: '8', ontologyVersion: 'v1', persona: 'admin' });
  const route = reactive({ name: 'glossary', path: '/build/ontology/glossary', fullPath: '/build/ontology/glossary?ontology=8', query: {} });
  const context = () => ({ ontologyId: app.ontologyId, demoAs: app.persona });
  const base = { target: 'knowledge', targetId: 'K-1', version: 'v1', lockVersion: 2, name: '巡检通过',
    base: { synonyms: ['检查通过'], desc: '原说明' } };
  const metadata = kind => new Promise((resolve, reject) => refreshes.push({ kind, resolve, reject }));
  const sandbox = { computed, ref, watch, nextTick, JSON, Error, URL, Date,
    onMounted() {}, onBeforeUnmount: fn => cleanup.push(fn),
    useAppStore: () => app, useRoute: () => route, useRouter: () => ({}),
    currentApiContext: context, assistantVersionReady: () => true,
    assistantCurrentDefinition: () => ({ target: 'knowledge', targetId: 'K-1' }),
    getAssistantEditBase: async () => { lookups.push(base.targetId); return structuredClone(base); }, clearAssistantPrefill() {},
    generateAssistantDraft: (target, prompt, history, edit, context) => new Promise(resolve => generations.push({ target, prompt, history, edit, context, resolve })),
    applyAssistantEdit: (target, edit, draft) => new Promise((resolve, reject) => writes.push({ target, edit, draft, resolve, reject })),
    invalidateStaticAfterWrite: ver => events.push(['invalidate', ver]), invalidateActionSnapshot() {},
    loadReleases: () => metadata('releases'), apiClient: () => ({ get: () => metadata('capabilities') }),
    assistantFieldLabels: { synonyms: '同义词', type: '数据类型' }, message: { success: text => events.push(['success', text]) },
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
    window: { removeEventListener() {}, dispatchEvent: event => events.push(['event', event.type]), location: { origin: 'http://localhost:5280' } },
    sessionStorage: { getItem: key => storage[key] ?? null, setItem: (key, value) => { storage[key] = value; }, removeItem: key => { delete storage[key]; } } };
  vm.createContext(sandbox);
  scope.run(() => vm.runInContext(source + '\nthis.assistant = { startEdit, apply, generate, loadSession, clearConversation, editing, openAssistant, prompt, history, result, resultScope, acceptedFields, receipt, historical, needsRebase, error, fieldLabel };', sandbox));
  const h = { ...sandbox.assistant, app, route, writes, refreshes, events, storage, generations, lookups,
    key: 'ontology:assistant:v1:admin:8:definition:knowledge:K-1',
    async edit() {
      await h.startEdit();
      h.history.value = [{ role: 'user', content: '保留原同义词，再添加巡检通过' }];
      h.result.value = { target: 'knowledge', message: '追加同义词', draft: { synonyms: ['检查通过', '巡检通过'], desc: '不要采用此字段' },
        warnings: [], edit: { targetId: base.targetId, version: base.version, lockVersion: base.lockVersion } };
      h.resultScope.value = { path: route.fullPath, version: app.ontologyVersion };
      await settle(); h.acceptedFields.value = ['synonyms'];
    },
    async reply(question, response) {
      h.prompt.value = question;
      const count = generations.length, pending = h.generate();
      assert.equal(generations.length, count + 1, h.error.value || 'follow-up must reach the current module');
      generations.at(-1).resolve({ intent: Object.keys(response.draft).length || response.dropFields?.length ? 'revise_draft' : 'explain', fields: Object.keys(response.draft), dropFields: [], ...response }); await pending; await settle();
    },
    stop() { cleanup.forEach(fn => fn()); scope.stop(); } };
  return h;
}
{
  const h = harness();
  const initial = { target: 'metric', message: '新建指标', draft: { name: '合成计数', formula: 'COUNT(Device.id)', unit: '个', desc: '原说明' }, warnings: [] };
  h.result.value = initial; h.resultScope.value = { path: h.route.fullPath, version: h.app.ontologyVersion };
  h.history.value = [{ role: 'user', content: '创建合成计数指标' }, { role: 'assistant', content: JSON.stringify(initial) }];
  await h.reply('这个指标的公式用了什么函数？', { target: 'metric', message: '使用COUNT计数。', draft: {}, warnings: [] });
  assert.equal(h.generations.at(-1).target, 'auto'); assert.equal(h.generations.at(-1).context.current.target, 'metric');
  assert.equal(h.result.value.draft.formula, initial.draft.formula, 'empty explanation retains adoptable preview');
  assert.deepEqual(JSON.parse(h.history.value.at(-1).content).draft, {}, 'per-turn original reply stays intact');
  await h.reply('把说明优化得简短些', { target: 'metric', message: '简化说明', draft: { desc: '计数' }, warnings: [] });
  assert.equal(h.editing.value, null); assert.equal(h.lookups.length, 0, 'new-draft follow-up cannot edit the selected existing definition');
  assert.equal(h.result.value.draft.name, initial.draft.name); assert.equal(h.result.value.draft.desc, '计数');
  assert.equal(h.generations.at(-1).context.current.draft.formula, initial.draft.formula, 'model receives the accumulated preview separately from original replies');
  const key = Object.keys(h.storage).find(key => key.startsWith('ontology:assistant:v1:'));
  h.loadSession(key);
  assert.equal(h.result.value.draft.formula, initial.draft.formula); assert.equal(h.result.value.draft.desc, '计数', 'refresh restores accumulated preview');
  const original = JSON.stringify(h.result.value);
  await h.reply('创建一个对象类型', { intent: 'new_module', target: 'object', message: '明确新建对象', draft: { name: '另一个对象' }, warnings: [] });
  assert.equal(JSON.stringify(h.result.value), original); assert.match(h.error.value, /新建对话/);
  h.stop();
}
{
  const h = harness(); await h.edit();
  assert.equal(h.fieldLabel('type'), '知识类型');
  const edit = { ...h.result.value.edit };
  await h.reply('解释同义词即可', { target: 'knowledge', edit, message: '同义词用于匹配。', draft: {}, warnings: [] });
  assert.deepEqual([...h.acceptedFields.value], ['synonyms']);
  await h.reply('说明清空，其他不变', { target: 'knowledge', edit, message: '清空说明', draft: { desc: '' }, warnings: [] });
  assert.deepEqual([...h.acceptedFields.value], ['synonyms'], 'unchanged selections stay; unselected fields never become accepted');
  assert.equal(h.result.value.draft.desc, '');
  await h.reply('同义词清空', { target: 'knowledge', edit, message: '清空同义词', draft: { synonyms: [] }, warnings: [] });
  assert.equal(h.result.value.draft.synonyms.length, 0); assert.equal(h.acceptedFields.value.length, 0, 'changed fields require review again');
  const before = JSON.stringify(h.result.value);
  await h.reply('再解释一下', { target: 'knowledge', edit: { ...edit, baseDigest: 'a'.repeat(64) }, message: 'wrong baseline', draft: {}, warnings: [] });
  assert.equal(JSON.stringify(h.result.value), before); assert.match(h.error.value, /版本/);
  h.result.value = { ...h.result.value, edit: { ...edit, baseDigest: 'a'.repeat(64) } };
  h.acceptedFields.value = ['desc']; await h.apply();
  assert.equal(h.writes.length, 0, 'mismatched edit digest cannot be adopted');
  h.stop();
}
{
  const h = harness();
  const edit = { targetId: 'O-1', version: 'v1', lockVersion: 2, baseDigest: 'b'.repeat(64) };
  h.editing.value = { ...edit, target: 'object', name: '合成对象', base: {} };
  h.result.value = { target: 'object', edit, message: '属性修改', draft: { desc: '保留', properties: [{ api: 'a', name: 'A', desc: '前轮说明' }, { api: 'b', name: 'B' }] }, warnings: [] };
  h.resultScope.value = { path: h.route.fullPath, version: h.app.ontologyVersion };
  assert.equal(h.fieldLabel('type'), '数据类型', 'knowledge label must not change object property data types');
  await h.reply('a改名称并增加c', { target: 'object', edit, message: '累计属性', draft: { properties: [{ api: 'a', name: '新版A' }, { api: 'c', name: 'C' }] }, warnings: [] });
  assert.equal(h.result.value.draft.properties.length, 3);
  assert.equal(h.result.value.draft.properties[0].desc, '前轮说明');
  assert.equal(h.result.value.draft.properties[0].name, '新版A');
  assert.equal(h.result.value.draft.properties[1].api, 'b');
  assert.equal(h.result.value.draft.desc, '保留'); h.stop();
}
{
  const h = harness();
  await h.reply('帮我建一个术语', { intent: 'new_module', target: 'knowledge', message: '新草稿', draft: { name: '新术语', type: '术语' }, warnings: [] });
  assert.equal(h.generations.length, 1); assert.equal(h.generations[0].target, 'auto');
  assert.equal(h.editing.value, null); assert.equal(h.lookups.length, 0, 'AI creation never binds the selected existing definition');
  const before = JSON.stringify(h.result.value);
  h.prompt.value = '解释一下'; const pending = h.generate();
  h.generations.at(-1).resolve({ target: 'knowledge', message: 'legacy model reply', draft: {}, warnings: [] }); await pending;
  assert.equal(JSON.stringify(h.result.value), before); assert.match(h.error.value, /结构化意图/);
  h.stop();
}
{
  const h = harness();
  const edit = { targetId: 'K-1', version: 'v1', lockVersion: 2, baseDigest: 'c'.repeat(64) };
  const definition = '不代替任何原始业务约束。';
  await h.reply('只更新类型，定义沿用', { intent: 'edit_selected', target: 'knowledge', edit,
    editBase: { ...edit, target: 'knowledge', name: '当前知识', base: { type: '术语', definition } },
    message: '只修改知识类型', draft: { type: '业务规则' }, warnings: [] });
  assert.equal(h.editing.value.targetId, 'K-1'); assert.equal(h.result.value.draft.type, '业务规则', 'binding an edit session cannot clear its first response');
  assert.equal(h.editing.value.base.definition, definition); assert.equal('definition' in h.result.value.draft, false);
  assert.equal(h.history.value.at(-1).role, 'assistant');
  const stored = JSON.parse(h.storage[h.key]); assert.equal(stored.result.draft.type, '业务规则');
  assert.equal(h.writes.length, 0);
  const pageKey = `ontology:assistant:v1:admin:8:${encodeURIComponent(h.route.fullPath)}`;
  h.storage[pageKey] = JSON.stringify({ v: 2, scope: pageKey, prompt: '旧页面草稿不能回捞', history: [],
    result: { target: 'knowledge', message: '旧页面稿', draft: { name: '旧名字' }, warnings: [] },
    resultScope: { path: h.route.fullPath, version: h.app.ontologyVersion } });
  const otherModule = 'ontology:assistant:v1:admin:8:other-module', otherWorkspace = 'ontology:assistant:v1:admin:9:other-module';
  h.storage[otherModule] = 'other module stays'; h.storage[otherWorkspace] = 'other workspace stays';
  h.clearConversation();
  assert.equal(h.editing.value, null); assert.equal(h.result.value, null); assert.equal(h.history.value.length, 0); assert.equal(h.prompt.value, '');
  assert.equal(h.historical.value, false); assert.equal(h.needsRebase.value, false);
  assert.equal(h.storage[h.key], undefined); assert.equal(h.storage[pageKey], undefined);
  assert.equal(h.storage[otherModule], 'other module stays'); assert.equal(h.storage[otherWorkspace], 'other workspace stays');
  await h.reply('现在创建一个新知识', { intent: 'new_module', target: 'knowledge', message: '全新定义', draft: { name: '全新知识', type: '术语' }, warnings: [] });
  assert.equal(h.generations.at(-1).context.current, undefined, 'a confirmed new conversation sends no old edit context');
  assert.equal(h.generations.at(-1).edit, undefined); assert.equal(h.result.value.draft.name, '全新知识');
  assert.equal(h.editing.value, null); assert.equal(h.writes.length, 0); h.stop();
}
{
  const h = harness(); await h.startEdit();
  const edit = { targetId: h.editing.value.targetId, version: h.editing.value.version, lockVersion: h.editing.value.lockVersion };
  h.editing.value.base.definition = '不代替原定义。';
  h.result.value = { intent: 'revise_draft', target: 'knowledge', edit, fields: ['definition'], dropFields: [],
    message: '此前待采用定义', draft: { definition: '此前已经勾选的修改' }, warnings: ['仅修改 definition 字段，未改动其他字段。'] };
  h.resultScope.value = { path: h.route.fullPath, version: h.app.ontologyVersion };
  h.acceptedFields.value = ['definition'];
  await h.reply('只更新type，definition保留原定义不要改', { intent: 'revise_draft', target: 'knowledge', edit,
    message: '撤销旧定义补丁，只修改类型', dropFields: ['definition'], draft: { type: '业务规则' }, warnings: [] });
  assert.equal('definition' in h.result.value.draft, false);
  assert.equal(h.result.value.warnings.length, 0, 'the current preview cannot retain obsolete assertions from an earlier reply');
  assert.equal(h.acceptedFields.value.includes('definition'), false, 'a withdrawn patch cannot keep its old approval');
  assert.equal(h.editing.value.base.definition, '不代替原定义。');
  assert.equal('definition' in JSON.parse(h.storage[h.key]).result.draft, false, 'persisted preview excludes withdrawn patches');
  h.loadSession(h.key); assert.equal('definition' in h.result.value.draft, false, 'refresh cannot resurrect a withdrawn patch');
  await h.reply('解释当前预览', { intent: 'explain', target: 'knowledge', edit, message: '只保留类型修改。', draft: {}, warnings: [] });
  assert.equal('definition' in h.generations.at(-1).context.current.draft, false, 'the next model sees the withdrawn patch removed');
  const before = JSON.stringify(h.result.value);
  await h.reply('继续', { intent: 'revise_draft', target: 'knowledge', edit, message: 'invalid repeated withdrawal', dropFields: ['definition'], draft: {}, warnings: [] });
  assert.equal(JSON.stringify(h.result.value), before); assert.match(h.error.value, /撤销字段/);
  h.acceptedFields.value = ['type']; const saving = h.apply();
  assert.equal(h.writes.length, 1); assert.deepEqual(Object.keys(h.writes[0].draft), ['type']);
  assert.equal(h.writes[0].draft.type, '业务规则', 'actual in-memory save request contains only the retained accepted patch');
  h.writes[0].resolve({ ver: 'v2' }); await settle();
  h.refreshes.forEach(value => value.resolve({})); await saving; h.stop();
}
{
  const h = harness(); await h.edit(); const saving = h.apply();
  assert.deepEqual(Object.keys(h.writes[0].draft), ['synonyms'], 'only explicitly accepted fields are saved');
  h.writes[0].resolve({ ver: 'v2' }); await settle();
  assert.equal(h.refreshes.length, 2);
  assert.equal(JSON.parse(h.storage[h.key]).receipt.version, 'v2', 'acknowledgement is durable before metadata completes');
  assert.equal(h.receipt.value.version, 'v2'); assert.equal(h.historical.value, true);
  await h.apply(); assert.equal(h.writes.length, 1, 'acknowledged preview is immediately read-only');
  h.refreshes.forEach(r => r.reject(new Error('metadata unavailable'))); await saving;
  assert.equal(h.receipt.value.version, 'v2', 'refresh failure does not turn a confirmed save into an unknown result'); h.stop();
}
for (const change of ['workspace', 'page', 'identity', 'unmount']) {
  const h = harness(); await h.edit(); const saving = h.apply();
  if (change === 'workspace') h.app.ontologyId = '9';
  if (change === 'page') h.route.fullPath += '&tab=usage';
  if (change === 'identity') h.app.persona = 'other';
  if (change === 'unmount') h.stop();
  else { h.prompt.value = '新上下文尚未发送的要求'; h.history.value = [{ role: 'user', content: '只属于新页面' }]; }
  const before = { ...h.storage };
  h.writes[0].resolve({ ver: 'v2' }); await saving;
  const saved = JSON.parse(h.storage[h.key]);
  assert.equal(saved.receipt.version, 'v2', `${change}: receipt belongs to the originating definition`);
  assert.equal(saved.history[0].content, '保留原同义词，再添加巡检通过');
  assert.equal(saved.editSnapshot.base.synonyms[0], '检查通过');
  assert.equal(h.events.length, 0, `${change}: stale acknowledgement cannot invalidate or notify the current page`);
  assert.equal(h.refreshes.length, 0);
  for (const [key, value] of Object.entries(before)) if (key !== h.key) assert.equal(h.storage[key], value);
  if (change !== 'unmount') {
    assert.equal(h.prompt.value, '新上下文尚未发送的要求'); assert.equal(h.receipt.value, null); h.stop();
  }
  const restored = harness(h.storage); await restored.openAssistant();
  assert.equal(restored.receipt.value.version, 'v2'); assert.equal(restored.historical.value, true);
  await restored.apply(); assert.equal(restored.writes.length, 0, 'restoration never resends an old patch'); restored.stop();
}
{
  const h = harness(); await h.edit(); const saving = h.apply(); h.writes[0].reject(new Error('version conflict')); await saving;
  assert.equal(h.receipt.value, null); assert.equal(JSON.parse(h.storage[h.key]).receipt, null);
  assert.equal(h.error.value, 'version conflict'); assert.equal(h.result.value.draft.synonyms[1], '巡检通过'); h.stop();
}
console.log('assistant save receipts: accepted fields, slow/failed metadata, page/workspace/identity switch, unmount and read-only restoration passed');
