<script setup lang="ts" generic="Member extends { id: number; width: number; height: number; thumbnail_url: string }">
import { computed, nextTick, useTemplateRef, watch } from 'vue';
import { comparisonGeometry, type Matrix } from './comparison-geometry';
import LoadingOverlay from '../shared/LoadingOverlay.vue';

const props = defineProps<{ alignment?: Matrix | null; images: Member[]; urls: Map<number, string>; failed: Set<number>; preview: 'left' | 'right' | null; label: string }>();
const geometry = computed(() => props.preview ? comparisonGeometry(props.images, props.alignment) : null);
const emit = defineEmits<{ failedImage: [id: number] }>();
const pair = useTemplateRef('pair');
let animations: Animation[] = [];
watch(() => props.preview, side => {
  if (side) {
    animations.forEach(animation => animation.cancel());
    animations = [];
  }
});

async function animateReturn() {
  const root = pair.value;
  if (!root || props.preview !== 'right' || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const mirror = geometry.value?.mirror;
  // Both layers keep their held-preview geometry until the two-column layout is restored.
  const starts = Array.from(root.querySelectorAll('.duplicate-image'), (panel, index) => {
    const { width, height } = props.images[index];
    const aligned = panel.querySelector('image')?.getScreenCTM();
    if (aligned) return DOMMatrix.fromMatrix(aligned).translate(width / 2, height / 2).scale(width, height);
    const img = panel.querySelector('img')!;
    const frame = img.getBoundingClientRect();
    const w = img.naturalWidth || width, h = img.naturalHeight || height;
    const scale = Math.min(frame.width / w, frame.height / h);
    return new DOMMatrix().translate(frame.x + frame.width / 2, frame.y + frame.height / 2).scale(w * scale, h * scale);
  });

  await nextTick();
  if (root !== pair.value || props.preview) return;
  root.querySelectorAll<HTMLImageElement>('.duplicate-image img').forEach((img, index) => {
    const box = img.getBoundingClientRect();
    const width = img.naturalWidth || props.images[index].width;
    const height = img.naturalHeight || props.images[index].height;
    const fit = Math.min(box.width / width, box.height / height, getComputedStyle(img).objectFit === 'scale-down' ? 1 : Infinity);
    if (!fit) return;
    const start = starts[index];
    const dx = start.e - (box.x + box.width / 2), dy = start.f - (box.y + box.height / 2);
    const shape = new DOMMatrix([start.a, start.b, start.c, start.d, 0, 0]).scale(1 / (width * fit), 1 / (height * fit));
    let from = shape.toString(), to = 'matrix(1, 0, 0, 1, 0, 0)';
    if (index === 1 && mirror) {
      // Factor the reflection out of the affine transform so it turns through depth.
      const horizontal = mirror === 'horizontal';
      const rotation = horizontal ? 'rotateY' : 'rotateX';
      const perspective = `perspective(${2 * Math.max(box.width, box.height)}px)`;
      from = `${shape.scale(horizontal ? -1 : 1, horizontal ? 1 : -1)} ${perspective} ${rotation}(180deg)`;
      to += ` ${perspective} ${rotation}(0deg)`;
    }
    animations.push(img.animate([
      { translate: `${dx}px ${dy}px`, transform: from, zIndex: index + 1 },
      { translate: '0px 0px', transform: to, zIndex: index + 1 },
    ], { duration: 560, easing: 'cubic-bezier(.28, .72, .25, 1)' }));
  });
}
defineExpose({ animateReturn });
</script>
<template>
  <div ref="pair" class="duplicate-pair" :class="{ comparing: preview }">
    <section v-for="(image, index) in images" :key="index" class="contents" :style="{ '--column': index + 1 }" :aria-label="`图片 #${image.id}`">
      <div class="duplicate-image loading-region" :class="{ invisible: preview && (preview === 'left') !== (index === 0) }" :aria-busy="!urls.has(image.id) && !failed.has(image.id)">
        <LoadingOverlay :show="!urls.has(image.id) || failed.has(image.id)" center :error="failed.has(image.id)" :label="failed.has(image.id) ? '图片加载失败' : '正在加载图片…'" />
        <svg v-if="geometry" class="aligned-view" :viewBox="geometry.viewBox" role="img" :aria-label="`${label} #${image.id}`">
          <image :key="image.id" :width="image.width" :height="image.height" preserveAspectRatio="none"
            :transform="index === 1 ? geometry.transform : undefined" :href="!failed.has(image.id) && urls.get(image.id) || image.thumbnail_url"
            @error="urls.has(image.id) && !failed.has(image.id) && emit('failedImage', image.id)" />
        </svg>
        <img v-else :key="image.id" :src="!failed.has(image.id) && urls.get(image.id) || image.thumbnail_url" :alt="`${label} #${image.id}`"
          :style="{ maxWidth: preview ? undefined : `${image.width}px`, maxHeight: preview ? undefined : `${image.height}px`, objectFit: preview || !urls.has(image.id) || failed.has(image.id) ? 'contain' : undefined }"
          @error="urls.has(image.id) && emit('failedImage', image.id)" />
        <span v-if="preview" class="preview-side">
          <span v-if="geometry && (geometry.mirror || geometry.degrees)" class="alignment-label">
            右图<template v-if="geometry.mirror">{{ geometry.mirror === 'horizontal' ? '水平镜像' : '垂直镜像' }}</template><template v-if="geometry.degrees"> {{ geometry.degrees > 0 ? '↻' : '↺' }} {{ Math.abs(geometry.degrees).toFixed(1) }}°</template>
          </span>
          <span>{{ index === 0 ? '左图' : '右图' }}<slot name="preview-label" :image="image" :index="index"> #{{ image.id }}</slot></span>
        </span>
      </div>
      <div v-show="!preview" class="duplicate-caption"><slot :image="image" :index="index" /></div>
    </section>
  </div>
</template>
<style scoped>
.duplicate-pair { flex: 1; min-height: 0; display: grid; grid-template: minmax(0, 1fr) / repeat(2, minmax(0, 1fr)); gap: 8px 16px; isolation: isolate; }
.duplicate-image { grid-column: var(--column); grid-row: 1; min-height: 0; min-width: 0; display: flex; align-items: center; justify-content: center; background: var(--comparison-ground, var(--panel)); }
.comparing .duplicate-image { grid-column: 1 / -1; }
.preview-side { position: absolute; top: 8px; left: 8px; background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: 4px; padding: 2px 8px; font-size: 13px; }
.aligned-view { width: 100%; height: 100%; }
.preview-side { display: inline-flex; align-items: center; gap: 4px; }
.duplicate-image img { @apply block w-full h-full object-scale-down; }
.duplicate-caption { grid-column: var(--column); grid-row: 2; min-width: 0; font-size: 13px; }
@media (width < theme('breakpoint.sm')), (height <= theme('verticalBreakpoint.compact')) { .duplicate-pair { column-gap: 8px; } }
</style>
