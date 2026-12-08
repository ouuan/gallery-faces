<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ArrowRight, CalendarDays, Copy, Gamepad2, RotateCcw, ScanFace, Trophy, Users } from '@lucide/vue';
import { NAlert, NButton, NCheckbox, NInput, useMessage } from 'naive-ui';
import { filterOnlyQuery, fromQuery, type Filter } from './filters';
import { rangeError } from './date-range';
import { useConfirm } from './confirm';
import { useGameRoom, type Settings } from './use-game-room';
import { useLibrary } from './store';
import { usePageTitle } from './page-title';
import GameBoard from './GameBoard.vue';
import { faceAccuracy } from './face-game';
import { averageCells, compareGrid, compareGridLife } from './face-grid';
import { boardUnavailable, parseRules, ruleQuery, ruleSummary } from './game-rules';
import GameSetup from './GameSetup.vue';
import GameNickname from './GameNickname.vue';
import GameRank from './GameRank.vue';
import { coloredTeams, teamMembers } from './game-setup';
import './challenge.css';
import GameRoomRules from './GameRoomRules.vue';
import GameResultFooter from './GameResultFooter.vue';
import { api } from './api';
import type { components } from './schema';
import RoomPersonalResult from './RoomPersonalResult.vue';
import RoomPlayerName from './RoomPlayerName.vue';
import RoomStartDialog from './RoomStartDialog.vue';
import { requestRoomNotifications, useRoomNotifications } from './room-notifications';
import { playerLabel } from './room-player';
import GameUpload from './GameUpload.vue';
import SoloGameResult from './SoloGameResult.vue';
import GameFilterSummary from './GameFilterSummary.vue';
import GameRoomSources from './GameRoomSources.vue';
import PersonSelect from './PersonSelect.vue';
import HistoryBoard from './HistoryBoard.vue';
import HistoryDayHistogram from './HistoryDayHistogram.vue';
import { average, closestResult, compareHistory, dayLabel, difference, formatPoints, middleDay } from './history-quiz';

const props = defineProps<{ history?: boolean; solo?: boolean }>();
const gamePath = props.history ? '/history-quiz' : '/face-game';
const route = useRoute(), router = useRouter(), toast = useMessage(), library = useLibrary();
const confirm = useConfirm();
const PostDetail = defineAsyncComponent(() => import('./PostDetail.vue'));
const postKey = computed(() => (props.solo || props.history) && typeof route.query.post === 'string' ? route.query.post : '');
const { code, token, room: live, busy, error, syncError, seconds, gridStarted, enter, act, refresh } = useGameRoom(props.history, props.solo);
const room = computed(() => live.value?.result ?? live.value);
const preparation = computed(() => live.value?.phase === 'preparing' ? `${live.value.match_id}:${live.value.stage}` : '');
const hiddenPreparation = ref('');
const resumeButton = ref<InstanceType<typeof NButton> | null>(null);
function focusResumeButton() {
  void nextTick(() => resumeButton.value?.$el.focus());
}
const canJoinMatch = computed(() => live.value?.result && !live.value.ending && (!live.value.round || (live.value.settings.allow_late_join && !live.value.settings.single_life)));
const gameName = props.history ? '史官测验' : '认脸挑战';
useRoomNotifications(live, gameName);
usePageTitle(() => postKey.value ? '帖子详情' : props.solo ? gameName : code.value ? `对战房间 ${code.value}` : '多人对战');
const filters = ref(fromQuery(route.query)), draftFilters = ref(filters.value);
const activeFilter = computed(() => room.value ? fromQuery(room.value.filters) : filters.value);
const query = computed(() => filterOnlyQuery(activeFilter.value));
const roomFilters = (value: Filter) => ({ ...filterOnlyQuery(value), include_no_faces: value.include_no_faces });
const nickname = ref(localStorage.getItem('game:nickname')?.trim() || '匿名玩家'), joinCode = ref(''), joining = ref(false);
watch(nickname, value => localStorage.setItem('game:nickname', value.trim()));
const setupPath = props.solo ? gamePath : gamePath + '/rooms';
const settings = ref(parseRules(route.query, !!props.history)), draftSettings = ref<Settings>({ ...settings.value });
const emptySelection = ref(route.query.pick === 'none'), draftEmpty = ref(false), loadingDefaults = ref(false);
const setupRevision = ref(0);
const editorQuery = computed(() => ({ ...ruleQuery(settings.value, filters.value, !!props.history, !props.solo), ...(emptySelection.value && { pick: 'none' }) }));
const freshSetup = computed(() => route.path === setupPath && !Object.keys(route.query).length);
watch(freshSetup, async (fresh, _, cleanup) => {
  if (!fresh) return;
  let active = true;
  cleanup(() => { active = false; loadingDefaults.value = false; });
  loadingDefaults.value = true;
  try {
    await library.load();
    if (!active) return;
    const people = teamMembers(coloredTeams(library.people, library.groups));
    filters.value = { ...fromQuery({}), people };
    emptySelection.value = !people.length;
  } catch (cause) {
    if (active) { error.value = (cause as Error).message; emptySelection.value = true; }
  } finally { if (active) loadingDefaults.value = false; }
}, { immediate: true });
const activeSettings = computed(() => room.value?.settings ?? settings.value);
const resultRules = computed(() => `${props.history ? '猜最早来源日期' : '看图认人'} · ${ruleSummary(activeSettings.value, !!props.history)}`);
const rules = computed(() => ruleQuery(activeSettings.value, activeFilter.value, !!props.history));
const setupRoute = computed(() => ({ path: setupPath, query: props.solo ? rules.value : ruleQuery(activeSettings.value, activeFilter.value, !!props.history, true) }));
const otherMode = computed(() => ({ path: props.solo ? gamePath + '/rooms' : gamePath,
  query: loadingDefaults.value ? {} : { ...ruleQuery(activeSettings.value, activeFilter.value, !!props.history, !!props.solo), ...(!room.value && emptySelection.value && { pick: 'none' }) } }));
