import type { components } from '../api/schema';

export type Matrix = components['schemas']['PairAlignment']['matrix'];
type ImageSize = { id: number; width: number; height: number };

function inverse([a, b, c, d, e, f]: Matrix): Matrix {
  const det = a * d - b * c;
  return [d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det];
}

export function comparisonGeometry(images: ImageSize[], matrix?: Matrix | null) {
  if (!matrix || images.length !== 2) return null;
  const [left, right] = images;
  // The stored transform goes from the lower image ID to the higher one.
  const rightToLeft = right.id < left.id ? matrix : inverse(matrix);
  const [a, b, c, d, e, f] = rightToLeft;
  const xs = [0, left.width], ys = [0, left.height];
  for (const x of [0, right.width]) for (const y of [0, right.height]) {
    xs.push(a * x + c * y + e);
    ys.push(b * x + d * y + f);
  }
  const x = Math.min(...xs), y = Math.min(...ys);
  const viewBox = [x, y, Math.max(...xs) - x, Math.max(...ys) - y].join(' ');
  const mirrored = a * d - b * c < 0;
  // For reflections choose the mirror axis requiring the smaller subsequent rotation.
  const horizontal = mirrored && a < 0;
  const angle = Math.atan2(horizontal ? -b : b, horizontal ? -a : a) * 180 / Math.PI;
  const degrees = Math.abs(angle) > .1 ? Math.round(angle * 10) / 10 : 0;
  return { viewBox, transform: `matrix(${rightToLeft.join(' ')})`, degrees,
    mirror: mirrored ? (horizontal ? 'horizontal' : 'vertical') : null };
}
