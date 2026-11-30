import assert from 'node:assert/strict';
import test from 'node:test';
import { endId, entryId, forwardLinks } from '../src/pages/ontology/parts/automationCanvasLinks.ts';

test('a gateway shows its two successors and unconfigured successors follow plan order', () => {
  const links = forwardLinks([
    { id: 'decision', kind: 'branch', otherwise: 'review' },
    { id: 'dispatch', kind: 'action', next: endId },
    { id: 'review', kind: 'approval' },
  ]);
  assert.deepEqual(links.map(({ from, to, port }) => [from, to, port]), [
    [entryId, 'decision', undefined],
    ['decision', 'dispatch', 'next'],
    ['decision', 'review', 'otherwise'],
    ['dispatch', endId, 'next'],
    ['review', endId, 'next'],
  ]);
  assert.equal(forwardLinks([{ id: 'missing', kind: 'action', next: 'deleted' }]).length, 1);
});
