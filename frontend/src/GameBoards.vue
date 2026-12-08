<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { NButton } from 'naive-ui';
import { Trophy } from '@lucide/vue';
import './challenge.css';
import { api } from './api';
import { filterOnlyQuery, fromQuery } from './filters';
import { boardLabels, boardUnavailable, parseRules, ruleQuery, ruleSummary } from './game-rules';
import GameFilterSummary from './GameFilterSummary.vue';
import GameBoardRecords from './GameBoardRecords.vue';
import GameShareCode from './GameShareCode.vue';
import { usePageTitle } from './page-title';
import type { components } from './schema';

type Board = components['schemas']['Board'];
const route = useRoute();
const game = computed(() => String(route.params.game)), path = computed(() => '/' + game.value);
const history = computed(() => game.value === 'history-quiz');
const filter = computed(() => fromQuery(route.query)), settings = computed(() => parseRules(route.query, history.value));
const scope = computed(() => String(route.params.scope)), rules = computed(() => ruleQuery(settings.value, filter.value, history.value));
const multiplayer = computed(() => route.query.room === '1');
const unavailable = computed(() => boardUnavailable(settings.value, multiplayer.value));
const setupQuery = computed(() => ruleQuery(settings.value, filter.value, history.value, multiplayer.value));
const title = computed(() => `${history.value ? '史官测验' : '认脸挑战'} · ${boardLabels[scope.value as keyof typeof boardLabels]}`);
usePageTitle(() => title.value);
const nickname = localStorage.getItem('game:nickname')?.trim();
const detail = ref<components['schemas']['BoardView']>(), boards = ref<components['schemas']['ListedBoard'][]>(), error = ref(''), retry = ref(0);
watch([() => route.fullPath, retry], async (_, __, cleanup) => {
  const controller = new AbortController(); cleanup(() => controller.abort());
  detail.value = undefined; boards.value = undefined; error.value = '';
  const body = { settings: settings.value, filters: { ...filterOnlyQuery(filter.value), include_no_faces: filter.value.include_no_faces },
    nickname: scope.value !== 'current' && nickname ? nickname : undefined };
  const options = { method: 'POST', body: JSON.stringify(body), signal: controller.signal };
  try {
    if (scope.value === 'current') detail.value = await api(`${path.value}/boards/current`, options);
    else boards.value = await api(`${path.value}/boards/list?scope=${scope.value}`, options);
  } catch (cause) { if (!controller.signal.aborted) error.value = (cause as Error).message; }
}, { immediate: true });
const boardQuery = (board: Board) => ruleQuery(board.settings, fromQuery(board.filters), history.value);
</script>
<template>
  <main class="boards challenge-page" :class="{ 'history-challenge': history }"><header><div><h1><Trophy aria-hidden="true" />{{ history ? '史官测验' : '认脸挑战' }} · 排行榜</h1><p v-if="scope !== 'current' && nickname" class="nickname">当前昵称：{{ nickname }}</p></div><router-link :to="{ path: multiplayer ? path + '/rooms' : path, query: setupQuery }">返回游戏</router-link></header>
    <nav class="game-nav" aria-label="榜单范围"><template v-for="(label, key) in boardLabels" :key="key">
      <span v-if="key === 'current' && unavailable" role="link" aria-disabled="true" :title="unavailable">{{ label }}</span>
      <router-link v-else :to="{ path: `${path}/boards/${key}`, query: route.query }" :aria-current="scope === key ? 'page' : undefined">{{ label }}</router-link>
    </template></nav>
    <GameFilterSummary v-if="scope === 'filters'" class="scope-filter" :filter="filter" />
    <p v-if="error" role="alert">{{ error }} <n-button @click="retry++">重试</n-button></p>
    <template v-else-if="detail"><div class="current-board"><div class="board-info"><h2>{{ ruleSummary(detail.board.settings, history) }}</h2><GameFilterSummary :filter="fromQuery(detail.board.filters)" />
      <router-link :to="{ path, query: boardQuery(detail.board) }">按此规则开局</router-link></div>
      <GameShareCode :to="{ path: route.path, query: rules }" label="榜单链接" /></div>
      <GameBoardRecords :board="detail" :nickname="nickname" />
    </template>
    <template v-else-if="boards"><p v-if="!boards.length">暂无榜单</p><div v-else><article v-for="board in boards" :key="board.id" class="board-row">
      <div class="board-info"><h2><router-link :to="{ path: path + '/boards/current', query: boardQuery(board) }">{{ ruleSummary(board.settings, history) }}</router-link></h2>
        <GameFilterSummary v-if="scope === 'all'" :filter="fromQuery(board.filters)" /></div>
      <div class="board-actions">
        <strong v-if="board.my_rank != null">我的排名 {{ board.my_rank }} / {{ board.members }}</strong>
        <span v-else>{{ board.members }} 人上榜</span>
        <router-link :to="{ path, query: boardQuery(board) }">按此规则开局</router-link></div></article></div></template>
    <p v-else role="status">正在读取榜单…</p>
  </main>
</template>
<style scoped>
.boards { width: min(100%, 960px); margin-inline: auto; padding: 20px 28px 40px; display: grid; align-content: start; gap: 20px; }
header, .board-row, .board-actions { display: flex; align-items: baseline; justify-content: space-between; gap: 0 16px; flex-wrap: wrap; }
header, article, .scope-filter { border-bottom: 1px solid var(--line); }
.scope-filter { padding-bottom: 16px; }
.game-nav [aria-disabled=true] { display: grid; place-items: center; color: var(--muted); }
article { padding-block: 8px 12px; }
.board-info { flex: 1 1 24rem; min-width: 0; display: grid; gap: 8px; }
.current-board { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: 16px; }
.current-board .share-code { margin-top: calc(4px - var(--qr-quiet-zone)); }
.current-board .board-info > a { justify-self: start; }
.board-actions { align-items: center; font-variant-numeric: tabular-nums; }
.board-actions span, .nickname { color: var(--muted); }
.nickname { margin: 0 0 8px; overflow-wrap: anywhere; }
h2 { font-size: 1.1rem; }
a { display: inline-flex; min-height: 44px; align-items: center; }
@media (max-width: 599px) {
  .boards { padding: 8px 16px 28px; gap: 16px; }
  .board-actions { width: 100%; }
}
</style>
