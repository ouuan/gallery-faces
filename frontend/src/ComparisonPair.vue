<script setup lang="ts" generic="Member extends { id: number; width: number; height: number; thumbnail_url: string }">
import LoadingOverlay from './LoadingOverlay.vue';

defineProps<{ images: Member[]; urls: Map<number, string>; failed: Set<number>; preview: 'left' | 'right' | null; label: string }>();
const emit = defineEmits<{ failedImage: [id: number] }>();
</script>
<template>
  <div class="duplicate-pair" :class="{ comparing: preview }">
    <section v-for="(image, index) in images" :key="index" class="duplicate-photo" :style="{ '--column': index + 1 }" :aria-label="`图片 #${image.id}`">
      <div v-show="!preview || (preview === 'left') === (index === 0)" class="duplicate-image loading-region" :aria-busy="!urls.has(image.id) && !failed.has(image.id)">
        <LoadingOverlay :show="!urls.has(image.id) || failed.has(image.id)" center :error="failed.has(image.id)" :label="failed.has(image.id) ? '图片加载失败' : '正在加载图片…'" />
        <img :key="image.id" :src="!failed.has(image.id) && urls.get(image.id) || image.thumbnail_url" :alt="`${label} #${image.id}`"
          :style="{ maxWidth: preview ? undefined : `${image.width}px`, maxHeight: preview ? undefined : `${image.height}px`, objectFit: preview || !urls.has(image.id) || failed.has(image.id) ? 'contain' : undefined }"
          @error="urls.has(image.id) && emit('failedImage', image.id)" />
        <span v-if="preview" class="preview-side">{{ index === 0 ? '左图' : '右图' }}<slot name="preview-label" :image="image" :index="index"> #{{ image.id }}</slot></span>
      </div>
      <div class="duplicate-caption"><slot :image="image" :index="index" /></div>
    </section>
  </div>
</template>
<style scoped>
.duplicate-pair { flex: 1; min-height: 0; display: grid; grid-template: minmax(0, 1fr) auto / repeat(2, minmax(0, 1fr)); gap: 8px 16px; }
.duplicate-photo { display: contents; }
.duplicate-image { grid-column: var(--column); grid-row: 1; min-height: 0; min-width: 0; display: flex; align-items: center; justify-content: center; background: var(--comparison-ground, var(--panel)); }
.comparing .duplicate-image { grid-column: 1 / -1; }
.preview-side { position: absolute; top: 8px; left: 8px; background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: 4px; padding: 2px 8px; font-size: 13px; }
.duplicate-image img { display: block; width: 100%; height: 100%; object-fit: scale-down; }
.duplicate-caption { grid-column: var(--column); grid-row: 2; min-width: 0; font-size: 13px; }
@media (max-width: 640px), (max-height: 600px) { .duplicate-pair { column-gap: 8px; } }
</style>
