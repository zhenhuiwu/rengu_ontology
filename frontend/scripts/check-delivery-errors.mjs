import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
const source = await readFile(new URL('../src/api/deliveryErrors.ts', import.meta.url), 'utf8');
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { validationDetails } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
assert.deepEqual(validationDetails({ checks: [{ code: 'INVALID', field: 'name', reason: '名称重复' }], payload: { message: 'raw payload' } }), ['INVALID · name：名称重复']);
assert.deepEqual(validationDetails({ checks: [{ field: 'query', message: 'SELECT * FROM secret' }] }), []);
assert.equal(validationDetails({ fields: Array.from({ length: 50 }, () => ({ field: 'x', message: '无效' })) }).length, 20);
