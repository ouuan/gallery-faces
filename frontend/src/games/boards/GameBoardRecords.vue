<script setup lang="ts">
import { dateLabel } from '../../api/api';
import GameRank from '../GameRank.vue';
import type { components } from '../../api/schema';

defineProps<{ board: components['schemas']['BoardView']; limit?: number; nickname?: string }>();
</script>

<template>
  <table v-if="board.records.length" aria-label="公开榜单成绩">
    <thead><tr><th scope="col">名次</th><th scope="col">昵称</th><th scope="col">成绩</th><th v-if="!limit" scope="col">上榜时间</th></tr></thead>
    <tbody><tr v-for="entry in board.records.slice(0, limit)" :key="entry.nickname" :class="{ 'own-row': entry.nickname === nickname }">
      <td class="place"><GameRank :rank="entry.rank" /></td><th scope="row">{{ entry.nickname }}<small v-if="entry.nickname === nickname"> · 我</small></th>
      <td>{{ board.board.game === 'history-quiz' ? `平均偏差 ${(entry.deviation / entry.rounds).toFixed(1)} 天` : `${entry.correct} 题` }}<template v-if="board.board.settings.grid && entry.correct"> · 平均 {{ (entry.cells / entry.correct).toFixed(1) }} 格</template></td>
      <td v-if="!limit"><time :datetime="entry.recorded_at">{{ dateLabel(entry.recorded_at).replace(' ', '\n') }}</time></td>
    </tr></tbody>
  </table>
  <p v-else class="empty">暂无上榜成绩</p>
</template>

<style scoped>
table { @apply w-full border-collapse tabular-nums; }
th, td { text-align: start; border-bottom: 1px solid var(--line); padding: 10px 8px; overflow-wrap: anywhere; }
thead th, time, .empty { color: var(--muted); }
thead th { @apply font-medium whitespace-nowrap; }
th:first-child, .place { width: 4em; padding-inline-start: 0; }
td:last-child, th:last-child { @apply text-end pe-0; }
time { font-size: .875rem; white-space: nowrap; }
@screen lt-sm {
  th, td { padding-inline: 4px; }
  time { @apply inline-block whitespace-pre; }
}
</style>
