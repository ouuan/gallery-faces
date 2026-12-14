<script setup lang="ts">
import LoadingOverlay from "../shared/LoadingOverlay.vue";
import { useReviewShortcuts } from "./review-shortcuts";
import { computed, h, ref, useTemplateRef, watch, onUnmounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import { NButton, NCascader, NDropdown, NSelect, NAlert, useMessage } from "naive-ui";
import { Copy, ChevronDown } from "@lucide/vue";
import { useConfirm } from "../shared/confirm";
import type { components } from "../api/schema";
import { api, ApiError, send, type Source } from "../api/api";
import CompareButton from '../gallery/CompareButton.vue';
import ComparisonPair from '../gallery/ComparisonPair.vue';
import ComparisonSources from '../gallery/ComparisonSources.vue';
import DetailDialogs from '../gallery/DetailDialogs.vue';
import { detailEntryState } from '../gallery/detail-navigation';
import { useReviewImages } from "./use-review-images";
import { useLatestRequest } from "../shared/use-latest-request";
import { duplicateIndex } from './duplicate-cursor';

type CandidateImage = {
  id: number; width: number; height: number; group_id: number;
  people: { name: string }[]; sources: Source[];
};
type Candidate = Omit<components["schemas"]["DuplicateCandidate"], "images"> & { images: CandidateImage[] };
type CandidatePage = Omit<components["schemas"]["DuplicatePage"], "items"> & { items: Candidate[] };
type Action = components["schemas"]["DuplicateInput"]["action"];
const message = useMessage(), confirm = useConfirm();
const route = useRoute(), router = useRouter();
const scopedImage = computed(() => route.query.image === undefined ? null : String(route.query.image ?? ''));
const scopeGroup = ref<number | null>(null);
const rows = ref<Candidate[]>([]);
const status = computed(() => {
  const query = route.query.decision;
  if (query === undefined) return 'pending';
  const value = Array.isArray(query) ? query[0] : query;
  return statusOptions.find(option => option.value === value)?.value ?? 'all';
});
function setStatus(value: string) {
  void router.replace({ query: { ...route.query, decision: value }, state: { duplicateCursor: null } });
}
const statusOptions = [
  { value: "all", label: "全部状态" },
  { value: "pending", label: "待审核" }, { value: "auto", label: "自动合并" },
  { value: "excluded", label: "算法排除" },
  { value: "merge", label: "人工合并" }, { value: "separate", label: "不是重复／已拆分" },
];
const detectionOptions = [
  { label: '图像变换', value: 'scope', children: [
    { value: 'whole', label: '无变换' }, { value: 'crop', label: '裁剪' }, { value: 'padding', label: '纯色补边' },
    { value: 'rotation', label: '旋转' }, { value: 'flip', label: '翻转' }] },
  { label: '编辑特征', value: 'edits', children: [
    { value: 'edge', label: '边缘差异' }, { value: 'overlay', label: '疑似文字或图案覆盖' }, { value: 'filter', label: '疑似滤镜' },
    { value: 'blur', label: '疑似模糊或马赛克' }] },
  { label: '不同图证据', value: 'differences', children: [
    { value: 'distinct', label: '全图明显不同' }, { value: 'burst', label: '疑似连拍' }] },
  { label: '未确定', value: 'unknown', children: [
    { value: 'no_geometry', label: '未能对齐' }, { value: 'uncertain', label: '证据不足' },
    { value: 'legacy_difference', label: '旧版差异未细分' }, { value: 'no_record', label: '无检测记录' }] },
];
const tagLabels = new Map(detectionOptions.flatMap(group => group.children.map(tag => [tag.value, tag.label] as const)));
const detection = computed(() => [route.query.detection].flat().filter((v): v is string => !!v && tagLabels.has(v)));
function setDetection(values: string[] | null) {
  void router.replace({ query: { ...route.query, detection: values?.length ? values : undefined }, state: { duplicateCursor: null } });
}
const current = ref(0), saving = ref<Action | null>(null), loading = ref(false), error = ref("");
const menuOpen = ref(false);
const pageSize = 50, offset = ref(0), total = ref(0), estimated = ref(false);
const position = computed(() => offset.value + current.value);
const canGoBack = computed(() => estimated.value || position.value > 0);
const canGoForward = computed(() => estimated.value || position.value + 1 < total.value);
const detailOpen = computed(() => Boolean(route.query.post || route.query.photo));
const row = computed(() => rows.value[current.value]);
const wholeScore = computed(() => {
  const pair = row.value;
  if (!pair) return false;
  if (pair.tags.includes('whole')) return true;
  return pair.overlap_rects?.every(([x, y, right, bottom], index) =>
    x === 0 && y === 0 && right === pair.images[index]?.width && bottom === pair.images[index]?.height
  ) && !pair.tags.includes('crop') && !pair.tags.includes('padding');
});
const images = computed(() => row.value?.images.map(image => ({ ...image, thumbnail_url: `/api/v1/admin/media/${image.id}?thumbnail=true` })) ?? []);
const blocked = computed(() => !!saving.value || loading.value || !!error.value);
const { urls: imageUrls, failed: failedImages } = useReviewImages(() => row.value?.images.map(image => image.id) ?? []);
const postRelation = computed(() => {
  const [left, right] = row.value?.images ?? [];
  const leftIds = new Set(left?.sources.map(source => source.id));
  if (right?.sources.some(source => source.id != null && leftIds.has(source.id))) return '同一帖子';
  if (!left?.sources.length || !right?.sources.length || leftIds.has(undefined) || right.sources.some(source => source.id == null)) return '帖子未知';
  return '不同帖子';
});
const pair = useTemplateRef('pair');
const compareButton = useTemplateRef('compareButton');
const preview = ref<'left' | 'right' | null>(null);
watch([row, blocked, detailOpen, menuOpen], () => { preview.value = null; });
const people = (image: CandidateImage) => image.people.map(p => p.name).join("、") || "未知人物";
let request = 0;
const listRequest = useLatestRequest();
let successors: Candidate[] | null = null;
let targetPage = 1, targetIndex = 0;
type Direction = 'next' | 'previous' | 'advance' | 'restore';
type Anchor = { pair: number[]; score: number | null; direction: Direction };
let anchor: Anchor | undefined;
function anchorFor(pair: Candidate, direction: Direction): Anchor {
  return { pair: [pair.a, pair.b], score: pair.ssim ?? pair.score ?? null, direction };
}
function rememberPosition(cursor = row.value && anchorFor(row.value, 'restore')) {
  if (route.path !== '/admin/duplicates') return;
  history.replaceState({ ...history.state, duplicateCursor: { path: route.fullPath,
    page: Math.floor(position.value / pageSize) + 1, index: current.value, ...cursor } }, '');
}
async function load() {
  const signal = listRequest.start();
  const id = ++request;
  loading.value = true;
  error.value = "";
  const query = new URLSearchParams({ page: String(targetPage), page_size: String(pageSize) });
  if (status.value !== 'all') query.set('decision', status.value);
  detection.value.forEach(tag => query.append('detection', tag));
  if (scopedImage.value !== null) query.set("image_id", scopedImage.value);
  if (anchor) {
    anchor.pair.forEach(value => query.append('pair', String(value)));
    query.set('direction', anchor.direction);
    if (anchor.score != null) query.set('anchor_score', String(anchor.score));
  }
  try {
    const response = await api<Candidate[] | CandidatePage>(`/admin/duplicates?${query}`, { signal });
    if (id !== request) return;
    const result = Array.isArray(response) ? response : response.items;
    scopeGroup.value = Array.isArray(response) ? null : response.scope_group_id ?? null;
    const page = Array.isArray(response) ? 1 : response.page;
    offset.value = Array.isArray(response) ? 0 : response.offset ?? (page - 1) * pageSize;
    total.value = Array.isArray(response) ? result.length : response.total;
    estimated.value = false;
    const fallback = page < targetPage ? result.length - 1 : targetIndex;
    current.value = (!Array.isArray(response) ? response.index : undefined) ??
      duplicateIndex(result, successors, fallback, anchor?.direction === 'restore' ? anchor.pair : undefined);
    rows.value = result;
    successors = null;
    anchor = undefined;
    targetPage = page;
    rememberPosition();
  } catch (e) {
    if (id === request) {
      if (scopedImage.value !== null && e instanceof ApiError && [404, 409].includes(e.status)) rows.value = [];
      error.value = `${successors !== null ? "已保存，列表刷新失败：" : "加载失败："}${(e as Error).message}`;
    }
  } finally {
    if (id === request) loading.value = false;
  }
}
watch([() => route.path, scopedImage, status, () => detection.value.join(',')], () => {
  if (route.path !== '/admin/duplicates') return;
  const cursor = history.state?.duplicateCursor;
  const saved = cursor?.path === route.fullPath ? cursor : null;
  successors = null;
  targetPage = saved?.page ?? 1;
  targetIndex = saved?.index ?? 0;
  anchor = saved?.pair ? { pair: saved.pair, score: saved.score ?? null, direction: saved.direction ?? 'restore' } : undefined;
  rows.value = [];
  void load();
}, { immediate: true });
onUnmounted(() => { request++; });
function moveGroup(index: number) {
  if (blocked.value) return;
  const destination = offset.value + index;
  if (!estimated.value && (destination < 0 || destination >= total.value)) return;
  if (index >= 0 && index < rows.value.length) { current.value = index; rememberPosition(); }
  else {
    anchor = anchorFor(row.value!, index < 0 ? 'previous' : 'next');
    targetPage = Math.max(1, Math.floor(destination / pageSize) + 1);
    targetIndex = destination % pageSize;
    void load();
  }
}
useReviewShortcuts({
  c: { run: () => compareButton.value?.holdShortcut(), enabled: () => row.value?.images.length === 2 },
  arrowleft: { run: () => moveGroup(current.value - 1), enabled: () => canGoBack.value },
  arrowright: { run: () => moveGroup(current.value + 1), enabled: () => canGoForward.value },
  m: { run: () => decide("merge") },
  x: { run: () => decide("separate") },
}, () => !!row.value && !blocked.value && !detailOpen.value && !menuOpen.value);

function confirmMerge(candidate: Candidate, samePost: boolean) {
  const names = candidate.missing_people?.map(person => person.name).join('、');
  if (!names) return confirm('两张图片来自同一帖子，确定合并吗？', false, '确认合并');
  return confirm(() => h('div', [
    samePost && h('p', '两张图片来自同一帖子'),
    h('p', '合并后的代表图将缺少以下人物：'),
    h('p', { style: { maxHeight: '35dvh', overflow: 'auto', overflowWrap: 'anywhere', fontWeight: 600 } }, names),
  ]), false, '确认并打开审核页');
}

function openReview(tab: Window | null, href: string) {
  if (tab && !tab.closed) {
    tab.location.replace(href);
    return;
  }
  message.warning(() => h('span', [
    '已合并，未能打开新标签页。', h('a', { href, target: '_blank', rel: 'noopener' }, '打开审核页'),
  ]), { duration: 0, closable: true });
}

async function decide(action: Action) {
  if (blocked.value || !row.value) return;
  saving.value = action;
  const candidate = row.value;
  const { a, b } = candidate;
  const path = route.fullPath;
  let reviewTab: Window | null = null;
  let reviewHref: string | undefined;
  try {
    if (action === 'merge') {
      const samePost = postRelation.value === '同一帖子';
      const missing = candidate.missing_people?.length;
      if ((samePost || missing) && !await confirmMerge(candidate, samePost)) return;
      if (route.fullPath !== path || row.value !== candidate) return;
      if (missing) {
        reviewHref = router.resolve({ path: '/admin/review', query: { state: 'image', image: candidate.merge_representative_id } }).href;
        // Reserve the tab during the click, but fetch review data only after the merge commits.
        reviewTab = window.open('about:blank', '_blank');
        if (reviewTab) reviewTab.opener = null;
      }
    }
    if (action === "delete_a" || action === "delete_b" || action === "delete_both") {
      const targets = action === "delete_a" ? `左图 #${a}` : action === "delete_b" ? `右图 #${b}` : `左图 #${a} 和右图 #${b}`;
      if (!await confirm(`将${targets}移入回收站？不影响其他图片或重复分组。将清理本地图片文件，保留缩略图和审核记录；恢复时需要重新取得原文件。`)) return;
    }
    const result = await send("/admin/duplicates", { a, b, action });
    if (reviewHref) {
      openReview(reviewTab, reviewHref);
      reviewTab = null;
    }
    if (route.fullPath !== path) return;
    successors = rows.value.slice(current.value + 1);
    targetIndex = current.value;
    anchor = anchorFor(row.value, 'advance');
    if (result.affected_groups) {
      const affected = new Set<number>(result.affected_groups);
      const safe = rows.value.filter(pair => (pair.a !== a || pair.b !== b) && pair.images.length === 2 &&
        pair.images.every(image => !affected.has(image.group_id)));
      const following = new Set(successors);
      const next = safe.findIndex(pair => following.has(pair));
      if (next >= 0) {
        total.value -= rows.value.length - safe.length;
        estimated.value = true;
        current.value = next;
        rows.value = safe;
        successors = null;
        anchor = undefined;
        rememberPosition();
        return;
      }
    }
    rememberPosition(anchor);
    await load();
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    reviewTab?.close();
    saving.value = null;
  }
}
</script>

<template>
  <div class="flex flex-wrap items-center justify-between gap-y-2 gap-x-6">
    <div v-if="scopedImage !== null" class="duplicate-scope"><strong>图片 #{{ scopedImage }} 及同组版本</strong>
      <n-button text :disabled="!!saving" @click="router.replace('/admin/duplicates')">清除范围</n-button>
    </div>
    <div class="duplicate-filter"><label for="duplicate-status">审核状态</label>
    <n-select id="duplicate-status" :value="status" @update:value="setStatus" :disabled="!!saving" :options="statusOptions" :input-props="{ 'aria-label': '审核状态' }" />
  </div>
    <div class="duplicate-filter"><label for="duplicate-detection">检测结果</label>
      <n-cascader id="duplicate-detection" multiple cascade clearable check-strategy="child" :show-path="false"
        :max-tag-count="1" :value="detection" :options="detectionOptions" placeholder="全部检测结果"
        :disabled="!!saving" @update:value="setDetection" />
    </div>
    <nav v-if="row" class="duplicate-navigation" aria-label="候选组切换">
      <n-button :disabled="blocked || !canGoBack" @click="moveGroup(current - 1)" aria-label="上一组" aria-keyshortcuts="ArrowLeft">上一组<kbd class="shortcut-key" aria-hidden="true">←</kbd></n-button>
      <span aria-live="polite">第 {{ position + 1 }} / {{ estimated ? '约 ' : '' }}{{ total }} 组</span>
      <n-button :disabled="blocked || !canGoForward" @click="moveGroup(current + 1)" aria-label="下一组" aria-keyshortcuts="ArrowRight">下一组<kbd class="shortcut-key" aria-hidden="true">→</kbd></n-button>
    </nav>
  </div>
  <n-alert v-if="error" type="error">{{ error }} <n-button @click="load()">重试加载</n-button></n-alert>
  <div class="duplicate-content loading-region" :aria-busy="loading">
  <LoadingOverlay :show="loading" label="正在加载候选…" />
  <div v-if="!row && !error" :style="{ visibility: loading ? 'hidden' : undefined }" class="flex-1 min-h-0 flex flex-col justify-center items-center gap-2 text-center">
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
        <span class="muted">{{ statusOptions.find(option => option.value === row.decision)?.label }}
          · {{ (row.tags ?? ['no_record']).map(tag => tagLabels.get(tag)).join('、') }}
          <template v-if="row.ssim != null"> · {{ wholeScore ? '整图' : '重叠区域' }} SSIM {{ row.ssim.toFixed(3) }}</template>
          <template v-else-if="row.score != null"> · 历史分数 {{ row.score.toFixed(3) }}</template>
        </span>
      </div>
      <CompareButton ref="compareButton" v-model="preview" @restore="pair?.animateReturn()" :disabled="blocked || row.images.length !== 2" aria-keyshortcuts="c">
        <kbd class="shortcut-key" aria-hidden="true">C</kbd>
      </CompareButton>
    </div>
    <ComparisonPair ref="pair" :alignment="row.alignment" v-slot="{ image, index }" :images="images" :urls="imageUrls" :failed="failedImages" :preview="preview" label="重复图片候选" @failed-image="failedImages.add($event)">
      <div class="duplicate-metadata">
        <p class="photo-facts"><b>{{ index === 0 ? '左图' : '右图' }}</b>
          <span v-if="scopedImage !== null && (image.group_id === scopeGroup || String(image.id) === scopedImage)" class="scope-label">{{ String(image.id) === scopedImage ? '当前图片' : '同组版本' }}</span>
          <span>{{ image.width }} × {{ image.height }}</span></p>
        <p class="duplicate-people" :title="people(image)">{{ people(image) }}</p>
      </div>
      <ComparisonSources :key="image.id" :sources="image.sources" @open="router.push({ query: { ...route.query, post: $event }, state: detailEntryState(route) })" />
    </ComparisonPair>
    <div v-show="!preview" class="duplicate-actions">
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
  <DetailDialogs v-if="detailOpen" />
</template>

<style scoped>
.duplicate-content { @apply flex-1 min-h-0 flex flex-col; }
.duplicate-scope { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; font-size: 13px; }
.scope-label { color: var(--accent); }
.photo-facts { @apply flex flex-wrap items-baseline gap-y-0 gap-x-1.5; }
.photo-facts > * { white-space: nowrap; }
.duplicate-summary h3 a { text-decoration: underline; text-underline-offset: 3px; }
.duplicate-filter { flex: 1 1 240px; min-width: 0; max-width: 480px; display: flex; align-items: center; gap: 12px; }
.duplicate-filter label { flex-shrink: 0; }
.duplicate-filter .n-select { max-width: 560px; }
.duplicate-review { @apply flex-1 min-h-0 flex flex-col gap-3; }
.duplicate-navigation, .duplicate-heading, .duplicate-actions { @apply flex items-center gap-3 shrink-0; }
.duplicate-navigation { @apply justify-between tabular-nums; }
.duplicate-actions { flex-wrap: wrap; }
.duplicate-actions > :last-child { margin-left: auto; }
.duplicate-heading { justify-content: space-between; border-top: 1px solid var(--line); padding-top: 8px; font-size: 13px; }
.duplicate-summary { @apply flex items-baseline flex-wrap gap-y-0.5 gap-x-3 tabular-nums; }
.duplicate-people { @apply overflow-hidden whitespace-nowrap text-ellipsis; }
@media (width < theme('breakpoint.sm')), (height <= theme('verticalBreakpoint.compact')) {
  .duplicate-review { gap: 8px; }
}
@screen lt-sm {
  .duplicate-filter, .duplicate-navigation { flex-basis: 100%; max-width: none; }
  .duplicate-summary .muted { flex-basis: 100%; }
}
@media (width >= theme('breakpoint.sm')) and (height <= theme('verticalBreakpoint.compact')) {
  .duplicate-review { display: grid; grid-template: auto minmax(0, 1fr) / minmax(0, 1fr) minmax(280px, 38%); gap: 8px 16px; }
  .duplicate-heading { grid-area: 1 / 2; padding: 0; border: none; align-items: flex-start; gap: 4px; }
  .duplicate-summary .muted { flex-basis: 100%; }
  .duplicate-pair { grid-area: 1 / 1 / 3; gap: 4px 8px; }
  .duplicate-metadata { @apply flex flex-wrap items-baseline gap-x-2; }
  .duplicate-people { flex: 1 1 4em; min-width: 0; color: var(--muted); }
  .duplicate-actions { grid-area: 2 / 2; align-content: flex-start; gap: 4px; }
  .duplicate-actions > :last-child { margin: 0; }
  .duplicate-actions .shortcut-key { display: none; }
  .comparison-sources { max-height: 2.4em; }
}
</style>
