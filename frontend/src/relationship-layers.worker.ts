import { chart, extendChart, type Graph } from './relationship-layout';

type Request = { graph: Graph; initial: ReturnType<typeof chart>; focus: number | null; scales: number[]; total: number };

self.onmessage = ({ data }: MessageEvent<Request>) => {
  const { graph, initial, focus, scales, total } = data;
  let layer = initial;
  for (const [index, scale] of scales.entries()) {
    layer = extendChart(layer, chart(graph, initial.width, scale, focus, initial.height), scale);
    const done = layer.positions.length === total || index === scales.length - 1;
    self.postMessage({ index: index + 1, layer, done });
    if (done) break;
  }
  self.close();
};
