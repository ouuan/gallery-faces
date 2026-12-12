type Pair = { a: number; b: number };

export function duplicateIndex(rows: Pair[], successors: Pair[] | null, fallback: number, restore?: number[]) {
  if (restore) {
    const index = rows.findIndex(pair => pair.a === restore[0] && pair.b === restore[1]);
    if (index >= 0) return index;
  }
  for (const pair of successors ?? []) {
    const index = rows.findIndex(row => row.a === pair.a && row.b === pair.b);
    if (index >= 0) return index;
  }
  return Math.max(0, Math.min(fallback, rows.length - 1));
}
