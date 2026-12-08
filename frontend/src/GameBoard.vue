<script setup lang="ts">
import { computed, ref, watch, watchEffect } from 'vue';
import { Check, Flag, Grid2X2, X, ZoomIn } from '@lucide/vue';
import { NButton } from 'naive-ui';
import { facePosition } from './api';
import { cropBox, croppedImageStyle, faceZoom, gridViewport } from './face-game';
import { visibleCells } from './face-grid';
import { useReviewShortcuts } from './review-shortcuts';
import { nativeKeyAction } from './game-keyboard';
import LoadingOverlay from './LoadingOverlay.vue';
import RoomPlayerName from './RoomPlayerName.vue';
import type { RoomPlayer } from './room-player';
import type { components } from './schema';

const props = withDefaults(defineProps<{ photo?: components['schemas']['RoomPhoto'] | null; cropped: boolean; revealed: boolean;
  pendingChoices?: number; preloading?: boolean;
  locked: boolean; selected?: number | null; correctId?: number | null; answerName?: string | null; voided?: boolean;
  gridSize: number; order?: number[]; started?: number | null; interval?: number; reviewCells?: number | null; reviewLabel?: string; wrongChoices?: (number | null)[];
  tallies?: components['schemas']['ChoiceTally'][] | null; players?: RoomPlayer[] }>(), { reviewLabel: '按住查看答对时的格子', players: () => [] });
const emit = defineEmits<{ choose: [choice: number | null, cells: number]; loaded: [] }>();
const imageReady = ref(false), failed = ref(false);
const preview = ref<'zoom' | 'grid' | null>(null);
const zoomed = computed(() => preview.value === 'zoom');
const liveGrid = computed(() => !!props.order && !props.revealed);
const canReview = computed(() => props.revealed && !!props.order && props.reviewCells != null && !props.voided);
const grid = computed(() => liveGrid.value || (canReview.value && preview.value === 'grid'));
const crop = computed(() => props.cropped && (!props.revealed || grid.value));
const liveCells = ref(0);
const gridStart = computed(() => props.photo && liveGrid.value ? props.started : null);
const shown = computed(() => props.revealed ? props.reviewCells ?? 0 : liveCells.value);
watchEffect(cleanup => {
  const order = props.order, start = gridStart.value, seconds = props.interval;
  liveCells.value = 0;
  if (!order || start == null || !seconds) return;
  let timer: number;
  function tick() {
    const elapsed = performance.now() - start!;
    const count = visibleCells(elapsed, seconds!, order!.length);
    liveCells.value = count;
    if (count < order!.length) timer = window.setTimeout(tick, Math.max(1, (count + 1) * seconds! * 1000 - elapsed));
  }
  tick(); cleanup(() => clearTimeout(timer));
});
const visible = computed(() => new Set(props.order?.slice(0, shown.value)));
const resultLabels = { right: '你答对了', 'answer-key': '正确答案', wrong: '已答错' };
function optionResult(id: number | null): keyof typeof resultLabels | undefined {
  if (props.voided) return;
  if (props.revealed && id === props.correctId) return id === props.selected ? 'right' : 'answer-key';
  if (props.wrongChoices?.includes(id) || (props.revealed && id === props.selected)) return 'wrong';
}
const choices = computed(() => [...(props.photo?.choices ?? []), { id: null, name: '都不是' }].map(choice => {
  const tally = props.revealed ? props.tallies?.find(item => item.choice === choice.id) : undefined;
  const voter = props.players.find(player => player.id === tally?.player_id);
  return { ...choice, result: optionResult(choice.id), tally, voter };
}));
function unavailable(choice: number | null) {
  return props.locked || props.revealed || !props.photo || (grid.value && shown.value === 0) || !!props.wrongChoices?.includes(choice);
}
function choose(choice: number | null) {
  if (!unavailable(choice)) emit('choose', choice, shown.value);
}
const shortcuts = Object.fromEntries(['1', '2', '3', '4', '5', ' '].map((key, index) => {
  const choice = () => key === ' ' ? null : choices.value[index]?.id;
  return [key, { enabled: () => { const id = choice(); return id !== undefined && !unavailable(id); },
    run: () => { const id = choice(); if (id !== undefined) choose(id); } }];
}));
useReviewShortcuts(shortcuts, event => !nativeKeyAction(event));
const bounds = computed(() => {
  const photo = props.photo;
  if (!photo) return [0, 0, 1, 1] as const;
  if (crop.value) return cropBox(photo.box, photo.width, photo.height);
  if (grid.value) return gridViewport(photo.box, photo.width, photo.height);
  return [0, 0, photo.width, photo.height] as const;
});
const frame = computed(() => {
  const [, , width, height] = bounds.value;
  const ratio = width / height;
  const nativeWidth = grid.value && props.photo ? Math.min(props.photo.width, props.photo.height * ratio) : width;
  return { width: `min(100%, ${crop.value ? '100%' : nativeWidth + 'px'}, ${ratio * 100}cqh)`, aspectRatio: `${width} / ${height}` };
});
watch(() => props.revealed, () => { preview.value = null; });
function holdPreview(event: PointerEvent, mode: 'zoom' | 'grid') {
  if (!event.isPrimary || event.button !== 0 || !imageReady.value) return;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  preview.value = mode;
}
function releasePreview(mode: 'zoom' | 'grid') {
  if (preview.value === mode) preview.value = null;
}
const targetStyle = computed(() => {
  if (!props.photo) return;
  const { box } = props.photo;
  const [left, top, width, height] = bounds.value;
  return facePosition([box[0]! - left, box[1]! - top, box[2]!, box[3]!], width, height);
});
const imageStyle = computed(() => {
  if (!props.photo) return;
  const { width, height } = props.photo;
  if (crop.value || grid.value) {
    return croppedImageStyle(bounds.value, width, height);
  }
  if (!zoomed.value) return;
  const { scale, left, top } = faceZoom(props.photo.box, width, height);
  return { transform: `translate(${left * 100}%, ${top * 100}%) scale(${scale})` };
});
</script>

