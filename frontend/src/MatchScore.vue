<script setup lang="ts">
import { computed } from 'vue';

const props = defineProps<{ score: number }>();
const color = computed(() => {
  const strength = Math.min(1, Math.max(0, props.score / 0.8)) * 100;
  return strength <= 50
    ? `color-mix(in srgb, var(--match-mid) ${strength * 2}%, var(--error))`
    : `color-mix(in srgb, var(--success) ${(strength - 50) * 2}%, var(--match-mid))`;
});
</script>

<template>
  <span :style="{ color }">{{ score.toFixed(3) }}</span>
</template>

<style scoped>
span { font-variant-numeric: tabular-nums; }
</style>
