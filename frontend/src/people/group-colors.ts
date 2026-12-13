type ColorGroup = { id: number; color?: string | null };

function candidate(hue: number, dark: boolean, variant: number) {
  const lightness = (dark ? 0.68 : 0.43) + variant * 0.07;
  const chroma = 0.58 * Math.min(lightness, 1 - lightness);
  const channel = (phase: number) => {
    const angle = (phase + hue / 30) % 12;
    const value = lightness - chroma * Math.max(-1, Math.min(angle - 3, 9 - angle, 1));
    return Math.round(value * 255).toString(16).padStart(2, '0');
  };
  return `#${channel(0)}${channel(8)}${channel(4)}`;
}

function rgb(hex: string) {
  return [1, 3, 5].map(start => parseInt(hex.slice(start, start + 2), 16));
}

function distance(first: number[], second: number[]) {
  const red = (first[0] + second[0]) / 512;
  return (2 + red) * (first[0] - second[0]) ** 2 + 4 * (first[1] - second[1]) ** 2 + (3 - red) * (first[2] - second[2]) ** 2;
}

export function groupColors(groups: ColorGroup[], dark: boolean) {
  const colors = new Map<number, string>();
  const candidates = Array.from({ length: 144 }, (_, index) => {
    const hex = candidate((215 + index * 7.5) % 360, dark, Math.floor(index / 48) - 1);
    return { hex, rgb: rgb(hex), gap: Infinity };
  });
  function reserve(hex: string) {
    const channels = rgb(hex);
    for (const entry of candidates) entry.gap = Math.min(entry.gap, distance(entry.rgb, channels));
  }
  for (const group of groups) if (group.color) { colors.set(group.id, group.color); reserve(group.color); }
  for (const group of [...groups].sort((a, b) => a.id - b.id)) {
    if (colors.has(group.id)) continue;
    const best = candidates.reduce((left, right) => left.gap >= right.gap ? left : right);
    colors.set(group.id, best.hex); reserve(best.hex);
  }
  return colors;
}
