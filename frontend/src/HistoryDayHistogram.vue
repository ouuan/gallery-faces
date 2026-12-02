<script setup lang="ts">
import { computed } from 'vue';
import { dayHistogram } from './history-quiz';

const props = defineProps<{ counts: Record<string, number>; answered: number }>();
const bins = computed(() => dayHistogram(props.counts));
const peak = computed(() => Math.max(...bins.value.map(bin => bin.count)));
const complete = computed(() => bins.value.reduce((sum, bin) => sum + bin.count, 0) === props.answered);
</script>

<template>
  <figure v-if="complete" class="histogram">
    <dl><div v-for="bin in bins" :key="bin.start" class="bin">
      <dt>{{ bin.start }}<template v-if="bin.end !== bin.start">～<wbr>{{ bin.end }}</template></dt>
      <dd :aria-label="bin.count ? undefined : '0 题'"><span v-if="bin.count">{{ bin.count }} 题</span><i aria-hidden="true" :style="{ height: `${bin.count / peak * 80}px` }" /></dd>
    </div></dl>
    <figcaption>偏差天数（负数为猜早，正数为猜晚）</figcaption>
  </figure>
  <p v-else>本局未记录完整的偏差天数</p>
</template>

<style scoped>
.histogram, dl, dd, p { margin: 0; }
dl { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); }
.bin { display: flex; flex-direction: column; text-align: center; font-variant-numeric: tabular-nums; }
dt, figcaption, p { color: var(--muted); }
dt { order: 1; border-top: 1px solid var(--line); padding-top: 4px; font-size: 12px; overflow-wrap: anywhere; }
dd { height: 100px; padding-inline: 1px; display: flex; flex-direction: column; justify-content: end; font-size: 12px; }
dd span { line-height: 20px; }
dd i { flex: none; background: var(--accent); }
figcaption { margin-top: 8px; font-size: 13px; text-align: center; }
</style>
