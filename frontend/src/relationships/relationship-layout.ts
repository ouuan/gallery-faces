import type { components } from '../api/schema';
import { forceTargets } from './relationship-forces';
import { extendFocus } from './relationship-radial';
import { overviewSelection } from './relationship-selection';

export type Graph = components['schemas']['RelationshipGraph'];
export type Person = Graph['nodes'][number];
export type Edge = Graph['edges'][number];
type Point = Person & { x: number; y: number; radius: number };
export type LayoutPoint = Point & { halfWidth: number };
export type Layer = { width: number; height: number; positions: LayoutPoint[] };

export const byScore = (left: Edge, right: Edge) => right.score - left.score || left.first - right.first || left.second - right.second;
export const partner = (edge: Edge, id: number) => edge.first === id ? edge.second : edge.first;
export const fmtScore = (score: number) => score.toLocaleString('zh-CN', { maximumSignificantDigits: 3 });

function layerBudget(width: number, scale: number, focus: number | null) {
  if (focus !== null) return Math.round((width < 480 ? 9 : width < 800 ? 15 : 23) * scale ** 1.8);
  return Math.round((width < 480 ? 10 : width < 800 ? 16 : 25) * scale ** 1.9);
}

export function layoutPlan(graph: Graph, width: number, height: number, focus: number | null, labelWidths: Map<number, number>) {
  const ranked = graph.edges.filter(edge => focus === null || edge.first === focus || edge.second === focus).sort(byScore);
  const byId = new Map(graph.nodes.map(node => [node.id, node]));
  const scores = new Map(focus === null ? [] : ranked.map(edge => [partner(edge, focus), edge.score] as const));
  const order = focus === null ? [...graph.nodes].sort((left, right) => right.photos - left.photos || left.id - right.id).map(node => node.id)
    : [focus, ...scores.keys()];
  const maxPhotos = graph.nodes.reduce((max, node) => Math.max(max, node.photos), 1);
  const candidates = [...new Set(order)].filter(id => byId.has(id)).map(id => {
    const node = byId.get(id)!;
    const radius = 5 + 13 * Math.sqrt(node.photos / maxPhotos);
    return { ...node, radius, halfWidth: Math.max(radius + 4, (labelWidths.get(id) ?? node.name.length * 14) / 2 + 3) };
  });
  const overview = focus === null ? overviewSelection(candidates, ranked) : null;
  return { width, height, ranked, focus, candidates, scores, overview };
}

export function extendLayer(plan: ReturnType<typeof layoutPlan>, previous: LayoutPoint[], scale: number, last = false): Layer {
  const { width, height, candidates, overview } = plan;
  const positions = [...previous];
  if (!width || !height) return { width, height, positions };
  const budget = last ? candidates.length : layerBudget(width, scale, plan.focus);
  if (!overview) return extendFocus(plan, positions, scale, budget);
  const placed = new Set(positions.map(node => node.id));
  const additions = overview.select(budget).filter(node => !placed.has(node.id));
  if (!additions.length) return { width, height, positions };
  const thorough = scale === 1 || last;
  const targets = forceTargets(plan, previous, additions, scale);
  for (const node of additions) {
    const target = targets.get(node.id)!;
    const cx = Math.max(node.halfWidth / scale, Math.min(width - node.halfWidth / scale, target.x));
    const cy = Math.max(node.radius / scale, Math.min(height - (node.radius + 22) / scale, target.y));
    const marginX = (node.halfWidth + 4) / scale, marginY = (node.radius + 4) / scale;
    function tryPlace(x: number, y: number) {
      if (x < marginX || x > width - marginX || y < marginY || y > height - marginY - 22 / scale) return false;
      for (const other of positions) {
        if (Math.abs(x - other.x) * scale < node.halfWidth + other.halfWidth + 16 &&
            Math.abs(y - other.y) * scale < node.radius + other.radius + 22 + 16) return false;
      }
      const point = { ...node, x, y };
      placed.add(node.id); positions.push(point);
      return true;
    }
    for (let attempt = 0; attempt < (thorough ? 1600 : 220); attempt++) {
      const radius = Math.sqrt(attempt) * 9 / scale, angle = attempt * 2.39996 + node.id * .73;
      if (tryPlace(cx + radius * Math.cos(angle), cy + radius * Math.sin(angle))) break;
    }
    if (thorough && !placed.has(node.id)) {
      for (let y = marginY; y <= height && !placed.has(node.id); y += 24 / scale) {
        for (let x = marginX; x <= width; x += 24 / scale) if (tryPlace(x, y)) break;
      }
    }
  }
  return { width, height, positions };
}

