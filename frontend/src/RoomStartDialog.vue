<script setup lang="ts">
import { computed, ref, watchPostEffect } from 'vue';
import { NButton, NModal } from 'naive-ui';
import type { RoomView } from './use-game-room';
import RoomPlayerName from './RoomPlayerName.vue';

const props = defineProps<{ room: RoomView; seconds: number | null; busy: boolean; syncError: string }>();
const emit = defineEmits<{ action: [action: 'start_ready' | 'force_start' | 'leave'] }>();
const online = computed(() => props.room.players.filter(player => player.online));
const ready = computed(() => online.value.filter(player => player.ready));
const host = computed(() => props.room.me === props.room.host);
const confirmed = computed(() => ready.value.some(player => player.id === props.room.me));
const primary = ref<InstanceType<typeof NButton> | null>(null);
watchPostEffect(() => primary.value?.$el.focus());
</script>

<template>
  <n-modal :show="true" :auto-focus="false" :mask-closable="false" :close-on-esc="false">
    <section class="start-dialog" role="dialog" aria-modal="true" aria-labelledby="start-title">
      <header>
        <h2 id="start-title">游戏即将开始</h2>
        <p>全员准备即开局，<span role="timer">{{ seconds }} 秒</span>后自动开始。</p>
      </header>
      <strong class="progress" role="status">已准备 {{ ready.length }} / {{ online.length }} 人</strong>
      <ul aria-label="玩家准备情况" tabindex="0">
        <li v-for="player in room.players" :key="player.id">
          <span><RoomPlayerName :player="player" :players="room.players" /><small v-if="player.id === room.me">你</small><small v-if="player.id === room.host">房主</small></span>
          <span class="state" :class="{ ready: player.online && player.ready }">{{ !player.online ? '离线' : player.ready ? '已准备' : '待准备' }}</span>
        </li>
      </ul>
      <p v-if="syncError" role="status">{{ syncError }}</p>
      <footer>
        <n-button quaternary :disabled="busy" @click="emit('action', 'leave')">离开房间</n-button>
        <n-button ref="primary" :type="!host && confirmed ? 'default' : 'primary'" :disabled="busy" :aria-disabled="busy || (!host && confirmed)" @click="!busy && (host || !confirmed) && emit('action', host ? 'force_start' : 'start_ready')">{{ host ? '直接开始' : confirmed ? '已准备' : '准备' }}</n-button>
      </footer>
    </section>
  </n-modal>
</template>

<style scoped>
.start-dialog { box-sizing: border-box; display: flex; flex-direction: column; width: min(400px, calc(100% - 32px)); max-height: calc(100dvh - 32px); overflow-y: auto; padding: clamp(16px, 5vw, 24px); border-radius: 10px; background: var(--panel); color: var(--text); }
h2 { margin: 0; font-size: 1.25rem; }
p { margin: 4px 0 0; color: var(--muted); }
[role="timer"] { font-variant-numeric: tabular-nums; white-space: nowrap; }
.progress { margin-top: 20px; }
ul { min-height: 3em; margin: 4px 0 0; padding: 0; overflow-y: auto; overscroll-behavior: contain; }
li { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; padding-block: 8px; border-bottom: 1px solid var(--line); }
small { margin-inline-start: 6px; color: var(--muted); white-space: nowrap; }
.state { color: var(--muted); flex: none; }
.ready { color: var(--accent); }
footer { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 12px; margin-top: 20px; }
footer button { min-height: 44px; }
footer button[aria-disabled="true"] { background: var(--panel); color: var(--muted); cursor: default; }
</style>
