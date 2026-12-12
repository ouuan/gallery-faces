import { extendLayer, layoutPlan, type Graph, type LayoutPoint } from './relationship-layout';

type Request = { graph: Graph; width: number; height: number; focus: number | null; labelWidths: Map<number, number>; scales: number[] };

self.onmessage = ({ data }: MessageEvent<Request>) => {
  const { graph, width, height, focus, labelWidths, scales } = data;
  const plan = layoutPlan(graph, width, height, focus, labelWidths);
  let positions: LayoutPoint[] = [];
  for (const [index, scale] of scales.entries()) {
    const layer = extendLayer(plan, positions, scale, index === scales.length - 1);
    positions = layer.positions;
    const done = layer.positions.length === plan.candidates.length || index === scales.length - 1;
    self.postMessage({ index, layer, done });
    if (done) break;
  }
  self.close();
};
