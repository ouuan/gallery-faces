<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { average, formatPoints } from './history-quiz';
import GameResultCard from './GameResultCard.vue';
import type { RouteLocationRaw } from 'vue-router';
import type { Filter } from './filters';
import { faceAccuracy } from './face-game';
import { averageCells } from './face-grid';
import type { RoomView } from './use-game-room';

const props = defineProps<{ gameName: string; name: string; rules: string; filter: Filter; setupRoute: RouteLocationRaw; room: RoomView; player: RoomView['players'][number]; rank: number | null; tied: boolean }>();
const totalDeviation = computed(() => props.room.history?.total_deviations[props.player.id] ?? 0);
const place = computed(() => props.rank ? `${props.tied ? '并列第' : '第'} ${props.rank} 名` : props.room.phase === 'finished' ? '暂无名次' : '');
const pending = computed(() => props.player.settlement === 'pending' ? '本题成绩待结算' : '');
const performance = computed(() => {
  const { room, player } = props;
  if (room.history) return [
    `${formatPoints(room.history.scores[player.id]!)} 分`, `平均偏差 ${average(totalDeviation.value, player.settled_rounds)}`,
    `已答 ${player.settled_rounds - player.unanswered} 题`, `未答 ${player.unanswered} 题`,
  ];
  if (room.settings.grid) return [
    room.settings.single_life ? `答对 ${player.correct} 题` : `${player.correct - player.wrong} 分`,
    `正确 ${player.correct}`, `错误 ${player.wrong}`, `答对时平均 ${averageCells(player.correct_cells ?? 0, player.correct)}`,
  ];
  const score = room.settings.single_life ? `已通过 ${player.correct} 题 · ${player.eliminated ? '已淘汰' : '存活'}` : `答对 ${player.correct} 题`;
  return [score, ...(!room.settings.single_life ? [`正确率 ${faceAccuracy(player.correct, player.wrong)}`] : []), `错误 ${player.wrong} 题`, `未答 ${player.unanswered} 题`];
});
const heading = ref<HTMLElement | null>(null);
onMounted(() => {
  heading.value?.focus({ preventScroll: true });
  window.scrollTo(0, 0);
});
</script>

<template>
  <GameResultCard :game-name="gameName" :rules="rules" :filter="filter" :setup-route="setupRoute" role="group" labelled-by="my-result-title"
    :lines="[`${gameName} · 多人对战`, name, place && `${place} · 共 ${room.players.length} 位玩家`, performance.join(' · '), pending].filter(Boolean)">
    <div class="result-identity"><span>{{ gameName }} · 多人对战</span><strong>{{ name }}</strong></div>
    <h2 id="my-result-title" ref="heading" tabindex="-1">我的战绩</h2>
    <div class="personal-score">
      <div v-if="place" class="place"><strong>{{ place }}</strong><span>共 {{ room.players.length }} 位玩家</span></div>
      <div class="measures"><strong>{{ performance[0] }}</strong><div><span v-for="metric in performance.slice(1)" :key="metric">{{ metric }}</span></div></div>
    </div>
    <p v-if="pending" role="status">{{ pending }}</p>
  </GameResultCard>
</template>

<style scoped>
.result-identity { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 16px; margin-bottom: 6px; color: var(--muted); overflow-wrap: anywhere; }
h2 { margin: 0 0 12px; }
.personal-score { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 48px; padding-bottom: 24px; border-bottom: 1px solid var(--line); }
.place, .measures { display: grid; gap: 4px; }
.place strong { font-size: 2rem; line-height: 1.25; }
.place span, .measures div { color: var(--muted); }
.measures strong { font-size: 1.15rem; }
.measures div { display: flex; flex-wrap: wrap; gap: 4px 16px; }
</style>
