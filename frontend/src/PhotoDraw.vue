<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { Images, SlidersHorizontal } from '@lucide/vue';
import { NButton, NDrawer, NDrawerContent, useMessage } from 'naive-ui';
import { api, ApiError } from './api';
import { clearFilters, filterOnlyQuery, fromQuery, hasFilters } from './filters';
import { rangeError } from './date-range';
import Filters from './Filters.vue';
import DrawLinkSize from './DrawLinkSize.vue';
import DetailDialogs from './DetailDialogs.vue';
import { detailEntryState } from './detail-navigation';
import { useLibrary } from './store';
import { useLatestRequest } from './use-latest-request';
import { usePageTitle } from './page-title';
import type { components } from './schema';
import LoadingOverlay from './LoadingOverlay.vue';

const props = defineProps<{ mode: 'daily' | 'random' }>();
const route = useRoute(), router = useRouter(), library = useLibrary(), message = useMessage();
const customTitle = computed(() => {
  const value = route.query.title;
  return (Array.isArray(value) ? value[0] : value)?.trim();
});
const title = computed(() => customTitle.value || (props.mode === 'daily' ? '每日一图' : '随机图片'));
usePageTitle(title);
const filter = computed(() => fromQuery(route.query));
const query = computed(() => filterOnlyQuery(filter.value));
const drawer = ref(false), draft = ref(filter.value);
function openFilters() {
  draft.value = filter.value;
  drawer.value = true;
  void library.load().catch(cause => message.error(cause.message));
}
function applyFilters() {
  drawer.value = false;
  void router.push({ path: route.path, query: { ...filterOnlyQuery(draft.value), title: route.query.title } });
}
const suffix = computed(() => {
  const params = new URLSearchParams(query.value).toString();
  return params ? `?${params}` : '';
});
const directLink = computed(() => `/api/v1/gallery/${props.mode}/image${suffix.value}`);
const latest = useLatestRequest();
const photo = ref<components['schemas']['PhotoDraw'] | null>(null);
const imageLoaded = ref(false);
const error = ref('');
const empty = ref(false);

async function load(previous?: number) {
  const signal = latest.start();
  photo.value = null;
  imageLoaded.value = false;
  error.value = '';
  empty.value = false;
  try {
    const params = new URLSearchParams(query.value);
    if (previous !== undefined) params.set('previous', String(previous));
    const result = await api<components['schemas']['PhotoDraw']>(`/gallery/${props.mode}${params.size ? '?' + params : ''}`, { signal });
    if (!signal.aborted) photo.value = result;
  } catch (cause) {
    if (signal.aborted) return;
    empty.value = cause instanceof ApiError && cause.status === 404;
    error.value = (cause as Error).message;
  }
}
watch([() => props.mode, suffix], () => load(), { immediate: true });
</script>

<template>
  <main class="draw-page">
    <header class="draw-tools">
      <h1 :class="{ 'visually-hidden': !customTitle }">{{ title }}</h1>
      <nav v-if="!customTitle" class="draw-tabs" aria-label="图片模式">
        <router-link v-for="tab in ['random', 'daily'] as const" :key="tab" :to="{ path: `/${tab}`, query: { ...query, title: route.query.title } }"
          :aria-current="mode === tab ? 'page' : undefined">{{ tab === 'random' ? '随机图片' : '每日一图' }}</router-link>
      </nav>
      <div v-if="!customTitle || mode === 'random'" class="draw-actions">
        <n-button v-if="!customTitle" @click="openFilters"><template #icon><SlidersHorizontal /></template>{{ hasFilters(filter) ? '已筛选' : '筛选' }}</n-button>
        <n-button v-if="mode === 'random'" type="primary" :disabled="!photo" @click="load(photo?.group_id)">换一张</n-button>
      </div>
    </header>
    <div class="draw-picture" :aria-busy="!error && !imageLoaded">
      <div v-if="error" class="draw-message" role="status">
        <p>{{ error }}</p><n-button v-if="!empty" @click="load()">重试</n-button>
      </div>
      <img v-else-if="photo" :src="photo.image_url" :alt="mode === 'daily' ? `${photo.date} 的${title}` : title"
        @load="imageLoaded = true" @error="error = '照片加载失败，请重试'" />
      <LoadingOverlay :show="!error && !imageLoaded" center :label="`正在加载${title}`" />
    </div>
    <footer class="draw-meta">
      <time v-if="mode === 'daily' && photo" :datetime="photo.date">{{ photo.date }}</time>
      <nav :aria-label="`${title}链接`">
        <router-link v-if="photo" aria-haspopup="dialog" :to="{ query: { ...route.query, photo: photo.group_id }, state: detailEntryState(route) }">
          <Images :size="17" aria-hidden="true" />查看图片详情
        </router-link>
        <router-link v-else-if="error" :to="{ path: '/', query }">返回图库</router-link>
        <a v-else role="link" aria-disabled="true"><Images :size="17" aria-hidden="true" />查看图片详情</a>
        <DrawLinkSize :href="directLink" />
      </nav>
    </footer>
  </main>
  <DetailDialogs v-if="route.query.photo || route.query.post" />
  <n-drawer v-if="!customTitle" v-model:show="drawer" placement="left" width="min(340px, 100vw)" aria-label="筛选照片">
    <n-drawer-content><Filters v-model="draft" contained @clear="draft = clearFilters(draft)" />
      <template #footer><n-button type="primary" block :disabled="!!rangeError(draft.start, draft.end)" @click="applyFilters">应用筛选</n-button></template>
    </n-drawer-content>
  </n-drawer>
</template>

<style scoped>
.draw-page { width: min(100%, 1200px); margin-inline: auto; padding: 20px 28px 12px; }
h1 { margin-bottom: 12px; overflow-wrap: anywhere; }
.visually-hidden { position: absolute; width: 1px; height: 1px; margin: -1px; overflow: hidden; clip-path: inset(50%); }
.draw-tools, .draw-actions, .draw-meta, nav, nav a { display: flex; align-items: center; }
.draw-tools { justify-content: space-between; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid var(--line); }
.draw-tabs { align-self: stretch; }
nav a { gap: 6px; min-height: 44px; }
.draw-tabs a { align-self: stretch; padding-inline: 12px; margin-bottom: -1px; border-bottom: 2px solid transparent; color: var(--muted); text-decoration: none; }
.draw-tabs a:hover { color: var(--text); }
.draw-tabs a[aria-current=page] { border-color: var(--accent); color: var(--accent); font-weight: 600; }
.draw-actions { gap: 8px; padding-bottom: 8px; }
.draw-picture { position: relative; display: grid; place-items: center; height: clamp(240px, calc(100svh - var(--site-header-height) - 220px), 1000px); margin-block: 16px 8px; }
.draw-picture img { display: block; max-width: 100%; max-height: 100%; min-height: 0; border-radius: 4px; }
.draw-meta { flex-wrap: wrap; gap: 4px 16px; color: var(--muted); font-variant-numeric: tabular-nums; }
.draw-meta nav { flex-wrap: wrap; justify-content: flex-end; gap: 0 16px; max-width: 100%; margin-inline-start: auto; }
.draw-meta a { color: inherit; }
.draw-meta a[aria-disabled=true] { cursor: default; text-decoration: none; }
.draw-message { text-align: center; color: var(--muted); }
.draw-message button { margin-top: 12px; }
@media (max-width: 600px) {
  .draw-page { padding: 12px 16px 8px; }
  .draw-tabs a { padding-inline: 8px; }
  .draw-picture { margin-block-start: 12px; }
}
</style>
