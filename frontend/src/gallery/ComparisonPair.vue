<script setup lang="ts" generic="Member extends { id: number; width: number; height: number; thumbnail_url: string }">
import { computed } from 'vue';
import { comparisonGeometry, type Matrix } from './comparison-geometry';
import LoadingOverlay from '../shared/LoadingOverlay.vue';

const props = defineProps<{ alignment?: Matrix | null; images: Member[]; urls: Map<number, string>; failed: Set<number>; preview: 'left' | 'right' | null; label: string }>();
const geometry = computed(() => props.preview ? comparisonGeometry(props.images, props.alignment) : null);
const arc = computed(() => {
  const angle = geometry.value?.degrees ?? 0;
  const rad = angle * Math.PI / 180;
  return `M 28 16 A 12 12 0 0 ${angle > 0 ? 1 : 0} ${16 + 12 * Math.cos(rad)} ${16 + 12 * Math.sin(rad)}`;
});
const emit = defineEmits<{ failedImage: [id: number] }>();
</script>
<template>
  <div class="duplicate-pair" :class="{ comparing: preview }">
    <section v-for="(image, index) in images" :key="index" class="contents" :style="{ '--column': index + 1 }" :aria-label="`图片 #${image.id}`">
      <div v-show="!preview || (preview === 'left') === (index === 0)" class="duplicate-image loading-region" :aria-busy="!urls.has(image.id) && !failed.has(image.id)">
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
            <svg v-if="geometry.degrees" width="30" height="30" viewBox="0 0 32 32" aria-hidden="true">
              <path d="M 16 16 H 31" stroke="currentColor" stroke-dasharray="2 2" />
              <path :d="arc" fill="none" stroke="currentColor" />
              <g :transform="`rotate(${geometry.degrees} 16 16)`">
                <path d="M 16 16 H 30" stroke="currentColor" />
                <path :d="geometry.degrees > 0 ? 'M25 13 L28 17 L31 13' : 'M25 19 L28 15 L31 19'" fill="none" stroke="currentColor" />
              </g>
            </svg>
            右图{{ geometry.mirror }}<template v-if="geometry.degrees"> {{ geometry.degrees > 0 ? '↻' : '↺' }} {{ Math.abs(geometry.degrees).toFixed(1) }}°</template>
          </span>
          <span>{{ index === 0 ? '左图' : '右图' }}<slot name="preview-label" :image="image" :index="index"> #{{ image.id }}</slot></span>
        </span>
      </div>
      <div v-show="!preview" class="duplicate-caption"><slot :image="image" :index="index" /></div>
    </section>
  </div>
</template>
<style scoped>
.duplicate-pair { flex: 1; min-height: 0; display: grid; grid-template: minmax(0, 1fr) / repeat(2, minmax(0, 1fr)); gap: 8px 16px; }
.duplicate-image { grid-column: var(--column); grid-row: 1; min-height: 0; min-width: 0; display: flex; align-items: center; justify-content: center; background: var(--comparison-ground, var(--panel)); }
.comparing .duplicate-image { grid-column: 1 / -1; }
.preview-side { position: absolute; top: 8px; left: 8px; background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: 4px; padding: 2px 8px; font-size: 13px; }
.aligned-view { width: 100%; height: 100%; }
.preview-side, .alignment-label { display: inline-flex; align-items: center; gap: 4px; }
.duplicate-image img { @apply block w-full h-full object-scale-down; }
.duplicate-caption { grid-column: var(--column); grid-row: 2; min-width: 0; font-size: 13px; }
@media (width < theme('breakpoint.sm')), (height <= theme('verticalBreakpoint.compact')) { .duplicate-pair { column-gap: 8px; } }
</style>
