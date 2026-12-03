import { expect, it } from 'vitest';
import { emptyFilter, relationshipPhotos } from '../src/filters';
import { chart, hiddenInViewport, type Graph } from '../src/relationship-layout';

it('keeps an independent inclusion requirement when drilling through an existing people filter', () => {
  const filter = { ...emptyFilter(), people: [2, 3], publishers: ['x:alice'] };
  expect(relationshipPhotos(filter, [1]).query).toEqual({ people: '2-3', required: '1', publishers: 'x:alice' });
  expect(relationshipPhotos(filter, [1, 2], true).query).toEqual({ people: '1-2', match: 'exact', publishers: 'x:alice' });
  expect(relationshipPhotos(filter, [4, 5], true).query).toEqual({ people: '2-3', required: '4,5', required_exact: 'true', publishers: 'x:alice' });
  expect(relationshipPhotos({ ...filter, onlySelected: true }, [2]).query).toMatchObject({ people: '2-3', match: 'subset', required: '2' });
});

it('scales the overview and keeps focus local to actual partners', () => {
  const graph: Graph = { nodes: Array.from({ length: 30 }, (_, index) => ({ id: index + 1, name: String(index + 1), photos: 40 - index, circle: index % 4 })),
    edges: [{ first: 1, second: 2, score: 1, photos: 1, duos: 1, posts: 1 }] };
  const mobile = chart(graph, 360, 1, null), desktop = chart(graph, 1100, 1, null);
  expect(mobile.positions.length).toBeLessThan(desktop.positions.length);
  expect(mobile.links.some(link => link.from.circle !== link.to.circle)).toBe(true);
  expect(chart(graph, 360, 2, null).positions.length).toBeGreaterThan(mobile.positions.length);
  expect(chart(graph, 360, 1, 1).positions.map(node => node.id)).toEqual([1, 2]);
  expect(chart(graph, 360, 1, 30).links).toEqual([]);
});

it('counts only undisplayed nodes inside the current camera bounds', () => {
  const positions = [20, 60, 110].map((x, id) => ({ id, name: String(id), photos: 1, circle: 0, x, y: 10, radius: 5 }));
  const drawn = new Set([0]);
  expect(hiddenInViewport(positions, drawn, 100, 60, 1, { x: 0, y: 0 })).toBe(1);
  expect(hiddenInViewport(positions, drawn, 100, 60, 2, { x: 0, y: 0 })).toBe(0);
  expect(hiddenInViewport(positions, drawn, 100, 60, 2, { x: -120, y: 0 })).toBe(2);
  expect(hiddenInViewport(positions, drawn, 100, 60, 2, { x: -120, y: 70 })).toBe(0);
});
