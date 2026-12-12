<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NAlert, NButton, NRadioButton, NRadioGroup, useMessage } from 'naive-ui';
import { CalendarDays } from '@lucide/vue';
import { api } from '../api/api';
import { rangeError } from '../shared/date-range';
import { clearFilters, filterOnlyQuery, fromQuery, hasFilters, type Filter } from '../filters/filters';
import { heatmapRange, heatmapScale, type HeatmapDay, type Metric } from './heatmap';
import { usePageTitle } from '../shared/page-title';
import { useLibrary } from '../shared/store';
import { useLatestRequest } from '../shared/use-latest-request';
import Filters from '../filters/Filters.vue';
import FilterDrawer from '../filters/FilterDrawer.vue';
import HeatmapYear from './HeatmapYear.vue';
import LoadingOverlay from '../shared/LoadingOverlay.vue';

usePageTitle('热力图');
const route = useRoute(), router = useRouter(), library = useLibrary(), message = useMessage();
const filter = computed(() => fromQuery(route.query));
const query = computed(() => new URLSearchParams(filterOnlyQuery(filter.value)).toString());
const metric = ref<Metric>('new_photos');
const days = shallowRef<HeatmapDay[]>([]), loading = ref(true), error = ref('');
const range = computed(() => heatmapRange(filter.value.start, filter.value.end, days.value));
const data = computed(() => new Map(days.value.map(day => [day.date, day])));
const scale = computed(() => heatmapScale(days.value.map(day => day[metric.value])));
const requests = useLatestRequest();
const visibleYears = ref(12);
const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
function apply(value: Filter) { return router.push({ path: '/heatmap', query: filterOnlyQuery(value) }); }
async function load() {
  const signal = requests.start();
  days.value = [];
  visibleYears.value = 12;
  error.value = rangeError(filter.value.start, filter.value.end);
  loading.value = !error.value;
  if (error.value) return;
  const params = new URLSearchParams(query.value);
  params.set('timezone', zone);
  try {
    const result = await api<HeatmapDay[]>('/gallery/heatmap?' + params, { signal });
    if (!signal.aborted) days.value = result;
  } catch (cause) {
    if (!signal.aborted) error.value = (cause as Error).message;
  } finally { if (!signal.aborted) loading.value = false; }
}
watch(query, load, { immediate: true });
onMounted(() => library.load().catch(cause => message.error(cause.message)));
</script>

<template>
  <main class="gallery-shell">
    <aside class="desktop-filters"><Filters :model-value="filter" @update:model-value="apply" @clear="apply(clearFilters(filter))" /></aside>
    <div class="gallery-content">
      <header class="mb-4 flex items-center justify-between gap-3"><h1>热力图</h1><FilterDrawer button-class="mobile-filter" :model-value="filter" @apply="apply" /></header>
      <div class="flex max-w-[1000px] flex-wrap items-center justify-between gap-x-6 gap-y-3 pb-5">
        <n-radio-group v-model:value="metric" aria-label="统计指标" role="radiogroup"><n-radio-button value="new_photos">新照片</n-radio-button><n-radio-button value="posts">帖子</n-radio-button></n-radio-group>
        <div v-if="!loading && !error && range" class="heatmap-meta" role="group" :aria-label="metric === 'posts' ? '帖子数图例' : '新照片数图例'">
          <span v-for="band in scale" :key="band.end" class="flex items-center gap-1"><i class="size-3 rounded-[2px]" aria-hidden="true" :style="{ backgroundColor: band.color }" />{{ band.label }}</span>
        </div>
      </div>
      <div class="loading-region min-h-[180px] max-w-[1000px]" :aria-busy="loading">
        <LoadingOverlay v-if="loading" show center label="正在加载热力图" />
        <n-alert v-else-if="error" type="error" title="无法显示热力图">{{ error }} <button v-if="!rangeError(filter.start, filter.end)" class="text-button" @click="load">重试</button></n-alert>
        <template v-else-if="range">
          <HeatmapYear v-for="year in range.years.slice(0, visibleYears)" :key="year" :year="year" :first="range.first" :last="range.last" :data="data" :metric="metric" :scale="scale" :filter="filter" />
          <n-button v-if="visibleYears < range.years.length" @click="visibleYears += 12">显示更早年份</n-button>
        </template>
        <div v-else class="empty-state"><CalendarDays :size="44" :stroke-width="1" /><h2>当前范围内没有照片或帖子</h2><n-button v-if="hasFilters(filter)" @click="apply(clearFilters(filter))">清空筛选</n-button></div>
      </div>
    </div>
  </main>
</template>
