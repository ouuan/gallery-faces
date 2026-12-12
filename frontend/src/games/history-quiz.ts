import type { components } from '../api/schema';

export type HistoryPhoto = components['schemas']['HistoryPhoto'];
const millisecondsPerDay = 86_400_000;
export const dayNumber = (date: string) => Date.parse(`${date}T00:00:00Z`) / millisecondsPerDay;
export const dayLabel = (day: number) => new Date(day * millisecondsPerDay).toISOString().slice(0, 10);
export const middleDay = (photo: HistoryPhoto) => Math.floor((dayNumber(photo.first_date) + dayNumber(photo.last_date)) / 2);
export const average = (total: number, count: number) => count ? `${(total / count).toFixed(1)} 天` : '—';
export const formatPoints = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 5 }).format;
function splitDays(start: number, end: number, groups: number) {
  const boundary = (index: number) => start + Math.round(index * (end - start + 1) / groups);
  return Array.from({ length: groups }, (_, index) => ({ start: boundary(index), end: boundary(index + 1) - 1, count: 0 }));
}

function mirrorDayBins(bins: ReturnType<typeof splitDays>) {
  const low = bins[0].start, high = bins[bins.length - 1].end;
  if (low >= 0 || high <= 0) return bins;
  const widths = bins.map(bin => bin.end - bin.start + 1);
  if (widths.every(width => width === widths[0])) return bins;
  const current: typeof bins = [];
  let best = bins, bestMatches = -1, bestOffset = Infinity;
  function arrange(start: number, remaining: number[]) {
    if (!remaining.length) {
      const matches = current.filter(bin => current.some(other => other.start === -bin.end && other.end === -bin.start)).length;
      const zero = current.find(bin => bin.start <= 0 && bin.end >= 0)!;
      const offset = Math.abs(zero.start + zero.end);
      if (matches > bestMatches || (matches === bestMatches && offset < bestOffset)) {
        best = [...current]; bestMatches = matches; bestOffset = offset;
      }
      return;
    }
    for (const [index, width] of remaining.entries()) {
      if (remaining.indexOf(width) !== index) continue;
      const end = start + width - 1;
      if (start > low && end < high && start <= 0 && end >= 0 && start !== -end) continue;
      current.push({ start, end, count: 0 });
      arrange(end + 1, remaining.filter((_, other) => other !== index));
      current.pop();
    }
  }
  arrange(low, widths);
  return best;
}

export function dayHistogram(counts: Record<string, number>) {
  const days = Object.keys(counts).map(Number);
  if (!days.length) return [];
  const low = days.reduce((min, day) => Math.min(min, day));
  const high = days.reduce((max, day) => Math.max(max, day));
  const span = high - low + 1;
  const groups = Math.min(span, 7);
  let bins = splitDays(low, high, groups);
  const left = bins.findIndex(bin => bin.start <= 0 && bin.end >= 0);
  if (left > 0 && left < groups - 1) {
    const right = groups - left - 1;
    const radius = Math.min(Math.floor(span / groups / 2), -low - left, high - right);
    bins = [...splitDays(low, -radius - 1, left), { start: 0 - radius, end: radius, count: 0 },
      ...splitDays(radius + 1, high, right)];
  }
  bins = mirrorDayBins(bins);
  for (const day of days) bins.find(bin => day >= bin.start && day <= bin.end)!.count += counts[day];
  return bins;
}
type HistoryStatus = components['schemas']['HistoryStatus'];
type RankedPlayer = Pick<components['schemas']['PlayerView'], 'id' | 'settled_rounds'>;
export function compareHistory(history: HistoryStatus, first: RankedPlayer, second: RankedPlayer) {
  const points = history.scores[second.id]! - history.scores[first.id]!;
  if (points) return points;
  if (!first.settled_rounds || !second.settled_rounds) return second.settled_rounds - first.settled_rounds;
  return history.total_deviations[first.id]! * second.settled_rounds - history.total_deviations[second.id]! * first.settled_rounds;
}
export function closestResult(history: HistoryStatus, me: number) {
  const { closest, correct_date, guesses } = history;
  if (!closest || !correct_date || !guesses) return null;
  if (!closest.length) return { others: [], prefix: '', suffix: '本题无人作答，不计分' };
  const others = closest.filter(id => id !== me);
  if (closest.includes(me)) return others.length
    ? { others, prefix: '你和', suffix: '并列最接近' }
    : { others, prefix: '', suffix: '你猜得最接近' };
  const firstGuess = guesses[closest[0]!]!;
  const detail = closest.some(id => guesses[id] !== firstGuess)
    ? `相差 ${Math.abs(dayNumber(firstGuess) - dayNumber(correct_date))} 天`
    : firstGuess === correct_date ? '正好猜中' : difference(firstGuess, correct_date);
  return { others, prefix: '', suffix: `${closest.length > 1 ? '并列' : ''}最接近 · ${detail}` };
}
export function difference(guess: string, correct: string) {
  const days = dayNumber(guess) - dayNumber(correct);
  return days ? `${days < 0 ? '早' : '晚'}了 ${Math.abs(days)} 天` : '正好';
}
