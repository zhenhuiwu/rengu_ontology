import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
const Point = { create: point => ({ x: point.x, y: point.y }) };
class Rectangle {
  constructor(x, y, width, height) { Object.assign(this, { x, y, width, height }); }
  static create(box) { return new Rectangle(box.x, box.y, box.width, box.height); }
  moveAndExpand(delta) {
    this.x += delta.x; this.y += delta.y; this.width += delta.width; this.height += delta.height;
    return this;
  }
  getCenter() { return { x: this.x + this.width / 2, y: this.y + this.height / 2 }; }
  union(box) {
    const x = Math.min(this.x, box.x), y = Math.min(this.y, box.y);
    return new Rectangle(x, y, Math.max(this.x + this.width, box.x + box.width) - x, Math.max(this.y + this.height, box.y + box.height) - y);
  }
}

const source = await readFile(new URL('../src/components/graphEdges.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } });
const { graphEdgeRoutes, relationshipRoutes, graphLabelPlacement, positionGraphLabels, fitGraphContent } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
const layoutSource = await readFile(new URL('../src/components/graphLayout.ts', import.meta.url), 'utf8');
const layoutJs = ts.transpileModule(layoutSource, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } }).outputText
  .replace(/(['"])echarts\/lib\/chart\/graph\/forceHelper.js\1/, JSON.stringify(new URL('../node_modules/echarts/lib/chart/graph/forceHelper.js', import.meta.url).href));
const { layoutGraph } = await import(`data:text/javascript;base64,${Buffer.from(layoutJs).toString('base64')}`);
const nodes = [
  { id: 'a', x: 0, y: 100, width: 100, height: 40 },
  { id: 'b', x: 240, y: 100, width: 100, height: 40 },
  { id: 'c', x: 480, y: 100, width: 100, height: 40 },
];
const routes = graphEdgeRoutes(nodes, [
  { id: 'forward', from: 'a', to: 'b' },
  { id: 'return', from: 'b', to: 'a' },
  { id: 'loop', from: 'b', to: 'b' },
  { id: 'skip', from: 'a', to: 'c' },
]);
assert.equal(routes.get('forward').vertices.length, 0);
assert.equal(routes.get('forward').source.anchor.args.dy, 0);
assert.equal(routes.get('return').source.anchor.name, 'top');
assert.equal(routes.get('loop').vertices.length, 2);
assert.notEqual(routes.get('loop').source.anchor.args.dx, routes.get('loop').target.anchor.args.dx);
assert.ok(routes.get('skip').vertices.every((p) => p.y > 140));
assert.ok([...routes.values()].every((r) => r.connector.name === 'normal' && Number.isFinite(r.labelPosition.distance)));
const parallel = graphEdgeRoutes([nodes[0], { ...nodes[1], x: 0, y: 300 }], [
  { id: 'one', from: 'a', to: 'b', text: '下单门店' }, { id: 'two', from: 'a', to: 'b', text: '履约门店' },
]);
assert.notEqual(parallel.get('one').source.anchor.args.dx, parallel.get('two').source.anchor.args.dx);
assert.ok(parallel.get('one').labelPosition.offset.x < 0 && parallel.get('two').labelPosition.offset.x > 0);
let updates = 0;
const edge = { label: { position: { distance: 0.5 } }, getLabelAt() { return this.label; },
  getProp: () => ({ offset: { x: 0, y: -12 } }), setLabelAt(_index, label) { this.label = label; updates++; } };
const view = { cell: edge, isEdgeView: () => true, sourcePoint: { x: 0, y: 0 }, targetPoint: { x: 200, y: 100 },
  routePoints: [{ x: 100, y: 0 }, { x: 100, y: 100 }], container: { querySelector: () => ({ getBBox: () => ({ width: 60, height: 18 }) }) } };
const graph = { getNodes: () => [], getEdges: () => [edge], findViewByCell: () => view };
positionGraphLabels(graph); positionGraphLabels(graph);
assert.equal(updates, 1);
assert.equal(edge.label.position.distance, 1 / 6);
// Realistic cyclic, parallel and self-linked topology; no fixed position table.
const objects = ['order', 'member', 'refund', 'refundLine', 'orderLine', 'product', 'category', 'supplier', 'level', 'promotion', 'shipment', 'stock', 'warehouse', 'province', 'employee', 'area', 'store'].map((id) => ({ id, name: id }));
const relations = [['order', 'member'], ['order', 'refund'], ['refund', 'refundLine'], ['refundLine', 'orderLine'],
  ['order', 'orderLine'], ['orderLine', 'product'], ['product', 'category'], ['category', 'category'], ['product', 'supplier'],
  ['member', 'level'], ['member', 'promotion'], ['promotion', 'product'], ['order', 'shipment'], ['shipment', 'warehouse'],
  ['stock', 'warehouse'], ['stock', 'product'], ['store', 'warehouse'], ['warehouse', 'store'], ['store', 'area'],
  ['area', 'province'], ['store', 'employee'], ['employee', 'store'], ['order', 'store'], ['member', 'store'],
  ['order', 'store'], ['warehouse', 'area']].map(([from, to], i) => ({ id: `relation-${i}`, from, to, name: '关系名称', text: '关系名称' }));
const boxes = [...layoutGraph(objects, relations)].map(([id, box]) => ({ id, ...box }));
assert.deepEqual([...layoutGraph(objects, relations)], [...layoutGraph([...objects].reverse(), [...relations].reverse())]);
assert.ok(boxes.every((a, i) => boxes.slice(i + 1).every((b) => Math.hypot(a.x - b.x, a.y - b.y) > 143)));
const relationship = relationshipRoutes(boxes, relations);
assert.equal(relationship.size, relations.length);
assert.ok([...relationship.values()].every((route) => route.router.name === 'normal' && route.labelPosition.options.ensureLegibility));
assert.notDeepEqual(relationship.get('relation-22').vertices, relationship.get('relation-24').vertices);
const moved = relationshipRoutes(boxes.map((box) => box.id === 'order' ? { ...box, x: box.x + 100 } : box), relations);
assert.notDeepEqual(relationship.get('relation-22').vertices, moved.get('relation-22').vertices);
const overlap = (a, b) => a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y;
assert.ok(boxes.every((a, i) => boxes.slice(i + 1).every((b) => !overlap(a, b))));
const retailRoutes = graphEdgeRoutes(boxes, relations);
const endpoints = new Set();
const labels = [];
for (const route of retailRoutes.values()) {
  const points = ['source', 'target'].map((end) => {
    const terminal = route[end], node = boxes.find((n) => n.id === terminal.cell), side = terminal.anchor.name;
    const offset = terminal.anchor.args.dx ?? terminal.anchor.args.dy ?? 0;
    const key = `${node.id}:${side}:${offset}`;
    assert.ok(!endpoints.has(key), `shared terminal ${key}`); endpoints.add(key);
    return side === 'top' || side === 'bottom' ? { x: node.x + node.width / 2 + offset, y: side === 'top' ? node.y : node.y + node.height }
      : { x: side === 'left' ? node.x : node.x + node.width, y: node.y + node.height / 2 + offset };
  });
  // Manhattan routes are evaluated by X6 in the browser, not by this pure geometry check.
  if (route.router.name !== 'normal') continue;
  const path = [points[0], ...route.vertices, points[1]];
  assert.ok(path.slice(1).every((p, i) => p.x === path[i].x || p.y === path[i].y), 'non-orthogonal segment');
  const placement = graphLabelPlacement(path, 64, 22, [...boxes, ...labels]);
  assert.ok(placement && [...boxes, ...labels].every((box) => !overlap(placement.box, box)), 'label collision');
  labels.push(placement.box);
}
assert.ok(labels.length > 5);
// The longest horizontal segment is blocked: a free shorter segment must be used.
const placement = graphLabelPlacement([{ x: 0, y: 0 }, { x: 200, y: 0 }, { x: 200, y: 100 }, { x: 280, y: 100 }], 60, 18,
  [{ x: -40, y: -80, width: 280, height: 140 }]);
assert.ok(placement.box.y > 60);
let fitOptions;
let includedLabels = 0;
fitGraphContent({ ...graph, getContentArea: (options) => { fitOptions = options; return { union() { includedLabels++; return this; } }; }, zoomToRect() {} });
assert.equal(fitOptions.useCellGeometry, true);
assert.equal(includedLabels, 1);
assert.deepEqual(positionGraphLabels({ ...graph, findViewByCell: () => ({ ...view, cell: { ...edge } }) }), [], 'same-ID stale views cannot supply label geometry');

// Exhausting collision candidates still includes the label that remains on the graph.
const crowdedEdge = { ...edge, label: { position: { distance: 0.5, offset: 0 } },
  getProp: key => key === 'relationship' ? true : { distance: 0.5, offset: 0 },
};
const crowdedView = { ...view, cell: crowdedEdge,
  getPointAtRatio: ratio => ({ x: ratio * 200, y: 0 }),
  getTangentAtRatio: () => ({ start: { x: 0, y: 0 }, end: { x: 200, y: 0 } }),
};
const crowdedLabels = positionGraphLabels({ getNodes: () => [{ getBBox: () => new Rectangle(-1000, -1000, 2000, 2000) }],
  getEdges: () => [crowdedEdge], findViewByCell: () => crowdedView });
assert.equal(crowdedLabels.length, 1);
assert.equal(crowdedEdge.label.position.distance, 0.5);

// Use the installed X6 fit/centering implementation against a 61-node model.
const transformSource = await readFile(new URL('../node_modules/@antv/x6/src/graph/transform.ts', import.meta.url), 'utf8');
const transformTree = ts.createSourceFile('transform.ts', transformSource, ts.ScriptTarget.Latest, true);
const transformClass = transformTree.statements.find(n => ts.isClassDeclaration(n) && n.name.text === 'TransformManager');
const methods = transformClass.members.filter(n => ['scaleContentToFitImpl', 'zoomToRect', 'centerPoint'].includes(n.name?.getText(transformTree))).map(n => n.getText(transformTree)).join('\n');
const transformJs = ts.transpileModule(`class Fit { ${methods} }; globalThis.Fit = Fit;`, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
const env = { Point, Rectangle, NumberExt: { normalizeSides: n => ({ top: n, right: n, bottom: n, left: n }), clamp: (n, min, max) => Math.max(min, Math.min(max, n)) } };
runInNewContext(transformJs, env);
const transform = new env.Fit();
let scale = { sx: 1, sy: 1 }, translation = { tx: 0, ty: 0 }, zoomOptions, fittedArea;
transform.options = { x: 0, y: 0, width: 1200, height: 700 };
transform.graph = { options: transform.options, localToGraph: area => area };
transform.getScale = () => scale;
transform.getTranslation = () => translation;
transform.getComputedSize = () => transform.options;
transform.scale = (sx, sy) => { scale = { sx, sy }; };
transform.translate = (tx, ty) => { translation = { tx, ty }; };
const largeNodes = Array.from({ length: 61 }, (_, i) => ({ getBBox: () => new Rectangle((i % 7) * 200, Math.floor(i / 7) * 200, 72, 72) }));
fitGraphContent({ getNodes: () => largeNodes, getEdges: () => [crowdedEdge], findViewByCell: () => undefined,
  getContentArea: options => {
    assert.equal(options.useCellGeometry, true, 'fit must use the replacement model before its SVG mounts');
    return largeNodes.map(node => node.getBBox()).reduce((area, box) => area.union(box));
  },
  zoomToRect: (area, options) => { fittedArea = area; zoomOptions = options; transform.zoomToRect(area, options); },
});
assert.equal(zoomOptions.minScale, undefined);
assert.ok(scale.sx < 0.86, 'large relationships must be able to fit below the old floor');
for (const node of largeNodes) {
  const box = node.getBBox();
  assert.ok(box.x * scale.sx + translation.tx >= 32 - 1e-6);
  assert.ok(box.y * scale.sy + translation.ty >= 32 - 1e-6);
  assert.ok((box.x + box.width) * scale.sx + translation.tx <= 1200 - 32 + 1e-6);
  assert.ok((box.y + box.height) * scale.sy + translation.ty <= 700 - 32 + 1e-6);
}
assert.equal(fittedArea.height, 1672);
console.log('Graph edge tracks: OK');
