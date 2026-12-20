import { expect, it } from 'vitest';
import { emptyFilter, relationshipPhotos } from '../src/filters/filters';
import { byScore, edgeOpacity, extendLayer, hiddenInViewport, layoutPlan, viewportRelations, type Graph } from '../src/relationships/relationship-layout';
import { overviewSelection } from '../src/relationships/relationship-selection';

const people = (count: number) => Array.from({ length: count }, (_, id) => ({ id, name: String(id), photos: id + 1 })).reverse();
const tie = (first: number, second: number, score: number) => ({ first, second, score, photos: 1, duos: 1, posts: 1 });

it('breaks equal community gains by ID and leaves isolated people separate', () => {
  const nodes = people(4), edges = [tie(1, 2, 1), tie(0, 1, 1)];
  const communities = () => layoutPlan({ nodes, edges }, 800, 600, null, new Map()).overview!.community;
  expect(communities()).toEqual(new Map([[0, 0], [1, 0], [2, 2], [3, 3]]));
  nodes.reverse();
  edges.reverse();
  expect(communities()).toEqual(new Map([[0, 0], [1, 0], [2, 2], [3, 3]]));
});

it('weights a pair by both people’s total scores and orders each batch by photos', () => {
  const edges = [tie(0, 1, 10), tie(2, 3, 9), tie(2, 4, 8), tie(3, 5, 8)];
  const { select } = overviewSelection(people(6), edges);
  expect(select(2).map(n => n.id)).toEqual([3, 2]);
  expect(select(4).map(n => n.id)).toEqual([3, 2, 1, 0]);
  expect(select(6).map(n => n.id)).toEqual([3, 2, 1, 0, 5, 4]);
});

it('balances communities across layers and never splits a pair to fill the last slot', () => {
  const edges = [tie(3, 4, 13), tie(0, 1, 10), tie(0, 2, 10), tie(1, 2, 10)];
  const { select } = overviewSelection(people(6), edges);
  expect(select(2).map(n => n.id)).toEqual([1, 0]);
  // The triangle's remaining edge now scores 200 / 1.5, below the other pair's 169.
  expect(select(4).map(n => n.id)).toEqual([1, 0, 4, 3]);
  const other = overviewSelection(people(6), edges);
  expect(other.select(3).map(n => n.id)).toEqual([2, 1, 0]);
  expect(other.select(4).map(n => n.id)).toEqual([2, 1, 0, 5]);
});

it.each([[479, 10, 22], [480, 16, 35], [799, 16, 35], [800, 25, 54]])(
  'uses the canvas width %i for overview budgets and falls back to photos without edges', (width, first, second) => {
    const nodes = people(60);
    const plan = layoutPlan({ nodes, edges: [] }, width, 900, null, new Map());
    const start = extendLayer(plan, [], 1).positions;
    const next = extendLayer(plan, start, 1.5).positions;
    expect(start.map(n => n.id)).toEqual(nodes.slice(0, first).map(n => n.id));
    expect(next.map(n => n.id)).toEqual(nodes.slice(0, second).map(n => n.id));
    expect(next.slice(0, first)).toEqual(start);
  });

it('retries a selected person whose label cannot fit until the next layer', () => {
  const graph = { nodes: people(30), edges: [tie(0, 1, 100)] };
  const plan = layoutPlan(graph, 360, 600, null, new Map([[0, 400]]));
  const start = extendLayer(plan, [], 1).positions;
  expect(start.map(n => n.id)).toEqual([29, 28, 27, 26, 25, 24, 23, 22, 1]);
  const next = extendLayer(plan, start, 1.5).positions;
  expect(next.slice(0, start.length)).toEqual(start);
  expect(next[start.length].id).toBe(0);
  expect(next).toHaveLength(22);
});

it('searches beyond the local neighborhood to fit the first ten labels on a phone', () => {
  const nodes = people(10);
  const edges = nodes.slice(0, -1).map(n => tie(n.id - 1, n.id, 1));
  const plan = layoutPlan({ nodes, edges }, 356, 400, null, new Map(nodes.map(n => [n.id, 78])));
  const { positions } = extendLayer(plan, [], 1);
  expect(positions).toHaveLength(10);
  for (const [index, node] of positions.entries()) {
    expect(node.x - node.halfWidth).toBeGreaterThanOrEqual(4);
    expect(node.x + node.halfWidth).toBeLessThanOrEqual(352);
    for (const other of positions.slice(0, index)) {
      expect(Math.abs(node.x - other.x) >= node.halfWidth + other.halfWidth + 16 ||
        Math.abs(node.y - other.y) >= node.radius + other.radius + 38).toBe(true);
    }
  }
});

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

it('ends the painted line outside each node at every zoom, including the focus ring', () => {
  const positions = [{ id: 1, x: 20, y: 20, radius: 5 }, { id: 2, x: 50, y: 60, radius: 12 }].map(node => ({ ...node, name: '', photos: 1, halfWidth: 16 }));
  const layer = { positions, width: 200, height: 200 };
  const edges = [{ first: 1, second: 2, score: 1, photos: 1, duos: 1, posts: 1 }];
  for (const scale of [1, 1.5, 3]) for (const focus of [null, 1, 2]) {
    const [link] = viewportRelations(layer, edges, 200, 200, scale, { x: 0, y: 0 }, focus).links;
    expect(Math.hypot(link.x1 - link.from.x, link.y1 - link.from.y) * scale).toBeCloseTo(5 + (focus === 1 ? 4.5 : 1));
    expect(Math.hypot(link.x2 - link.to.x, link.y2 - link.to.y) * scale).toBeCloseTo(12 + (focus === 2 ? 4.5 : 1));
  }
});

