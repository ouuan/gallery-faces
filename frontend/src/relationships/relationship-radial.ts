import type { layoutPlan, LayoutPoint } from './relationship-layout';

type Plan = ReturnType<typeof layoutPlan>;
type Candidate = Plan['candidates'][number];
const turn = 2 * Math.PI;
const goldenFraction = (3 - Math.sqrt(5)) / 2;

function directions(angles: number[], focus: number) {
  if (!angles.length) {
    const start = turn * ((focus + 1) * goldenFraction % 1);
    return [0, 1, 2, 3].map(index => ({ angle: (start + index * turn / 4) % turn, clearance: turn }));
  }
  const samples = angles.flatMap((start, index) => {
    const end = angles[index + 1] ?? angles[0] + turn, gap = end - start;
    const split = .5 - (.5 - goldenFraction) * Math.min(1, gap / Math.PI);
    return [split, 1 - split, .25, .75].map(fraction => ({ angle: (start + gap * fraction) % turn, clearance: gap * Math.min(fraction, 1 - fraction) }));
  });
  return samples.sort((left, right) => right.clearance - left.clearance || left.angle - right.angle);
}

function crossesLabel(dx: number, dy: number, distance: number, label: { x: number; y: number; radius: number; halfWidth: number }) {
  let near = 0, far = distance;
  for (const [direction, low, high] of [[dx, label.x - label.halfWidth, label.x + label.halfWidth],
    [dy, label.y + label.radius + 2, label.y + label.radius + 19]]) {
    if (Math.abs(direction) < 1e-10) { if (low > 0 || high < 0) return false; }
    else {
      near = Math.max(near, Math.min(low / direction, high / direction));
      far = Math.min(far, Math.max(low / direction, high / direction));
    }
  }
  return near <= far;
}

export function extendFocus(plan: Plan, positions: LayoutPoint[], scale: number, budget: number) {
  const { width, height, candidates, ranked, scores } = plan;
  const center = { x: width / 2, y: height / 2 };
  if (!positions.length && candidates.length) positions.push({ ...candidates[0], ...center });
  const offset = (point: LayoutPoint) => ({ x: (point.x - center.x) * scale, y: (point.y - center.y) * scale });
  const others = positions.map(point => ({ ...point, ...offset(point) }));
  const angles = others.slice(1).map(point => (Math.atan2(point.x, -point.y) + turn) % turn).sort((left, right) => left - right);
  const inner = 60, outer = Math.max(inner, .45 * Math.min(width, height));
  const maxScore = Math.log1p(ranked[0]?.score || 1);

  function place(node: Candidate, target: number, floor: number) {
    let best: { x: number; y: number; angle: number; distance: number; clearance: number; crossings: number } | undefined;
    for (const { angle, clearance } of directions(angles, positions[0].id)) {
      if (best && clearance < best.clearance - 1e-10) break;
      const dx = Math.sin(angle), dy = -Math.cos(angle);
      const roomX = center.x * scale - node.halfWidth - 4;
      const roomY = center.y * scale - node.radius - 4 - (dy > 0 ? 22 : 0);
      if (roomX < 0 || roomY < 0) continue;
      let min = floor, max = Math.min(roomX / Math.max(1e-10, Math.abs(dx)), roomY / Math.max(1e-10, Math.abs(dy)));
      for (const other of others) {
        const along = other.x * dx + other.y * dy;
        if (along <= 0) continue;
        const cross = Math.abs(other.x * dy - other.y * dx);
        const distance = Math.hypot(other.x, other.y);
        // The new spoke must stop before hitting an old dot; the new dot must clear the old spoke.
        if (cross < other.radius + 2) max = Math.min(max, along - Math.sqrt((other.radius + 2) ** 2 - cross ** 2));
        min = Math.max(min, Math.min((node.radius + 2) * distance / Math.max(1e-10, cross), distance ** 2 / along));
        if (min > max) break;
      }
      if (min > max) continue;
      const ideal = Math.max(min, Math.min(max, target));
      searchRadius: for (let step = 0; ; step += 8) {
        for (const distance of step ? [Math.min(max, ideal + step), Math.max(min, ideal - step)] : [ideal]) {
          const x = dx * distance, y = dy * distance;
          if (others.some(other => Math.abs(x - other.x) < node.halfWidth + other.halfWidth + 12 &&
            Math.abs(y - other.y) < node.radius + other.radius + 32)) continue;
          const label = { ...node, x, y };
          let crossings = 0;
          for (const other of others) {
            if (crossesLabel(dx, dy, distance, other)) crossings++;
            const length = Math.hypot(other.x, other.y);
            if (length && crossesLabel(other.x / length, other.y / length, length, label)) crossings++;
          }
          if (!best || crossings < best.crossings || (crossings === best.crossings && Math.abs(distance - target) < Math.abs(best.distance - target) - 1e-8))
            best = { x, y, angle, distance, clearance, crossings };
          break searchRadius;
        }
        if (ideal + step >= max && ideal - step <= min) break;
      }
    }
    return best;
  }

  let lastScore = Infinity, floor = 0, farthest = 0;
  for (const node of candidates.slice(positions.length, budget)) {
    const score = scores.get(node.id)!;
    if (score < lastScore) floor = farthest + .01;
    const point = place(node, outer - (outer - inner) * Math.log1p(score) / maxScore, floor);
    if (!point) break;
    positions.push({ ...node, x: center.x + point.x / scale, y: center.y + point.y / scale });
    others.push({ ...node, x: point.x, y: point.y });
    angles.push(point.angle); angles.sort((left, right) => left - right);
    farthest = Math.max(farthest, point.distance); lastScore = score;
  }
  return { width, height, positions };
}
