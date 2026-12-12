<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue';
import { NButton } from 'naive-ui';
import { Layers2 } from '@lucide/vue';

defineProps<{ disabled?: boolean }>();
const emit = defineEmits<{ restore: [] }>();
const preview = defineModel<'left' | 'right' | null>({ required: true });
let timer: ReturnType<typeof setTimeout> | undefined;
function reset() {
  clearTimeout(timer);
  preview.value = null;
}
function hold(event: PointerEvent | KeyboardEvent) {
  if (event instanceof PointerEvent) {
    if (!event.isPrimary || event.button !== 0) return;
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  } else if (event.repeat) return;
  clearTimeout(timer);
  preview.value = 'left';
}
function release() {
  if (preview.value !== 'left') return;
  preview.value = 'right';
  timer = setTimeout(() => {
    reset();
    emit('restore');
  }, 1000);
}
watch(preview, side => { if (!side) clearTimeout(timer); });
onMounted(() => window.addEventListener('blur', reset));
onUnmounted(() => { window.removeEventListener('blur', reset); clearTimeout(timer); });
</script>
<template>
  <n-button class="select-none touch-none" :disabled="disabled" title="按住看左图，松开看右图 1 秒" aria-label="按住对比：按住看左图，松开看右图 1 秒"
    @pointerdown="hold" @pointerup="release" @pointercancel="reset" @lostpointercapture="preview === 'left' && reset()" @blur="reset"
    @keydown.space.prevent="hold" @keyup.space.prevent="release" @keydown.enter.prevent="hold" @keyup.enter.prevent="release" @contextmenu.prevent>
    <template #icon><Layers2 aria-hidden="true" /></template>按住对比
  </n-button>
</template>
