// Exercise the actual account controllers with controlled API replies, without account mutations.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileStyle, compileTemplate } from '@vue/compiler-sfc';

const read = name => readFileSync(new URL(`../src/${name}`, import.meta.url), 'utf8');
const files = ['pages/admin/Users.vue', 'pages/admin/UserManagement.vue', 'pages/admin/AccountProfile.vue', 'components/ChangePasswordModal.vue'];
for (const file of files) {
  const { descriptor, errors } = parse(read(file), { filename: file });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  for (const style of descriptor.styles) assert.deepEqual(compileStyle({ source: style.content, filename: file, id: file }).errors, []);
}
const tick = async () => { for (let index = 0; index < 8; index++) { await Promise.resolve(); await vue.nextTick(); } };
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const code = (file, names) => ts.transpileModule(`${parse(read(file)).descriptor.scriptSetup.content}\nexport { ${names} };`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;

function accountHarness() {
  const context = vue.reactive({ ontologyId: '23' });
  const auth = vue.reactive({ user: { code: 'U1', functionPermissions: { users: 'manage' } } });
  const state = { next: null, value: { id: 'U1', name: '实际账号', account: 'user@example.test', status: '启用' } };
  const unmount = [], exports = {}, scope = vue.effectScope();
  scope.run(() => runInNewContext(code('pages/admin/Users.vue', 'account,activeTab,canViewUsers,reload,passwordOpen'), {
    exports, require: name => ({
      vue: { ...vue, onBeforeUnmount: fn => unmount.push(fn) },
      '@/stores/auth': { useAuthStore: () => auth },
      '@/api/http': { currentApiContext: () => context, isApiError: () => false },
      '@/api/admin': { adminApiOn: () => true, fetchCurrentAccount: async () => {
        const next = state.next; state.next = null; return next ? next.promise : state.value;
      } },
    }[name] ?? (name.endsWith('.vue') ? {} : assert.fail(`Missing ${name}`))),
  }));
  return { ...exports, context, auth, state, close() { unmount.forEach(fn => fn()); scope.stop(); } };
}
const account = accountHarness(); await tick();
assert.equal(account.activeTab.value, 'users');
assert.equal(account.account.value.name, '实际账号');
account.activeTab.value = 'account'; account.passwordOpen.value = true;
account.auth.user.functionPermissions.users = 'none'; await tick();
assert.equal(account.activeTab.value, 'account'); assert.equal(account.canViewUsers.value, false);
const oldAccount = deferred(); account.state.next = oldAccount;
const readingOldAccount = account.reload();
account.context.ontologyId = '24'; account.state.value = { ...account.state.value, name: '新上下文账号' }; await tick();
assert.equal(account.passwordOpen.value, false);
oldAccount.resolve({ ...account.state.value, name: '过期账号' }); await readingOldAccount;
assert.equal(account.account.value.name, '新上下文账号');
const leavingAccount = deferred(); account.state.next = leavingAccount;
const leaving = account.reload(); account.close(); leavingAccount.resolve({ name: '离开后的账号' }); await leaving;
assert.notEqual(account.account.value?.name, '离开后的账号');

function managementHarness() {
  const context = vue.reactive({ ontologyId: '23', ver: null, previewAs: null });
  const auth = vue.reactive({ user: { code: 'U1', functionPermissions: { users: 'manage' } } });
  const workspaceReadonly = vue.ref(true), calls = [], unmount = [], scope = vue.effectScope();
  const original = { id: 'U2', name: '受管账号', account: 'managed@example.test', dept: '设备部', role: '编辑者', status: '启用', lockVersion: 7, loginEnabled: true };
  const state = { nextRead: null, nextWrite: null, confirm: null, allowDiscard: true, guards: 0,
    rows: [original], total: 43, canAssignRole: true };
  const confirmation = {
    ask: async request => { calls.push(['confirmation', request.title]); return state.confirm ? state.confirm.promise : true; },
    settle: value => { calls.push(['settle', value]); state.confirm?.resolve(value); },
  };
  const write = async (name, ...args) => {
    calls.push([name, ...args]); const next = state.nextWrite; state.nextWrite = null;
    return next ? next.promise : { ...original, id: 'U3', ...args[0] };
  };
  const api = {
    queryUsers: async query => { calls.push(['query', query]); const next = state.nextRead; state.nextRead = null;
      return next ? next.promise : { items: state.rows, total: state.total }; },
    fetchUserOptions: async () => ({ depts: ['设备部'], roles: [{ name: '编辑者' }], canAssignRole: state.canAssignRole }),
    createUser: form => write('create', form), updateUser: (id, form) => write('update', id, form),
    setUserPassword: (id, value) => write('password', id, value),
    enableUser: id => write('enable', id), disableUser: id => write('disable', id),
  };
  const exports = {};
  scope.run(() => runInNewContext(code('pages/admin/UserManagement.vue', 'rows,total,page,keyword,department,status,form,editor,credential,password,confirmation,busy,error,modalError,canManage,load,edit,searchUsers,passwords,closeEditor,closePassword,save,savePassword,requestStatus'), {
    exports, require: name => ({
      vue: { ...vue, onBeforeUnmount: fn => unmount.push(fn) },
      '@ant-design/icons-vue': {}, 'ant-design-vue': { Grid: { useBreakpoint: () => vue.ref({ xl: true }) }, message: { success() {} } },
      '@/stores/auth': { useAuthStore: () => auth }, '@/stores/confirm': { useConfirmStore: () => confirmation },
      '@/api/http': { currentApiContext: () => context, isApiError: () => false },
      '@/composables/useReadonly': { useReadonly: () => ({ readonly: workspaceReadonly }) },
      '@/composables/useAdaptivePageSize': { useAdaptivePageSize: () => ({ size: vue.ref(20) }) },
      '@/tableColumns': { fitColumns: value => value },
      '@/composables/useUnsavedGuard': { useUnsavedGuard: dirty => async fn => {
        state.guards++; if (!dirty() || state.allowDiscard) { fn(); return true; } return false;
      } },
      '@/api/admin': api,
    }[name] ?? assert.fail(`Missing ${name}`)),
  }));
  return { ...exports, context, auth, workspaceReadonly, state, calls, original, close() { unmount.forEach(fn => fn()); scope.stop(); } };
}
const users = managementHarness(); await tick();
assert.equal(users.workspaceReadonly.value, true);
assert.equal(users.canManage.value, true, 'workspace viewer status does not revoke global user management permission');
assert.equal(users.rows.value[0].name, '受管账号');
assert.equal(users.calls[0][1].size, 20);
users.page.value = 3; await tick();
const searches = users.calls.filter(call => call[0] === 'query').length;
users.keyword.value = '受管'; users.searchUsers(); await tick();
assert.equal(users.page.value, 1);
assert.equal(users.calls.filter(call => call[0] === 'query').length, searches + 1, 'search fetches once after resetting a later page');
assert.equal(users.calls.filter(call => call[0] === 'query').at(-1)[1].kw, '受管');
users.department.value = '设备部'; users.status.value = '停用'; users.searchUsers(); await tick();
assert.equal(users.calls.filter(call => call[0] === 'query').at(-1)[1].status, '停用');
assert.equal(users.calls.filter(call => call[0] === 'query').at(-1)[1].dept, '设备部');

users.edit(users.original); users.form.name = '修改中的姓名'; users.state.allowDiscard = false;
users.closeEditor(); await tick(); assert.equal(users.editor.value, true, 'cancel preserves dirty edits when discard is declined');
users.state.allowDiscard = true; users.closeEditor(); await tick(); assert.equal(users.editor.value, false);
users.edit(users.original); users.form.name = '新姓名'; await users.save();
const updated = users.calls.find(call => call[0] === 'update');
assert.equal(updated[1], 'U2'); assert.equal(updated[2].lockVersion, 7);
users.edit(); Object.assign(users.form, { name: '新账号', account: 'new@example.test', dept: '设备部', role: '编辑者' });
await users.save();
assert.equal(users.credential.value.id, 'U3', 'account creation proceeds to the existing credential dialog');
users.password.value = 'short'; users.confirmation.value = 'short'; await users.savePassword();
assert.equal(users.calls.some(call => call[0] === 'password'), false);
users.password.value = 'synthetic-password'; users.confirmation.value = 'synthetic-password'; await users.savePassword();
assert.equal(users.calls.filter(call => call[0] === 'password').length, 1);
assert.equal(users.password.value, ''); assert.equal(users.confirmation.value, ''); assert.equal(users.credential.value, null);

users.passwords({ ...users.original, id: 'U1' }); assert.equal(users.credential.value, null, 'self reset stays on the personal password path');
users.passwords({ ...users.original, status: '停用' }); assert.equal(users.credential.value, null);
users.state.confirm = deferred();
const awaitingStatus = users.requestStatus(users.original); await tick();
users.context.ontologyId = '24'; await tick();
await awaitingStatus;
assert.equal(users.calls.some(call => call[0] === 'disable'), false, 'context changes cancel the old status confirmation');
assert.equal(users.calls.some(call => call[0] === 'settle' && call[1] === false), true);

const oldRows = deferred(); users.state.nextRead = oldRows;
const pendingList = users.load(); users.context.ontologyId = '25'; users.state.rows = [{ ...users.original, name: '当前列表' }]; await tick();
oldRows.resolve({ items: [{ ...users.original, name: '过期列表' }], total: 999 }); await pendingList;
assert.equal(users.rows.value[0].name, '当前列表');
assert.notEqual(users.total.value, 999);
users.passwords(users.original); users.password.value = 'do-not-persist';
users.context.ver = 'historical-version'; await tick();
assert.equal(users.password.value, ''); assert.equal(users.credential.value, null); assert.equal(users.editor.value, false);
const writesBeforeReadonly = users.calls.filter(call => ['create','update','password','disable','enable'].includes(call[0])).length;
users.edit(users.original); await users.save(); await users.savePassword(); await users.requestStatus(users.original);
assert.equal(users.calls.filter(call => ['create','update','password','disable','enable'].includes(call[0])).length, writesBeforeReadonly);
users.context.ver = null; await tick();
assert.equal(users.canManage.value, true, 'leaving history restores the original global management permission');
users.passwords(users.original); users.password.value = 'preview-secret'; users.confirmation.value = 'preview-secret';
users.context.previewAs = 'U9'; await tick();
assert.equal(users.canManage.value, false);
assert.equal(users.password.value, ''); assert.equal(users.confirmation.value, ''); assert.equal(users.credential.value, null);
const writesBeforePreview = users.calls.filter(call => ['create','update','password','disable','enable'].includes(call[0])).length;
users.edit(users.original); await users.save(); await users.savePassword(); await users.requestStatus(users.original);
assert.equal(users.calls.filter(call => ['create','update','password','disable','enable'].includes(call[0])).length, writesBeforePreview);
users.auth.user.functionPermissions.users = 'none'; await tick(); assert.equal(users.rows.value.length, 0);
users.close();

const usersFile = read('pages/admin/Users.vue'), managementFile = read('pages/admin/UserManagement.vue');
assert.doesNotMatch(usersFile, /<a-tabs/);
assert.match(usersFile, /#toolbar-actions/);
assert.match(usersFile, /title="我的账号"/);
assert.match(usersFile, /<AccountProfile/);
assert.match(managementFile, /title="账号详情"/);
assert.match(managementFile, /class="user-identity"/);
assert.match(managementFile, /创建后继续设置初始密码/);
assert.match(managementFile, /class="user-table scroll-area"/); assert.match(managementFile, /class="user-footer"/);
assert.match(managementFile, /height:100%/); assert.doesNotMatch(managementFile, /flex:none; min-width:0/);
assert.match(read('components/ChangePasswordModal.vue'), /const fieldId = useId\(\)/);
console.log('Account workspace passed: separated views, bounded list, filtering, original API/version/credentials, dirty edits, stale reads and confirmation guards.');
