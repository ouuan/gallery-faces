import { expect, it } from 'vitest';
import { emptyFilter, relationshipPhotos } from '../src/filters';
import { byScore, edgeOpacity, extendLayer, hiddenInViewport, layoutPlan, viewportRelations, type Graph } from '../src/relationship-layout';

it('keeps an independent inclusion requirement when drilling through an existing people filter', () => {
  const filter = { ...emptyFilter(), people: [2, 3], publishers: ['x:alice'] };
  expect(relationshipPhotos(filter, [1]).query).toEqual({ people: '2-3', required: '1', publishers: 'x:alice' });
  expect(relationshipPhotos(filter, [1, 2], true).query).toEqual({ people: '1-2', match: 'exact', publishers: 'x:alice' });
  expect(relationshipPhotos(filter, [4, 5], true).query).toEqual({ people: '2-3', required: '4,5', required_exact: 'true', publishers: 'x:alice' });
  expect(relationshipPhotos({ ...filter, onlySelected: true }, [2]).query).toMatchObject({ people: '2-3', match: 'subset', required: '2' });
});

it('scales the overview and keeps focus local to actual partners', () => {
  const graph: Graph = { nodes: Array.from({ length: 30 }, (_, index) => ({ id: index + 1, name: String(index + 1), photos: 1 + Math.floor(index / 2) })),
    edges: [{ first: 1, second: 2, score: 1, photos: 1, duos: 1, posts: 1 }] };
  const plan = (width: number, focus: number | null = null) => layoutPlan(graph, width, 400, focus, new Map());
  const mobile = extendLayer(plan(360), [], 1), desktop = extendLayer(plan(1100), [], 1);
  expect(plan(360).candidates.slice(0, 4).map(node => node.id)).toEqual([29, 30, 27, 28]);
  expect(mobile.positions.length).toBeLessThan(desktop.positions.length);
  const next = extendLayer(plan(360), mobile.positions, 2);
  expect(next.positions.length).toBeGreaterThan(mobile.positions.length);
  expect(next.positions.slice(0, mobile.positions.length)).toEqual(mobile.positions);
  for (const [index, node] of next.positions.entries()) for (const other of next.positions.slice(0, index)) {
    expect(2 * Math.abs(node.x - other.x) >= node.halfWidth + other.halfWidth + 16 ||
      2 * Math.abs(node.y - other.y) >= node.radius + other.radius + 38).toBe(true);
  }
  expect(extendLayer(plan(360, 1), [], 1).positions.map(node => node.id)).toEqual([1, 2]);
  expect(extendLayer(plan(360, 30), [], 1).positions.map(node => node.id)).toEqual([30]);
});

it('draws every in-view pair, ranks offscreen partners and lifts weak ties in sparse views', () => {
  const positions = [50, 100, 150, 200, 400].map((x, id) => ({ id, name: String(id), photos: 1, x, y: 80, radius: 5, halfWidth: 8 }));
  const edges = positions.flatMap(first => positions.slice(first.id + 1).map(second => ({ first: first.id, second: second.id, score: 1, photos: 1, duos: 1, posts: 1 }))).sort(byScore);
  const layer = { positions, width: 250, height: 160 };
  const view = (ranked: typeof edges, x = 0) => viewportRelations(layer, ranked, 250, 160, 1, { x, y: 0 });
  const dense = view(edges), sparse = view(edges.slice(0, 1));
  expect(dense.links).toHaveLength(6);
  expect(dense.rows).toHaveLength(10);
  const nearLeft = view(edges, -38);
  expect(nearLeft.boundaryOpacity.get(0)).toBe(.5);
  expect(nearLeft.links.find(link => link.edge.first === 0)?.boundaryOpacity).toBe(.5);
  expect(nearLeft.links.find(link => link.edge.first === 1)?.boundaryOpacity).toBe(1);
  expect(view(edges, -50).boundaryOpacity.get(0)).toBe(0);
  expect(view(edges, -51).visible.has(0)).toBe(false);
  expect(view(edges, 5).links.map(link => link.edge)).toEqual(dense.links.map(link => link.edge));
  expect(edgeOpacity(.1, sparse.openness)).toBeGreaterThan(edgeOpacity(.1, dense.openness));
  expect(edgeOpacity(1, sparse.openness)).toBeCloseTo(edgeOpacity(1, dense.openness));
});

it('uses ties between two newcomers in the same zoom layer and reproduces their positions', () => {
  const nodes = [1, 2, 3].map(id => ({ id, name: String(id), photos: 1 }));
  const previous = [{ ...nodes[0], x: 150, y: 100, radius: 18, halfWidth: 22 }];
  const place = (edges: Graph['edges']) => extendLayer(layoutPlan({ nodes, edges }, 860, 540, null, new Map()), previous, 3).positions;
  const tie = { first: 2, second: 3, score: 10, photos: 10, duos: 10, posts: 10 };
  const together = place([tie]);
  expect(together).toHaveLength(3);
  expect(together[0]).toEqual(previous[0]);
  expect(together).toEqual(place([tie]));
  expect(together.slice(1)).not.toEqual(place([]).slice(1));
});

it('counts only undisplayed nodes inside the current camera bounds', () => {
  const positions = [20, 60, 110].map((x, id) => ({ id, name: String(id), photos: 1, x, y: 10, radius: 5 }));
  const drawn = new Set([0]);
  expect(hiddenInViewport(positions, drawn, 100, 60, 1, { x: 0, y: 0 })).toBe(1);
  expect(hiddenInViewport(positions, drawn, 100, 60, 2, { x: 0, y: 0 })).toBe(0);
  expect(hiddenInViewport(positions, drawn, 100, 60, 2, { x: -120, y: 0 })).toBe(2);
  expect(hiddenInViewport(positions, drawn, 100, 60, 2, { x: -120, y: 70 })).toBe(0);
});
