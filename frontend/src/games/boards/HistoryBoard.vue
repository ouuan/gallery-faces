<script setup lang="ts">
import { computed, ref } from 'vue';
import { NButton, NDatePicker } from 'naive-ui';
import { ChevronLeft, ChevronRight, Circle, Flag } from '@lucide/vue';
import { nativeKeyAction } from '../game-keyboard';
import { useReviewShortcuts } from '../../review/review-shortcuts';
import { dayLabel, dayNumber, difference, middleDay, type HistoryPhoto } from '../history-quiz';
import LoadingOverlay from '../../shared/LoadingOverlay.vue';
import { cropBox, croppedImageStyle } from '../face-game';

const props = defineProps<{ photo: HistoryPhoto | null; selected?: string | null; correct?: string | null; locked?: boolean; unanswered?: boolean; preloading?: boolean }>();
const emit = defineEmits<{ choose: [date: string]; change: [date: string]; loaded: [] }>();
const midpoint = computed(() => props.photo ? middleDay(props.photo) : 0);
const draft = ref(midpoint.value);
const day = computed(() => props.selected ? dayNumber(props.selected) : props.unanswered ? midpoint.value : draft.value);
const first = computed(() => props.photo ? dayNumber(props.photo.first_date) : 0), last = computed(() => props.photo ? dayNumber(props.photo.last_date) : 0);
const loaded = ref(false), failed = ref(false);
const crop = computed(() => props.photo?.box && !props.correct ? cropBox(props.photo.box, props.photo.width, props.photo.height) : null);
const disabled = computed(() => props.locked || !!props.correct || !props.photo);
const calendarOpen = ref(false);
function timelinePosition(value: number) {
  return (first.value === last.value ? 50 : 100 * (value - first.value) / (last.value - first.value)) + '%';
}
const firstLocal = computed(() => Date.parse(`${props.photo?.first_date}T00:00:00`));
const lastLocal = computed(() => Date.parse(`${props.photo?.last_date}T23:59:59.999`));
function outsideRange(timestamp: number) {
  return timestamp < firstLocal.value || timestamp > lastLocal.value;
}
function select(value: number) {
  draft.value = value;
  emit('change', dayLabel(value));
}
function submit() { if (!disabled.value) emit('choose', dayLabel(day.value)); }
useReviewShortcuts({
  arrowleft: { enabled: () => day.value > first.value, run: () => select(day.value - 1) },
  arrowright: { enabled: () => day.value < last.value, run: () => select(day.value + 1) },
  enter: { run: submit },
}, event => !disabled.value && !nativeKeyAction(event) && !calendarOpen.value);
</script>

