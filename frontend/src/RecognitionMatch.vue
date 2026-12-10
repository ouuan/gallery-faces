<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue';
import { ArrowRight, Info } from '@lucide/vue';
import { NPopover } from 'naive-ui';
import type { components } from './schema';

const props = defineProps<{
  number: number; photo: string; size: [number, number];
  face: components['schemas']['RecognitionFace'];
}>();
const hovered = ref(false), pinned = ref(false);
const expanded = computed(() => hovered.value || pinned.value);
const failedPortrait = ref<string>();
function scoreColor(score: number) {
  const strength = Math.min(1, Math.max(0, score / 0.8)) * 100;
  return strength <= 50
    ? `color-mix(in srgb, var(--match-mid) ${strength * 2}%, var(--error))`
    : `color-mix(in srgb, var(--success) ${(strength - 50) * 2}%, var(--match-mid))`;
}
const crop = computed(() => {
  const [width, height] = props.size;
  const [left, top, boxWidth, boxHeight] = props.face.box;
  return [left * width, top * height, boxWidth * width, boxHeight * height].join(' ');
});
let hideTimer: ReturnType<typeof setTimeout>;
const trigger = ref<HTMLElement>();
function enter(event: PointerEvent) {
  clearTimeout(hideTimer);
  if (event.pointerType === 'mouse') hovered.value = true;
}
function leave() { hideTimer = setTimeout(() => { hovered.value = false; }, 150); }
function outside(event: MouseEvent) { if (!trigger.value?.contains(event.target as Node)) close(); }
onBeforeUnmount(() => clearTimeout(hideTimer));
function toggle() {
  pinned.value = !pinned.value;
  hovered.value = false;
}
function close() { hovered.value = false; pinned.value = false; }
</script>

<template>
  <section class="match">
    <div class="summary">
      <div class="comparison">
      <svg class="crop" :viewBox="crop" preserveAspectRatio="xMidYMid slice" role="img" :aria-label="`人脸 ${number} 的局部照片`">
        <image :href="photo" :width="size[0]" :height="size[1]" />
      </svg>
      <template v-if="face.candidates.length">
        <ArrowRight :size="18" aria-hidden="true" />
        <img v-if="face.portrait && failedPortrait !== face.portrait" class="crop" :src="face.portrait" :alt="`${face.candidates[0].name}的参考人脸`" @error="failedPortrait = face.portrait" />
        <span v-else class="crop missing">暂无参考图</span>
      </template>
      </div>
      <span class="identity">
        <small>人脸 {{ number }}<template v-if="face.candidates.length"> 最像</template></small>
        <span v-if="face.candidates.length" class="person-name">{{ face.candidates[0].name }}</span>
        <span v-else>没有可匹配的人物</span>
        <span v-if="face.candidates.length" class="score">匹配度 <span :style="{ color: scoreColor(face.candidates[0].score) }">{{ face.candidates[0].score.toFixed(3) }}</span></span>
      </span>
      <n-popover v-if="face.candidates.length > 1" trigger="manual" placement="bottom-end" :show="expanded" :on-clickoutside="outside">
        <template #trigger>
          <button ref="trigger" class="rank-trigger" type="button" :aria-label="`查看人脸 ${number} 的完整候选排名`"
            :aria-expanded="expanded" :aria-controls="`rank-${number}`" @pointerenter="enter" @pointerleave="leave" @click="toggle" @keydown.esc="close">
            <Info :size="16" aria-hidden="true" />
          </button>
        </template>
        <ol :id="`rank-${number}`" aria-label="完整候选排名" @pointerenter="enter" @pointerleave="leave">
          <li v-for="candidate in face.candidates" :key="candidate.person_id"><span>{{ candidate.name }}</span><small :style="{ color: scoreColor(candidate.score) }">{{ candidate.score.toFixed(3) }}</small></li>
        </ol>
      </n-popover>
    </div>
  </section>
</template>

<style scoped>
.match { display: grid; grid-column: 1 / -1; grid-template-columns: subgrid; border-bottom: 1px solid var(--line); }
.summary { display: grid; grid-column: 1 / -1; grid-template-columns: subgrid; align-items: center; padding-block: 12px; }
.rank-trigger { display: grid; place-items: center; flex: none; width: 32px; height: 32px; padding: 0; border: 0; border-radius: 6px; background: transparent; color: inherit; cursor: pointer; }
.rank-trigger:hover, .rank-trigger:focus-visible { background: var(--selection); }
.crop { flex: none; width: 64px; height: 64px; border-radius: 6px; background: var(--panel); object-fit: cover; }
.comparison { display: flex; align-items: center; gap: 8px; color: var(--muted); }
.missing { display: grid; place-items: center; font-size: 12px; }
.comparison, .identity { margin-inline-end: 12px; }
.identity:has(> span:only-of-type):not(:has(.person-name)) { grid-column: 2 / -1; }
@container (max-width: 380px) {
  .comparison, .identity { margin-inline-end: 8px; }
  .comparison { gap: 4px; }
  .crop { width: clamp(44px, 15cqi, 56px); height: auto; aspect-ratio: 1; }
  .rank-trigger { width: 44px; height: 44px; }
}
.identity { display: grid; gap: 3px; min-width: 0; overflow-wrap: anywhere; }
.person-name { font-size: clamp(20px, 1.8vw, 24px); line-height: 1.25; }
.person-name { font-weight: 700; }
.score { color: var(--muted); font-size: 13px; }
small { color: var(--muted); font-size: 13px; } .score, li small { font-variant-numeric: tabular-nums; }
ol { min-width: 140px; max-width: min(280px, 65vw); margin: 0; padding-inline-start: 24px; } li { padding: 4px 0; overflow-wrap: anywhere; } li small { float: right; margin-inline-start: 12px; }
</style>
