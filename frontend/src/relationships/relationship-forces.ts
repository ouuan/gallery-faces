import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY } from 'd3-force';
import type { SimulationLinkDatum } from 'd3-force';
import type { LayoutPoint, layoutPlan } from './relationship-layout';

type Plan = ReturnType<typeof layoutPlan>;
type Position = { x: number; y: number };
type Body = Position & { id: number; anchor: Position; radius: number; fx?: number; fy?: number };
type Link = SimulationLinkDatum<Body> & { distance: number; strength: number };

function fit(nodes: Position[], width: number, height: number, inset: number) {
  for (const [axis, size] of [['x', width], ['y', height]] as const) {
    const values = nodes.map(node => node[axis]);
    const min = Math.min(...values), max = Math.max(...values);
    for (const node of nodes) node[axis] = size * (max - min < 1 ? .5 : inset + (1 - 2 * inset) * (node[axis] - min) / (max - min));
  }
}

export function forceTargets(plan: Plan, previous: LayoutPoint[], additions: Plan['candidates'], scale: number) {
  const { width, height, ranked, focus } = plan;
  const fixed = new Map(previous.map(node => [node.id, node]));
  const byId = new Map([...previous, ...additions].map(node => [node.id, node]));
  const weighted = new Map<number, { x: number; y: number; total: number }>();
  const links: Link[] = [];
  const community = scale === 1 ? plan.overview?.community : undefined;
  const maxWeight = Math.log1p(ranked[0]?.score || 1);
  for (const edge of ranked) {
    if (!byId.has(edge.first) || !byId.has(edge.second)) continue;
    const first = fixed.get(edge.first), second = fixed.get(edge.second);
    if (first && second) continue;
    const anchor = first ?? second;
    if (anchor) {
      const id = first ? edge.second : edge.first, sum = weighted.get(id) ?? { x: 0, y: 0, total: 0 };
      const weight = Math.sqrt(edge.score);
      sum.x += anchor.x * weight; sum.y += anchor.y * weight; sum.total += weight;
      weighted.set(id, sum);
    }
    const w = Math.log1p(edge.score) / maxWeight;
    const source = edge.first, target = edge.second;
    if (!community) {
      links.push({ source, target, distance: (225 - 142 * w) / scale, strength: .012 + .39 * w ** 2 });
    } else if (community.get(source) === community.get(target)) {
      links.push({ source, target, distance: 120 - 60 * w, strength: .1 + .4 * w ** 2 });
    } else {
      links.push({ source, target, distance: 180 - 80 * w, strength: .2 * w ** 2 });
    }
  }
  const middle = { x: width / 2, y: height / 2 };
  const bodies: Body[] = previous.map(node => ({ ...node, fx: node.x, fy: node.y, anchor: node }));
  for (const node of additions) {
    const sum = weighted.get(node.id);
    const anchor = sum?.total ? { x: sum.x / sum.total, y: sum.y / sum.total } : middle;
    const angle = node.id * 2.39996;
    bodies.push({ id: node.id, anchor, radius: node.radius, x: anchor.x + 25 * Math.cos(angle) / scale, y: anchor.y + 25 * Math.sin(angle) / scale,
      ...(node.id === focus ? { fx: middle.x, fy: middle.y } : {}) });
  }
  forceSimulation(bodies).stop()
    .force('links', forceLink<Body, Link>(links).id(node => node.id)
      .distance(link => link.distance).strength(link => link.strength))
    .force('charge', forceManyBody().strength(-530 / scale ** 2))
    .force('collide', forceCollide<Body>().radius(node => (24 + node.radius / 2) / scale))
    .force('x', forceX<Body>(node => node.anchor.x).strength(.14))
    .force('y', forceY<Body>(node => node.anchor.y).strength(.14)).tick(previous.length ? 72 : 160);
  if (!previous.length && focus === null) fit(bodies, width, height, .13);
  return new Map(bodies.map(node => [node.id, node]));
}