<template>
  <div class="game-layout">
    <div class="game-picture">
      <slot v-if="!photo" name="placeholder" />
      <div v-else-if="failed" role="alert">照片加载失败 <n-button @click="failed = false">重试加载照片</n-button></div>
      <div v-else class="game-frame" :class="{ preloading }" :style="frame">
        <img :src="photo.image_url" :style="imageStyle" alt="题目照片" @load="imageReady = true; emit('loaded')" @error="imageReady = false; failed = true" />
        <div v-if="grid && order" class="grid-mask" aria-hidden="true" :style="{ '--side': gridSize }">
          <i v-for="cell in gridSize ** 2" :key="cell" :class="{ covered: !visible.has(cell - 1) }" />
        </div>
        <span v-if="imageReady && !crop && !zoomed" class="target-face" :class="{ 'grid-target': grid }" :style="targetStyle" aria-label="要辨认的人脸" />
        <LoadingOverlay :show="!imageReady || !!preloading" center label="正在加载照片…" />
      </div>
    </div>
    <div v-if="photo || pendingChoices" class="game-controls" :inert="!photo">
        <div class="game-prompt-row">
          <h2 id="game-prompt">{{ crop ? '这是谁？' : '框中的是谁？' }}</h2>
          <n-button v-if="revealed || (!cropped && !liveGrid)" quaternary circle :disabled="!imageReady" aria-label="按住放大人脸" title="按住放大人脸"
            @pointerdown="holdPreview($event, 'zoom')" @lostpointercapture="releasePreview('zoom')" @contextmenu.prevent
            @keydown.space.prevent="preview = 'zoom'" @keydown.enter.prevent="preview = 'zoom'" @keyup.space.prevent="releasePreview('zoom')" @keyup.enter.prevent="releasePreview('zoom')" @blur="releasePreview('zoom')">
            <ZoomIn :size="18" aria-hidden="true" />
          </n-button>
          <n-button v-if="canReview" quaternary circle :disabled="!imageReady" :aria-label="reviewLabel" :title="reviewLabel"
            @pointerdown="holdPreview($event, 'grid')" @lostpointercapture="releasePreview('grid')" @contextmenu.prevent
            @keydown.space.prevent="preview = 'grid'" @keydown.enter.prevent="preview = 'grid'" @keyup.space.prevent="releasePreview('grid')" @keyup.enter.prevent="releasePreview('grid')" @blur="releasePreview('grid')">
            <Grid2X2 :size="18" aria-hidden="true" />
          </n-button>
          <span v-if="grid && order && (revealed || gridStart != null)" class="grid-progress">已显示 {{ shown }} / {{ order.length }} 格</span>
        </div>
        <div v-if="!photo" class="game-options" aria-hidden="true">
          <span v-for="index in pendingChoices" :key="index" class="option-placeholder" />
          <span class="option-placeholder fallback" />
        </div>
        <div v-else class="game-options" role="group" aria-labelledby="game-prompt">
          <button v-for="(choice, index) in choices" :key="choice.id ?? 'none'" type="button" :disabled="unavailable(choice.id)" :aria-keyshortcuts="String(index + 1)"
            :aria-description="choice.result && resultLabels[choice.result]" :title="choice.result && resultLabels[choice.result]"
            :class="[choice.result, { fallback: choice.id === null, selected: !revealed && choice.id === selected }]"
            @click="choose(choice.id)">
            <span aria-hidden="true" class="option-index">{{ index + 1 }}</span>
            <span class="option-label">{{ choice.name }}<template v-if="revealed && !voided && choice.id === null && correctId === null && answerName">（{{ answerName }}）</template>
              <small v-if="choice.tally" class="option-tally"><RoomPlayerName v-if="choice.voter" :player="choice.voter" :players="players" truncate /><template v-else>{{ choice.tally.nickname ?? `${choice.tally.count} 人` }}</template></small>
            </span>
            <Check v-if="choice.result === 'right'" :size="16" aria-hidden="true" />
            <Flag v-else-if="choice.result === 'answer-key'" :size="16" aria-hidden="true" />
            <X v-else-if="choice.result === 'wrong'" :size="16" aria-hidden="true" />
          </button>
        </div>
      <slot v-if="photo" :grid-complete="liveGrid && liveCells === order?.length" />
    </div>
  </div>
