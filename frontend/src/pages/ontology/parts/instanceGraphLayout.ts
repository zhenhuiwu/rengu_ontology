import type { GraphEdge, GraphInstanceRef } from '@/api/instanceGraph';

export function instanceKey(node: GraphInstanceRef) {
  return JSON.stringify([node.objectType, node.objectId]);
}

export function instanceDepths(nodes: GraphInstanceRef[], edges: GraphEdge[], roots: Set<string>) {
  const adjacent = new Map(nodes.map(node => [instanceKey(node), [] as string[]]));
  for (const edge of edges) {
    const from = instanceKey(edge.source), to = instanceKey(edge.target);
    adjacent.get(from)?.push(to);
    adjacent.get(to)?.push(from);
  }
  const queue = [...roots].filter(key => adjacent.has(key));
  const levels = new Map(queue.map(key => [key, 0]));
  for (let index = 0; index < queue.length; index++) {
    const key = queue[index];
    for (const next of adjacent.get(key) ?? []) {
      if (levels.has(next)) continue;
      levels.set(next, levels.get(key)! + 1);
      queue.push(next);
    }
  }
  return levels;
}
