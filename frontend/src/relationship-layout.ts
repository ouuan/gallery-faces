import type { components } from './schema';

export type Graph = components['schemas']['RelationshipGraph'];
export type Person = Graph['nodes'][number];
export type Edge = Graph['edges'][number];
type Point = Person & { x: number; y: number; radius: number };
type Box = { x: number; y: number; width: number; height: number };

export const byScore = (left: Edge, right: Edge) => right.score - left.score || left.first - right.first || left.second - right.second;
export const partner = (edge: Edge, id: number) => edge.first === id ? edge.second : edge.first;
export const fmtScore = (score: number) => score.toLocaleString('zh-CN', { maximumSignificantDigits: 3 });

export function circleGroups(graph: Graph) {
  const groups = new Map<number, Person[]>();
  for (const node of graph.nodes) {
    if (!groups.has(node.circle)) groups.set(node.circle, []);
    groups.get(node.circle)!.push(node);
  }
  return [...groups.values()].map(members => {
    members.sort((left, right) => right.photos - left.photos || left.id - right.id);
    return { members, total: members.reduce((sum, node) => sum + node.photos, 0) };
  }).sort((left, right) => right.total - left.total);
}

function partition(groups: Person[][], box: Box): { members: Person[]; box: Box }[] {
  if (groups.length <= 1) return groups.length ? [{ members: groups[0], box }] : [];
  const total = groups.reduce((sum, group) => sum + group.length, 0);
  let split = 1, count = groups[0].length;
  while (split < groups.length - 1 && Math.abs(total / 2 - count - groups[split].length) < Math.abs(total / 2 - count)) count += groups[split++].length;
  const across = box.width > box.height * 1.1, axis = across ? 'width' : 'height';
  const size = box[axis] * count / total;
  return [...partition(groups.slice(0, split), { ...box, [axis]: size }), ...partition(groups.slice(split),
    { ...box, [axis]: box[axis] - size, ...(across ? { x: box.x + size } : { y: box.y + size }) })];
}

export function chart(graph: Graph, width: number, zoom: number, focus: number | null, height = width < 480 ? 400 : 440) {
  const budget = Math.min(graph.nodes.length, 384, Math.round((width < 480 ? 9 : width < 800 ? 15 : 23) * zoom ** 1.8));
  const area = { x: 0, y: 0, width: width * zoom, height: height * zoom };
  const ranked = [...graph.edges].sort(byScore);
  const byId = new Map(graph.nodes.map(node => [node.id, node]));
  const circles = circleGroups(graph);
  const positions: Point[] = [];
  const maxPhotos = Math.max(1, ...circles.map(group => group.members[0].photos));
  function place(node: Person, x: number, y: number) {
    positions.push({ ...node, x, y, radius: 5 + 13 * Math.sqrt(node.photos / maxPhotos) });
  }
  let links: Edge[] = [];
  if (focus !== null && byId.has(focus)) {
    links = ranked.filter(edge => edge.first === focus || edge.second === focus).slice(0, budget - 1);
    place(byId.get(focus)!, area.width / 2, area.height / 2);
    const rings = Math.max(1, Math.ceil(links.length / (width < 480 ? 8 : 12)));
    const perRing = Math.ceil(links.length / rings);
    links.forEach((edge, index) => {
      const ring = Math.floor(index / perRing), slots = Math.min(perRing, links.length - ring * perRing);
      const angle = 2 * Math.PI * (index % perRing) / slots - Math.PI / 2 + ring * 0.22;
      const distance = (ring + 1) / rings;
      place(byId.get(partner(edge, focus))!, area.width / 2 + Math.cos(angle) * (area.width / 2 - 60) * distance,
        area.height / 2 + Math.sin(angle) * (area.height / 2 - 42) * distance);
    });
  } else {
    const active = circles.slice(0, Math.max(3, Math.floor(budget / 3)));
    const sizes = active.map(() => 1);
    for (let count = active.length; count < budget; count++) {
      let best = -1, priority = 0;
      active.forEach((group, index) => {
        const next = group.members[sizes[index]];
        if (next && next.photos / sizes[index] > priority) { best = index; priority = next.photos / sizes[index]; }
      });
      if (best < 0) {
        if (active.length >= circles.length) break;
        active.push(circles[active.length]); sizes.push(1);
      } else sizes[best]++;
    }
    for (const { members, box } of partition(active.map((group, index) => group.members.slice(0, sizes[index])), area)) {
      const cols = Math.max(1, Math.min(members.length, Math.round(Math.sqrt(members.length * box.width / box.height * 0.85))));
      const rows = Math.ceil(members.length / cols);
      const slots = members.map((_, index) => {
        const row = Math.floor(index / cols), columns = Math.min(cols, members.length - row * cols);
        return { x: box.x + box.width * ((index % cols + 0.5) / columns), y: box.y + box.height * ((row + 0.5) / rows) - 6 };
      });
      const strength = new Map<number, Map<number, number>>();
      const ids = new Set(members.map(node => node.id));
      for (const edge of ranked) if (ids.has(edge.first) && ids.has(edge.second)) {
        for (const id of [edge.first, edge.second]) {
          if (!strength.has(id)) strength.set(id, new Map());
          strength.get(id)!.set(partner(edge, id), edge.score);
        }
      }
      const placed: Point[] = [];
      for (const node of members) {
        function cost(slot: typeof slots[number]) {
          return placed.reduce((sum, point) => sum + (strength.get(node.id)?.get(point.id) ?? 0) * Math.hypot(point.x - slot.x, point.y - slot.y),
            0.01 * Math.hypot(slot.x - box.x - box.width / 2, slot.y - box.y - box.height / 2));
        }
        slots.sort((left, right) => cost(left) - cost(right));
        const slot = slots.shift()!;
        place(node, slot.x, slot.y); placed.push(positions[positions.length - 1]);
      }
      const anchors = placed.map((point, index) => ({ x: point.x + 0.11 * box.width * Math.sin(index * 2.4 + 1),
        y: point.y + 0.09 * box.height * Math.cos(index * 2.4 + 1) }));
      const insetX = Math.min(44, box.width / 3), insetY = Math.min(36, box.height / 3);
      for (let step = 0; step < 48; step++) {
        for (const [index, point] of placed.entries()) {
          let dx = (anchors[index].x - point.x) * 0.035, dy = (anchors[index].y - point.y) * 0.035;
          for (const other of placed) {
            if (point === other) continue;
            const distance = Math.max(1, Math.hypot(other.x - point.x, other.y - point.y));
            const pull = Math.log1p(strength.get(point.id)?.get(other.id) ?? 0) * 0.012;
            const rest = Math.max(72, (point.name.length + other.name.length) * 6 + 14);
            const force = pull * (distance - rest) - 1600 / (distance * distance) - Math.max(0, rest - distance) * 0.23;
            dx += force * (other.x - point.x) / distance; dy += force * (other.y - point.y) / distance;
          }
          point.x = Math.min(box.x + box.width - insetX, Math.max(box.x + insetX, point.x + dx));
          point.y = Math.min(box.y + box.height - insetY, Math.max(box.y + insetY, point.y + dy));
        }
      }
    }
    const visible = new Set(positions.map(node => node.id));
    const joined = new Set<number>(), bridges = new Set<string>();
    for (const edge of ranked) {
      if (!visible.has(edge.first) || !visible.has(edge.second)) continue;
      const first = byId.get(edge.first)!.circle, second = byId.get(edge.second)!.circle;
      const key = [Math.min(first, second), Math.max(first, second)].join(':');
      if (first !== second ? bridges.size < Math.ceil(positions.length / 3) && !bridges.has(key) :
        !joined.has(edge.first) || !joined.has(edge.second) || links.length < positions.length / 2) {
        links.push(edge);
        if (first !== second) bridges.add(key);
        else { joined.add(edge.first); joined.add(edge.second); }
      }
    }
  }
  const points = new Map(positions.map(node => [node.id, node]));
  const maxScore = Math.log1p(links[0]?.score || 1);
  return { ...area, positions, links: links.map(edge => ({ edge, from: points.get(edge.first)!, to: points.get(edge.second)!,
          weight: Math.log1p(edge.score) / maxScore })).reverse() };
}

