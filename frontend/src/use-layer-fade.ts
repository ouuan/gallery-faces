import { computed, onScopeDispose, shallowRef, watch, type Ref } from 'vue';
import type { Layer } from './relationship-layout';

export function useLayerFade(layer: Ref<Layer>, focus: Ref<number | null>) {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const reducedMotion = shallowRef(reduced.matches);
  const combined = shallowRef<Layer>();
  const opacity = shallowRef(new Map<number, number>());
  let frame = 0;

  function finish() {
    cancelAnimationFrame(frame);
    combined.value = undefined;
    opacity.value = new Map();
  }

  watch([layer, focus], ([next, nextFocus], [previous, previousFocus]) => {
    if (nextFocus !== previousFocus || !previous.positions.length || !next.positions.length || reduced.matches) { finish(); return; }
    const before = combined.value ?? previous;
    const targets = new Set(next.positions.map(node => node.id));
    const existing = new Set(before.positions.map(node => node.id));
    const leaving = before.positions.filter(node => !targets.has(node.id));
    const positions = [...next.positions, ...leaving];
    const changes = positions.map(node => ({ id: node.id,
      from: opacity.value.get(node.id) ?? Number(existing.has(node.id)), to: Number(targets.has(node.id))
    })).filter(change => change.from !== change.to);
    finish();
    if (!changes.length) return;
    combined.value = leaving.length ? { ...next, positions } : next;
    const start = performance.now();
    function tick(now: number) {
      const progress = Math.min(1, (now - start) / 160);
      if (progress >= 1) { finish(); return; }
      opacity.value = new Map(changes.map(({ id, from, to }) => [id, from + (to - from) * progress]));
      frame = requestAnimationFrame(tick);
    }
    tick(start);
  });
  function changePreference() { reducedMotion.value = reduced.matches; finish(); }
  reduced.addEventListener('change', changePreference);
  onScopeDispose(() => { cancelAnimationFrame(frame); reduced.removeEventListener('change', changePreference); });
  return { combined, opacity, reducedMotion, active: computed(() => !!combined.value) };
}
