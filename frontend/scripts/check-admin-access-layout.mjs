// Source-only regression definitions. Run only after the user authorizes tests.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse } from '@vue/compiler-sfc';

const read = name => readFileSync(new URL(`../src/pages/admin/${name}.vue`, import.meta.url), 'utf8');
const roles = read('Roles');
const governance = read('Governance');
for (const [filename, source] of [['Roles.vue', roles], ['Governance.vue', governance]]) {
  assert.deepEqual(parse(source, { filename }).errors, []);
}
assert.match(roles, /permissionPages = computed/);
assert.match(roles, /:data-source="permissionPages\.slice/);
assert.match(roles, /v-model:value="draft\.func\[record\.key\]"/);
assert.match(roles, /class="ui-text-btn rl-scope-help"/);
assert.match(roles, /class="rl-savebar"/);
assert.doesNotMatch(roles, /rl-permission-grid/);
assert.match(governance, /const tab = ref\('resources'\)/);
assert.match(governance, /:data-source="grantRows\.slice/);
assert.match(governance, /:open="grantIndex !== null"/);
assert.match(governance, /v-model:value="currentGrant\.operations"/);
assert.match(governance, /class="gov-savebar"/);
assert.match(governance, /savePolicy\(document\.value\.revision, clone\(draft\.value\)\)/);
assert.doesNotMatch(governance, /tab-position="left"/);
