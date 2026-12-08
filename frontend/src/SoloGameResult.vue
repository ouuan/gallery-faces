<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { NButton, NStatistic } from 'naive-ui';
import { RotateCcw } from '@lucide/vue';
import type { RouteLocationRaw } from 'vue-router';
import GameResultCard from './GameResultCard.vue';
import type { Filter } from './filters';

defineProps<{
  setupRoute: RouteLocationRaw;
  gameName: string;
  rules: string;
  filter: Filter; count: number; label: string; value: string; unit?: string; detail: string;
  breakdown?: { label: string; count: number; tone: 'success' | 'error' | 'muted' }[];
}>();
const heading = ref<HTMLElement | null>(null);
onMounted(() => heading.value?.focus());
</script>

<template>
  <GameResultCard :game-name="gameName" :rules="rules" :filter="filter" :setup-route="setupRoute" labelled-by="solo-result-title"
    :lines="[gameName, `已答 ${count} 题 · ${label} ${value}${unit ?? ''}`, detail]">
    <header class="result-heading">
      <h1 ref="heading" tabindex="-1"><small>{{ gameName }}</small><span id="solo-result-title">本局结果</span></h1>
      <span class="answered">已答 {{ count }} 题</span>
    </header>
    <div class="report">
      <div class="measure">
        <n-statistic :label="label" :value="value" tabular-nums :theme-overrides="{ valueFontSize: '3.5rem', valueFontWeight: '650' }">
          <template v-if="unit" #suffix><span class="unit">{{ unit }}</span></template>
        </n-statistic>
        <p>{{ detail }}</p>
      </div>
      <section class="breakdown" aria-label="作答分布"><h3>作答分布</h3>
        <slot v-if="count" name="distribution"><dl><div v-for="item in breakdown" :key="item.label" class="row">
          <dt>{{ item.label }}</dt><dd><span class="track" aria-hidden="true"><i :class="item.tone" :style="{ width: `${item.count / count * 100}%` }" /></span><span>{{ item.count }} 题</span></dd>
        </div></dl></slot>
        <p v-else>本局尚未提交答案</p>
      </section>
    </div>
    <template #actions>
    <n-button class="replay" type="primary" @click="$router.push(setupRoute)"><template #icon><RotateCcw :size="17" aria-hidden="true" /></template>再来一局</n-button>
    </template>
  </GameResultCard>
</template>

<style scoped>
.result-heading { display: flex; justify-content: space-between; align-items: end; gap: 12px; }
h1, h3, p, dl, dd { margin: 0; }
h1 { line-height: 1.25; font-size: clamp(1.5rem, 3vw, 2rem); }
h1 small { display: block; margin-bottom: 6px; font-size: .875rem; color: var(--accent); }
.answered, p, .unit { color: var(--muted); }
.report { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.3fr); align-items: center; gap: 40px; padding-block: 28px; border-bottom: 1px solid var(--line); }
.measure { min-width: 0; }
.measure :deep(.n-statistic-value) { line-height: 1.18; overflow-wrap: anywhere; }
.unit { font-size: 20px; font-weight: 500; }
.measure p { margin-top: 12px; }
.breakdown h3 { margin-bottom: 12px; font-size: 16px; }
.row, dd { display: grid; align-items: center; gap: 12px; }
.row { grid-template-columns: 3em minmax(0, 1fr); padding-block: 6px; }
dd { grid-template-columns: minmax(0, 1fr) auto; text-align: end; }
dd > span:last-child { min-width: 4ch; }
.track { background: var(--line); height: 8px; border-radius: 2px; overflow: hidden; }
.track i { display: block; height: 100%; }
.success { background: var(--success); } .error { background: var(--error); } .muted { background: var(--muted); }
.replay { min-width: 9rem; margin-inline-start: auto; }
@media (max-width: 600px) {
  .report { grid-template-columns: minmax(0, 1fr); gap: 24px; padding-block: 24px; }
  .replay { grid-column: 1 / -1; width: 100%; }
}
</style>