it('keeps spokes to visible partners as the focus crosses the viewport boundary', () => {
  const positions = [60, 100, 160, 300].map((x, id) => ({ id, x, y: 50, name: String(id), photos: 1, radius: 5, halfWidth: 8 }));
  const edges = [[0, 1], [1, 2], [1, 3]].map(([first, second]) => ({ first, second, score: 1, photos: 1, duos: 1, posts: 1 }));
  const layer = { positions, width: 100, height: 100 };
  const view = (x: number, focus: number | null = 1) => viewportRelations(layer, edges, 100, 100, 1, { x, y: 0 }, focus);
  for (const [offset, edge] of [[-101, edges[1]], [-100, edges[1]], [1, edges[0]]] as const) {
    expect(view(offset).links).toMatchObject([{ edge, boundaryOpacity: 1 }]);
  }
  for (const offset of [-101, -100, -99, -1, 0, 1]) {
    expect(view(offset).visible.has(1)).toBe(true);
    expect(view(offset).boundaryOpacity.get(1) ?? 1).toBe(1);
  }
  expect(view(-109).visible.has(1)).toBe(false);
  expect(view(9).visible.has(1)).toBe(false);
  expect(view(-101).rows).toEqual([edges[1]]);
  expect(view(-148).links[0].boundaryOpacity).toBe(.5);
  expect(view(-101, null).links).toHaveLength(0);
  expect(view(-400).links).toHaveLength(0);
});

it('spreads the first four partners without a regular cross or random jitter', () => {
  const nodes = [1, 2, 3, 4, 5].map(id => ({ id, name: String(id), photos: 1 }));
  const edges = nodes.slice(1).map(({ id }) => ({ first: 1, second: id, score: 6 - id, photos: 1, duos: 1, posts: 1 }));
  const plan = layoutPlan({ nodes, edges }, 800, 600, 1, new Map());
  const { positions } = extendLayer(plan, [], 1);
  expect(positions).toHaveLength(5);
  expect(extendLayer(plan, [], 1).positions).toEqual(positions);
  const angles = positions.slice(1).map(point => Math.atan2(point.y - 300, point.x - 400) * 180 / Math.PI).sort((left, right) => left - right);
  const gaps = angles.map((angle, index) => (angles[index + 1] ?? angles[0] + 360) - angle);
  expect(Math.min(...gaps)).toBeGreaterThan(30);
  expect(Math.max(...gaps) - Math.min(...gaps)).toBeGreaterThan(20);
});

it('reveals a ranked prefix, with radial ordering only among newcomers and clear spokes across layers', () => {
  const nodes = Array.from({ length: 38 }, (_, id) => ({ id, name: `Person ${id}`, photos: 10 }));
  const edges = nodes.slice(1).map(({ id }) => ({ first: 0, second: id, score: 40 - Math.floor(id / 2), photos: 1, duos: 1, posts: 1 }));
  const plan = layoutPlan({ nodes, edges: [...edges].reverse() }, 480, 420, 0, new Map());
  let previous: ReturnType<typeof extendLayer>['positions'] = [], reusedInnerSpace = false;
  const distance = (point: { x: number; y: number }) => Math.hypot(point.x - 240, point.y - 210);
  for (const scale of [1, 1.5, 2, 3, 4, 6, 8]) {
    const { positions } = extendLayer(plan, previous, scale);
    expect(positions[0]).toMatchObject({ id: 0, x: 240, y: 210 });
    expect(positions.map(node => node.id)).toEqual(nodes.slice(0, positions.length).map(node => node.id));
    expect(positions.slice(0, previous.length)).toEqual(previous);
    const newcomers = positions.slice(Math.max(1, previous.length));
    for (const [index, node] of newcomers.entries()) {
      for (const earlier of newcomers.slice(0, index)) {
        if (plan.scores.get(earlier.id)! > plan.scores.get(node.id)!) expect(distance(earlier)).toBeLessThan(distance(node));
      }
      if (previous.some(old => distance(node) < distance(old))) reusedInnerSpace = true;
    }
    for (const end of positions.slice(1)) for (const dot of positions.slice(1)) {
      if (end === dot) continue;
      const dx = end.x - 240, dy = end.y - 210;
      const along = Math.max(0, Math.min(1, ((dot.x - 240) * dx + (dot.y - 210) * dy) / (dx * dx + dy * dy)));
      expect(Math.hypot(dot.x - 240 - along * dx, dot.y - 210 - along * dy) * scale).toBeGreaterThan(dot.radius);
    }
    previous = positions;
  }
  expect(reusedInnerSpace).toBe(true);
  expect(previous).toHaveLength(nodes.length);
});

it('defers a partner that cannot fit and does not skip ahead in the ranking', () => {
  const nodes = [1, 2, 3].map(id => ({ id, name: String(id), photos: 1 }));
  const edges = [2, 3].map(id => ({ first: 1, second: id, score: 5 - id, photos: 1, duos: 1, posts: 1 }));
  const plan = layoutPlan({ nodes, edges }, 300, 300, 1, new Map([[2, 600]]));
  const first = extendLayer(plan, [], 1);
  expect(first.positions.map(node => node.id)).toEqual([1]);
  expect(extendLayer(plan, first.positions, 3).positions.map(node => node.id)).toEqual([1, 2, 3]);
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
