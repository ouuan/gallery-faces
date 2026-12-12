import { defineConfig, presetWind4, transformerDirectives } from "unocss";
import { breakpoint } from './src/shared/breakpoints';

export default defineConfig({
  presets: [presetWind4()],
  transformers: [transformerDirectives()],
  outputToCssLayers: { cssLayerName: layer => layer === 'base' ? 'reset' : null },
  theme: {
    breakpoint,
    verticalBreakpoint: { compact: '600px' },
    spacing: { DEFAULT: '4px' },
    colors: {
      muted: 'var(--muted)', ink: 'var(--text)', accent: 'var(--accent)',
      panel: 'var(--panel)', line: 'var(--line)',
    },
  },
  shortcuts: {
    'heatmap-meta': 'flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] tabular-nums text-muted',
  },
});
