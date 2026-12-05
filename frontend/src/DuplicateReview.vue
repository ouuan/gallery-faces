<script setup lang="ts">
import LoadingOverlay from "./LoadingOverlay.vue";
import { useReviewShortcuts } from "./review-shortcuts";
import { computed, ref, watch, onMounted, onUnmounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import { NButton, NDropdown, NModal, NSelect, NAlert, useMessage } from "naive-ui";
import { Copy, ChevronDown, Layers2 } from "@lucide/vue";
import { useConfirm } from "./confirm";
import type { components } from "./schema";
import { api, ApiError, send, platformLabel, dateLabel, type Source } from "./api";
import { useLibrary } from "./store";
import { useReviewImages } from "./use-review-images";
import { useLatestRequest } from "./use-latest-request";
import { duplicateIndex } from './duplicate-cursor';

type CandidateImage = {
  id: number; width: number; height: number; group_id: number;
  people: { name: string }[]; sources: Source[];
};
type Candidate = { a: number; b: number; decision: string; score: number | null; match_type?: 'whole' | 'crop' | 'padding' | null; images: CandidateImage[] };
type Action = components["schemas"]["DuplicateInput"]["action"];
const store = useLibrary(), message = useMessage(), confirm = useConfirm();
const route = useRoute(), router = useRouter();
const scopedImage = computed(() => route.query.image === undefined ? null : String(route.query.image ?? ''));
const scopeGroup = ref<number | null>(null);
const rows = ref<Candidate[]>([]);
const status = computed(() => {
  const query = route.query.decision;
  if (query === undefined) return scopedImage.value === null ? 'pending' : 'all';
  const value = Array.isArray(query) ? query[0] : query;
  return statusOptions.find(option => option.value === value)?.value ?? 'all';
});
function setStatus(value: string) {
  void router.replace({ query: { ...route.query, decision: value }, state: { duplicateCursor: null } });
}
const statusOptions = [
  { value: "all", label: "全部状态" },
  { value: "pending", label: "待审核" }, { value: "auto", label: "自动合并" },
  { value: "merge", label: "人工合并" }, { value: "separate", label: "不是重复／已拆分" },
];
const current = ref(0), saving = ref<Action | null>(null), loading = ref(false), error = ref("");
const menuOpen = ref(false);
const pageSize = 50, page = ref(1), total = ref(0);
const position = computed(() => (page.value - 1) * pageSize + current.value);
const details = ref<CandidateImage | null>(null);
const row = computed(() => rows.value[current.value]);
const blocked = computed(() => !!saving.value || loading.value || !!error.value);
const { urls: imageUrls, failed: failedImages } = useReviewImages(() => row.value?.images.map(image => image.id) ?? []);
const postRelation = computed(() => {
  const [left, right] = row.value?.images ?? [];
  const leftIds = new Set(left?.sources.map(source => source.id));
  if (right?.sources.some(source => source.id != null && leftIds.has(source.id))) return '同一帖子';
  if (!left?.sources.length || !right?.sources.length || leftIds.has(undefined) || right.sources.some(source => source.id == null)) return '帖子未知';
  return '不同帖子';
});
const preview = ref<'left' | 'right' | null>(null);
let previewTimer: ReturnType<typeof setTimeout> | undefined;
function resetPreview() {
  clearTimeout(previewTimer);
  preview.value = null;
}
function holdPreview(event: PointerEvent | KeyboardEvent) {
  if (event instanceof PointerEvent) {
    if (!event.isPrimary || event.button !== 0) return;
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  } else if (event.repeat) return;
  clearTimeout(previewTimer);
  preview.value = 'left';
}
function releasePreview() {
  if (preview.value !== 'left') return;
  preview.value = 'right';
  previewTimer = setTimeout(resetPreview, 3000);
}
watch([row, blocked, details, menuOpen], resetPreview);
onMounted(() => window.addEventListener('blur', resetPreview));
onUnmounted(() => { window.removeEventListener('blur', resetPreview); resetPreview(); });
const people = (image: CandidateImage) => image.people.map(p => p.name).join("、") || "未知人物";
function publishers(image: CandidateImage) {
  return [...new Map(image.sources.map(source => [
    `${source.platform}:${source.author?.toLowerCase() || store.publisherName(source)}`,
    `${platformLabel(source.platform)} · ${store.publisherName(source)}`,
  ])).values()];
}
let request = 0;
const listRequest = useLatestRequest();
let successors: Candidate[] | null = null;
let targetPage = 1, targetIndex = 0;
let restorePair: number[] | undefined;
function rememberPosition() {
  if (route.path !== '/admin/duplicates') return;
  const pair = row.value;
  history.replaceState({ ...history.state, duplicateCursor: { path: route.fullPath, page: page.value,
    index: current.value, pair: pair ? [pair.a, pair.b] : undefined } }, '');
}
async function load() {
  const signal = listRequest.start();
  const id = ++request;
  loading.value = true;
  error.value = "";
  const query = new URLSearchParams({ page: String(targetPage), page_size: String(pageSize) });
  if (status.value !== 'all') query.set('decision', status.value);
  if (scopedImage.value !== null) query.set("image_id", scopedImage.value);
  restorePair?.forEach(value => query.append('pair', String(value)));
  try {
    const response = await api<Candidate[] | { items: Candidate[]; page: number; total: number; scope_group_id?: number | null }>(`/admin/duplicates?${query}`, { signal });
    if (id !== request) return;
    const result = Array.isArray(response) ? response : response.items;
    scopeGroup.value = Array.isArray(response) ? null : response.scope_group_id ?? null;
    page.value = Array.isArray(response) ? 1 : response.page;
    total.value = Array.isArray(response) ? result.length : response.total;
    const fallback = page.value < targetPage ? result.length - 1 : targetIndex;
    current.value = duplicateIndex(result, successors, fallback, restorePair);
    restorePair = undefined;
    const advancePage = successors?.length === 0 && result[current.value]?.a === row.value?.a &&
      result[current.value]?.b === row.value?.b && current.value === result.length - 1 && position.value + 1 < total.value;
    rows.value = result;
    successors = null;
    targetPage = page.value;
    rememberPosition();
    if (advancePage) { targetPage++; targetIndex = 0; await load(); }
  } catch (e) {
    if (id === request) {
      if (scopedImage.value !== null && e instanceof ApiError && [404, 409].includes(e.status)) rows.value = [];
      error.value = `${successors ? "已保存，列表刷新失败：" : "加载失败："}${(e as Error).message}`;
    }
  } finally {
    if (id === request) loading.value = false;
  }
}
watch(() => route.fullPath, () => {
  if (route.path !== '/admin/duplicates') return;
  const cursor = history.state?.duplicateCursor;
  const saved = cursor?.path === route.fullPath ? cursor : null;
  successors = null;
  targetPage = saved?.page ?? 1;
  targetIndex = saved?.index ?? 0;
  restorePair = saved?.pair;
  rows.value = [];
  void load();
}, { immediate: true });
onUnmounted(() => { request++; });
function moveGroup(index: number) {
  if (blocked.value) return;
  const destination = (page.value - 1) * pageSize + index;
  if (destination < 0 || destination >= total.value) return;
  if (index >= 0 && index < rows.value.length) { current.value = index; rememberPosition(); }
  else {
    targetPage = Math.floor(destination / pageSize) + 1;
    targetIndex = destination % pageSize;
    void load();
  }
}
useReviewShortcuts({
  arrowleft: { run: () => moveGroup(current.value - 1), enabled: () => position.value > 0 },
  arrowright: { run: () => moveGroup(current.value + 1), enabled: () => position.value < total.value - 1 },
  m: { run: () => decide("merge") },
  x: { run: () => decide("separate") },
}, () => !!row.value && !blocked.value && !details.value && !menuOpen.value);
async function decide(action: Action) {
  if (blocked.value || !row.value) return;
  saving.value = action;
  const { a, b } = row.value;
  try {
    if (action === "delete_a" || action === "delete_b" || action === "delete_both") {
      const targets = action === "delete_a" ? `左图 #${a}` : action === "delete_b" ? `右图 #${b}` : `左图 #${a} 和右图 #${b}`;
      if (!await confirm(`将${targets}移入回收站？不影响其他图片或重复分组。将清理本地图片文件，保留缩略图和审核记录；恢复时需要重新取得原文件。`)) return;
    }
    const path = route.fullPath;
    const result = await send("/admin/duplicates", { a, b, action });
    if (route.fullPath !== path) return;
    successors = rows.value.slice(current.value + 1);
    targetIndex = current.value;
    if (result.affected_groups) {
      const affected = new Set<number>(result.affected_groups);
      const safe = rows.value.filter(pair => (pair.a !== a || pair.b !== b) && pair.images.length === 2 &&
        pair.images.every(image => !affected.has(image.group_id)));
      if (safe.length) {
        total.value -= rows.value.length - safe.length;
        current.value = duplicateIndex(safe, successors, Math.min(targetIndex, safe.length - 1));
        rows.value = safe;
        successors = null;
        rememberPosition();
        return;
      }
      targetPage = 1;
      targetIndex = 0;
    }
    await load();
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    saving.value = null;
  }
}
</script>

<template>
  <div class="duplicate-toolbar">
    <div v-if="scopedImage !== null" class="duplicate-scope"><strong>图片 #{{ scopedImage }} 及同组版本</strong>
      <n-button text :disabled="!!saving" @click="router.replace('/admin/duplicates')">清除范围</n-button>
    </div>
    <div class="duplicate-filter"><label for="duplicate-status">审核状态</label>
    <n-select id="duplicate-status" :value="status" @update:value="setStatus" :disabled="!!saving" :options="statusOptions" :input-props="{ 'aria-label': '审核状态' }" />
  </div>
    <nav v-if="row" class="duplicate-navigation" aria-label="候选组切换">
      <n-button :disabled="blocked || position === 0" @click="moveGroup(current - 1)" aria-label="上一组" aria-keyshortcuts="ArrowLeft">上一组<kbd class="shortcut-key" aria-hidden="true">←</kbd></n-button>
      <span aria-live="polite">第 {{ position + 1 }} / {{ total }} 组</span>
      <n-button :disabled="blocked || position >= total - 1" @click="moveGroup(current + 1)" aria-label="下一组" aria-keyshortcuts="ArrowRight">下一组<kbd class="shortcut-key" aria-hidden="true">→</kbd></n-button>
    </nav>
  </div>
  <n-alert v-if="error" type="error">{{ error }} <n-button @click="load()">重试加载</n-button></n-alert>
  <div class="duplicate-content loading-region" :aria-busy="loading">
  <LoadingOverlay :show="loading" label="正在加载候选…" />
  <div v-if="!row && !error" :style="{ visibility: loading ? 'hidden' : undefined }" class="duplicates-empty">
    <Copy :size="40" /><h2>{{ scopedImage === null ? '当前状态下暂无重复图片候选' : status !== 'all' ? '当前状态下没有与此图相关的判断' : '此图及同组版本暂无重复判断' }}</h2>
    <n-button v-if="scopedImage !== null && status !== 'all'" @click="setStatus('all')">查看此图全部状态</n-button>
    <p v-if="scopedImage === null">导入图片后自动检测相同文件和尺寸、压缩变体</p>
  </div>
  <article v-if="row" class="duplicate-review" aria-label="重复图片审核">
    <div class="duplicate-heading">
      <div class="duplicate-summary"><h3>
        <router-link :to="{ path: '/admin/review', query: { state: 'image', image: row.a } }">#{{ row.a }}</router-link>
        <span> 与 </span>
        <router-link :to="{ path: '/admin/review', query: { state: 'image', image: row.b } }">#{{ row.b }}</router-link>
      </h3><strong>{{ postRelation }}</strong>
        <span class="muted">{{ statusOptions.find(option => option.value === row.decision)?.label || row.decision }} · {{ row.match_type === 'padding' ? '纯色补边 · 重叠区域' : row.match_type === 'crop' ? '局部匹配 · 重叠区域' : '整图' }} SSIM {{ row.score?.toFixed(3) ?? '—' }}</span>
      </div>
      <n-button class="compare-button" :disabled="blocked || row.images.length !== 2" title="按住看左图，松开看右图 3 秒" aria-label="按住对比：按住看左图，松开看右图 3 秒"
        @pointerdown="holdPreview" @pointerup="releasePreview" @pointercancel="resetPreview" @lostpointercapture="preview === 'left' && resetPreview()" @blur="resetPreview"
        @keydown.space.prevent="holdPreview" @keyup.space.prevent="releasePreview" @keydown.enter.prevent="holdPreview" @keyup.enter.prevent="releasePreview" @contextmenu.prevent>
        <template #icon><Layers2 aria-hidden="true" /></template>按住对比
      </n-button>
    </div>
    <div class="duplicate-pair" :class="{ comparing: preview }">
      <section v-for="(image, index) in row.images" :key="image.id" class="duplicate-photo" :style="{ '--column': index + 1 }" :aria-label="`图片 #${image.id}`">
        <div v-show="!preview || (preview === 'left') === (index === 0)" class="duplicate-image loading-region" :aria-busy="!imageUrls.has(image.id) && !failedImages.has(image.id)">
          <LoadingOverlay :show="!imageUrls.has(image.id) || failedImages.has(image.id)" center :error="failedImages.has(image.id)" :label="failedImages.has(image.id) ? '图片加载失败' : '正在加载图片…'" />
          <img :key="image.id" :style="{ maxWidth: preview ? undefined : `${image.width}px`, maxHeight: preview ? undefined : `${image.height}px`, objectFit: preview || !imageUrls.has(image.id) || failedImages.has(image.id) ? 'contain' : undefined }" :src="!failedImages.has(image.id) && imageUrls.get(image.id) || `/api/v1/admin/media/${image.id}?thumbnail=true`" :alt="`重复图片候选 #${image.id}`" @error="imageUrls.has(image.id) && failedImages.add(image.id)" />
          <span v-if="preview" class="preview-side">{{ index === 0 ? '左图' : '右图' }} #{{ image.id }}</span>
        </div>
        <div class="duplicate-caption">
          <p class="photo-facts"><b>{{ index === 0 ? '左图' : '右图' }}</b>
            <span v-if="scopedImage !== null && (image.group_id === scopeGroup || String(image.id) === scopedImage)" class="scope-label">{{ String(image.id) === scopedImage ? '当前图片' : '同组版本' }}</span>
            <span>{{ image.width }} × {{ image.height }}</span></p>
          <p class="duplicate-people">{{ people(image) }}</p>
          <div class="duplicate-publishers"><p v-for="publisher in publishers(image)" :key="publisher">{{ publisher }}</p><p v-if="!image.sources.length">暂无来源</p></div>
          <n-button :aria-label="`查看图片 #${image.id} 详情`" @click="details = image">查看详情</n-button>
        </div>
      </section>
    </div>
    <div class="duplicate-actions">
      <n-button class="stable-loading-button" type="primary" :disabled="blocked" :loading="saving === 'merge'" aria-label="合并为一组" aria-keyshortcuts="m" @click="decide('merge')">合并为一组<kbd class="shortcut-key" aria-hidden="true">M</kbd></n-button>
      <n-button :disabled="blocked" :aria-label="row.images[0]?.group_id === row.images[1]?.group_id ? '拆分图片' : '不是重复'" aria-keyshortcuts="x" @click="decide('separate')">{{ row.images[0]?.group_id === row.images[1]?.group_id ? '拆分图片' : '不是重复' }}<kbd class="shortcut-key" aria-hidden="true">X</kbd></n-button>
      <n-dropdown v-model:show="menuOpen" trigger="click" placement="top-end" :options="[
        { key: 'delete_a', label: `仅左图 #${row.a}` }, { key: 'delete_b', label: `仅右图 #${row.b}` },
        { key: 'delete_both', label: '两张都删' },
      ]" @select="decide">
        <n-button :disabled="blocked" aria-haspopup="menu" :aria-expanded="menuOpen">移入回收站<ChevronDown :size="14" aria-hidden="true" /></n-button>
      </n-dropdown>
    </div>
  </article>
  </div>
  <n-modal :show="!!details" @update:show="!$event && (details = null)" preset="card" role="dialog" aria-modal="true" :title="`图片 #${details?.id} 详情`" class="duplicate-details-dialog" :bordered="false">
    <template v-if="details">
      <p>{{ details.width }} × {{ details.height }}</p>
      <h3>人物</h3><p>{{ people(details) }}</p>
      <h3>来源</h3>
      <p v-if="!details.sources.length" class="muted">暂无来源</p>
      <p v-for="source in details.sources" :key="source.id">
        <a :href="source.url" target="_blank" rel="noopener noreferrer">{{ platformLabel(source.platform) }} · {{ store.publisherName(source) }} · {{ dateLabel(source.published_at) }}</a>
      </p>
      <p class="hint">拆分后的图片不会再次自动合并</p>
    </template>
  </n-modal>