const hasRuleBoard = computed(() => !boardUnavailable(activeSettings.value, !props.solo));
const boardRoute = computed(() => ({ path: `${gamePath}/boards/${hasRuleBoard.value ? 'current' : 'filters'}`,
  query: { ...setupRoute.value.query, ...(!props.solo && { room: '1' }) } }));
watch(() => route.fullPath, () => {
  if (route.path !== setupPath) return;
  const current = editorQuery.value;
  if (router.resolve({ path: setupPath, query: current }).fullPath !== route.fullPath) {
    filters.value = fromQuery(route.query); settings.value = parseRules(route.query, !!props.history); emptySelection.value = route.query.pick === 'none';
    setupRevision.value++;
  }
});
watch([editorQuery, loadingDefaults], ([value, loading]) => {
  if (!loading && route.path === setupPath && router.resolve({ path: setupPath, query: value }).fullPath !== route.fullPath)
    void router.replace({ path: setupPath, query: value });
}, { immediate: true });
const person = ref<number | null>(null), notFace = ref(false), content = ref(''), editing = ref(false), showLink = ref(false);
const me = computed(() => room.value?.players.find(player => player.id === room.value?.me));
const livePlayer = computed(() => live.value?.players.find(player => player.id === live.value?.me));
async function renamePlayer(name: string) {
  const result = await act('rename', { nickname: name });
  if (result?.players.find(player => player.id === result.me)?.name !== name) return false;
  nickname.value = name;
  return true;
}
const host = computed(() => me.value?.id === room.value?.host);
const online = computed(() => room.value?.players.filter(player => player.online).length ?? 0);
const record = computed(() => room.value?.history);
const closest = computed(() => room.value && record.value && closestResult(record.value, room.value.me));
const closestPlayers = computed(() => room.value?.players.filter(player => closest.value?.others.includes(player.id)) ?? []);
const deviation = (id: number) => record.value?.total_deviations[id] ?? 0;
type Player = NonNullable<typeof room.value>['players'][number];
function compare(first: Player, second: Player) {
  if (record.value) return compareHistory(record.value, first, second);
  const winner = room.value?.streak_winner;
  if (winner && first.id !== second.id && (first.id === winner || second.id === winner)) return first.id === winner ? -1 : 1;
  if (room.value?.settings.single_life && room.value.settings.grid) return compareGridLife(first, second);
  if (room.value?.settings.grid) return compareGrid(first, second);
  return Number(first.eliminated) - Number(second.eliminated) || second.correct - first.correct;
}
const ranking = computed(() => [...(room.value?.players ?? [])].sort((first, second) => compare(first, second) || first.id - second.id));
function rank(player: (typeof ranking.value)[number]) {
  return ranking.value.findIndex(item => compare(item, player) === 0) + 1;
}
const myRank = computed(() => me.value ? rank(me.value) : 0);
const tied = computed(() => ranking.value.some(player => player.id !== me.value?.id && rank(player) === myRank.value));
const survivors = computed(() => ranking.value.filter(player => !player.eliminated));
const eliminationOver = computed(() => room.value?.settings.single_life && survivors.value.length < (props.solo ? 1 : 2));
const lastRound = computed(() => (eliminationOver.value && !room.value?.grid_gap) || (room.value && room.value.settings.round_limit > 0 && room.value.round >= room.value.settings.round_limit));
const readyLabel = computed(() => props.solo ? lastRound.value ? '查看结果' : '下一题' : lastRound.value ? (me.value?.ready ? '等待结算' : '确认结算') : (me.value?.ready ? '已准备继续' : '继续'));
const myAnswered = computed(() => record.value ? record.value.settled - (me.value?.unanswered ?? 0) : (me.value?.correct ?? 0) + (me.value?.wrong ?? 0));
const myAccuracy = computed(() => faceAccuracy(me.value?.correct ?? 0, me.value?.wrong ?? 0, me.value?.disputed));
const soloFeedback = computed(() => {
  const view = room.value;
  return (faceId: number | null, feedbackId: number) => {
    if (view && room.value?.stage === view.stage && view.accepted === null && me.value?.answered && view.choice !== view.correct_choice && faceId === view.revealed_face_id)
      void act('dispute', { feedback_id: feedbackId });
  };
});
const voteName = computed(() => room.value?.proposal?.suggested_name || (room.value?.proposal?.not_face ? '不是人脸' : '无法确定人物'));
const proposer = computed(() => room.value?.players.find(player => player.id === room.value?.proposer));
const invite = computed(() => `${location.origin}${gamePath}/rooms/${code.value}`);
const phaseName = { lobby: '等待开局', preparing: '开局准备中', loading: props.solo ? '加载中' : '等待玩家加载照片', answer: '答题中', reveal: '答案揭晓', draft: '填写反馈', vote: '反馈投票', waiting: '等待出题', finished: '最终排名' };
const roundProgress = computed(() => {
  const view = room.value;
  if (!view) return '';
  const limit = view.settings.round_limit ? `/${view.settings.round_limit}` : '';
  return view.round ? `第 ${view.round}${limit} 题 · ${phaseName[view.phase]}` : phaseName[view.phase];
});
const canInvite = computed(() => !props.solo && room.value && !room.value.ending && room.value.phase !== 'finished' && (!room.value.round || (room.value.settings.allow_late_join && !room.value.settings.single_life)));
const beforeStart = computed(() => room.value?.phase === 'lobby' || room.value?.phase === 'preparing');
const personalResult = computed(() => !props.solo && (me.value?.settlement === 'pending' || me.value?.settlement === 'settled'));
const inRound = computed(() => room.value && !beforeStart.value && room.value.phase !== 'finished' && !personalResult.value);
async function confirmInMatch(message: string) {
  const view = room.value, credential = token.value, path = route.path;
  return !!view && await confirm(message) && route.path === path && token.value === credential && room.value?.match_id === view.match_id;
}
async function finishGame() {
  const message = props.solo ? '确定结束本局？结束后不能继续答题' : '确定结束你的游戏？本局将不再接受你的作答';
  if (await confirmInMatch(message) && inRound.value && (props.solo || me.value?.settlement === 'active')) await act('finish');
}
async function leaveRoom() {
  if (inRound.value) {
    let message = '确定离开房间？';
    if (me.value?.settlement === 'active') message += room.value?.settings.single_life && !me.value.eliminated
      ? '一命模式中途离开视为弃赛' : '中途离开可能无法上传本局成绩';
    if (!await confirmInMatch(message)) return;
  }
  await act('leave');
}
async function kickPlayer(player: Player) {
  if (!room.value || !await confirmInMatch(`确定将「${playerLabel(player, room.value.players)}」移出房间？`)) return;
  if (host.value && room.value?.phase === 'lobby' && room.value.players.some(member => member.id === player.id))
    await act('kick', { target_id: player.id });
}
const spectatorStatus = computed(() => me.value?.eliminated ? '已淘汰，正在观战' : '你将从下一题起参赛');
const showGuess = computed(() => inRound.value && !!record.value?.correct_date);
const showRank = computed(() => !beforeStart.value && (!record.value || record.value.settled > 0));
const isJoin = computed(() => Boolean(code.value) || joining.value);
const previewCode = computed(() => isJoin.value && !token.value ? code.value || joinCode.value.trim().toUpperCase() : '');
function tooFewPeople(filter: Filter, empty: boolean) {
  if (props.history) return false;
  const selected = new Set(filter.people);
  const count = selected.size ? library.people.filter(person => selected.has(person.id)).length : library.people.length;
  return empty || count < 2;
}
const tooFewSelected = computed(() => tooFewPeople(filters.value, emptySelection.value));
const tooFewDraft = computed(() => tooFewPeople(draftFilters.value, draftEmpty.value));
const entryDisabled = computed(() => (!props.solo && !nickname.value.trim()) || (isJoin.value ? previewCode.value.length !== 6 : loadingDefaults.value || emptySelection.value || tooFewSelected.value || !!rangeError(filters.value.start, filters.value.end)));
const preview = ref<components['schemas']['RoomPreview'] | null>(null), previewError = ref('');
const phaseHeading = ref<HTMLElement | null>(null);
const readyButton = ref<InstanceType<typeof NButton> | null>(null);
watch(() => !busy.value && !me.value?.ready && readyButton.value, button => {
  if (button && !postKey.value && !document.activeElement?.closest('[aria-modal="true"], [role="dialog"], [role="alertdialog"]')) {
    button.$el.focus({ preventScroll: true });
  }
}, { flush: 'post' });
watch(previewCode, async (target, _, cleanup) => {
  preview.value = null; previewError.value = '';
  if (target.length !== 6) return;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  try {
    const result = await api<components['schemas']['RoomPreview']>(`${gamePath}/rooms/${encodeURIComponent(target)}/preview`, { signal: controller.signal });
    if (!controller.signal.aborted) preview.value = result;
  } catch (cause) { if (!controller.signal.aborted) previewError.value = (cause as Error).message; }
}, { immediate: true });
watch(() => room.value?.phase, (phase, previous) => {
  editing.value = false;
  if (previous === 'preparing') void nextTick(() => phaseHeading.value?.focus());
  if (phase === 'draft') {
    person.value = null; notFace.value = false; content.value = '';
    library.load().catch(cause => { error.value = (cause as Error).message; });
  }
});
function enterRoom() {
  const name = nickname.value.trim();
  if (entryDisabled.value) return;
  if (!props.solo) requestRoomNotifications();
  if (isJoin.value) void enter(name, previewCode.value);
  else void enter(name, '', { settings: settings.value, filters: roomFilters(filters.value) });
}
async function copyInvite() {
  try { await navigator.clipboard.writeText(invite.value); toast.success('已复制邀请链接'); }
  catch { showLink.value = true; }
}
function editSettings() {
  if (!room.value) return;
  draftEmpty.value = false;
  draftSettings.value = { ...room.value.settings }; draftFilters.value = fromQuery(room.value.filters); editing.value = true;
}
async function saveSettings() {
  if (await act('settings', { settings: draftSettings.value, filters: roomFilters(draftFilters.value) }) && room.value) {
    settings.value = { ...room.value.settings };
    editing.value = false;
  }
}
</script>

