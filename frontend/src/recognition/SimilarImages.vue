<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from 'vue';
import { useRoute } from 'vue-router';
import { NButton, NModal } from 'naive-ui';
import { ChevronLeft, ChevronRight, X } from '@lucide/vue';
import type { components } from '../api/schema';
import CompareButton from '../gallery/CompareButton.vue';
import ComparisonPair from '../gallery/ComparisonPair.vue';
import ComparisonSources from '../gallery/ComparisonSources.vue';
import DetailDialogs from '../gallery/DetailDialogs.vue';
import { detailEntryState } from '../gallery/detail-navigation';
import { useImageDownloads } from '../review/use-review-images';

const props = defineProps<{
  photo: string;
  size: [number, number];
  matches: components['schemas']['RecognitionDuplicate'][];
}>();
const emit = defineEmits<{ close: [] }>();
const route = useRoute();
const index = ref(0);
const current = computed(() => props.matches[index.value]);
const pair = useTemplateRef('pair');
const preview = ref<'left' | 'right' | null>(null);
watch(index, () => { preview.value = null; });

// ComparisonPair interprets the matrix from the lower ID to the higher one.
const uploadId = 0;
const images = computed(() => [
  { id: uploadId, width: props.size[0], height: props.size[1], thumbnail_url: props.photo },
  { ...current.value, id: current.value.image_id },
]);
const { urls, failed } = useImageDownloads(() => [{ id: current.value.image_id, url: current.value.image_url }]);
const pairUrls = computed(() => new Map(urls.value).set(uploadId, props.photo));
function postLink(key: string) {
  return { query: { ...route.query, post: key }, state: detailEntryState(route) };
}
function step(delta: number) {
  index.value = (index.value + delta + props.matches.length) % props.matches.length;
}
</script>

<template>
  <n-modal :show="true" @update:show="!$event && emit('close')">
    <div class="lightbox similar" role="dialog" aria-modal="true" aria-labelledby="similar-heading"
      @keydown.left.prevent="step(-1)" @keydown.right.prevent="step(1)">
      <header>
        <h2 id="similar-heading">相似图片对比</h2>
        <span class="score">SSIM {{ current.ssim.toFixed(3) }}</span>
        <CompareButton v-model="preview" @restore="pair?.animateReturn()" />
        <n-button quaternary circle aria-label="关闭对比" @click="emit('close')"><X :size="20" /></n-button>
      </header>
      <ComparisonPair ref="pair" :images="images" :urls="pairUrls" :failed="failed" :preview="preview"
        :alignment="current.alignment" label="相似图片对比" @failed-image="failed.add($event)">
        <template #preview-label="{ index: side }">
          · {{ side ? '图库图片' : '上传图片' }}<template v-if="side"> · {{ index + 1 }} / {{ matches.length }}</template>
        </template>
        <template #default="{ image, index: side }">
          <div class="caption">
            <strong>{{ side ? '图库图片' : '上传图片' }}</strong>
            <span>{{ image.width }} × {{ image.height }}</span>
          </div>
          <ComparisonSources v-if="side" :key="current.image_id" :sources="current.sources" :post-link="postLink" />
          <div v-else-if="matches.length > 1" class="navigation" role="group" aria-label="切换相似图片">
            <n-button quaternary circle aria-label="上一张" @click="step(-1)"><ChevronLeft :size="20" /></n-button>
            <span aria-live="polite">{{ index + 1 }} / {{ matches.length }}</span>
            <n-button quaternary circle aria-label="下一张" @click="step(1)"><ChevronRight :size="20" /></n-button>
          </div>
        </template>
      </ComparisonPair>
    </div>
  </n-modal>
  <DetailDialogs v-if="route.query.photo || route.query.post" />
</template>

<style scoped>
.similar { padding: 0 clamp(12px, 2vw, 24px) max(8px, env(safe-area-inset-bottom)); }
header, .navigation, .caption { @apply flex items-center tabular-nums; }
header { @apply gap-2 py-2; }
h2 { margin: 0; font-size: 18px; }
.score { margin-inline-end: auto; font-size: 13px; white-space: nowrap; }
.n-button { @apply min-h-11 min-w-11; }
.caption { @apply flex-wrap gap-x-2 min-h-6; }
.caption strong { font-size: 15px; }
.caption span, .score { color: var(--muted); }
.navigation { flex-wrap: wrap; }
.comparison-sources :deep(a) { @apply min-h-11 content-center; }
@media (width < 400px) {
  header { gap: 4px; }
  h2 { font-size: 16px; }
}
@media (width < 360px) {
  h2 { @apply sr-only; }
}
</style>
