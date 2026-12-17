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
function start(event: PointerEvent) {
  if (
    !props.drawing ||
    props.disabled ||
    !urls.value.has(props.image.id) ||
    failed.value.has(props.image.id) ||
    drag.value ||
    !event.isPrimary ||
    event.button !== 0 ||
    !photo.value?.naturalWidth
  )
    return;
  event.preventDefault();
  surface.value!.focus({ preventScroll: true });
  surface.value!.setPointerCapture(event.pointerId);
  drag.value = {
    pointer: event.pointerId,
    start: point(event),
    previous: props.modelValue,
  };
}
function move(event: PointerEvent) {
  if (drag.value?.pointer !== event.pointerId) return;
  const [x, y] = point(event),
    [sx, sy] = drag.value.start;
  emit(
    "update:modelValue",
    [Math.min(x, sx), Math.min(y, sy), Math.abs(x - sx), Math.abs(y - sy)].join(
      ",",
    ),
  );
}
function release() {
  const pointer = drag.value?.pointer;
  drag.value = null;
  if (pointer !== undefined && surface.value?.hasPointerCapture(pointer))
    surface.value.releasePointerCapture(pointer);
}
function finish(event: PointerEvent) {
  if (drag.value?.pointer !== event.pointerId) return;
  const [x, y] = point(event),
    [sx, sy] = drag.value.start;
  const bounds = photo.value!.getBoundingClientRect();
  // Ignore clicks and tiny accidental drags; keep any previous draft.
  if (
    (Math.abs(x - sx) * bounds.width) / props.image.width < 4 ||
    (Math.abs(y - sy) * bounds.height) / props.image.height < 4
  )
    emit("update:modelValue", drag.value.previous);
  else move(event);
  release();
}
function cancelDrag(event: PointerEvent) {
  if (drag.value?.pointer !== event.pointerId) return;
  emit("update:modelValue", drag.value.previous);
  release();
}
watch(() => props.drawing, drawing => {
  if (drawing) surface.value?.focus({ preventScroll: true });
  else release();
}, { flush: "post" });
</script>

<template>
  <div
    ref="surface"
    class="annotated-image face-box-editor"
    :style="{ aspectRatio: `${image.width} / ${image.height}` }"
    :aria-busy="!urls.has(image.id) && !failed.has(image.id)"
    :class="{ disabled, drawing, 'boxes-hidden': boxesHidden }"
    :tabindex="drawing ? 0 : undefined"
    role="group"
    :aria-label="drawing ? '拖拽框选人脸；按 Escape 取消' : '人脸框'"
    :aria-disabled="disabled"
    @pointerdown="start"
    @pointermove="move"
    @pointerup="finish"
    @pointercancel="cancelDrag"
    @lostpointercapture="cancelDrag"
  >
    <img
      :key="image.id"
      ref="photo"
      :src="!failed.has(image.id) && urls.get(image.id) || `/api/v1/admin/media/${image.id}?thumbnail=true`"
      alt="正在审核的图片"
      :draggable="false"
      @error="urls.has(image.id) && failed.add(image.id)"
    />
    <LoadingOverlay :show="failed.has(image.id) || !urls.has(image.id)" center :error="failed.has(image.id)" :label="failed.has(image.id) ? '图片加载失败' : '正在加载图片…'" />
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
</template>

<style scoped>
.face-box-editor {
  user-select: none;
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
