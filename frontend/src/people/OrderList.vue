<script setup lang="ts" generic="T extends { id: number; name: string }">
import { nextTick, onBeforeUnmount, ref } from "vue";
import { ArrowDown, ArrowUp, GripVertical } from "@lucide/vue";

const items = defineModel<T[]>({ required: true });
const props = defineProps<{ disabled: boolean }>();
const list = ref<HTMLElement>();
const dragging = ref<number>();
const target = ref<number>();
const distance = ref(0);
const announcement = ref("");
let frame = 0;
let pointerY = 0;
let grabOffset = 0;
let slots: { top: number; height: number }[] = [];

// Measure before Vue moves the keyed rows, including any motion still in progress.
function animateChange(active: number) {
  if (!list.value || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const rows = Array.from(list.value.children);
  const before = rows.map(row => row.getBoundingClientRect().top);
  for (const row of rows) row.getAnimations().forEach(animation => animation.cancel());
  nextTick(() => {
    const offsets = rows.map((row, i) => before[i] - row.getBoundingClientRect().top);
    rows.forEach((row, i) => {
      if (Math.abs(offsets[i]) < 0.5) return;
      row.animate({
        transform: [`translateY(${offsets[i]}px)`, "none"],
        ...(i === active && {
          backgroundColor: ["var(--selection)", "var(--bg)"],
          zIndex: [1, 1],
        }),
      }, { duration: 200, easing: "cubic-bezier(0.2, 0.8, 0.25, 1)" });
    });
  });
}

function move(from: number, to: number, focus = false) {
  if (props.disabled || from === to || to < 0 || to >= items.value.length) return;
  const updated = items.value.slice();
  const [item] = updated.splice(from, 1);
  updated.splice(to, 0, item);
  items.value = updated;
  if (focus) animateChange(from);
  announcement.value = `${item.name} 已移至第 ${to + 1} 位`;
  if (focus) nextTick(() => {
    const row = list.value?.children[to];
    const button = row?.querySelector<HTMLButtonElement>(to < from ? ".up:enabled" : ".down:enabled")
      ?? row?.querySelector<HTMLButtonElement>("button:enabled");
    button?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: "nearest" });
  });
}

function shift(index: number) {
  const from = dragging.value, to = target.value;
  if (from === undefined || to === undefined) return;
  if (index === from) return `translateY(${distance.value}px)`;
  if (index > from && index <= to) return `translateY(-${slots[from].height}px)`;
  if (index < from && index >= to) return `translateY(${slots[from].height}px)`;
}

function locate() {
  const from = dragging.value;
  if (!list.value || from === undefined) return;
  // Use the original slots so the animated rows cannot move their own hit areas.
  const row = slots[from];
  const top = pointerY - list.value.getBoundingClientRect().top - grabOffset;
  distance.value = Math.max(0, Math.min(top, list.value.offsetHeight - row.height)) - row.top;
  const edge = top < row.top ? top : top + row.height;
  const index = slots.findIndex(slot => edge < slot.top + slot.height / 2);
  const before = index < 0 ? slots.length : index;
  target.value = before > from ? before - 1 : before;
}

function scroll() {
  const delta = pointerY < 60 ? -12 : pointerY > window.innerHeight - 60 ? 12 : 0;
  if (delta) {
    window.scrollBy(0, delta);
    locate();
  }
  frame = requestAnimationFrame(scroll);
}

function start(event: PointerEvent, index: number) {
  if (!list.value || props.disabled || !event.isPrimary || event.button !== 0 || items.value.length < 2) return;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  const rows = Array.from(list.value.children) as HTMLElement[];
  grabOffset = event.clientY - rows[index].getBoundingClientRect().top;
  rows.forEach(row => row.getAnimations().forEach(animation => animation.cancel()));
  slots = rows.map(row => ({ top: row.offsetTop, height: row.offsetHeight }));
  dragging.value = target.value = index;
  pointerY = event.clientY;
  frame = requestAnimationFrame(scroll);
}

function drag(event: PointerEvent) {
  if (dragging.value === undefined || !event.isPrimary) return;
  pointerY = event.clientY;
  locate();
}

function reset() {
  if (dragging.value === undefined) return;
  animateChange(dragging.value);
  cancelAnimationFrame(frame);
  distance.value = 0;
  dragging.value = target.value = undefined;
}

function drop(event: PointerEvent) {
  drag(event);
  if (dragging.value !== undefined && target.value !== undefined) move(dragging.value, target.value);
  reset();
}
onBeforeUnmount(() => cancelAnimationFrame(frame));
</script>

<template>
  <div ref="list" class="order-list" :class="{ sorting: dragging !== undefined }">
    <div v-for="(item, index) in items" :key="item.id" class="order-row"
      :class="{ dragging: dragging === index }"
      :style="{ transform: shift(index) }">
      <span class="grip" aria-hidden="true" title="拖动排序" :class="{ inactive: disabled || items.length < 2 }"
        @pointerdown.prevent="start($event, index)" @pointermove="drag" @pointerup="drop"
        @lostpointercapture="reset" @pointercancel="reset">
        <GripVertical :size="19" />
      </span>
      <slot :item="item" />
      <button type="button" class="up" title="上移" :aria-label="`上移 ${item.name}`"
        :disabled="disabled || index === 0" @click="move(index, index - 1, true)"><ArrowUp :size="18" /></button>
      <button type="button" class="down" title="下移" :aria-label="`下移 ${item.name}`"
        :disabled="disabled || index === items.length - 1" @click="move(index, index + 1, true)"><ArrowDown :size="18" /></button>
    </div>
  </div>
  <span class="sr-only" role="status">{{ announcement }}</span>
</template>

<style scoped>
.order-row { position: relative; display: flex; align-items: center; min-height: 56px; overflow-wrap: anywhere; }
.order-row + .order-row { border-top: 1px solid var(--line); }
.order-list { position: relative; }
.sorting .order-row:not(.dragging) { transition: transform 160ms cubic-bezier(0.2, 0.8, 0.25, 1); }
.order-row.dragging {
  z-index: 1;
  background: var(--selection);
  box-shadow: 0 4px 12px rgb(0 0 0 / 14%);
}
.grip, button {
  display: grid;
  place-items: center;
  flex: 0 0 44px;
  height: 44px;
  border: 0;
  background: transparent;
  color: var(--muted);
}
.grip { cursor: grab; touch-action: none; user-select: none; }
.dragging .grip { cursor: grabbing; }
button:enabled:hover, .grip:not(.inactive):hover { color: var(--accent); background: var(--selection); }
button:disabled, .inactive { opacity: 0.35; cursor: default; }
</style>
