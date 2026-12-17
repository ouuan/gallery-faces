<script setup lang="ts">
import LoadingOverlay from "../shared/LoadingOverlay.vue";
import { computed, ref, watch } from "vue";
import { useReviewImages } from "./use-review-images";

const props = defineProps<{
  image: { id: number; width: number; height: number; faces: any[] };
  modelValue: string;
  drawing: boolean;
  boxesHidden: boolean;
  disabled?: boolean;
  selectedIds?: number[];
  hoveredId: number | null;
}>();
const emit = defineEmits<{
  "update:modelValue": [value: string];
  activate: [faceId: number];
}>();
const { urls, failed } = useReviewImages(() => [props.image.id]);
const photo = ref<HTMLImageElement>();
const surface = ref<HTMLDivElement>();
type Point = { x: number; y: number };
const zoom = ref(1);
// Offsets in viewport units keep the same crop when the preview resizes.
const offset = ref<Point>({ x: 0, y: 0 });
const layerStyle = computed(() => ({
  width: `${zoom.value * 100}%`,
  height: `${zoom.value * 100}%`,
  left: `${offset.value.x * 100}%`,
  top: `${offset.value.y * 100}%`,
}));
const pointers = new Map<number, Point>();
const panning = ref(false);
let suppressClick = false;
const drag = ref<{
  pointer: number;
  start: [number, number];
  previous: string;
} | null>(null);
const draft = computed(() => {
  const values = props.modelValue.split(",").map(Number);
  if (values.length !== 4 || !values.every(Number.isFinite)) return null;
  const [x, y, width, height] = values as [number, number, number, number];
  return x >= 0 &&
    y >= 0 &&
    width > 0 &&
    height > 0 &&
    x + width <= props.image.width &&
    y + height <= props.image.height
    ? values
    : null;
});
function style(box: number[]) {
  return {
    left: `${(box[0]! / props.image.width) * 100}%`,
    top: `${(box[1]! / props.image.height) * 100}%`,
    width: `${(box[2]! / props.image.width) * 100}%`,
    height: `${(box[3]! / props.image.height) * 100}%`,
  };
}
function point(event: PointerEvent): [number, number] {
  const bounds = photo.value!.getBoundingClientRect();
  return [
    Math.round(
      Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)) *
        props.image.width,
    ),
    Math.round(
      Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height)) *
        props.image.height,
    ),
  ];
}
function local(event: MouseEvent): Point {
  const bounds = surface.value!.getBoundingClientRect();
  return { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
}
function distance(a: Point, b: Point) {
  return Math.hypot(a.x - b.x, a.y - b.y);
}
function midpoint(a: Point, b: Point) {
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
}
function transform(scale: number, from: Point, to = from) {
  const { width, height } = surface.value!.getBoundingClientRect();
  const next = Math.min(8, Math.max(1, scale));
  const ratio = next / zoom.value;
  // Keep the image point under the cursor or pinch midpoint, up to the edges.
  const clamp = (value: number) => Math.min(0, Math.max(1 - next, value));
  offset.value = {
    x: clamp(to.x / width - (from.x / width - offset.value.x) * ratio),
    y: clamp(to.y / height - (from.y / height - offset.value.y) * ratio),
  };
  zoom.value = next;
}
function wheel(event: WheelEvent) {
  if (props.disabled || drag.value) return;
  event.preventDefault();
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? surface.value!.clientHeight : 1;
  transform(zoom.value * Math.exp(-event.deltaY * unit * 0.002), local(event));
}
function start(event: PointerEvent) {
  if (props.disabled || event.button !== 0 || pointers.size >= 2) return;
  if (!pointers.size) suppressClick = false;
  pointers.set(event.pointerId, local(event));
  // Capture on the original target so a tap still activates the face button.
  (event.target as Element).setPointerCapture(event.pointerId);
  if (pointers.size === 2) {
    suppressClick = true;
    panning.value = true;
    if (drag.value) {
      emit("update:modelValue", drag.value.previous);
      drag.value = null;
    }
    return;
  }
  if (
    !props.drawing ||
    !urls.value.has(props.image.id) ||
    failed.value.has(props.image.id) ||
    !event.isPrimary ||
    !photo.value?.naturalWidth
  )
    return;
  event.preventDefault();
  surface.value!.focus({ preventScroll: true });
  drag.value = {
    pointer: event.pointerId,
    start: point(event),
    previous: props.modelValue,
  };
}
function move(event: PointerEvent) {
  const before = pointers.get(event.pointerId);
  if (!before) return;
  const after = local(event);
  if (!drag.value && !panning.value && distance(before, after) < 5) return;
  pointers.set(event.pointerId, after);
  if (drag.value) return draw(drag.value.start, point(event));
  panning.value = true;
  suppressClick = true;
  const other = [...pointers].find(([id]) => id !== event.pointerId)?.[1];
  if (other) {
    const scale = zoom.value * distance(after, other) / Math.max(1, distance(before, other));
    transform(scale, midpoint(before, other), midpoint(after, other));
  } else if (!props.drawing && zoom.value > 1) {
    transform(zoom.value, before, after);
  }
}
function draw([sx, sy]: [number, number], [x, y]: [number, number]) {
  emit(
    "update:modelValue",
    [Math.min(x, sx), Math.min(y, sy), Math.abs(x - sx), Math.abs(y - sy)].join(
      ",",
    ),
  );
}
function finish(event: PointerEvent) {
  if (!pointers.delete(event.pointerId)) return;
  if (!pointers.size) panning.value = false;
  if (drag.value?.pointer !== event.pointerId) return;
  const [x, y] = point(event),
    [sx, sy] = drag.value.start;
  const bounds = photo.value!.getBoundingClientRect();
  // Ignore clicks and tiny accidental drags; keep any previous draft.
  if (
    event.type !== "pointerup" ||
    (Math.abs(x - sx) * bounds.width) / props.image.width < 4 ||
    (Math.abs(y - sy) * bounds.height) / props.image.height < 4
  )
    emit("update:modelValue", drag.value.previous);
  else draw(drag.value.start, [x, y]);
  drag.value = null;
}
function click(event: MouseEvent) {
  if (suppressClick && event.detail) {
    event.preventDefault();
    event.stopPropagation();
  }
}
watch(() => props.drawing, drawing => {
  drag.value = null;
  pointers.clear();
  panning.value = false;
  if (drawing) surface.value?.focus({ preventScroll: true });
}, { flush: "post" });
</script>

<template>
  <div
    ref="surface"
    class="annotated-image face-box-editor"
    :style="{ aspectRatio: `${image.width} / ${image.height}` }"
    :aria-busy="!urls.has(image.id) && !failed.has(image.id)"
    :class="{ disabled, drawing, zoomed: zoom > 1, panning, 'boxes-hidden': boxesHidden }"
    :tabindex="drawing ? 0 : undefined"
    role="group"
    :aria-label="drawing ? '拖拽框选人脸；按 Escape 取消' : '人脸框'"
    :aria-disabled="disabled"
    @wheel="wheel"
    @click.capture="click"
    @pointerdown="start"
    @pointermove="move"
    @pointerup="finish"
    @pointercancel="finish"
    @lostpointercapture="finish"
  >
    <div class="photo-layer" :style="layerStyle">
      <img
        :key="image.id"
        ref="photo"
        :src="!failed.has(image.id) && urls.get(image.id) || `/api/v1/admin/media/${image.id}?thumbnail=true`"
        alt="正在审核的图片"
        :draggable="false"
        @error="urls.has(image.id) && failed.add(image.id)"
      />
      <button
        v-for="(face, index) in image.faces"
        :key="face.id"
        type="button"
        :disabled="drawing || disabled"
        :aria-label="`人脸框 #${index + 1}`"
        :aria-pressed="selectedIds?.includes(face.id)"
        @click="emit('activate', face.id)"
        class="face-box"
        :class="{ ignored: face.ignored, selected: selectedIds?.includes(face.id), hovered: hoveredId === face.id }"
        :style="style(face.box)"
        ><span class="box-number">#{{ index + 1 }}</span></button
      >
      <span v-if="draft" class="face-box draft-box" :style="style(draft)"
        ><span>待保存</span></span
      >
    </div>
    <LoadingOverlay :show="failed.has(image.id) || !urls.has(image.id)" center :error="failed.has(image.id)" :label="failed.has(image.id) ? '图片加载失败' : '正在加载图片…'" />
  </div>
</template>

<style scoped>
.face-box-editor {
  overflow: clip;
  touch-action: pan-y;
  user-select: none;
}
.photo-layer {
  position: absolute;
}
.photo-layer > img {
  display: block;
  width: 100%;
  height: 100%;
}
.face-box-editor.zoomed {
  cursor: grab;
  touch-action: none;
}
.face-box-editor.zoomed.panning,
.face-box-editor.zoomed.panning button {
  cursor: grabbing;
}
.face-box-editor.drawing {
  cursor: crosshair;
  touch-action: none;
}
.face-box-editor.disabled {
  cursor: wait;
}
.boxes-hidden .face-box {
  display: none;
}
button.face-box {
  display: flex;
  align-items: flex-start;
  padding: 0;
  cursor: pointer;
  touch-action: manipulation;
}
button.face-box:disabled, .draft-box {
  pointer-events: none;
}
.draft-box {
  border-style: dashed;
}
.face-box.selected {
  outline: 2px solid white;
  z-index: 1;
}
.face-box.hovered {
  border-color: #ffda47;
  background: rgb(255 218 71 / 24%);
  outline: 2px solid rgb(0 0 0 / 75%);
  z-index: 2;
}
.box-number {
  padding: 0 2px;
}
.face-box.selected .box-number, .face-box.ignored .box-number {
  background: var(--accent);
  color: white;
}
.face-box.ignored {
  border-style: dashed;
}
.draft-box > span {
  display: inline-block;
  padding: 2px 4px;
  color: white;
  background: var(--accent);
  text-shadow: none;
  white-space: nowrap;
}
</style>
