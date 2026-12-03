<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NAlert, NButton, NDrawer, NDrawerContent, NSelect, useMessage } from 'naive-ui';
import { ArrowLeft, House, Minus, Network, Plus, SlidersHorizontal } from '@lucide/vue';
import Filters from './Filters.vue';
import PersonSelect from './PersonSelect.vue';
import { peopleOptions } from './people-cascader';
import { groupColors } from './group-colors';
import RelationshipRanking from './RelationshipRanking.vue';
import RelationshipDetail from './RelationshipDetail.vue';
import LoadingOverlay from './LoadingOverlay.vue';
import { api } from './api';
import { rangeError } from './date-range';
import { clearFilters, filterOnlyQuery, fromQuery, hasFilters, relationshipPhotos, type Filter } from './filters';
import { usePageTitle } from './page-title';
import { byScore, chart, extendChart, hiddenInViewport, viewportRelations, type Edge, type Graph } from './relationship-layout';
import { DETAIL_SCALES, MAX_GRAPH_ZOOM, useGraphCamera } from './use-graph-camera';
import { useLibrary } from './store';
import { useLatestRequest } from './use-latest-request';

usePageTitle('人物关系图');
const router = useRouter(), route = useRoute(), library = useLibrary(), message = useMessage();
const filter = computed(() => fromQuery(route.query));
const query = computed(() => new URLSearchParams(filterOnlyQuery(filter.value)).toString());
const drawer = ref(false), draft = ref(filter.value), loading = ref(true), error = ref('');
const data = shallowRef<Graph>({ nodes: [], edges: [] });
const focus = ref<number | null>(null), selected = shallowRef<Edge | null>(null);
const viewport = ref<HTMLElement>(), detail = ref<HTMLElement>(), width = ref(0);
const height = ref(0);
const camera = useGraphCamera(viewport);
const { zoom, offset, dragging } = camera;
const rankLimit = ref(20);
const wideScreen = matchMedia('(min-width: 1000px)'), compact = ref(!wideScreen.matches);
const sheet = shallowRef<ReturnType<typeof viewportRelations> | null>(null), sheetEdge = shallowRef<Edge | null>(null);
const backButton = ref<HTMLButtonElement>();
let sourceRow: HTMLElement | null;
function closeRanking() { sheet.value = null; sheetEdge.value = null; sourceRow = null; }
function resizeScreen() { compact.value = !wideScreen.matches; closeRanking(); }
wideScreen.addEventListener('change', resizeScreen);
onUnmounted(() => wideScreen.removeEventListener('change', resizeScreen));
const requests = useLatestRequest();
const people = computed(() => new Map(data.value.nodes.map(node => [node.id, node])));
const person = computed(() => people.value.get(focus.value ?? -1));
const ranked = computed(() => data.value.edges.filter(edge => focus.value === null || edge.first === focus.value || edge.second === focus.value).sort(byScore));
const options = computed(() => [...data.value.nodes].sort((left, right) => right.photos - left.photos).map(node => ({ value: node.id, label: node.name })));
const groupedOptions = computed(() => peopleOptions(library.people.filter(member => people.value.has(member.id)), library.groups));
const useGroups = computed(() => groupedOptions.value.length > 1 && !groupedOptions.value.some(group => group.children.length === people.value.size));
const palette = computed(() => groupColors(library.groups, library.dark));
const memberships = computed(() => {
  const manual = new Set(library.groups.filter(group => group.color).map(group => group.id));
  return new Map(library.people.map(member => {
    const primary = member.groups.find(group => manual.has(group.id)) ?? member.groups[0];
    return [member.id, { primary, groups: member.groups.map(group => group.id) }];
  }));
});
function sharedGroup(first: number, second: number) {
  const other = memberships.value.get(second)?.groups;
  return memberships.value.get(first)?.groups.find(id => other?.includes(id));
}
const drawnLinks = computed(() => (isOverview.value ? drawing.value.links : localView.value.links).map(link => ({
  ...link, group: sharedGroup(link.from.id, link.to.id),
})));
type Layer = ReturnType<typeof chart>;
const prepared = shallowRef<Layer[]>([]), complete = shallowRef<Layer>();
const layers = [computed(() => chart(data.value, width.value, 1, focus.value, height.value))];
for (const scale of DETAIL_SCALES.slice(1)) {
  const index = layers.length, previous = layers[index - 1];
  layers.push(computed(() => prepared.value[index] ?? extendChart(previous.value, chart(data.value, width.value, scale, focus.value, height.value), scale)));
}
watch(layers[0], (initial, _, cleanup) => {
  prepared.value = []; complete.value = undefined;
  if (!initial.width || !initial.height || !data.value.nodes.length) return;
  const total = focus.value === null ? data.value.nodes.length : ranked.value.length + 1;
  if (initial.positions.length === total) { complete.value = initial; return; }
  const worker = new Worker(new URL('./relationship-layers.worker.ts', import.meta.url), { type: 'module' });
  worker.onmessage = ({ data: { index, layer, done } }: MessageEvent<{ index: number; layer: Layer; done: boolean }>) => {
    const updated = [...prepared.value];
    updated[index] = layer;
    prepared.value = updated;
    if (done) complete.value = layer;
  };
  worker.postMessage({ graph: data.value, initial, focus: focus.value, scales: DETAIL_SCALES.slice(1), total });
  cleanup(() => worker.terminate());
}, { immediate: true });
const drawing = computed(() => {
  const next = DETAIL_SCALES.findIndex(scale => scale > zoom.value);
  return layers[next < 0 ? layers.length - 1 : next - 1].value;
});
const localView = computed(() => viewportRelations(drawing.value, ranked.value, width.value, height.value, zoom.value, offset.value));
const drawnIds = computed(() => new Set(drawing.value.positions.map(node => node.id)));
const hiddenCount = computed(() => complete.value ? hiddenInViewport(complete.value.positions, drawnIds.value, width.value, height.value, zoom.value, offset.value) : null);
const isOverview = computed(() => zoom.value === 1 && offset.value.x === 0 && offset.value.y === 0);
function openRanking() { sheet.value = localView.value; rankLimit.value = 20; }
async function showSheetEdge(edge: Edge) {
  sourceRow = document.activeElement as HTMLElement; sheetEdge.value = edge;
  await nextTick(); backButton.value?.focus();
}
async function backToList() { sheetEdge.value = null; await nextTick(); sourceRow?.focus({ preventScroll: true }); }
const number = (count: number) => count.toLocaleString('zh-CN');
const name = (id: number) => people.value.get(id)!.name;
const color = (group?: number) => group == null ? 'var(--muted)' : palette.value.get(group) ?? 'var(--muted)';
const photos = (ids: number[], exact = false) => relationshipPhotos(filter.value, ids, exact);
function apply(value: Filter) { void router.push({ path: '/relationships', query: filterOnlyQuery(value) }); }
function closeDrawer() { if (drawer.value) { drawer.value = false; apply(draft.value); } }
function selectPerson(id: number | null) {
  closeRanking(); focus.value = id; selected.value = null; rankLimit.value = 20; camera.reset();
}
async function selectEdge(edge: Edge) {
  selected.value = edge;
  await nextTick(); detail.value?.focus({ preventScroll: true }); detail.value?.scrollIntoView({ block: 'nearest' });
}
async function load() {
  const signal = requests.start();
  selectPerson(null); data.value = { nodes: [], edges: [] };
  error.value = rangeError(filter.value.start, filter.value.end); loading.value = !error.value;
  if (error.value) return;
  try {
    const result = await api<Graph>('/gallery/relationships?' + query.value, { signal });
    if (!signal.aborted) data.value = result;
  } catch (cause) { if (!signal.aborted) error.value = (cause as Error).message; }
  finally { if (!signal.aborted) loading.value = false; }
}
watch(query, load, { immediate: true });
watch(viewport, (element, _, cleanup) => {
  if (!element) return;
  function measure() { width.value = element!.clientWidth; height.value = element!.clientHeight; }
  measure();
  const resize = new ResizeObserver(measure);
  resize.observe(element); cleanup(() => resize.disconnect());
}, { flush: 'post' });
onMounted(() => library.load().catch(cause => message.error(cause.message)));
</script>

