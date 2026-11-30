// Run from frontend when regression checks are authorized.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/pages/qa/pages/metricDrillTarget.ts', import.meta.url), 'utf8');
const exports = {};
runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports });
const descriptor = {
  metricId: 'metric', query: { snapshot: true, period: 'none', page: 1, size: 10 },
  dateKey: 'c0', dimensions: { status: 'c1', verified: 'c2' },
};
const row = { c0: '全部数据', c1: '等待确认', c2: '否',
  metricDrillKey: { date: 'snapshot', dimensions: { status: 'pending', verified: false }, objectCode: 'pk' } };
const target = exports.metricDrillTarget(descriptor, row);
assert.equal(target.row.date, 'snapshot');
assert.equal(target.row.objectCode, 'pk');
assert.equal(target.row.dimensions.status, 'pending');
assert.equal(target.row.dimensions.verified, false);
assert.equal(exports.metricDrillTarget(descriptor, { c0: '全部数据', c2: false }), undefined);
