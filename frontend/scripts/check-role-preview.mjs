import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse } from '@vue/compiler-sfc';
import { computed, reactive, ref } from 'vue';
import ts from 'typescript';

const { descriptor, errors } = parse(readFileSync(new URL('../src/pages/admin/Roles.vue', import.meta.url), 'utf8'));
assert.equal(errors.length, 0);
const source = descriptor.scriptSetup.content;
const parsed = ts.createSourceFile('Roles.ts', source, ts.ScriptTarget.Latest, true);
assert.equal(parsed.statements.some((s) => ts.isVariableStatement(s) && s.declarationList.declarations.some((d) => d.name.getText(parsed) === 'pvUser')), false, 'an unknown user id must not be turned into a preview profile');
const names = new Set(['scopeForm', 'scopeProp']);
const statements = parsed.statements.filter((s) => ts.isVariableStatement(s) && s.declarationList.declarations.some((d) => names.has(d.name.getText(parsed))));
assert.equal(statements.length, 2);
const scopeProps = ref([{ objType: '订单', prop: '区域' }]);
const output = {};
const code = `${statements.map((s) => s.getText(parsed)).join('\n')}\nexports.scopeProp = scopeProp;\nexports.scopeForm = scopeForm;`;
runInNewContext(ts.transpileModule(code, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText,
  { computed, reactive, scopeProps, exports: output });
output.scopeForm.values = ['华东', '华南'];
assert.equal(output.scopeProp.value, undefined, 'a preview without a known property stays closed');
output.scopeForm.key = '订单.区域';
assert.equal(output.scopeProp.value.objType, '订单');
assert.equal(output.scopeProp.value.prop, '区域');
output.scopeForm.key = '订单.不存在';
assert.equal(output.scopeProp.value, undefined, 'an unknown property key stays closed');
assert.match(descriptor.template.content, /v-if="scopeProp && scopeForm\.values\.length"/);
console.log('Role preview resolves a known scope property; unknown users and unknown properties stay closed.');
