<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NAlert, NButton, NModal, useMessage } from 'naive-ui';
import { ChevronLeft, ChevronRight, Download, X, ZoomIn, ZoomOut } from '@lucide/vue';
import { api, type Photo } from '../api/api';
import { useLatestRequest } from '../shared/use-latest-request';
import { useLibrary } from '../shared/store';
import { useImageDownloads } from '../review/use-review-images';
import PhotoSidebar from './PhotoSidebar.vue';
import DetailBack from './DetailBack.vue';
import { useDetailNavigation } from './detail-navigation';
import LoadingOverlay from '../shared/LoadingOverlay.vue';
const VersionComparison = defineAsyncComponent(() => import('./VersionComparison.vue'));
const PostDetail = defineAsyncComponent(() => import('../posts/PostDetail.vue'));
const props = defineProps<{ photos?: Photo[]; query?: Record<string, string> }>();
const emit = defineEmits<{ present: [value: boolean] }>();
const route = useRoute(), router = useRouter();
const postKey = computed(() => !props.photos && typeof route.query.post === 'string' ? route.query.post : '');
const selectedId = computed(() => route.name !== 'gallery-post' && !postKey.value && Number(route.query.photo) || null);
const detail = ref<Photo | null>(null), detailError = ref(''), zoom = ref(1);
const authenticated = ref(false);
const latest = useLatestRequest();
const library = useLibrary(), message = useMessage();
const viewport = ref<HTMLElement | null>(null), photoImage = ref<HTMLImageElement | null>(null);
const drag = ref<{ pointer: number; x: number; y: number; left: number; top: number } | null>(null);