<template>
  <main class="gallery-content relationships">
      <header class="heading"><div class="heading-title"><h1>人物关系图</h1><p class="muted" v-if="!loading && !error">{{ number(data.nodes.length) }} 位人物 · {{ number(data.edges.length) }} 对同框关系</p></div>
        <div class="heading-actions"><n-button v-if="data.nodes.length" aria-label="恢复初始总览" title="恢复初始总览" @click="selectPerson(null)"><template #icon><House /></template></n-button>
          <n-button @click="draft = filter; drawer = true"><template #icon><SlidersHorizontal /></template>{{ hasFilters(filter) ? '已筛选' : '筛选' }}</n-button></div>
        <div v-if="data.nodes.length" class="person-picker"><PersonSelect v-if="useGroups" :model-value="focus" :grouped-options="groupedOptions" accessible-label="搜索人物" placeholder="搜索人物" @update:model-value="selectPerson" />
          <n-select v-else filterable clearable virtual-scroll placeholder="搜索人物" aria-label="搜索人物" :value="focus" :options="options" @update:value="selectPerson" /></div>
      </header>
      <section class="loading-region" :aria-busy="loading">
        <LoadingOverlay v-if="loading" show center label="正在计算人物关系" />
        <n-alert v-else-if="error" type="error" title="无法显示关系图">{{ error }} <button v-if="!rangeError(filter.start, filter.end)" class="text-button" @click="load">重试</button></n-alert>
        <div v-else-if="!data.nodes.length" class="empty-state"><Network :size="40" /><h2>当前范围内没有已识别人物</h2><n-button v-if="hasFilters(filter)" @click="apply(clearFilters(filter))">清空筛选</n-button></div>
        <div v-else class="workspace">
          <div class="map-pane">
          <div class="map-frame">
            <div ref="viewport" class="map-scroll" :class="{ dragging }" tabindex="0" aria-label="人物关系图画布，可拖动平移，滚轮或双指缩放"
              @pointerdown="camera.down" @pointermove="camera.pan" @pointerup="camera.up" @pointercancel="camera.up" @lostpointercapture="camera.up" @wheel.prevent="camera.wheel" @click.capture="camera.click">
              <svg v-if="width" width="100%" height="100%" role="group" aria-label="同框关系">
                <g :transform="`translate(${offset.x} ${offset.y}) scale(${zoom})`">
                <TransitionGroup name="detail-fade" tag="g">
                <g v-for="link in drawnLinks" :key="link.edge.first + ':' + link.edge.second" class="edge" role="button" tabindex="0" :aria-label="`${name(link.edge.first)}与${name(link.edge.second)}，同框 ${link.edge.photos} 张`" @click="selectEdge(link.edge)" @keydown.enter.prevent="selectEdge(link.edge)" @keydown.space.prevent="selectEdge(link.edge)">
                  <title>{{ name(link.edge.first) }} × {{ name(link.edge.second) }} · {{ link.edge.photos }} 张</title>
                  <line :x1="link.from.x" :y1="link.from.y" :x2="link.to.x" :y2="link.to.y" stroke="transparent" stroke-width="16" />
                  <line class="ink" :class="{ chosen: selected?.first === link.edge.first && selected?.second === link.edge.second }" :x1="link.from.x" :y1="link.from.y" :x2="link.to.x" :y2="link.to.y" :stroke="color(link.group)" :stroke-dasharray="link.group == null ? '5 4' : undefined" :opacity="0.22 + link.weight * 0.56" :stroke-width="0.7 + link.weight * 5.3" />
                </g>
                </TransitionGroup>
                <TransitionGroup name="detail-fade" tag="g">
                <g v-for="node in drawing.positions" :key="node.id" class="node" role="button" tabindex="0" :aria-label="`${node.name}，入镜 ${node.photos} 张`" :transform="`translate(${node.x} ${node.y}) scale(${1 / zoom})`" @click="selectPerson(node.id)" @keydown.enter.prevent="selectPerson(node.id)" @keydown.space.prevent="selectPerson(node.id)">
                  <title>{{ node.name }} · {{ memberships.get(node.id)?.primary?.name ?? '未分组' }} · {{ number(node.photos) }} 张</title><circle r="22" fill="transparent" />
                  <circle v-if="node.id === focus" :r="node.radius + 4" fill="none" :stroke="color(memberships.get(node.id)?.primary?.id)" />
                  <circle :r="node.radius" :fill="color(memberships.get(node.id)?.primary?.id)" stroke="var(--panel)" stroke-width="2" />
                  <text text-anchor="middle" :y="node.radius + 16">{{ node.name }}</text>
                </g>
                </TransitionGroup>
                </g>
              </svg>
            </div>
            <div class="map-foot">
              <span v-if="hiddenCount === null">视野内已显示 {{ number(localView.visible.size) }} 人</span>
              <span v-else-if="hiddenCount > 0">视野内已显示 {{ number(localView.visible.size) }} / {{ number(localView.visible.size + hiddenCount) }} 人，放大可查看更多人物</span>
              <span v-else>视野内共 {{ number(localView.visible.size) }} 人，已全部显示</span>
              <div class="zoom"><button title="缩小" aria-label="缩小" :disabled="zoom <= 1" @click="camera.step('out')"><Minus :size="16" /></button><span>{{ Math.round(zoom * 100) }}%</span><button title="放大" aria-label="放大" :disabled="zoom >= MAX_GRAPH_ZOOM" @click="camera.step('in')"><Plus :size="16" /></button></div></div>
          </div>
          </div>
          <aside class="inspector" aria-label="关系详情与排行榜">
          <section v-if="selected" ref="detail" class="pair-detail" tabindex="-1" aria-label="同框详情">
            <div class="detail-head"><h2>同框详情</h2><button class="text-button" @click="selected = null">收起</button></div>
            <RelationshipDetail :edge="selected" :people="people" :filter="filter" @focus="selectPerson" />
          </section>
          <section class="rank"><div v-if="person || !compact" class="detail-head"><div><h2>{{ person ? '同框伙伴' : '高分同框关系' }}</h2><p v-if="person" class="muted">{{ person.name }}入镜 <router-link class="relationship-count-link" :to="photos([person.id])">{{ number(person.photos) }} 张</router-link> · {{ localView.rows.length }} 位伙伴</p></div></div>
            <RelationshipRanking :view="localView" :limit="compact ? 3 : rankLimit" :people="people" :filter="filter" :focus="focus" @select="selectEdge" />
            <n-button v-if="compact && localView.rows.length > 3" class="more" block aria-haspopup="dialog" @click="openRanking">查看全部 {{ number(localView.rows.length) }} 对关系</n-button>
            <n-button v-else-if="!compact && rankLimit < localView.rows.length" class="more" @click="rankLimit += 50">显示更多关系</n-button>
          </section>
          </aside>
        </div>
      </section>
  </main>
  <n-drawer :show="!!sheet" placement="bottom" height="min(80dvh, 720px)" aria-label="同框关系排行榜" @update:show="!$event && closeRanking()">
    <n-drawer-content closable :body-content-style="{ height: '100%', padding: 0 }">
      <template #header><div class="sheet-heading"><template v-if="sheetEdge"><button ref="backButton" class="text-button" aria-label="返回排行榜" @click="backToList"><ArrowLeft :size="20" /></button>同框详情</template>
        <template v-else>{{ person ? `${person.name}的同框伙伴` : '同框关系排行' }}<small v-if="sheet">{{ number(sheet.rows.length) }} 对</small></template></div></template>
      <div v-if="sheet" v-show="!sheetEdge" class="sheet-body">
        <RelationshipRanking :view="sheet" :limit="rankLimit" :people="people" :filter="filter" :focus="focus" @select="showSheetEdge" />
        <n-button v-if="rankLimit < sheet.rows.length" class="more" block @click="rankLimit += 50">显示更多关系</n-button>
      </div>
      <div v-if="sheetEdge" class="sheet-body"><RelationshipDetail :edge="sheetEdge" :people="people" :filter="filter" @focus="selectPerson" /></div>
    </n-drawer-content>
  </n-drawer>
  <n-drawer :show="drawer" placement="left" width="min(340px, 100vw)" aria-label="筛选照片" @update:show="!$event && closeDrawer()"><n-drawer-content><Filters v-model="draft" contained @clear="draft = clearFilters(draft)" /><template #footer><n-button type="primary" block @click="closeDrawer">应用筛选</n-button></template></n-drawer-content></n-drawer>
