<script setup lang="ts">
defineProps<{ limit: number; singleLife?: boolean }>();
</script>

<template>
  <p v-if="singleLife || limit === 0" class="round-hint">{{ singleLife ? '答错一题即淘汰' : '不限题数，可随时结束，不参与公开排名' }}</p>
</template>

<style scoped>
.round-hint { flex-basis: 100%; margin: 8px 0 0; color: var(--muted); }
</style>