async function zoomTo(value: number, point?: MouseEvent) {
  const frame = viewport.value, image = photoImage.value;
  const scale = Math.max(1, Math.min(3, value));
  if (!frame || !image || scale === zoom.value) return;
  const before = image.getBoundingClientRect(), bounds = frame.getBoundingClientRect();
  if (!before.width || !before.height) return;
  const x = point?.clientX ?? bounds.left + bounds.width / 2;
  const y = point?.clientY ?? bounds.top + bounds.height / 2;
  const fractionX = (x - before.left) / before.width, fractionY = (y - before.top) / before.height;
  zoom.value = scale;
  await nextTick();
  if (frame !== viewport.value || zoom.value !== scale) return;
  const after = image.getBoundingClientRect();
  frame.scrollBy(after.left + fractionX * after.width - x, after.top + fractionY * after.height - y);
}
function wheelZoom(event: WheelEvent) {
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? viewport.value!.clientHeight : 1;
  zoomTo(zoom.value * Math.exp(-event.deltaY * unit * 0.002), event);
}
let mouseDown = false, zoomedOnFirstClick = false;
function clickPhoto(event: MouseEvent) {
  if (event.detail !== 1) return;
  zoomedOnFirstClick = mouseDown && zoom.value === 1 && event.target === photoImage.value;
  if (zoomedOnFirstClick) zoomTo(2, event);
}
function pointerDown(event: PointerEvent) {
  mouseDown = event.pointerType === 'mouse';
  const frame = viewport.value;
  if (!frame || !mouseDown || event.button !== 0 || zoom.value <= 1) return;
  frame.setPointerCapture(event.pointerId);
  drag.value = { pointer: event.pointerId, x: event.clientX, y: event.clientY, left: frame.scrollLeft, top: frame.scrollTop };
}
function pan(event: PointerEvent) {
  const start = drag.value;
  if (start?.pointer === event.pointerId) viewport.value?.scrollTo(start.left + start.x - event.clientX, start.top + start.y - event.clientY);
}
const versionIndices = ref<[number, number] | null>(null);
const members = computed(() => detail.value?.members ?? []);
const pair = computed(() => versionIndices.value?.map(index => members.value[index]) ?? []);
function compareVersions(imageId?: number) {
  if (members.value.length < 2) return;
  const first = Math.max(0, members.value.findIndex(member => member.id === detail.value?.image_id));
  const second = imageId === undefined ? (first + 1) % members.value.length : members.value.findIndex(member => member.id === imageId);
  if (second >= 0 && second !== first) versionIndices.value = [first, second];
}
const { urls: detailImageUrls, failed: failedDetailImages } = useImageDownloads(() =>
  versionIndices.value ? pair.value.map(image => ({ id: image.id, url: image.image_url })) :
  selectedId.value && detail.value?.id === selectedId.value && detail.value.image_url
    ? [{ id: detail.value.image_id, url: detail.value.image_url }] : [],
);
const { back, closeAll } = useDetailNavigation();
async function loadDetail() {
  const signal = latest.start();
  detailError.value = "";
  detail.value = null;
  zoom.value = 1;
  drag.value = null;
  if (!selectedId.value) return;
  try {
    const result = await api<Photo>(
      `/gallery/${selectedId.value}`, { signal },
    );
    if (!signal.aborted) detail.value = result;
  } catch (cause) {
    if (!signal.aborted) detailError.value = (cause as Error).message;
  }
}
const index = computed(() =>
  props.photos?.findIndex((p) => p.id === selectedId.value) ?? -1,
);
function move(delta: number) {
  const photo = props.photos?.[index.value + delta];
  if (photo)
    router.replace({
      query: {
        ...route.query,
        photo: photo.id,
        source: undefined,
      },
    });
}
function keys(event: KeyboardEvent) {
  if (!props.photos || versionIndices.value) return;
  if (
    !selectedId.value ||
    ["INPUT", "TEXTAREA"].includes((event.target as HTMLElement).tagName)
  )
    return;
  if (event.key === "ArrowLeft") move(-1);
  if (event.key === "ArrowRight") move(1);
}
let contextRequested = false;
watch(selectedId, id => {
  versionIndices.value = null;
  if (id) emit('present', true);
  if (id && !contextRequested) {
    contextRequested = true;
    void library.load().catch(cause => message.error(cause.message));
    void api<{ admin: boolean }>("/session").then(session => { authenticated.value = session.admin; }).catch(() => {});
  }
  loadDetail();
}, {
  immediate: true,
});
onMounted(() => {
  if (props.photos) window.addEventListener("keydown", keys);
});
onUnmounted(() => {
  window.removeEventListener("keydown", keys);
});
</script>
<template>
  <n-modal
    :show="!!selectedId"
    @after-leave="emit('present', false)"
    @update:show="!$event && back()"
    :auto-focus="true"
    ><div
      class="lightbox"
      role="dialog"
      aria-modal="true"
      aria-label="照片详情"
    >
      <div class="lightbox-tools">
        <DetailBack @click="back" />
        <div v-if="photos" class="lightbox-tool-group" role="group" aria-label="切换图片">
          <n-button quaternary circle aria-label="上一张" :disabled="index <= 0" @click="move(-1)">
            <ChevronLeft />
          </n-button>
          <n-button
            quaternary circle
            aria-label="下一张"
            :disabled="index < 0 || index >= photos.length - 1"
            @click="move(1)"
          ><ChevronRight /></n-button>
        </div>
        <div class="lightbox-tool-group" role="group" aria-label="图片操作">
          <n-button quaternary circle aria-label="缩小" :disabled="zoom <= 1" @click="zoomTo(zoom - 0.25)">
            <ZoomOut />
          </n-button>
          <n-button quaternary circle aria-label="放大" :disabled="!detail || zoom >= 3" @click="zoomTo(zoom + 0.25)">
            <ZoomIn />
          </n-button>
          <n-button tag="a" quaternary circle
            v-if="detail"
            :href="detail.download_url"
            aria-label="下载图片"
          ><Download /></n-button>
        </div>
        <n-button quaternary circle class="close-detail" aria-label="关闭全部弹窗" title="关闭全部弹窗" @click="closeAll"><X /></n-button>
      </div>
      <n-alert v-if="detailError" type="error"
        >{{ detailError }}<n-button @click="loadDetail">重试</n-button></n-alert
      >
      <div v-else-if="detail" class="detail-body">
        <div ref="viewport" class="detail-image loading-region" :class="{ zoomed: zoom > 1, dragging: drag }"
          :aria-busy="!detailImageUrls.has(detail.image_id) && !failedDetailImages.has(detail.image_id)"
          @wheel.prevent="wheelZoom" @click="clickPhoto"
          @dblclick="!zoomedOnFirstClick && ($event.target === photoImage || zoom > 1) && zoomTo(zoom > 1 ? 1 : 2, $event)"
          @pointerdown="pointerDown" @pointermove="pan" @lostpointercapture="drag = null">
          <img
            ref="photoImage"
            :key="detail.image_id"
            :src="!failedDetailImages.has(detail.image_id) && detailImageUrls.get(detail.image_id) || detail.thumbnail_url"
            :style="{
              width: `calc(min(${detail.width}px, 100cqw, ${100 * detail.width / detail.height}cqh) * ${zoom})`,
              aspectRatio: `${detail.width} / ${detail.height}`,
            }"
            alt="当前照片"
            draggable="false"
            @error="detailImageUrls.has(detail.image_id) && failedDetailImages.add(detail.image_id)"
          />
          <LoadingOverlay :show="failedDetailImages.has(detail.image_id) || !detailImageUrls.has(detail.image_id)" center :error="failedDetailImages.has(detail.image_id)" :label="failedDetailImages.has(detail.image_id) ? '图片加载失败' : '正在加载图片…'" />
        </div>
        <PhotoSidebar :detail="detail" :authenticated="authenticated" :query="query ?? {}" :inline-post="!photos" :compare-version="compareVersions"
          @changed="detail.pending_feedback_count = (detail.pending_feedback_count || 0) + 1" />
      </div>
      <div v-else class="detail-loading loading-region" aria-busy="true"><LoadingOverlay show center label="正在加载照片详情" /></div></div
  ></n-modal>
  <VersionComparison v-if="versionIndices && detail" v-model="versionIndices" :images="pair" :alignments="detail.alignments" :count="members.length" :sources="detail.sources ?? []"
    :urls="detailImageUrls" :failed="failedDetailImages" @failed-image="failedDetailImages.add($event)" @close="versionIndices = null" />
  <PostDetail v-if="postKey" :post-key="postKey" inline />
