import type { Edge, Person } from './relationship-layout';

const resolution = 1.8, personWeight = .5, balance = .25;

type Community = {
  id: number;
  members: number[];
  degree: number;
  neighbors: Map<Community, number>;
};

// Greedily maximize weighted modularity. Keep the smallest member ID as the
// community ID so that equal gains are independent of the input node order.
function cluster(degrees: Map<number, number>, ranked: Edge[]) {
  const active = new Map<number, Community>();
  let total = 0;
  for (const [id, degree] of degrees) {
    active.set(id, { id, members: [id], degree, neighbors: new Map() });
    total += degree;
  }
  for (const { first, second, score } of ranked) {
    const a = active.get(first)!, b = active.get(second)!;
    a.neighbors.set(b, score);
    b.neighbors.set(a, score);
  }

  while (active.size > 1 && total > 0) {
    let best: { gain: number; keep: Community; merge: Community } | undefined;
    for (const a of active.values()) for (const [b, weight] of a.neighbors) {
      if (a.id >= b.id) continue;
      const gain = weight - resolution * a.degree * b.degree / total;
      if (gain <= 1e-10 || (best && gain < best.gain)) continue;
      if (best && gain === best.gain && (a.id > best.keep.id || (a.id === best.keep.id && b.id > best.merge.id))) continue;
      best = { gain, keep: a, merge: b };
    }
    if (!best) break;
    const { keep, merge } = best;
    active.delete(merge.id);
    keep.degree += merge.degree;
    keep.members.push(...merge.members);
    for (const [neighbor, weight] of merge.neighbors) {
      neighbor.neighbors.delete(merge);
      if (neighbor === keep) continue;
      const combined = (keep.neighbors.get(neighbor) ?? 0) + weight;
      keep.neighbors.set(neighbor, combined);
      neighbor.neighbors.set(keep, combined);
    }
  }
  const community = new Map<number, number>();
  for (const { id, members } of active.values()) for (const member of members) community.set(member, id);
  return community;
}

export function overviewSelection<T extends Person>(byPhotos: T[], ranked: Edge[]) {
  const degrees = new Map(byPhotos.map(node => [node.id, 0]));
  for (const { first, second, score } of ranked) {
    degrees.set(first, degrees.get(first)! + score);
    degrees.set(second, degrees.get(second)! + score);
  }
  const community = cluster(degrees, ranked);
  const pairs = ranked.map(({ first, second, score }) => ({
    first, second, left: community.get(first)!, right: community.get(second)!,
    weight: score * (degrees.get(first)! * degrees.get(second)!) ** personWeight,
  }));
  const counts = new Map<number, number>();
  const selected = new Set<number>();
  const order: T[] = [];

  function add(id: number) {
    if (selected.has(id)) return;
    selected.add(id);
    const group = community.get(id)!;
    counts.set(group, (counts.get(group) ?? 0) + 1);
  }

  // Grow one prefix across zoom levels, including people awaiting a free spot.
  function select(budget: number) {
    const batch = byPhotos.filter(node => !selected.has(node.id));
    // Once everyone fits the budget, only the photo order within the batch matters.
    while (selected.size < budget && budget < byPhotos.length) {
      let best = 0, winner: typeof pairs[number] | undefined;
      for (const pair of pairs) {
        const needed = Number(!selected.has(pair.first)) + Number(!selected.has(pair.second));
        if (!needed || selected.size + needed > budget) continue;
        const occupancy = ((counts.get(pair.left) ?? 0) + (counts.get(pair.right) ?? 0)) / 2;
        const priority = pair.weight / (1 + balance * occupancy);
        // Pairs are already in score and ID order for breaking ties.
        if (priority > best) { best = priority; winner = pair; }
      }
      if (!winner) break;
      add(winner.first);
      add(winner.second);
    }
    for (const node of batch) {
      if (selected.size < budget) add(node.id);
      if (selected.has(node.id)) order.push(node);
    }
    return order.slice(0, budget);
  }
  return { community, select };
}
