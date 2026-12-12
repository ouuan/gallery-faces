import { expect, it } from 'vitest';
import { duplicateIndex } from '../src/review/duplicate-cursor';

const pairs = (ids: number[]) => ids.map(id => ({ a: id, b: id + 1 }));

it.each([
  { name: 'middle pair removed', rows: [1, 5], next: [5], fallback: 1, index: 1 },
  { name: 'last pair removed', rows: [1, 3], next: [], fallback: 2, index: 1 },
  { name: 'reordered history', rows: [5, 1, 3], next: [3, 5], fallback: 0, index: 2 },
  { name: 'first successor missing', rows: [1, 5], next: [3, 5], fallback: 0, index: 1 },
  { name: 'empty page', rows: [], next: [3, 5], fallback: 2, index: 0 },
])('selects the next duplicate after $name', ({ rows, next, fallback, index }) => {
  expect(duplicateIndex(pairs(rows), pairs(next), fallback)).toBe(index);
});

it('restores the complete pair from history in preference to advancing', () => {
  const rows = [{ a: 1, b: 3 }, { a: 1, b: 2 }];
  expect(duplicateIndex(rows, rows, 0, [1, 2])).toBe(1);
});
