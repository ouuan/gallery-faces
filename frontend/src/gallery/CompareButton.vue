<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue';
import { NButton } from 'naive-ui';
import { Layers2 } from '@lucide/vue';

defineProps<{ disabled?: boolean }>();
const emit = defineEmits<{ restore: [] }>();
const preview = defineModel<'left' | 'right' | null>({ required: true });
let timer: ReturnType<typeof setTimeout> | undefined;
let heldByShortcut = false;
function reset() {
  clearTimeout(timer);
  heldByShortcut = false;
  preview.value = null;
}
function startPreview(shortcut: boolean) {
  clearTimeout(timer);
  heldByShortcut = shortcut;
  preview.value = 'left';
}
function hold(event: PointerEvent | KeyboardEvent) {
  if (event instanceof PointerEvent) {
    if (!event.isPrimary || event.button !== 0) return;
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  } else if (event.repeat) return;
  startPreview(false);
}
function release(shortcut = false) {
  if (preview.value !== 'left' || heldByShortcut !== shortcut) return;
  heldByShortcut = false;
  preview.value = 'right';
  timer = setTimeout(() => {
    reset();
    emit('restore');
  }, 1000);
}
function releaseShortcut(event: KeyboardEvent) {
  if (event.key.toLowerCase() === 'c') release(true);
}
function holdShortcut() {
  startPreview(true);
  window.addEventListener('keyup', releaseShortcut);
}
function stopShortcut() { window.removeEventListener('keyup', releaseShortcut); }
watch(preview, side => {
  if (side !== 'left') stopShortcut();
  if (!side) clearTimeout(timer);
});
defineExpose({ holdShortcut });
onMounted(() => window.addEventListener('blur', reset));
onUnmounted(() => { window.removeEventListener('blur', reset); stopShortcut(); clearTimeout(timer); });
</script>
<template>
  <n-button class="select-none touch-none" :disabled="disabled" title="按住看左图，松开看右图 1 秒" aria-label="按住对比：按住看左图，松开看右图 1 秒"
    @pointerdown="hold" @pointerup="release()" @pointercancel="reset" @lostpointercapture="preview === 'left' && reset()" @blur="reset"
    @keydown.space.prevent="hold" @keyup.space.prevent="release()" @keydown.enter.prevent="hold" @keyup.enter.prevent="release()" @contextmenu.prevent>
    <template #icon><Layers2 aria-hidden="true" /></template>按住对比<slot />
  </n-button>
</template>
