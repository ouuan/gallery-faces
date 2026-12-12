import { expect, test } from 'vitest';
import { comparisonGeometry, type Matrix } from '../src/gallery/comparison-geometry';

const left = { id: 1, width: 80, height: 60 };
const right = { id: 2, width: 70, height: 90 };

test('keeps all corners in a common frame in both comparison orders', () => {
  const matrix: Matrix = [0, 1, -1, 0, 60, 5];
  expect(comparisonGeometry([left, right], matrix)).toMatchObject({
    viewBox: '-5 -10 90 70', degrees: -90, transform: 'matrix(0 -1 1 0 -5 60)',
  });
  expect(comparisonGeometry([right, left], matrix)).toMatchObject({ viewBox: '0 0 70 90', degrees: 90 });
  expect(comparisonGeometry([left, right], null)).toBeNull();
});

test('distinguishes horizontal and vertical reflection from subsequent rotation', () => {
  expect(comparisonGeometry([left, right], [-1, 0, 0, 1, 80, 0])).toMatchObject({ mirror: 'horizontal', degrees: 0 });
  expect(comparisonGeometry([left, right], [1, 0, 0, -1, 0, 60])).toMatchObject({ mirror: 'vertical', degrees: 0 });
  const rad = Math.PI / 6;
  const matrix: Matrix = [-Math.cos(rad), -Math.sin(rad), -Math.sin(rad), Math.cos(rad), 50, 50];
  expect(comparisonGeometry([left, right], matrix)).toMatchObject({ mirror: 'horizontal', degrees: 30 });
});
