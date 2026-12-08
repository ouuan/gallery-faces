<script setup lang="ts">
defineProps<{ rank: number }>();
const medals = ['🥇', '🥈', '🥉'];
</script>

<template>
  <span class="rank-medal"><span v-if="medals[rank - 1]" aria-hidden="true">{{ medals[rank - 1] }}</span>{{ rank }}</span>
</template>

<style scoped>
.rank-medal { display: inline-flex; align-items: center; gap: 3px; font-variant-numeric: tabular-nums; }
</style>
