<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue';
import { NTooltip } from 'naive-ui';
import RelationshipCounts from './RelationshipCounts.vue';
import type { Filter } from './filters';
import { fmtScore, partner, type Edge, type Person, type viewportRelations } from './relationship-layout';

const props = defineProps<{ view: ReturnType<typeof viewportRelations>; limit: number; people: Map<number, Person>; filter: Filter; focus: number | null }>();
defineEmits<{ select: [edge: Edge] }>();
const rows = computed(() => props.view.rows.slice(0, props.limit).map(edge => ({ edge,
  ids: props.focus !== null ? [partner(edge, props.focus)] : props.view.visible.has(edge.first) ? [edge.first, edge.second] : [edge.second, edge.first],
})));
const tip = useId(), hovering = ref(false), pinned = ref(false), keyboard = ref(false);
const trigger = ref<HTMLButtonElement>(), showTip = computed(() => hovering.value || pinned.value || keyboard.value);
const tipWidth = ref('21em'), placement = ref<'top-start' | 'top-end'>('top-end');
watch(showTip, (open, _, cleanup) => {
  if (!open || !trigger.value) return;
  function fit() {
    const bounds = trigger.value!.getBoundingClientRect();
    const leftRoom = bounds.right, rightRoom = document.documentElement.clientWidth - bounds.left;
    placement.value = leftRoom >= rightRoom ? 'top-end' : 'top-start';
    tipWidth.value = `min(21em, ${Math.floor(Math.max(leftRoom, rightRoom)) - 12}px)`;
  }
  fit();
  const resize = new ResizeObserver(fit);
  resize.observe(trigger.value.closest('table')!);
  const visibility = new IntersectionObserver(([entry]) => { if (!entry.isIntersecting) hide(); });
  visibility.observe(trigger.value);
  window.addEventListener('resize', fit);
  cleanup(() => { resize.disconnect(); visibility.disconnect(); window.removeEventListener('resize', fit); });
});
function hide() { hovering.value = pinned.value = keyboard.value = false; }
</script>

<template>
  <table v-if="rows.length" aria-label="同框关系排行榜"><thead><tr><th scope="col" aria-label="排名">#</th><th scope="col">{{ focus === null ? '人物' : '同框伙伴' }}</th>
    <th scope="col"><n-tooltip trigger="manual" :show="showTip" :to="true" :placement="placement" :style="{ width: tipWidth }" @clickoutside="hide">
      <template #trigger><button ref="trigger" class="score-help" aria-label="同框分的计算方式" :aria-describedby="showTip ? tip : undefined"
        @pointerenter="hovering = $event.pointerType === 'mouse'" @pointerleave="hovering = false" @click="pinned ? hide() : pinned = true"
        @focus="keyboard = ($event.target as HTMLElement).matches(':focus-visible')" @blur="hide" @keydown.esc.stop="hide">同框分</button></template>
      <span :id="tip" class="score-tip">每张照片计 1 分，由照片中所有已识别的人物对均分。同一对人物在同一帖子只取最高的单张分，再跨帖子相加。重复照片只计入最早的公开来源帖子。</span>
    </n-tooltip></th><th scope="col"><span class="count-columns"><span>双人</span><span>/</span><span>同框</span></span></th></tr></thead>
    <tbody><tr v-for="({ edge, ids }, index) in rows" :key="edge.first + ':' + edge.second"><td>{{ index + 1 }}</td>
      <td><button class="pair" :class="{ single: ids.length === 1 }" @click="$emit('select', edge)">
        <template v-for="(id, side) in ids" :key="id"><span v-if="side">·</span><span :class="{ muted: !view.visible.has(id) }" :title="view.visible.has(id) ? undefined : '画外人物'">{{ people.get(id)?.name }}</span></template>
      </button></td>
      <td>{{ fmtScore(edge.score) }}</td><td><RelationshipCounts class="count-columns" :edge="edge" :filter="filter" /></td></tr></tbody>
  </table>
  <p v-else class="muted">当前视野内没有同框关系</p>
</template>

<style scoped>
table { width: 100%; border-collapse: separate; border-spacing: 0; font-variant-numeric: tabular-nums; }
th, td { padding: 5px 4px; border-bottom: 1px solid var(--line); text-align: center; vertical-align: middle; }
th { position: sticky; top: 0; z-index: 1; padding-block: 8px; background: var(--ranking-bg, var(--bg)); color: var(--muted); font-size: 13px; font-weight: 500; }
td:first-child { color: var(--muted); }td:not(:nth-child(2)) { width: 1%; white-space: nowrap; }th { white-space: nowrap; }
button { border: 0; background: transparent; color: inherit; }
.pair, .count-columns { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 3px; }
th .count-columns { min-width: max-content; }
.pair { width: 100%; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); overflow-wrap: anywhere; padding: 5px 0; min-height: 36px; }.pair span:first-child { text-align: right; }.pair span:last-child { text-align: left; }.pair:hover { text-decoration: underline; }
.pair.single { display: block; text-align: center; }
.score-help { display: block; margin-inline: auto; padding: 0; font: inherit; text-decoration: underline dotted; text-underline-offset: 3px; cursor: help; }.score-help::after { content: ''; position: absolute; inset: 0; }.score-help:hover,.score-help:focus-visible { color: var(--accent); }
.score-tip { display: block; max-height: calc(50dvh - 2.5rem); overflow: auto; white-space: normal; line-height: 1.6; }
@media (max-width: 999px) { th { top: var(--ranking-top, var(--site-header-height)); } }
</style>
