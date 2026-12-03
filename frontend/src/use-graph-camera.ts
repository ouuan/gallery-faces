import { computed, onScopeDispose, ref, type Ref } from 'vue';

type Point = { x: number; y: number };
export const DETAIL_SCALES = [1, 1.5, 2, 3, 4, 6, 8] as const;
export const MAX_GRAPH_ZOOM = DETAIL_SCALES[DETAIL_SCALES.length - 1];
export function useGraphCamera(viewport: Ref<HTMLElement | undefined>) {
  const zoom = ref(1), offset = ref<Point>({ x: 0, y: 0 }), dragging = ref(false);
  const pointers = new Map<number, Point>();
  const wheeling = ref(false);
  const moving = computed(() => dragging.value || wheeling.value);
  let wheelEnd = 0, frame = 0;
  let pending: { zoom: number; offset: Point } | undefined;
  let origin: Point | undefined, suppressClick = false;

  function cancelPending() {
    cancelAnimationFrame(frame); frame = 0; pending = undefined;
    clearTimeout(wheelEnd); wheeling.value = false;
  }
  onScopeDispose(cancelPending);

  function reset(scale = 1, originOffset: Point = { x: 0, y: 0 }) {
    cancelPending();
    pointers.clear(); dragging.value = false; origin = undefined; suppressClick = false;
    zoom.value = scale; offset.value = originOffset;
  }
  function local(event: MouseEvent): Point {
    const bounds = viewport.value!.getBoundingClientRect();
    return { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
  }
  function move(scale: number, from: Point, to = from) {
    const next = Math.min(MAX_GRAPH_ZOOM, Math.max(1, scale));
    const ratio = next / (pending?.zoom ?? zoom.value);
    const current = pending?.offset ?? offset.value;
    pending = { zoom: next, offset: { x: to.x - (from.x - current.x) * ratio, y: to.y - (from.y - current.y) * ratio } };
    if (!frame) frame = requestAnimationFrame(() => {
      zoom.value = pending!.zoom; offset.value = pending!.offset;
      frame = 0; pending = undefined;
    });
  }
  function step(direction: 'in' | 'out') {
    const element = viewport.value!;
    const next = direction === 'in' ? DETAIL_SCALES.find(scale => scale > zoom.value) ?? MAX_GRAPH_ZOOM
      : [...DETAIL_SCALES].reverse().find(scale => scale < zoom.value) ?? 1;
    move(next, { x: element.clientWidth / 2, y: element.clientHeight / 2 });
  }
  function wheel(event: WheelEvent) {
    wheeling.value = true;
    clearTimeout(wheelEnd);
    wheelEnd = window.setTimeout(() => { wheeling.value = false; }, 150);
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? viewport.value!.clientHeight : 1;
    move((pending?.zoom ?? zoom.value) * Math.exp(-event.deltaY * unit * 0.002), local(event));
  }
  function down(event: PointerEvent) {
    if (event.button !== 0 || pointers.size >= 2) return;
    const point = local(event);
    if (!pointers.size) { origin = point; suppressClick = false; }
    else { suppressClick = true; dragging.value = true; }
    pointers.set(event.pointerId, point);
    (event.target as Element).setPointerCapture(event.pointerId);
  }
  function midpoint(first: Point, second: Point) { return { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2 }; }
  function distance(first: Point, second: Point) { return Math.hypot(first.x - second.x, first.y - second.y); }
  function pan(event: PointerEvent) {
    const before = pointers.get(event.pointerId);
    if (!before) return;
    const after = local(event);
    if (!dragging.value && origin && distance(origin, after) < 5) return;
    if (!viewport.value!.hasPointerCapture(event.pointerId)) viewport.value!.setPointerCapture(event.pointerId);
    dragging.value = true; suppressClick = true;
    pointers.set(event.pointerId, after);
    const other = [...pointers].find(([id]) => id !== event.pointerId)?.[1];
    const currentZoom = pending?.zoom ?? zoom.value;
    if (other) move(currentZoom * distance(after, other) / Math.max(1, distance(before, other)), midpoint(before, other), midpoint(after, other));
    else move(currentZoom, before, after);
  }
  function up(event: PointerEvent) {
    if (event.type === 'lostpointercapture' && viewport.value?.hasPointerCapture(event.pointerId)) return;
    pointers.delete(event.pointerId);
    if (!pointers.size) dragging.value = false;
  }
  function click(event: MouseEvent) {
    if (suppressClick && event.detail) { event.preventDefault(); event.stopPropagation(); }
  }
  return { zoom, offset, dragging, moving, reset, step, wheel, down, pan, up, click };
}