<template>
  <main class="room-page challenge-page" :class="{ 'game-start': !token || !inRound, 'history-challenge': history }">
    <header v-if="!solo || room?.phase !== 'finished'" :class="inRound ? 'round-bar' : 'game-heading'">
      <h1 v-if="inRound && room" ref="phaseHeading" tabindex="-1"><component :is="history ? CalendarDays : ScanFace" class="round-icon" aria-hidden="true" />{{ roundProgress }}</h1>
      <h1 v-else><component :is="history ? CalendarDays : ScanFace" aria-hidden="true" />{{ gameName }}</h1>
      <div v-if="inRound" class="round-meta"><strong v-if="room?.phase === 'reveal' && seconds === 0" role="status">{{ lastRound ? '等待确认结算' : '等待有人继续' }}</strong>
      <strong v-else-if="seconds !== null" role="timer">{{ seconds }} 秒</strong></div>
      <GameNickname v-if="!token" v-model="nickname" />
      <GameNickname v-else-if="!solo && livePlayer" :model-value="livePlayer.name" :confirm-name="renamePlayer" /></header>
    <nav v-if="!code && !room" class="game-nav" aria-label="挑战大厅"><router-link :to="solo ? route.fullPath : otherMode" :aria-current="solo ? 'page' : undefined"><Gamepad2 />单人挑战</router-link><router-link :to="solo ? otherMode : route.fullPath" :aria-current="!solo ? 'page' : undefined"><Users />多人对战</router-link><router-link :to="boardRoute"><Trophy />排行榜</router-link></nav>
    <router-link v-else-if="solo && !inRound && room?.phase !== 'finished'" :to="otherMode">多人对战</router-link>
    <n-alert v-if="error" type="error" role="alert" closable @close="error = ''">{{ error }}</n-alert>
    <p v-if="syncError" role="status">{{ syncError }}</p>
    <form v-if="!token" class="entry setup-entry" aria-label="玩法设置" @submit.prevent="enterRoom">
      <h2 v-if="code">加入房间 {{ code }}</h2>
      <div v-else-if="!solo" class="tabs" aria-label="对战入口"><button type="button" :aria-pressed="!joining" @click="joining = false">创建房间</button><button type="button" :aria-pressed="joining" @click="joining = true">加入房间</button></div>
      <div v-if="isJoin" class="setup-columns"><div v-if="joining && !code" class="setup-fields">
      <label>房间码<n-input v-model:value="joinCode" :maxlength="6" placeholder="6 位房间码" :input-props="{ 'aria-label': '房间码', autocapitalize: 'characters' }" /></label>
      </div><div v-if="isJoin && preview" class="setup-fields">
        <strong>{{ phaseName[preview.phase] }} · {{ preview.members }}/12 人</strong>
        <GameRoomRules :settings="preview.settings" :history="history" />
        <GameFilterSummary :filter="fromQuery(preview.filters)" />
      </div>
      <p v-else-if="previewCode.length === 6" role="status">{{ previewError || '正在读取房间信息…' }}</p></div>
      <GameSetup v-if="!isJoin" :key="setupRevision" v-model="settings" v-model:filter="filters" v-model:empty-selection="emptySelection" :too-few-people="tooFewSelected" :loading="loadingDefaults" :history="history" :solo="solo"><n-button type="primary" attr-type="submit" :loading="busy" :disabled="entryDisabled">{{ solo ? '开始挑战' : '创建并进入' }}<ArrowRight :size="18" aria-hidden="true" /></n-button></GameSetup>
      <n-button v-else type="primary" attr-type="submit" :loading="busy" :disabled="entryDisabled">进入房间</n-button>
    </form>
    <p v-else-if="!room" role="status">正在连接房间…</p>
    <template v-else>
      <div v-if="me && solo && inRound" class="my-record" role="group" aria-label="本局统计">
        <strong>{{ record ? `平均偏差 ${average(deviation(me.id), record.settled)}` : `正确率 ${myAccuracy}` }}</strong><span>已答 {{ myAnswered }}<template v-if="room.settings.round_limit">/{{ room.settings.round_limit }}</template> 题</span>
        <template v-if="!record"><span>正确 {{ me.correct }}</span><span>错误 {{ me.wrong - (me.disputed ?? 0) }}</span><span>存疑 {{ me.disputed ?? 0 }}</span></template><span v-if="room.grid">答对时平均 {{ averageCells(me.correct_cells ?? 0, me.correct) }}</span>
      </div>
      <div v-else-if="me && inRound" class="my-record" role="group" aria-label="我的战绩"><strong>我的战绩</strong>
        <template v-if="record"><strong>{{ formatPoints(record.scores[me.id]!) }} 分</strong><span>平均偏差 {{ average(deviation(me.id), record.settled) }}</span><span>已结算 {{ record.settled }} 题 · 未答 {{ me.unanswered }}</span></template>
        <template v-else-if="room.settings.grid && !room.settings.single_life"><strong>{{ me.correct - me.wrong }} 分</strong><span>正确 {{ me.correct }}</span><span>错误 {{ me.wrong }}</span><span>答对时平均 {{ averageCells(me.correct_cells ?? 0, me.correct) }}</span></template>
        <template v-else-if="room.settings.single_life"><span>已通过 {{ me.correct }} 题</span><small>{{ me.eliminated ? '已淘汰' : '存活' }} · 剩余 {{ survivors.length }} 人</small></template>
        <template v-else><span>正确 {{ me.correct }}</span><span>错误 {{ me.wrong }}</span><span>未答 {{ me.unanswered }}</span></template>
      </div>
      <template v-if="inRound">
        <div v-if="room.phase === 'waiting'" class="actions"><p role="status">{{ room.message }}</p><n-button :disabled="busy" @click="act('start')">重新出题</n-button></div>
        <HistoryBoard v-else-if="record?.photo" :key="room.round" :preloading="room.phase === 'loading'" @loaded="me?.playing && act('image_loaded')" :photo="record.photo" :selected="record.my_guess" :correct="record.correct_date"
          :unanswered="!!record.correct_date && !!me?.playing && !me.answered" :locked="busy || room.phase !== 'answer' || !me?.playing || me.answered" @choose="guess_date => act('answer', { guess_date })">
          <template #result><span v-if="!solo && closest">{{ closest.prefix }}<template v-for="(player, index) in closestPlayers" :key="player.id">{{ index ? '、' : '' }}<RoomPlayerName :player="player" :players="room.players" /></template>{{ closest.suffix }}</span></template>
          <p v-if="!me?.playing" role="status">{{ spectatorStatus }}</p>
          <p v-else-if="room.phase === 'answer' && me.answered" role="status">已提交，等待揭晓</p>
          <n-button v-if="room.phase === 'reveal' && me?.playing" ref="readyButton" type="primary" :disabled="busy || me.ready" @click="act('ready')">{{ readyLabel }}</n-button>
          <GameRoomSources v-if="room.source_photo" :group-id="room.source_photo.group_id" :image-id="room.source_photo.image_id" :query="query" inline-post />
        </HistoryBoard>
        <GameBoard v-else-if="room.photo" v-slot="{ gridComplete }" :key="room.round" :photo="room.photo" :preloading="room.phase === 'loading'" :cropped="room.settings.cropped" :revealed="room.phase !== 'loading' && room.phase !== 'answer'" @loaded="me?.playing && act('image_loaded')"
          :order="room.grid?.order" :grid-size="room.settings.grid_size" :started="gridStarted" :interval="room.settings.grid_seconds" :wrong-choices="room.grid?.wrong_choices" :review-cells="room.grid?.correct_cells" :review-label="solo ? '按住查看作答时的格子' : undefined"
          :locked="busy || room.phase !== 'answer' || !me?.playing || me.answered || !!room.grid?.gave_up" :selected="me?.answered ? room.choice : undefined"
          :correct-id="room.correct_choice" :voided="room.void" :tallies="solo ? null : room.tallies" :players="room.players" :answer-name="room.accepted ? room.proposal?.suggested_name : room.answer_name" @choose="choice => act('answer', { choice })">
          <p v-if="!me?.playing" role="status">{{ spectatorStatus }}</p>
          <div v-else-if="!solo && room.grid && room.phase === 'answer'" class="grid-answer-help">
            <p role="status">{{ room.grid.gave_up ? (room.settings.single_life ? '本题不再作答，等待揭晓' : '已放弃本题，等待其他玩家') : room.settings.single_life ? '答错即淘汰' : '答对 +1 分，答错 −1 分，可继续抢答' }}</p>
            <n-button v-if="gridComplete && !room.grid.gave_up && (!room.settings.single_life || survivors.length > 1)" :disabled="busy" @click="act('give_up')">放弃作答</n-button>
          </div>
          <p v-else-if="!solo && room.phase === 'answer'" role="status">{{ me.answered ? '已提交，等待揭晓' : '请选择答案' }} · {{ room.players.filter(player => player.playing && player.answered).length }}/{{ room.players.filter(player => player.playing).length }} 人已答</p>
          <div v-if="room.phase === 'reveal' && me?.playing" class="actions round-actions"><n-button ref="readyButton" type="primary" :disabled="busy || me.ready" @click="act('ready')">{{ readyLabel }}</n-button><n-button v-if="!solo && room.accepted === null" :disabled="busy" @click="act('draft')">我要反馈</n-button></div>
          <n-button v-if="room.can_push_streak" :disabled="busy || me?.ready" @click="act('push_streak')">继续冲榜</n-button>
          <p v-if="room.grid_gap && survivors[0]" role="status"><RoomPlayerName :player="survivors[0]" :players="room.players" /> 还需答对 {{ room.grid_gap }} 题即可获胜，答错或超时即结束追分。</p>
          <p v-if="room.phase !== 'loading' && room.phase !== 'answer'" role="status">图库答案：{{ room.answer_name }}<template v-if="room.accepted !== null"> · {{ solo ? (me?.answered && room.choice !== room.correct_choice ? '本题已记为存疑' : '反馈已提交') : room.accepted ? (room.void ? '反馈已采纳，本题不计分' : `反馈已采纳，按${voteName}计分`) : '反馈未通过，保留原判' }}</template></p>
          <p v-if="lastRound && room.phase === 'reveal'" role="status">{{ !solo && room.settings.single_life && !room.settings.grid && survivors.length ? '结算后公布最终排名。连对仍在继续的赢家可选择冲榜。' : '本题结算后结束对战' }}</p>
          <template v-if="room.phase === 'draft'"><p role="status"><RoomPlayerName v-if="proposer" :player="proposer" :players="room.players" /> 正在填写反馈，已暂停切题</p>
            <form v-if="room.proposer === room.me" class="feedback" @submit.prevent="act('submit', { suggested_person_id: notFace ? null : person, not_face: notFace, content })">
              <PersonSelect v-model="person" :disabled="notFace" accessible-label="建议人物" placeholder="建议人物（可不选）" />
              <n-checkbox v-model:checked="notFace">不是人脸</n-checkbox><n-input v-model:value="content" type="textarea" :maxlength="1000" placeholder="补充说明（可不填）" :input-props="{ 'aria-label': '补充说明' }" />
              <p>{{ solo ? '反馈仅管理员可见，不影响公开成绩' : '提交后，全房可见，并会送交管理员审核' }}</p><div class="actions"><n-button type="primary" attr-type="submit" :disabled="busy">提交反馈</n-button><n-button :disabled="busy" @click="act('cancel')">取消反馈</n-button></div>
            </form></template>
          <template v-if="room.proposal && !solo"><p class="proposal"><RoomPlayerName v-if="proposer" :player="proposer" :players="room.players" /> 提议：{{ voteName }}<template v-if="room.proposal.content"><br />{{ room.proposal.content }}</template></p>
            <p>赞成 {{ room.votes_for }} · 反对 {{ room.votes_against }}</p>
            <div v-if="room.phase === 'vote' && me?.playing && !room.voted" class="actions"><n-button type="primary" :disabled="busy" @click="act('vote', { support: true })">赞成</n-button><n-button :disabled="busy" @click="act('vote', { support: false })">反对</n-button></div>
            <p v-else-if="room.phase === 'vote' && room.voted" role="status">已投票，等待结果</p></template>
          <GameRoomSources v-if="room.source_photo" :group-id="room.source_photo.group_id" :image-id="room.source_photo.image_id" :query="query" :solo="solo" :wrong="me?.answered && room.choice !== room.correct_choice" :face-id="room.revealed_face_id ?? undefined" :choice="room.choice" :draft-key="`${room.match_id}:${room.round}`" :submitted="soloFeedback" />
        </GameBoard>
      </template>
      <RoomStartDialog v-if="live && preparation" :show="!live.result || preparation !== hiddenPreparation" :room="live" :reviewing="!!live.result" :resume-anchor="resumeButton?.$el" :seconds="seconds" :busy="busy" :sync-error="syncError" @hide="hiddenPreparation = preparation" @after-leave="focusResumeButton" @action="act">
        <GameNickname v-if="livePlayer" :model-value="livePlayer.name" :confirm-name="renamePlayer" />
      </RoomStartDialog>
      <div v-if="!solo" class="room-bar" :class="{ 'lobby-bar': beforeStart }"><strong>房间 <span class="code">{{ room.code }}</span></strong>
        <n-button v-if="live?.result && preparation" ref="resumeButton" type="primary" @click="hiddenPreparation = ''">查看开局准备 · {{ seconds }} 秒</n-button>
        <n-button v-if="canInvite" quaternary @click="copyInvite"><Copy :size="15" />复制邀请链接</n-button>
        <div class="room-exits"><n-button quaternary :disabled="busy" @click="leaveRoom">离开房间</n-button></div></div>
      <n-input v-if="showLink && canInvite" readonly :value="invite" :input-props="{ 'aria-label': '邀请链接' }" />
      <SoloGameResult v-if="solo && me && room.phase === 'finished'" :game-name="gameName" :filter="activeFilter" :count="myAnswered" :label="record ? '平均偏差' : '正确率'" :value="record ? record.settled ? (deviation(me.id) / record.settled).toFixed(1) : '—' : myAccuracy" :unit="record?.settled ? '天' : undefined"
        :rules="resultRules" :detail="record ? `累计偏差 ${deviation(me.id)} 天 · 未答 ${me.unanswered} 题` : `答对 ${me.correct} 题 · 未答 ${me.unanswered} 题${room.settings.grid ? ` · 答对时平均 ${averageCells(me.correct_cells ?? 0, me.correct)}` : ''}`"
        :breakdown="record ? undefined : [{ label: '正确', count: me.correct, tone: 'success' }, { label: '错误', count: me.wrong - (me.disputed ?? 0), tone: 'error' }, { label: '存疑', count: me.disputed ?? 0, tone: 'muted' }]" :setup-route="setupRoute">
        <template v-if="record" #distribution><HistoryDayHistogram :counts="record.day_counts ?? {}" :answered="myAnswered" /></template>
      </SoloGameResult>
      <RoomPersonalResult v-else-if="personalResult && me" :game-name="gameName" :name="livePlayer?.name ?? me.name" :rules="resultRules" :filter="activeFilter" :setup-route="setupRoute" :room="room" :player="me" :rank="room.phase === 'finished' && showRank ? myRank : null" :tied="tied" />
      <footer v-if="solo && inRound" class="actions solo-round-footer">
        <n-button :disabled="busy" @click="finishGame">结束本局</n-button>
        <nav aria-label="游戏导航"><router-link :to="otherMode">多人对战</router-link></nav>
      </footer>
      <div v-if="!solo" :class="{ 'lobby-layout': room.phase === 'lobby' && !editing }">
      <section v-if="room.phase === 'lobby'" class="entry lobby-entry" :class="{ 'setup-entry': editing }">
        <h2 ref="phaseHeading" tabindex="-1">等待开局 · {{ online }}/12 人</h2>
        <GameSetup v-if="editing" v-model="draftSettings" v-model:filter="draftFilters" v-model:empty-selection="draftEmpty" :too-few-people="tooFewDraft" :history="history"><div class="actions"><n-button type="primary" :disabled="busy || draftEmpty || tooFewDraft || !!rangeError(draftFilters.start, draftFilters.end)" @click="saveSettings">保存设置</n-button><n-button quaternary @click="editing = false">取消</n-button></div></GameSetup>
        <template v-else>
          <div v-if="host" class="actions"><n-button type="primary" :disabled="busy || online < 2" @click="act('start')">开始对战</n-button><n-button :disabled="busy" @click="editSettings">修改设置</n-button></div>
          <p v-else>等待房主开始对战</p>
          <GameRoomRules :settings="room.settings" :history="history" /></template>
        <GameFilterSummary v-if="!editing" :filter="activeFilter" />
      </section>
      <section class="standings"><div class="standings-heading"><h2>{{ room.phase === 'finished' ? '最终排名' : beforeStart ? '房间成员' : personalResult ? '实时排行榜' : '排行榜' }}</h2>
        <span v-if="personalResult && room.phase !== 'finished'" role="status">{{ roundProgress }}</span>
        <n-button v-if="room.phase === 'finished' && (live?.phase === 'finished' || live?.phase === 'lobby')" type="primary" :disabled="busy" @click="act('restart')"><RotateCcw :size="16" aria-hidden="true" />再来一局</n-button>
        <template v-else-if="live?.result && !preparation"><n-button v-if="canJoinMatch" type="primary" :disabled="busy" @click="act('join_match')">加入本局</n-button><span v-else role="status">房间对战中，等待下一局</span></template></div>
        <p v-if="room.phase === 'finished' && eliminationOver"><template v-if="room.settings.grid || room.streak_winner || survivors.length">获胜：<template v-for="(player, index) in ranking.filter(player => rank(player) === 1)" :key="player.id">{{ index ? '、' : '' }}<RoomPlayerName :player="player" :players="room.players" /></template></template><template v-else>无人存活</template></p>
        <div class="table-scroll"><table aria-label="房间排行榜"><thead><tr><th v-if="showRank" class="place-col" scope="col">名次</th><th class="player-col" scope="col">玩家</th><th v-if="host && room.phase === 'lobby'" class="member-action" scope="col"><span class="sr-only">成员操作</span></th><template v-if="!beforeStart"><template v-if="record"><th v-if="showGuess" scope="col">本题猜测</th><th scope="col">分数</th><th scope="col">平均偏差</th><th scope="col">未答</th></template><th v-else-if="room.settings.single_life" scope="col">通过题数</th><template v-else><th v-if="room.settings.grid" scope="col">分数</th><th scope="col">正确</th><th scope="col">错误</th><th scope="col">{{ room.settings.grid ? '平均格数' : '未答' }}</th></template></template></tr></thead>
          <tbody><tr v-for="player in ranking" :key="player.id" :class="{ 'own-row': player.id === room.me }"><td v-if="showRank" class="place-col"><GameRank :rank="rank(player)" /></td><th scope="row" class="player-col"><RoomPlayerName :player="player" :players="room.players" />
            <small>{{ [player.id === room.me ? '你' : '', player.id === room.host ? '房主' : '', player.viewing_result ? '查看结算中' : player.settlement === 'settled' ? '已结算' : player.settlement === 'pending' ? '等待结算' : '', player.eliminated ? '已淘汰' : '', !player.online ? '离线' : '', player.playing && player.ready && room.phase === 'reveal' ? '已准备' : ''].filter(Boolean).join(' · ') }}</small></th>
            <td v-if="host && room.phase === 'lobby'" class="member-action"><n-button v-if="player.id !== room.me" size="small" quaternary :disabled="busy" :aria-label="`移出${playerLabel(player, room.players)}`" @click="kickPlayer(player)">移出</n-button></td>
            <template v-if="!beforeStart"><template v-if="record"><td v-if="showGuess && record.photo && record.correct_date"><template v-if="player.settled_rounds >= room.round"><span>{{ record.guesses?.[player.id] ?? '未答（按居中日期计）' }}</span><small>{{ difference(record.guesses?.[player.id] ?? dayLabel(middleDay(record.photo)), record.correct_date) }}</small></template><span v-else>—</span></td><td>{{ formatPoints(record.scores[player.id]!) }}</td><td>{{ average(deviation(player.id), player.settled_rounds) }}</td><td>{{ player.unanswered }}</td></template>
            <template v-else><td v-if="room.settings.grid && !room.settings.single_life">{{ player.correct - player.wrong }}</td><td>{{ player.correct }}</td><template v-if="!room.settings.single_life"><td>{{ player.wrong }}</td><td>{{ room.settings.grid ? averageCells(player.correct_cells ?? 0, player.correct) : player.unanswered }}</td></template></template></template></tr></tbody></table></div>
        <n-button v-if="inRound && me?.settlement === 'active'" :disabled="busy" @click="finishGame">结束我的游戏</n-button>
        <GameResultFooter v-if="room.phase === 'finished' && me?.settlement !== 'settled'" :summary="resultRules" :share-to="setupRoute">
          <GameFilterSummary v-if="room.phase === 'finished'" :filter="activeFilter" />
        </GameResultFooter>
      </section>
      </div>
      <GameUpload v-if="me?.eligible" :key="`${room.match_id}:${room.me}`" v-model:nickname="nickname" :room-name="livePlayer?.name" :room="room" :token="token" :game-path="gamePath" @uploaded="refresh" />
      <router-link v-if="(room.phase === 'finished' || personalResult) && hasRuleBoard" class="result-board-link" :to="boardRoute">查看本局规则榜</router-link>
    </template>
  </main>
  <PostDetail v-if="postKey" :post-key="postKey" :return-path="route.path" />
