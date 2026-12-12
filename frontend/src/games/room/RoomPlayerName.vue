<script setup lang="ts">
import { computed } from 'vue';
import { duplicatePlayerId, playerLabel, type RoomPlayer } from './room-player';

const props = defineProps<{ player: RoomPlayer; players: readonly RoomPlayer[]; truncate?: boolean }>();
const id = computed(() => duplicatePlayerId(props.player, props.players));
</script>

<template>
  <span class="wrap-anywhere" :class="{ 'flex items-baseline': truncate }">
    <span :class="{ truncate }" :title="truncate ? playerLabel(player, players) : undefined">{{ player.name || '未填写昵称' }}</span><sup v-if="id !== undefined" class="whitespace-nowrap" :class="truncate ? 'flex-none self-start leading-[1.2]' : 'leading-0'">{{ id }}</sup>
  </span>
</template>