</template>

<style scoped>
.game-layout { display: grid; grid-template-columns: minmax(0, 2fr) minmax(280px, 1fr); gap: 28px; align-items: start; }
.game-picture { position: sticky; top: calc(var(--site-header-height) + 16px); display: grid; grid-template: 100% / 100%; place-items: center; container-type: size; height: 64svh; }
.game-frame { position: relative; overflow: hidden; border-radius: 4px; }
.preloading img, .preloading .target-face, .preloading .grid-mask { visibility: hidden; }
.grid-mask { position: absolute; inset: -1px; display: grid; grid-template: repeat(var(--side), 1fr) / repeat(var(--side), 1fr); pointer-events: none; }
.grid-mask .covered { background: var(--panel); box-shadow: inset 0 0 0 1px var(--line); }
.grid-progress { margin-inline-start: 8px; color: var(--muted); font-variant-numeric: tabular-nums; }
.game-frame img { position: absolute; inset: 0; width: 100%; height: 100%; max-width: none; transform-origin: top left; }
.target-face { position: absolute; border: 3px solid white; outline: 2px solid #222; pointer-events: none; }
.grid-target { border-width: 2px; outline-width: 1px; opacity: .65; }
.game-controls { min-width: 0; }
.game-prompt-row { display: flex; align-items: center; flex-wrap: wrap; min-height: 44px; gap: 4px; }
.game-prompt-row button { width: 44px; height: 44px; touch-action: none; user-select: none; }
.game-options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: 12px; }
.game-options button, .option-placeholder {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 8px;
  min-height: 44px; padding: 8px 12px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--panel); color: var(--text); font-size: 14px; line-height: 1.6; text-align: start; overflow-wrap: anywhere;
}
.game-options .fallback, .game-options > :first-child:nth-last-child(2) { grid-column: 1 / -1; }
.game-options .fallback { background: transparent; color: var(--muted); }
.option-label { min-width: 0; }
.option-index { display: inline-grid; place-items: center; min-width: 1.75rem; height: 1.75rem; border-radius: 50%; background: var(--selection); color: var(--accent); font-weight: 700; font-variant-numeric: tabular-nums; }
.game-options :is(.right, .answer-key) .option-index { color: var(--on-action); background: var(--success); }
.game-options .wrong .option-index { color: var(--on-action); background: var(--error); }
.option-tally { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); font-variant-numeric: tabular-nums; }
.game-options button:disabled { cursor: default; color: var(--muted); }
@media (hover: hover) { .game-options button:enabled:hover { border-color: var(--accent); color: var(--accent); } }
.game-options button.right, .game-options button.answer-key { border-color: var(--success); background: var(--success-bg); color: var(--success); }
.game-options button.answer-key { border-style: dashed; }
.game-options button.wrong { border-color: var(--error); color: var(--error); }
.game-options button.selected { border-color: var(--accent); color: var(--accent); }
@media (max-width: 768px) and (orientation: portrait), (max-width: 599px) {
  .game-layout { grid-template-columns: minmax(0, 1fr); gap: 8px; }
  .game-picture { position: relative; top: auto; height: clamp(8rem, calc(100svh - var(--game-control-reserve, 29rem) - env(safe-area-inset-bottom)), min(48svh, 75vw)); }
  .game-options { margin-top: 4px; }
}
@media (min-width: 600px) and (orientation: landscape) and (max-height: 540px) {
  .game-layout { grid-template-columns: minmax(0, 1fr) minmax(280px, 1fr); gap: 16px; }
  .game-picture { height: max(9rem, calc(100svh - var(--site-header-height) - 7rem)); }
  .game-options { margin-top: 4px; }
}
</style>
