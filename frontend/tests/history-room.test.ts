import { expect, test } from 'vitest';
import { closestResult, compareHistory, dayHistogram } from '../src/games/history-quiz';

const history = { photo: null, my_guess: null, correct_date: '2026-01-10', settled: 2,
  guesses: { 1: '2026-01-09', 2: '2026-01-11' }, closest: [1, 2],
  scores: { 1: 1.5, 2: 0.5, 3: 0.5 }, total_deviations: { 1: 12, 2: 8, 3: 3 } };
const players = [{ id: 1, name: '甲' }, { id: 2, name: '乙' }, { id: 3, name: '丙' }];

test('day bins include exact guesses, keep empty intervals and aggregate wide ranges', () => {
  expect(dayHistogram({})).toEqual([]);
  expect(dayHistogram({ 0: 3 })).toEqual([{ start: 0, end: 0, count: 3 }]);
  expect(dayHistogram({ 12: 3 })).toEqual([{ start: 12, end: 12, count: 3 }]);
  const wide = dayHistogram({ '-1000': 2, '-999': 1, 1: 4 });
  expect(wide.map(bin => bin.count)).toEqual([3, 0, 0, 0, 0, 0, 4]);
  expect(wide[0].start).toBe(-1000);
  expect(wide.at(-1)?.end).toBe(1);
  expect(wide.map(bin => bin.end - bin.start + 1).sort()).toEqual([143, 143, 143, 143, 143, 143, 144]);
});

test.each([
  [2, 0], [5, 0], [12, 1], [30, 4],
])('interior zero bin is symmetric for deviations up to %i days', (limit, radius) => {
  const counts = Object.fromEntries(Array.from({ length: limit * 2 + 1 }, (_, index) => [index - limit, 1]));
  const bins = dayHistogram(counts);
  expect(bins.slice(1, -1)).toContainEqual({ start: 0 - radius, end: radius, count: 2 * radius + 1 });
  expect(bins.reduce((sum, bin) => sum + bin.count, 0)).toBe(limit * 2 + 1);
});

test.each([[2, 10], [-21, -3], [-4, 5]])('bins cover only the played range %i to %i and spread the remainder', (low, high) => {
  const bins = dayHistogram({ [low]: 1, [high]: 1 });
  expect(bins[0].start).toBe(low);
  expect(bins.at(-1)?.end).toBe(high);
  const widths = bins.map(bin => bin.end - bin.start + 1);
  expect(Math.max(...widths) - Math.min(...widths)).toBeLessThanOrEqual(1);
  expect(bins.slice(1).every((bin, index) => bin.start === bins[index].end + 1)).toBe(true);
});

test.each([[-4, 5, 2], [-5, 4, 2], [-5, 5, 3], [-12, 12, 3]])('pairs mirror intervals without changing the spread for %i to %i', (low, high, pairs) => {
  const bins = dayHistogram({ [low]: 1, [high]: 1 });
  const widths = bins.map(bin => bin.end - bin.start + 1);
  expect(Math.max(...widths) - Math.min(...widths)).toBeLessThanOrEqual(1);
  expect(bins.filter(bin => bin.end < 0 && bins.some(other => other.start === -bin.end && other.end === -bin.start))).toHaveLength(pairs);
});

test('keeps equal widths when centering an edge bin would require unequal ones', () => {
  const bins = dayHistogram({ '-1': 2, 26: 1 });
  expect(bins[0]).toEqual({ start: -1, end: 2, count: 2 });
  expect(bins.every(bin => bin.end - bin.start + 1 === 4)).toBe(true);
});

test('points take priority over personal mean deviation and equal means share a rank', () => {
  const ranked = players.map(player => ({ ...player, settled_rounds: player.id === 2 ? 4 : 1 }));
  expect([...ranked].sort((first, second) => compareHistory(history, first, second)).map(player => player.id)).toEqual([1, 2, 3]);
  expect(compareHistory({ ...history, total_deviations: { 2: 12, 3: 3 } }, ranked[1], ranked[2])).toBe(0);
});

test('reveal names the closest players and avoids repeating the viewer’s own result', () => {
  expect(closestResult(history, 3)).toEqual({ others: [1, 2], prefix: '', suffix: '并列最接近 · 相差 1 天' });
  expect(closestResult(history, 2)).toEqual({ others: [1], prefix: '你和', suffix: '并列最接近' });
  expect(closestResult({ ...history, closest: [1] }, 1)?.suffix).toBe('你猜得最接近');
  expect(closestResult({ ...history, closest: [] }, 1)?.suffix).toBe('本题无人作答，不计分');
});

test.each([
  ['2026-01-09', '早了 1 天'],
  ['2026-01-11', '晚了 1 天'],
  ['2026-01-10', '正好猜中'],
])('reveal describes the shared closest date %s', (date, detail) => {
  const round = { ...history, guesses: { 1: date, 2: date, 3: '2026-01-07' } };
  expect(closestResult(round, 3)).toEqual({ others: [1, 2], prefix: '', suffix: `并列最接近 · ${detail}` });
  expect(closestResult({ ...round, closest: [1], guesses: { 1: date } }, 3)).toEqual({ others: [1], prefix: '', suffix: `最接近 · ${detail}` });
});
