<script setup lang="ts">
import { relationshipPhotos, type Filter } from '../filters/filters';
import type { Edge } from './relationship-layout';

defineProps<{ filter: Filter; edge: Edge }>();
</script>

<template>
  <span class="whitespace-nowrap tabular-nums">
    <router-link class="relationship-count-link" :to="relationshipPhotos(filter, [edge.first, edge.second], true)" :aria-label="`双人照 ${edge.duos}`">{{ edge.duos.toLocaleString('zh-CN') }}</router-link>
    <span class="text-muted" aria-hidden="true"> / </span>
    <router-link class="relationship-count-link" :to="relationshipPhotos(filter, [edge.first, edge.second])" :aria-label="`同框 ${edge.photos} 张`">{{ edge.photos.toLocaleString('zh-CN') }}</router-link>
  </span>
</template>
