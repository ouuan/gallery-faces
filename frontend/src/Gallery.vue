<script setup lang="ts">
import LoadingOverlay from "./LoadingOverlay.vue";
import { ref, watch, computed, onMounted, onUnmounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  NAlert,
  NButton,
  NSelect,
  NDrawer,
  NDrawerContent,
} from "naive-ui";
import {
  SlidersHorizontal,
  Images,
  Download,
  Check,
} from "@lucide/vue";
import { useLibrary } from "./store";
import { usePageTitle } from "./page-title";
import { api, type Photo } from "./api";
import SocialTime from './SocialTime.vue';
import { feedHref, hasFilters, clearFilters, emptyFilter, fromQuery, toQuery, type Filter } from "./filters";
import Filters from "./Filters.vue";
import DetailDialogs from "./DetailDialogs.vue";
import { detailEntryState } from './detail-navigation';
import { useMasonry } from "./use-masonry";
const store = useLibrary(),
  route = useRoute(),
  router = useRouter();
const postOpen = computed(() => route.name === 'gallery-post');
usePageTitle(() => postOpen.value ? '帖子详情' : '照片库');
const filter = computed(() => fromQuery(route.query)),
  draft = ref(emptyFilter()),
  drawer = ref(false),
  layout = ref(localStorage.getItem("layout") || "masonry");
const photos = ref<Photo[]>([]),
  total = ref<number | null>(null),
  cursor = ref<string | null>(null),
  loading = ref(false),
  error = ref("");
const relationScope = computed((): Record<string, string> => typeof route.query.required === 'string' && route.query.required
  ? { required: route.query.required, ...(route.query.required_exact === 'true' ? { required_exact: 'true' } : {}) } : {});
const galleryQuery = computed(() => ({ ...toQuery(filter.value), ...relationScope.value }));
const scopeNames = computed(() => relationScope.value.required?.split(',').map(id => store.people.find(person => person.id === Number(id))?.name ?? id).join('、'));
const alternate = (document.getElementById('gallery-rss') as HTMLLinkElement | null) ?? document.createElement('link');
Object.assign(alternate, { id: 'gallery-rss', rel: 'alternate', type: 'application/rss+xml', title: '订阅图库 RSS' });
watch([postOpen, () => feedHref(filter.value)], ([open, href]) => {
  if (open) alternate.remove();
  else { alternate.href = href; document.head.append(alternate); }
}, { immediate: true });
onUnmounted(() => alternate.remove());
const selecting = ref(false),
  downloadSelection = ref(new Set<number>()),
  preparingDownload = ref(false),
  slowPreparation = ref(false),
  downloadError = ref(""),
  downloadNotice = ref("");
