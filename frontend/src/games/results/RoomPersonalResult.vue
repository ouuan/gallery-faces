<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { average, formatPoints } from '../history-quiz';
import GameResultCard from './GameResultCard.vue';
import type { RouteLocationRaw } from 'vue-router';
import type { Filter } from '../../filters/filters';
import { faceAccuracy } from '../face-game';
import { averageCells } from '../face-grid';
import type { RoomView } from '../room/use-game-room';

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
    <div class="mb-1.5 flex flex-wrap justify-between gap-x-4 gap-y-1 wrap-anywhere text-muted"><span>{{ gameName }} · 多人对战</span><strong>{{ name }}</strong></div>
    <h2 id="my-result-title" class="mb-3" ref="heading" tabindex="-1">我的战绩</h2>
    <div class="flex flex-wrap items-center gap-x-12 gap-y-3 border-b border-line pb-6">
      <div v-if="place" class="grid gap-1"><strong class="text-[2rem] leading-[1.25]">{{ place }}</strong><span class="text-muted">共 {{ room.players.length }} 位玩家</span></div>
      <div class="grid gap-1"><strong class="text-[1.15rem]">{{ performance[0] }}</strong><div class="flex flex-wrap gap-x-4 gap-y-1 text-muted"><span v-for="metric in performance.slice(1)" :key="metric">{{ metric }}</span></div></div>
    </div>
    <p v-if="pending" role="status">{{ pending }}</p>
  </GameResultCard>
</template>
