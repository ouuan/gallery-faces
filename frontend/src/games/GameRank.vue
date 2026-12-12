<script setup lang="ts">
defineProps<{ rank: number }>();
const medals = ['🥇', '🥈', '🥉'];
</script>

<template>
  <span class="inline-flex items-center gap-[3px] tabular-nums"><span v-if="medals[rank - 1]" aria-hidden="true">{{ medals[rank - 1] }}</span>{{ rank }}</span>
</template>