</template>

<style scoped>
.room-page { width: min(100%, 1440px); margin: 0 auto; padding: 20px 28px 40px; }
header, header a, .room-bar, .round-bar, .actions, .tabs, .my-record { display: flex; align-items: center; gap: 10px; }
header, .round-bar { justify-content: space-between; }
header nav { display: flex; flex-wrap: wrap; gap: 12px; }
.game-heading { flex-wrap: wrap; gap: 0 16px; }
.result-board-link { display: inline-flex; align-items: center; min-height: 44px; }
.table-scroll { overflow-x: auto; }
header a, .room-bar button, .actions button, .entry > button, .standings > button { min-height: 44px; }
.room-bar { flex-wrap: wrap; gap: 24px 12px; margin-top: 24px; border-bottom: 1px solid var(--line); padding: 4px 0; }
.room-exits { display: flex; align-items: center; flex-wrap: wrap; gap: 24px; margin-inline-start: auto; }
.code { font-variant-numeric: tabular-nums; user-select: all; }
.entry, .feedback { display: grid; gap: 16px; max-width: 420px; margin: 20px 0; }
.lobby-bar { margin-top: 4px; gap: 4px 12px; padding-block: 8px; }
.lobby-bar .code { color: var(--accent); letter-spacing: .06em; }
.lobby-layout { display: grid; align-items: start; gap: 24px 40px; margin-top: 24px; }
.lobby-layout .entry, .lobby-layout .standings { margin: 0; padding: 0; max-width: none; min-width: 0; }
.lobby-entry h2, .lobby-entry p { margin: 0; }
@media (min-width: 760px) {
  .lobby-layout { grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); }
}
.setup-entry { max-width: none; gap: 20px; }
.setup-columns, .setup-fields { display: grid; gap: 20px; align-content: start; min-width: 0; }
.setup-fields > label { display: grid; gap: 6px; }
@media (min-width: 760px) {
  .setup-columns { grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr); align-items: start; gap: 48px; }
  .setup-columns > .game-filters { border-block: 0; }
}
.entry > button { justify-self: start; }
.setup-entry > button { min-width: 8rem; }
@media (max-width: 599px) {
  .setup-entry, .setup-columns, .setup-fields { gap: 10px; }
  .setup-fields > label { grid-template-columns: 5em minmax(0, 1fr); align-items: center; column-gap: 12px; }
  .setup-entry { margin-top: 12px; }
  .setup-entry > button { justify-self: stretch; }
}
.tabs { border-bottom: 1px solid var(--line); }
.tabs button { min-height: 44px; background: transparent; border: 0; border-bottom: 2px solid transparent; color: var(--muted); padding: 0 8px; }
.tabs button[aria-pressed=true] { color: var(--accent); border-color: var(--accent); }
.round-bar { min-height: 44px; font-variant-numeric: tabular-nums; }
.round-bar + .my-record { margin: 0 0 8px; padding-bottom: 8px; border-bottom: 1px solid var(--line); }
.round-actions { margin: 8px 0; }
.grid-answer-help { display: grid; justify-items: start; gap: 8px; margin-block-start: 12px; }
.room-bar a { display: inline-flex; align-items: center; min-height: 44px; }
.actions { flex-wrap: wrap; }
.solo-round-footer { justify-content: space-between; gap: 24px; margin-top: 24px; padding-top: 16px; border-top: 1px solid var(--line); }
.solo-round-footer nav { display: flex; flex-wrap: wrap; gap: 16px; }
.solo-round-footer a { display: inline-flex; align-items: center; min-height: 44px; }
.feedback p, .entry p, small, .rank { color: var(--muted); }
.proposal { white-space: pre-wrap; overflow-wrap: anywhere; }
.standings { padding-top: 20px; max-width: 960px; }
.standings-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
.standings-heading h2 { margin: 0; }
.my-record { flex-wrap: wrap; margin-top: 12px; font-variant-numeric: tabular-nums; }
.standings table { width: 100%; border-collapse: collapse; margin: 8px 0 20px; font-variant-numeric: tabular-nums; }
.standings th, .standings td { padding: 10px 12px; border-bottom: 1px solid var(--line); text-align: end; }
.standings thead th { font-size: .875rem; color: var(--muted); white-space: nowrap; }
.standings .player-col { text-align: start; overflow-wrap: anywhere; }
.standings .place-col { width: 4em; text-align: center; }
.standings .own-row { background: var(--selection); }
.standings small { display: block; font-weight: normal; }
.round-meta { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 4px 12px; min-width: 0; max-width: 48%; }
.room-identity { min-width: 0; max-width: 100%; color: var(--muted); font-weight: 600; }
.game-heading .room-identity { max-width: 48%; }
.standings .member-action { width: 1%; white-space: nowrap; }
.member-action button { min-height: 44px; }
@media (max-width: 768px) {
  .room-page { --game-control-reserve: 31rem; padding: 4px 16px 28px; }
  .standings th, .standings td { padding: 8px 6px; }
  .standings .place-col { width: 3em; }
  .round-actions button { flex: 1; }
}
</style>