export function hiddenInViewport(all: Point[], drawn: Set<number>, width: number, height: number, scale: number, offset: { x: number; y: number }) {
  let hidden = 0;
  for (const node of all) {
    if (drawn.has(node.id)) continue;
    const x = node.x * scale + offset.x, y = node.y * scale + offset.y;
    if (x >= 0 && x <= width && y >= 0 && y <= height) hidden++;
  }
  return hidden;
}

export function viewportRelations(drawing: Layer, ranked: Edge[], width: number, height: number,
                                  scale: number, offset: { x: number; y: number }, focus: number | null = null) {
  const visible = new Map<number, LayoutPoint>();
  let center: LayoutPoint | undefined;
  const interior = new Map<number, number>();
  const boundaryOpacity = new Map<number, number>();
  for (const node of drawing.positions) {
    if (node.id === focus) center = node;
    const x = node.x * scale + offset.x, y = node.y * scale + offset.y;
    if (x < 0 || x > width || y < 0 || y > height) {
      if (node.id === focus && x + node.halfWidth >= 0 && x - node.halfWidth <= width &&
          y + node.radius + 22 >= 0 && y - node.radius - 5 <= height) visible.set(node.id, node);
      continue;
    }
    visible.set(node.id, node);
    const clearance = Math.min(x, y, width - x, height - y);
    interior.set(node.id, Math.min(1, clearance / 48));
    if (node.id !== focus && clearance < 24) {
      const fraction = clearance / 24;
      boundaryOpacity.set(node.id, fraction * fraction * (3 - 2 * fraction));
    }
  }
  const links: { edge: Edge; from: LayoutPoint; to: LayoutPoint; x1: number; y1: number; x2: number; y2: number; weight: number; boundaryOpacity: number }[] = [], rows: Edge[] = [];
  let length = 0;
  const maxWeight = Math.log1p(ranked[0]?.score ?? 1);
  for (const edge of ranked) {
    if (!interior.has(edge.first) && !interior.has(edge.second)) continue;
    rows.push(edge);
    const from = edge.first === focus ? center : visible.get(edge.first);
    const to = edge.second === focus ? center : visible.get(edge.second);
    if (!from || !to) continue;
    const dx = to.x - from.x, dy = to.y - from.y, distance = Math.hypot(dx, dy) * scale;
    const start = from.radius + (from.id === focus ? 4.5 : 1), end = to.radius + (to.id === focus ? 4.5 : 1);
    if (distance <= start + end) continue;
    length += distance * (interior.get(from.id) ?? 0) * (interior.get(to.id) ?? 0);
    links.push({ edge, from, to, x1: from.x + dx * start / distance, y1: from.y + dy * start / distance,
      x2: to.x - dx * end / distance, y2: to.y - dy * end / distance, weight: Math.log1p(edge.score) / maxWeight,
      boundaryOpacity: Math.min(boundaryOpacity.get(from.id) ?? 1, boundaryOpacity.get(to.id) ?? 1) });
  }
  const density = length / Math.max(1, width * height);
  return { links: links.reverse(), rows, visible, boundaryOpacity, openness: 1 / (1 + (density / .045) ** 2) };
}

export function edgeOpacity(weight: number, openness: number) {
  const dense = .055 + .8 * weight ** 2;
  return dense + (.65 + .205 * weight - dense) * openness;
}
