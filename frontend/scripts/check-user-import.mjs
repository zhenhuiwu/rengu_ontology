// The user page no longer owns an import dialog. This checks the remaining import API.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

function load(path, imports) {
  const source = readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } });
  const exports = {};
  runInNewContext(outputText, { exports, require: (name) => {
    if (name in imports) return imports[name];
    throw new Error(`Missing ${name}`);
  } });
  return exports;
}

const posts = [];
let fail = false;
const http = {
  apiClient: () => ({
    isReal: () => true,
    post: async (path, body) => {
      if (fail) throw new Error('解析失败');
      posts.push({ path, body });
      if (String(path).includes('import-preview')) return { rows: [{ name: '真实用户', account: 'user@example.com', dept: 'dept', role: 'role', error: null }] };
      return { imported: body.rows.length };
    },
  }),
};
const admin = load('api/admin.ts', {
  './http': http,
  '@/mock/admin': { ADMIN_DEPTS: ['演示部门'], AUDIT_LOGS: [] },
  '@/mock/paginate': { paginateCursor: () => ({ items: [], nextCursor: null }) },
});
const csv = '\ufeff姓名,账号,部门,角色\n真实用户,user@example.com,dept,role';
const rows = await admin.previewImport({ csv });
assert.equal(posts[0].body.csv, csv, 'CSV must still send the original text');
assert.equal(rows[0].name, '真实用户');
await admin.previewImport({ xlsxBase64: 'eGxzeA==' });
assert.equal(posts.at(-1).body.xlsxBase64, 'eGxzeA==');
const imported = await admin.importUsers([{ name: '真实用户', account: 'user@example.com', dept: 'dept', role: 'role', error: 'skip' }]);
assert.equal(imported, 1);
const sent = posts.at(-1).body.rows[0];
assert.equal(sent.name, '真实用户');
assert.equal(sent.account, 'user@example.com');
assert.equal(sent.dept, 'dept');
assert.equal(sent.role, 'role');
assert.equal(Object.hasOwn(sent, 'error'), false);
fail = true;
await assert.rejects(admin.previewImport({ csv: 'broken' }), /解析失败/);
console.log('User import API keeps original CSV and xlsx payloads and drops non-import fields.');