</template>

<style scoped>
.relationships { min-width: 0; }
.heading, .map-foot, .detail-head, .zoom { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.heading-title, .heading-actions { display: flex; align-items: center; gap: 12px; }
.heading-actions { gap: 6px; }.person-picker { width: 230px; margin-left: auto; }
@media(max-width: 999px) {
  .heading { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 10px; }
  .heading-title { grid-column: 1 / -1; flex-wrap: wrap; gap: 2px 12px; }.heading-title p { font-size: 14px; }
  .heading-actions { grid-column: 1; }.person-picker { width: min(100%, 30em); margin: 0; }
}
.heading, .loading-region { max-width: 1200px; }.heading { margin-bottom: 22px; }.heading p, .detail-head p { margin: 4px 0 0; }
.loading-region { min-height: 210px; }
h2 { font-size: 18px; margin: 0; }.map-frame { border: 1px solid var(--line); background: var(--panel); border-radius: 8px; overflow: hidden; }
.map-scroll { overflow: clip; height: 440px; touch-action: none; user-select: none; cursor: grab; }.map-scroll svg { display: block; }.node,.edge { cursor: pointer; }.map-scroll.dragging, .map-scroll.dragging * { cursor: grabbing; }.node text { font-size: 13px; fill: var(--text); font-weight: 600; stroke: var(--panel); stroke-width: 4px; paint-order: stroke; stroke-linejoin: round; }
.node:hover text,.node:focus text { fill: var(--accent); }.edge:hover .ink,.edge:focus .ink,.ink.chosen { stroke: var(--accent); opacity: 1; }
.map-foot { min-height: 44px; border-top: 1px solid var(--line); padding: 0 8px 0 14px; color: var(--muted); font-size: 12px; }.zoom { font-variant-numeric: tabular-nums; gap: 0; }.zoom span { min-width: 38px; text-align: center; }
.zoom button { border: 0; background: transparent; color: var(--text); display: grid; place-items: center; min-width: 40px; height: 44px; }.zoom button:disabled { opacity: .35; cursor: default; }
.zoom { flex-shrink: 0; }
.pair-detail,.rank { margin-top: 16px; }.pair-detail { padding-bottom: 18px; border-bottom: 1px solid var(--line); }.rank .detail-head { margin-bottom: 8px; }.more { margin-top: 12px; }
.sheet-heading { display: flex; align-items: center; gap: 10px; }.sheet-heading small { color: var(--muted); font-weight: 400; }.sheet-heading button { display: grid; place-items: center; min-height: 32px; min-width: 32px; }
.sheet-body { --ranking-top: 0px; --ranking-bg: var(--panel); height: 100%; overflow-y: auto; overscroll-behavior: contain; padding: 0 16px max(16px, env(safe-area-inset-bottom)); background: var(--panel); }
@media(max-width: 720px) { .heading { margin-bottom: 16px; }.map-scroll { height: 400px; }.map-foot { gap: 6px; padding-left: 8px; } }
.edge line { vector-effect: non-scaling-stroke; }
.detail-fade-leave-active { pointer-events: none; }
@media (prefers-reduced-motion: no-preference) {
  .detail-fade-enter-active { transition: opacity 200ms ease-out; }
  .detail-fade-leave-active { transition: opacity 140ms ease-in; }
  .detail-fade-enter-from, .detail-fade-leave-to { opacity: 0; }
}
@media (min-width: 1000px) {
  .relationships { height: calc(100dvh - var(--site-header-height)); min-height: 420px; display: flex; flex-direction: column; padding: 18px 24px 0; }
  .relationships .heading { max-width: none; margin-bottom: 12px; }
  .relationships .heading { justify-content: flex-start; }
  :global(.relationships + .site-footer) { margin-top: 16px; }
  .relationships .loading-region { flex: 1; max-width: none; min-height: 0; }
  .workspace { display: grid; grid-template-columns: minmax(0, 1fr) clamp(340px, 30vw, 500px); gap: 24px; height: 100%; }
  .map-pane, .map-frame { display: flex; flex-direction: column; min-height: 0; }
  .map-frame, .map-scroll { flex: 1; min-height: 0; }
  .map-foot { flex-shrink: 0; }
  .inspector { min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; border-left: 1px solid var(--line); padding: 0 8px 16px 16px; }
  .inspector > :first-child { margin-top: 0; }
}
</style>