</template>

<style scoped>
.duplicate-content { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.duplicate-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 24px; }
.duplicate-scope { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; font-size: 13px; }
.scope-label { color: var(--accent); }
.photo-facts { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 6px; }
.photo-facts > * { white-space: nowrap; }
.duplicate-summary h3 a { text-decoration: underline; text-underline-offset: 3px; }
.duplicate-filter { flex: 1 1 240px; min-width: 0; max-width: 480px; display: flex; align-items: center; gap: 12px; }
.duplicate-filter label { flex-shrink: 0; }
.duplicate-filter .n-select { max-width: 560px; }
.duplicate-publishers { max-height: 4.8em; overflow-y: auto; overflow-wrap: anywhere; }
.duplicate-review { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 12px; }
.duplicate-navigation, .duplicate-heading, .duplicate-actions { display: flex; align-items: center; gap: 12px; flex-shrink: 0; }
.duplicate-navigation { justify-content: space-between; font-variant-numeric: tabular-nums; }
.duplicate-actions { flex-wrap: wrap; }
.duplicate-actions > :last-child { margin-left: auto; }
.duplicate-heading { justify-content: space-between; border-top: 1px solid var(--line); padding-top: 8px; font-size: 13px; }
.duplicate-summary { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 12px; font-variant-numeric: tabular-nums; }
.compare-button { user-select: none; touch-action: none; }
.duplicate-pair { flex: 1; min-height: 0; display: grid; grid-template: minmax(0, 1fr) auto / repeat(2, minmax(0, 1fr)); gap: 8px 16px; }
.duplicate-photo { display: contents; }
.duplicate-image { grid-column: var(--column); grid-row: 1; min-height: 0; min-width: 0; display: flex; align-items: center; justify-content: center; background: var(--panel); }
.comparing .duplicate-image { grid-column: 1 / -1; }
.preview-side { position: absolute; top: 8px; left: 8px; background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: 4px; padding: 2px 8px; font-size: 13px; }
.duplicate-image img { display: block; width: 100%; height: 100%; object-fit: scale-down; }
.duplicate-caption { grid-column: var(--column); grid-row: 2; min-width: 0; font-size: 13px; }
.duplicate-people { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.duplicate-caption .n-button { margin-top: 4px; }
.duplicates-empty { flex: 1; min-height: 0; display: flex; flex-direction: column; justify-content: center; align-items: center; gap: 8px; text-align: center; }
@media (max-width: 640px), (max-height: 600px) {
  .duplicate-review { gap: 8px; }
  .duplicate-pair { column-gap: 12px; }
}
@media (max-width: 640px) {
  .duplicate-filter, .duplicate-navigation { flex-basis: 100%; max-width: none; }
  .duplicate-summary .muted { flex-basis: 100%; }
}
@media (max-height: 600px) and (min-width: 641px) {
  .duplicate-review { display: grid; grid-template: auto minmax(0, 1fr) / minmax(0, 1fr) minmax(280px, 38%); gap: 8px 16px; }
  .duplicate-heading { grid-area: 1 / 2; padding: 0; border: none; align-items: flex-start; gap: 4px; }
  .duplicate-summary .muted { flex-basis: 100%; }
  .duplicate-pair { grid-area: 1 / 1 / 3; gap: 4px 8px; }
  .duplicate-caption { display: flex; align-items: center; justify-content: space-between; gap: 4px; }
  .duplicate-actions { grid-area: 2 / 2; align-content: flex-start; gap: 4px; }
  .duplicate-actions > :last-child { margin: 0; }
  .duplicate-actions .shortcut-key { display: none; }
  .duplicate-caption .n-button { margin: 0; }
  .duplicate-caption .duplicate-people, .duplicate-caption .duplicate-publishers { display: none; }
}
</style>
<style>
.duplicate-details-dialog { width: min(560px, calc(100vw - 32px)); max-height: calc(100dvh - 32px); overflow-y: auto; overflow-wrap: anywhere; }
.duplicate-details-dialog h3 { margin: 16px 0 8px; }
.duplicate-details-dialog p + p { margin-top: 8px; }
</style>
