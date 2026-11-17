// Evaluation-fixture and source-wiring check only; does not execute backend tests or business queries.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const cases = JSON.parse(readFileSync('../backend/tests/qa_context_scenarios.json', 'utf8'));
assert.ok(cases.length >= 16);
assert.equal(new Set(cases.map(item => item.id)).size, cases.length);
for (const category of ['shape', 'filter', 'cancellation', 'negation', 'time', 'isolation', 'action', 'ambiguity']) {
  assert.ok(cases.some(item => item.category === category), `missing ${category} evaluation`);
}
for (const item of cases) {
  assert.ok(item.id && item.question && item.generated && Object.keys(item.expect).length);
  assert.ok(item.expect.decision || item.expect.error || item.expect.keep?.length, `${item.id}: missing semantic assertions`);
}
const chain = readFileSync('../backend/app/modules/qa/chain.py', 'utf8');
const router = readFileSync('../backend/app/modules/qa/router.py', 'utf8');
const context = readFileSync('../backend/app/modules/qa/query_context.py', 'utf8');
assert.ok(context.includes('def continuation('), 'the legacy continuation helper remains available for regression fixtures');
assert.ok(!chain.includes('query_context.continuation('), 'production follows the validated structured plan');
assert.ok(chain.includes('query_context.apply_continuation(tree, query_plan)'));
assert.ok(chain.includes('query_context.freeze_clock(tree,'));
assert.ok(router.includes('"constraints": query_context.saved_constraints('));
assert.ok(router.includes('QA_CONTEXT_CONFLICT'));
assert.ok(context.includes('recorded != expected'));
assert.ok(context.includes('proof.get("sql") != turn.sql_text'));
assert.ok(!context.includes('turn.snapshot'), 'history constraints must never read result rows');
console.log(`Query context: ${cases.length} evaluation definitions and guarded execution/trace wiring checked; business cases were not run.`);
