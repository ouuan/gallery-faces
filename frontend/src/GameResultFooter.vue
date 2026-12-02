<script setup lang="ts">
import type { RouteLocationRaw } from 'vue-router';
import GameShareCode from './GameShareCode.vue';

defineProps<{ summary: string; shareTo?: RouteLocationRaw }>();
</script>

<template>
  <div class="result-footer">
    <div class="result-details">
      <p class="result-rules"><strong>本局规则</strong> {{ summary }}</p>
      <slot />
    </div>
    <GameShareCode v-if="shareTo" :to="shareTo" label="开局链接" />
  </div>
</template>

<style scoped>
.result-footer { display: flex; align-items: flex-start; gap: 16px; margin-top: 20px; }
.result-details { display: grid; flex: 1; min-width: 0; gap: 16px; }
.result-footer .share-code { margin-top: calc(4px - var(--qr-quiet-zone)); }
.result-rules { margin: 0; color: var(--muted); line-height: 1.6; }
.result-rules strong { margin-inline-end: 4px; color: var(--text); }
@media (max-width: 600px) {
  .result-rules strong { display: block; margin: 0 0 4px; }
}
</style>
