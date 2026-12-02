<script setup lang="ts">
import { computed } from 'vue';
import { duplicatePlayerId, playerLabel, type RoomPlayer } from './room-player';

const props = defineProps<{ player: RoomPlayer; players: readonly RoomPlayer[]; truncate?: boolean }>();
const id = computed(() => duplicatePlayerId(props.player, props.players));
</script>

<template>
  <span class="room-player-name" :class="{ truncated: truncate }"><span :title="truncate ? playerLabel(player, players) : undefined">{{ player.name || '未填写昵称' }}</span><sup v-if="id !== undefined">{{ id }}</sup></span>
</template>

<style scoped>
.room-player-name { overflow-wrap: anywhere; }
sup { white-space: nowrap; line-height: 0; }
.truncated { display: flex; align-items: baseline; }
.truncated > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.truncated > sup { flex: none; align-self: start; line-height: 1.2; }
</style>
