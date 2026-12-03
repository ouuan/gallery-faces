<script setup lang="ts">
import { relationshipPhotos, type Filter } from './filters';
import type { Edge } from './relationship-layout';

defineProps<{ filter: Filter; edge: Edge }>();
</script>

<template>
  <span class="counts">
    <router-link class="relationship-count-link" :to="relationshipPhotos(filter, [edge.first, edge.second], true)" :aria-label="`双人照 ${edge.duos}`">{{ edge.duos.toLocaleString('zh-CN') }}</router-link>
    <span aria-hidden="true"> / </span>
    <router-link class="relationship-count-link" :to="relationshipPhotos(filter, [edge.first, edge.second])" :aria-label="`同框 ${edge.photos} 张`">{{ edge.photos.toLocaleString('zh-CN') }}</router-link>
  </span>
</template>

<style scoped>
.counts { white-space: nowrap; font-variant-numeric: tabular-nums; }
.counts span { color: var(--muted); }
</style>
