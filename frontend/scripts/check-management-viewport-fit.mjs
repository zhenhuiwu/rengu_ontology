// Source regressions. Execute only after the user authorizes tests.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse, compileScript, compileStyle, compileTemplate } from '@vue/compiler-sfc';

const read = path => readFileSync(new URL(`../src/pages/${path}.vue`, import.meta.url), 'utf8');
const files = ['admin/UserManagement', 'admin/AuditLog', 'admin/Operations', 'admin/ModelSettings',
  'admin/Roles', 'admin/Governance', 'admin/ApiKeys', 'admin/Settings', 'admin/NotificationSettings',
  'data/Connections', 'data/SourceSyncPanel', 'data/DataQuality', 'data/ExternalSystems',
  'data/MirrorHistoryDrawer', 'data/SourceSyncHealthDrawer', 'data/GovernedBindingModal',
  'functions/RealFunctions', 'functions/FunctionJobs', 'functions/FunctionInvocations'];
for (const file of files) {
  const { descriptor, errors } = parse(read(file), { filename: file });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  for (const style of descriptor.styles) assert.deepEqual(compileStyle({ source: style.content, filename: file, id: file }).errors, []);
}
for (const file of ['admin/UserManagement', 'functions/FunctionJobs', 'functions/FunctionInvocations']) {
  const source = read(file);
  assert.match(source, /container: tableEl/);
  assert.match(source, /rowSelector: '\.ant-table-tbody > tr\.ant-table-row'/);
  assert.doesNotMatch(source, /:scroll="\{\s*x:/);
}
assert.match(read('admin/UserManagement'), /size:size\.value/);
assert.match(read('functions/FunctionJobs'), /:size="pageSize"/);
assert.match(read('functions/FunctionInvocations'), /:size="pageSize"/);
assert.match(read('functions/RealFunctions'), /fn\.inputs\.slice/);
assert.match(read('functions/RealFunctions'), /displayedSchema\.slice/);
assert.match(read('functions/RealFunctions'), /fn\.usedBy\.slice/);
assert.match(read('admin/Operations'), /filteredQueues\.slice/);
assert.match(read('admin/AuditLog'), /size: pageSize\.value/);
assert.match(read('admin/ModelSettings'), /v-show="section === 'connection'"/);
assert.match(read('admin/ModelSettings'), /v-show="section === 'runtime'"/);
assert.match(read('data/DataQuality'), /title="检查运行记录"/);
assert.match(read('data/DataQuality'), /container: historyEl/);
assert.doesNotMatch(read('data/DataQuality'), /width: 460px|flex-direction: column; overflow: auto/);
assert.match(read('data/ExternalSystems'), /linked\.slice/);
assert.match(read('data/ExternalSystems'), /grid-template-rows: repeat\(2, minmax\(0, 1fr\)\)/);
for (const file of ['admin/Roles', 'admin/Governance', 'admin/ApiKeys', 'data/Connections', 'data/SourceSyncPanel']) assert.doesNotMatch(read(file), /:scroll="\{\s*x:/);
assert.match(read('admin/Roles'), /permissionPages\.slice/);
assert.match(read('admin/Roles'), /draft\.objs\.slice/);
assert.match(read('admin/Roles'), /role\.scopes\.slice/);
assert.match(read('admin/Governance'), /draft\[section\.key\]\.slice/);
assert.match(read('admin/Governance'), /grantRows\.slice/);
assert.match(read('admin/Governance'), /effectiveRows\.slice/);
assert.match(read('admin/Governance'), /visibleResources\.slice/);
assert.match(read('admin/Governance'), /v-show="resourceSection === 'dependencies'"/);
assert.match(read('admin/ApiKeys'), /accounts\.slice/);
assert.match(read('admin/ApiKeys'), /screens\.value\.xl/);
assert.match(read('admin/ApiKeys'), /label="近 7 天调用"/);
assert.doesNotMatch(read('data/ExternalSystems'), /min-width:\s*(868|1000|1180)px/);
assert.doesNotMatch(read('data/GovernedBindingModal'), /min-width:790px/);
assert.match(read('data/MirrorHistoryDrawer'), /fields\.value\.slice/);
assert.doesNotMatch(read('data/MirrorHistoryDrawer'), /max-content|:scroll=/);
assert.doesNotMatch(read('data/SourceSyncHealthDrawer'), /:scroll=/);
console.log('Management viewport source regressions passed. Actual page fit still requires browser verification.');