</template>

<style scoped>
.lightbox-tools {
  --tool-gap: 8px;
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: var(--tool-gap);
  padding: 12px;
  border-bottom: 1px solid var(--line);
}
.lightbox-tool-group {
  display: flex;
  gap: var(--tool-gap);
}
.lightbox-tools :deep(.n-button) {
  @apply w-11 min-w-11 p-0 shrink-0;
}
.close-detail {
  margin-left: auto;
}
.detail-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  flex: 1;
  min-height: 0;
}
.detail-image {
  touch-action: manipulation;
  container-type: size;
  background: var(--bg);
  overflow: auto;
  scrollbar-width: none;
  user-select: none;
  display: flex;
  align-items: safe center;
  justify-content: safe center;
}
.detail-image img { @apply max-w-none shrink-0 object-contain; cursor: zoom-in; }
.detail-image.zoomed,
.detail-image.zoomed img { cursor: grab; }
.detail-image.dragging,
.detail-image.dragging img { cursor: grabbing; }
@screen lt-lg {
  .detail-body {
    grid-template-columns: minmax(0, 1fr) 280px;
  }
}
@screen lt-md {
  .detail-body {
    @apply block overflow-auto;
  }
  .detail-image {
    height: 55dvh;
  }
  .lightbox-tools {
    --tool-gap: 4px;
    padding: max(8px, env(safe-area-inset-top)) max(8px, env(safe-area-inset-right)) 8px max(8px, env(safe-area-inset-left));
  }
  .lightbox-tools:has([aria-label="切换图片"]) {
    --tool-gap: clamp(0px, calc((100vw - 316px) / 6), 4px);
    padding-left: max(4px, env(safe-area-inset-left));
    padding-right: max(4px, env(safe-area-inset-right));
  }
}
.detail-loading { @apply flex-1 min-h-0; }
</style>