export function extendChart(previous: ReturnType<typeof chart>, layer: ReturnType<typeof chart>, scale: number) {
  const positions = [...previous.positions];
  const points = new Map(positions.map(node => [node.id, node]));
  for (const node of layer.positions) {
    if (points.has(node.id)) continue;
    const center = { x: node.x / scale, y: node.y / scale };
    let best = center, clearance = -1;
    for (let attempt = 0; attempt < 80; attempt++) {
      const angle = attempt * 2.4, radius = 6 * Math.sqrt(attempt);
      const x = Math.max(20, Math.min(previous.width - 20, center.x + radius * Math.cos(angle)));
      const y = Math.max(18, Math.min(previous.height - 25, center.y + radius * Math.sin(angle)));
      const gap = positions.reduce((min, point) => Math.min(min, ((point.x - x) * 0.75) ** 2 + (point.y - y) ** 2), Infinity);
      if (gap > clearance) { best = { x, y }; clearance = gap; }
      if (gap > 40 ** 2) break;
    }
    const added = { ...node, ...best };
    points.set(node.id, added); positions.push(added);
  }
  const links = layer.links.map(link => ({ ...link, from: points.get(link.from.id)!, to: points.get(link.to.id)! }));
  return { ...previous, positions, links };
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

export function viewportRelations(drawing: ReturnType<typeof chart>, ranked: Edge[], width: number, height: number,
                                  scale: number, offset: { x: number; y: number }) {
  const visible = new Map<number, Point>();
  for (const node of drawing.positions) {
    const x = node.x * scale + offset.x, y = node.y * scale + offset.y;
    const margin = Math.max(node.radius, Array.from(node.name).length * 7);
    if (x >= margin && x <= width - margin && y >= node.radius && y <= height - node.radius - 20) visible.set(node.id, node);
  }
  const links: typeof drawing.links = [], rows: Edge[] = [];
  const degrees = new Map<number, number>();
  const maxWeight = Math.log1p(ranked[0]?.score ?? 1);
  for (const edge of ranked) {
    const from = visible.get(edge.first), to = visible.get(edge.second);
    if (!from && !to) continue;
    rows.push(edge);
    if (!from || !to) continue;
    const left = degrees.get(from.id) ?? 0, right = degrees.get(to.id) ?? 0;
    if (Math.min(left, right) >= 2) continue;
    links.push({ edge, from, to, weight: Math.log1p(edge.score) / maxWeight });
    degrees.set(from.id, left + 1); degrees.set(to.id, right + 1);
  }
  return { links: links.reverse(), rows, visible };
}
