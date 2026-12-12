<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from 'vue';
import { NButton, NModal } from 'naive-ui';
import { ChevronLeft, ChevronRight, X } from '@lucide/vue';
import type { DetailSource, Photo, PhotoMember } from '../api/api';
import CompareButton from './CompareButton.vue';
import ComparisonPair from './ComparisonPair.vue';
import ComparisonSources from './ComparisonSources.vue';
import PostDetail from '../posts/PostDetail.vue';
import DetailBack from './DetailBack.vue';
import { useDetailNavigation } from './detail-navigation';

const props = defineProps<{ images: PhotoMember[]; alignments?: Photo['alignments']; count: number; sources: DetailSource[]; urls: Map<number, string>; failed: Set<number> }>();
const indices = defineModel<[number, number]>({ required: true });
const { closeAll } = useDetailNavigation();
const emit = defineEmits<{ close: []; failedImage: [id: number] }>();
const pair = useTemplateRef('pair');
const preview = ref<'left' | 'right' | null>(null), postKey = ref<string | null>(null);
const byImage = computed(() => {
  const grouped = new Map<number, DetailSource[]>();
  for (const source of props.sources) for (const { image_id } of source.images ?? []) {
    if (!grouped.has(image_id)) grouped.set(image_id, []);
    grouped.get(image_id)!.push(source);
  }
  return grouped;
});
const alignment = computed(() => {
  const [left, right] = props.images;
  return left && right && props.alignments?.find(pair =>
    pair.a === Math.min(left.id, right.id) && pair.b === Math.max(left.id, right.id))?.matrix;
});
const sideName = (side: number) => side === 0 ? '左图' : '右图';
function step(side: number, delta: number) {
  const next: [number, number] = [...indices.value];
  do { next[side] = (next[side] + delta + props.count) % props.count; } while (next[side] === next[1 - side]);
  indices.value = next;
}
watch([indices, postKey], () => { preview.value = null; });
</script>
<template>
  <n-modal :show="true" @update:show="!$event && emit('close')">
    <div class="lightbox version-dialog" role="dialog" aria-modal="true" aria-labelledby="version-heading">
      <header class="version-tools">
        <DetailBack @click="emit('close')" />
        <h2 id="version-heading">来源图片对比</h2>
        <CompareButton v-model="preview" @restore="pair?.animateReturn()" />
        <n-button quaternary circle aria-label="关闭全部弹窗" title="关闭全部弹窗" @click="closeAll"><X :size="20" /></n-button>
      </header>
      <ComparisonPair ref="pair" :alignment="alignment" :images="images" :urls="urls" :failed="failed" :preview="preview" label="来源图片" @failed-image="emit('failedImage', $event)">
        <template #preview-label="{ index }"> · {{ indices[index] + 1 }}/{{ count }}</template>
        <template #default="{ image, index }">
          <div class="version-caption">
            <div class="version-facts">
              <strong>{{ sideName(index) }}</strong>
              <span class="text-muted tabular-nums whitespace-nowrap">{{ image.width }} × {{ image.height }}</span>
            </div>
            <div v-if="count > 2" class="version-stepper" role="group" :aria-label="`切换${sideName(index)}版本`">
              <n-button quaternary :aria-label="`${sideName(index)}上一个版本`" @click="step(index, -1)"><ChevronLeft :size="18" /></n-button>
              <span aria-live="polite">{{ indices[index] + 1 }}/{{ count }}</span>
              <n-button quaternary :aria-label="`${sideName(index)}下一个版本`" @click="step(index, 1)"><ChevronRight :size="18" /></n-button>
            </div>
          </div>
          <ComparisonSources :key="image.id" :sources="byImage.get(image.id) ?? []" @open="postKey = $event" />
        </template>
      </ComparisonPair>
    </div>
  </n-modal>
  <PostDetail v-if="postKey" :post-key="postKey" :on-dismiss="() => postKey = null" @open-picture="emit('close')" />
</template>
<style scoped>
.version-dialog { --comparison-ground: var(--bg); padding: 0 clamp(10px, 2vw, 24px) max(12px, env(safe-area-inset-bottom)); }
.version-tools, .version-caption, .version-stepper { @apply flex items-center; }
.version-tools { @apply gap-2 py-2.5; }
.version-tools h2 { margin: 0 auto 0 0; font-size: 18px; }
.version-tools .n-button { @apply min-h-11 min-w-11; }
.version-caption { @apply flex-wrap gap-y-0 gap-x-1; }
.version-facts { flex: 1 1 0; display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 6px; }
.version-caption strong { font-size: 15px; }
.version-stepper { @apply ms-auto tabular-nums; }
.version-stepper .n-button { @apply w-11 h-11 p-0; }
.comparison-sources { margin-top: 4px; }
@media (max-height: 500px) and (orientation: landscape) {
  .version-dialog { width: 100%; height: 100dvh; border-radius: 0; padding: 0 max(12px, env(safe-area-inset-right)) max(8px, env(safe-area-inset-bottom)) max(12px, env(safe-area-inset-left)); }
  .version-tools { padding-block: max(4px, env(safe-area-inset-top)) 4px; }
}
</style>