const allLoadedSelected = computed(() => photos.value.length > 0 && photos.value.every(photo => downloadSelection.value.has(photo.id)));
let downloadController: AbortController | null = null;
function cancelPreparation() {
  downloadController?.abort();
  downloadController = null;
  preparingDownload.value = false;
  slowPreparation.value = false;
}
function stopSelecting() {
  cancelPreparation();
  selecting.value = false;
  downloadSelection.value.clear();
  downloadError.value = "";
  downloadNotice.value = "";
}
function togglePhoto(photo: Photo) {
  if (preparingDownload.value) return;
  if (downloadSelection.value.has(photo.id)) downloadSelection.value.delete(photo.id);
  else downloadSelection.value.add(photo.id);
  downloadError.value = "";
  downloadNotice.value = "";
}
function toggleAllLoaded() {
  if (allLoadedSelected.value) downloadSelection.value.clear();
  else photos.value.forEach(photo => downloadSelection.value.add(photo.id));
  downloadError.value = "";
  downloadNotice.value = "";
}
async function downloadSelected() {
  if (preparingDownload.value || !downloadSelection.value.size || downloadSelection.value.size > 200) return;
  const controller = new AbortController();
  downloadController = controller;
  preparingDownload.value = true;
  const timer = setTimeout(() => {
    if (!controller.signal.aborted) slowPreparation.value = true;
  }, 1000);
  downloadError.value = "";
  downloadNotice.value = "";
  try {
    const result = await api<{ download_url: string; display_count: number; thumbnail_count: number }>("/gallery/downloads", {
      method: "POST",
      body: JSON.stringify({ group_ids: [...downloadSelection.value] }),
      signal: controller.signal,
    });
    if (controller.signal.aborted) return;
    // Let the browser stream to disk instead of buffering the ZIP in a Blob.
    const link = document.createElement("a");
    link.href = result.download_url;
    link.download = "";
    document.body.append(link);
    link.click();
    link.remove();
    const substitutes = [];
    if (result.display_count) substitutes.push(`${result.display_count} 张未能取得原文件，使用预览图`);
    if (result.thumbnail_count) substitutes.push(`${result.thumbnail_count} 张仅有缩略图`);
    downloadNotice.value = substitutes.length ? `已发起下载；准备时有 ${substitutes.join('，')}` : "已发起下载，可在浏览器中查看进度";
  } catch (e) {
    if (!controller.signal.aborted) downloadError.value = (e as Error).message;
  } finally {
    clearTimeout(timer);
    if (downloadController === controller) {
      slowPreparation.value = false;
      preparingDownload.value = false;
      downloadController = null;
    }
  }
}
const photoGrid = ref<HTMLElement | null>(null);
useMasonry(photoGrid, () => layout.value === "masonry", () => photos.value);
let requestVersion = 0;
const photoDialogPresent = ref(false);
let galleryController: AbortController | null = null;
async function load(more = false) {
  if (more && (loading.value || !cursor.value)) return;
  galleryController?.abort();
  galleryController = new AbortController();
  const version = ++requestVersion;
  if (!more) total.value = null;
  loading.value = true;
  error.value = "";
  try {
    const q = new URLSearchParams(galleryQuery.value);
    if (more && cursor.value) {
      q.set("cursor", cursor.value);
      q.set("include_total", "false");
    }
    const result = await api<{ items: Photo[]; next_cursor: string | null; total: number | null }>(
      "/gallery?" + q,
      { signal: galleryController.signal },
    );
    if (version !== requestVersion) return;
    photos.value = more ? [...photos.value, ...result.items] : result.items;
    cursor.value = result.next_cursor;
    if (result.total != null) total.value = result.total;
  } catch (e) {
    if (version === requestVersion) error.value = (e as Error).message;
  } finally {
    if (version === requestVersion) loading.value = false;
  }
}
function openFilters() {
  draft.value = JSON.parse(JSON.stringify(filter.value));
  drawer.value = true;
}
function apply(f: Filter, keepScope = true) {
  router.push({ query: { ...toQuery(f), ...(keepScope ? relationScope.value : {}) } });
}
function applyAndCloseFilters() {
  if (!drawer.value) return;
  apply(draft.value);
  drawer.value = false;
}
function open(photo: Photo) {
  router.push({
    state: detailEntryState(route),
    query: {
      ...route.query,
      photo: photo.id,
      source: undefined,
    },
  });
}
function keys(event: KeyboardEvent) {
  if (postOpen.value) return;
  if (event.key === "Escape" && selecting.value && !drawer.value && !route.query.photo) {
    stopSelecting();
  }
}
watch(
  () => JSON.stringify(galleryQuery.value),
  () => { stopSelecting(); load(); },
  { immediate: true },
);
watch(layout, (v) => localStorage.setItem("layout", v));
onMounted(() => {
  store.load().catch((e) => (error.value = e.message));
  window.addEventListener("keydown", keys);
});
onUnmounted(() => {
  window.removeEventListener("keydown", keys);
  requestVersion++;
  galleryController?.abort();
  downloadController?.abort();
});
</script>
<template>
  <main class="gallery-shell">
    <aside class="desktop-filters">
      <Filters
        :model-value="filter"
        @update:model-value="apply"
        @clear="apply(clearFilters(filter), false)"
      />
    </aside>
    <div class="gallery-content loading-region" :aria-busy="loading">
      <LoadingOverlay :show="loading && !cursor" label="正在加载照片" />
      <div class="gallery-toolbar">
        <div class="gallery-heading">
          <h1>照片库</h1>
          <p v-if="scopeNames">{{ relationScope.required_exact ? '仅限同框' : '必须入镜' }}：{{ scopeNames }} <button class="text-button" @click="apply(filter, false)">移除</button></p>
          <p class="muted">
            {{
              total == null
                ? "按人物、发布者和日期浏览"
                : `共 ${total} 张照片${cursor ? `，已展示 ${photos.length} 张` : ""}`
            }}
          </p>
        </div>
        <div class="toolbar-actions">
          <div class="gallery-buttons">
            <n-button v-if="!selecting" class="gallery-download" aria-label="下载" title="下载"
              :disabled="!photos.length || loading" @click="selecting = true">
              <Download :size="18" aria-hidden="true" />
              <span class="gallery-download-label">下载</span>
            </n-button>
            <n-button class="mobile-filter" @click="openFilters"
              ><template #icon><SlidersHorizontal /></template>筛选</n-button
            >
          </div>
          <div class="gallery-view-controls">
            <n-select
              aria-label="排序"
              :value="filter.sort"
              :options="[
                { label: '最新发布', value: 'newest' },
                { label: '最早发布', value: 'oldest' },
              ]"
              @update:value="apply({ ...filter, sort: $event })"
            /><n-select
              aria-label="布局"
              v-model:value="layout"
              :options="[
                { label: '等高排列', value: 'justified' },
                { label: '瀑布流', value: 'masonry' },
                { label: '方格', value: 'square' },
              ]"
            />
          </div>
        </div>
      </div>
      <section v-if="selecting" class="gallery-selection" aria-label="批量下载">
        <div class="selection-summary">
          <strong role="status">已选 {{ downloadSelection.size }} 张</strong>
          <span class="hint">每次最多 200 张</span>
        </div>
        <div class="selection-actions">
          <n-button :disabled="loading || preparingDownload || !photos.length" @click="toggleAllLoaded">
            {{ allLoadedSelected ? '取消全选' : '全选已加载' }}
          </n-button>
          <n-button type="primary" :loading="preparingDownload"
            :disabled="!downloadSelection.size || downloadSelection.size > 200" @click="downloadSelected">
            {{ slowPreparation ? '正在准备 ZIP…' : '下载 ZIP' }}
          </n-button>
          <n-button v-if="preparingDownload" @click="cancelPreparation">取消等待</n-button>
          <n-button v-else @click="stopSelecting">取消</n-button>
        </div>
        <n-alert v-if="downloadError" type="error" title="无法下载" class="selection-feedback">
          {{ downloadError }}
        </n-alert>
        <p v-else-if="downloadNotice" class="hint selection-feedback" role="status">{{ downloadNotice }}</p>
      </section>
      <n-alert v-if="error" type="error" title="无法加载照片"
        >{{ error }}
        <button class="text-button" @click="load()">重试</button></n-alert
      >
      <div v-if="!photos.length && !error" :style="{ visibility: loading ? 'hidden' : undefined }" class="empty-state">
        <Images :size="48" :stroke-width="1" />
        <h2>这里还没有照片</h2>
        <p>调整筛选条件，或在管理工作台导入第一批照片</p>
        <n-button v-if="hasFilters(filter) || scopeNames" @click="apply(clearFilters(filter), false)">清空筛选</n-button
        ><router-link to="/admin/import">前往导入</router-link>
      </div>
      <div ref="photoGrid" class="photo-grid" :class="layout">
        <button
          v-for="photo in photos"
          :key="photo.id"
          class="photo-card"
          :class="{ 'photo-selected': selecting && downloadSelection.has(photo.id) }"
          :style="{ '--ratio': photo.width / photo.height }"
          @click="selecting ? togglePhoto(photo) : open(photo)"
          :aria-pressed="selecting ? downloadSelection.has(photo.id) : undefined"
          :aria-disabled="selecting && preparingDownload || undefined"
          :aria-label="`${selecting ? '选择' : '查看'} ${photo.people.map((p) => p.name).join('、') || '未知人物'} 的照片`"
        >
          <span class="photo-preview">
          <img
            :src="photo.thumbnail_url"
            :width="photo.width"
            :height="photo.height"
            alt=""
            loading="lazy"
          />
          <span v-if="selecting" class="photo-selection-mark" aria-hidden="true">
            <Check v-if="downloadSelection.has(photo.id)" :size="20" />
          </span>
          </span><span class="photo-meta"
            ><strong>{{
              photo.people.map((p) => p.name).join(" · ") || "未知人物"
            }}</strong
            ><span
              >{{ store.publisherName(photo.matched_source) }} ·
              <SocialTime :value="photo.matched_source.published_at" in-card :disabled="photoDialogPresent || postOpen || drawer" /></span
            ><span v-if="photo.source_count > 1"
              >{{ photo.source_count }} 个来源</span
            ></span
          >
        </button>
      </div>
      <div class="load-more" role="status" aria-live="polite">
        <n-button class="stable-loading-button"
          v-if="cursor" :loading="loading"
          @click="load(true)"
          >加载更多</n-button
        >
      </div>
    </div>
  </main>
  <n-drawer
    :show="drawer"
    placement="left"
    width="min(340px, 100vw)"
    aria-label="筛选照片"
    @update:show="!$event && applyAndCloseFilters()"
    ><n-drawer-content
      ><Filters v-model="draft" contained @clear="draft = clearFilters(draft)" /><template
        #footer
        ><n-button
          type="primary"
          block
          @click="applyAndCloseFilters"
          >应用筛选</n-button
        ></template
      ></n-drawer-content
    ></n-drawer
  >
  <DetailDialogs :photos="photos" :query="galleryQuery" @present="photoDialogPresent = $event" />
  <router-view />
</template>
