<script setup lang="ts">
import RelationshipCounts from './RelationshipCounts.vue';
import { fmtScore, type Edge, type Person } from './relationship-layout';
import type { Filter } from './filters';
defineProps<{ edge: Edge; people: Map<number, Person>; filter: Filter }>();
defineEmits<{ focus: [id: number] }>();
</script>

<template>
  <div class="pair-title"><button v-for="id in [edge.first, edge.second]" :key="id" @click="$emit('focus', id)">{{ people.get(id)!.name }}</button></div>
  <dl><div><dt>双人 / 同框</dt><dd><RelationshipCounts :edge="edge" :filter="filter" /></dd></div>
    <div><dt>同框帖子</dt><dd>{{ edge.posts.toLocaleString('zh-CN') }}</dd></div><div><dt>同框分</dt><dd>{{ fmtScore(edge.score) }}</dd></div></dl>
  <p class="muted">同框占入镜照片的比例：<span v-for="id in [edge.first, edge.second]" :key="id">{{ people.get(id)!.name }} {{ (edge.photos / people.get(id)!.photos * 100).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) }}%　</span></p>
</template>

<style scoped>
.pair-title { margin: 12px 0; }.pair-title button { border: 0; background: transparent; color: var(--text); padding: 4px 0; }.pair-title button + button::before { content: '×'; margin: 0 10px; color: var(--muted); }.pair-title button:hover { text-decoration: underline; }
dl { display: flex; flex-wrap: wrap; gap: 12px 32px; }dt { font-size: 13px; color: var(--muted); }dd { margin: 3px 0 0; font-size: 17px; font-weight: 600; }
</style>