<template>
  <div class="history-board">
    <div class="picture">
      <div v-if="failed" role="alert">照片加载失败 <n-button @click="failed = false">重试加载照片</n-button></div>
      <div v-else-if="photo" class="photo-frame" :class="{ cropped: crop }" :style="{ visibility: preloading ? 'hidden' : undefined,
        ...(crop && { aspectRatio: `${crop[2]} / ${crop[3]}`, width: `min(100%, ${100 * crop[2] / crop[3]}cqh)` }) }">
        <img :src="photo.image_url" :width="photo.width" :height="photo.height" :style="crop ? croppedImageStyle(crop, photo.width, photo.height) : undefined"
          alt="题目照片" @load="loaded = true; emit('loaded')" @error="loaded = false; failed = true" />
      </div>
      <LoadingOverlay :show="(!loaded || !!preloading) && !failed" center :label="photo ? '正在加载照片…' : '正在出题…'" />
    </div>
    <section class="controls">
      <h2>这张照片最早发布于哪一天？</h2>
      <div class="date-step"><n-button quaternary circle aria-label="前一天" title="前一天" :disabled="disabled || day <= first" @click="select(day - 1)"><ChevronLeft :size="20" /></n-button>
        <output v-if="(locked && !preloading) || correct || (photo && first === last)">{{ dayLabel(day) }}</output>
        <label v-else class="date-picker"><span class="sr-only">选择猜测日期</span>
          <n-date-picker v-model:show="calendarOpen" type="date" value-format="yyyy-MM-dd" format="yyyy-MM-dd" input-readonly :actions="null"
            :disabled="disabled" :formatted-value="photo ? dayLabel(day) : null" :is-date-disabled="outsideRange" @update:formatted-value="select(dayNumber($event))" />
        </label>
        <n-button quaternary circle aria-label="后一天" title="后一天" :disabled="disabled || day >= last" @click="select(day + 1)"><ChevronRight :size="20" /></n-button></div>
      <div class="relative"><input type="range" aria-label="猜测日期" :aria-valuetext="photo ? dayLabel(day) : undefined" :min="first" :max="last" step="1" :value="day" :disabled="disabled || first === last" @input="select(($event.target as HTMLInputElement).valueAsNumber)" />
        <div v-if="correct" class="timeline-marks" aria-hidden="true"><Circle class="guess-mark" :size="12" :style="{ left: timelinePosition(day) }" /><Flag class="date-mark" :size="14" :style="{ left: timelinePosition(dayNumber(correct)) }" /></div></div>
      <div class="bounds"><span>{{ photo?.first_date }}</span><span>{{ photo?.last_date }}</span></div>
      <div v-if="correct" class="result" role="status"><strong><Flag :size="15" aria-hidden="true" /> 最早来源：{{ correct }}</strong><span><Circle :size="13" aria-hidden="true" /> {{ unanswered ? '未答（按居中日期计）' : '你的猜测' }}：{{ dayLabel(day) }} · {{ difference(dayLabel(day), correct) }}</span><slot name="result" /></div>
      <template v-else-if="!locked || preloading"><n-button type="primary" :disabled="disabled" @click="submit">提交日期</n-button><small class="key-hint">← → 调整日期 · Enter 提交</small></template>
      <slot />
    </section>
  </div>
</template>

<style scoped>
.result svg { vertical-align: middle; }
.key-hint { display: inline-block; margin-inline: 5px; color: var(--muted); }
.history-board { display: grid; grid-template-columns: minmax(0, 2fr) minmax(270px, 1fr); align-items: start; gap: 28px; }
.picture { position: sticky; top: calc(var(--site-header-height) + 12px); display: grid; grid-template: 100% / 100%; place-items: center; container-type: size; height: 64svh; }
.photo-frame { @apply w-full h-full; }
.photo-frame.cropped { @apply relative h-auto overflow-hidden; }
.cropped img { position: absolute; max-width: none; }
.picture img { @apply w-full h-full object-contain min-h-0; }
.controls { min-width: 0; }
.date-step, .bounds { @apply flex items-center justify-between tabular-nums; }
.date-step { margin-top: 14px; }
.timeline-marks { position: absolute; inset: 0 8px; pointer-events: none; color: var(--accent); }
.timeline-marks svg { position: absolute; } .guess-mark { top: calc(50% - 6px); transform: translateX(-50%); fill: var(--panel); } .date-mark { bottom: calc(50% + 4px); }
.date-step button { @apply w-11 h-11; }
.date-picker { width: 148px; max-width: calc(100% - 88px); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
output { font-size: 22px; font-weight: 600; }
input[type=range] { display: block; width: 100%; height: 44px; margin: 0; accent-color: var(--accent); }
.bounds { min-height: 1lh; color: var(--muted); font-size: 13px; margin-bottom: 16px; }
.result { display: grid; gap: 4px; padding: 12px 16px; background: var(--selection); color: var(--accent); border-radius: 8px; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
@media (width < theme('breakpoint.md')) and (orientation: portrait), (width < theme('breakpoint.sm')) {
  .history-board { @apply grid-cols-1 gap-3; }
  .picture { position: relative; top: auto; width: 100%; height: clamp(9rem, calc(100svh - 24rem), 46svh); }
  .date-step { margin-top: 4px; }
}
</style>
