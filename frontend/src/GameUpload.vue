<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NInput, useMessage } from 'naive-ui';
import { api } from './api';
import type { RoomView } from './use-game-room';
import type { components } from './schema';
import GameBoardRecords from './GameBoardRecords.vue';

const props = defineProps<{ room: RoomView; token: string; gamePath: string; roomName?: string }>();
const emit = defineEmits<{ uploaded: [code: string, token: string] }>();
const player = computed(() => props.room.players.find(member => member.id === props.room.me)!);
const nickname = defineModel<string>('nickname', { required: true });
const boardNameDraft = ref<string | null>(null);
const boardName = computed({
  get: () => boardNameDraft.value ?? (props.room.solo ? nickname.value : props.roomName ?? player.value.name),
  set: (value: string) => { boardNameDraft.value = value; },
});
const submissionKey = `game:score:${props.room.match_id}:${props.room.me}`;
const submittedName = ref(sessionStorage.getItem(submissionKey) || ''), busy = ref(false), message = useMessage();
const board = ref<components['schemas']['BoardView']>(), error = ref(''), retry = ref(0);
watch([submittedName, retry], async (_, __, cleanup) => {
  if (!submittedName.value) return;
  const controller = new AbortController(); cleanup(() => controller.abort());
  error.value = '';
  try {
    board.value = await api(`${props.gamePath}/boards/current`, { method: 'POST', signal: controller.signal,
      body: JSON.stringify({ settings: props.room.settings, filters: props.room.filters }) });
  } catch (cause) { if (!controller.signal.aborted) error.value = (cause as Error).message; }
}, { immediate: true });
async function upload() {
  if (busy.value || submittedName.value) return;
  busy.value = true;
  const { code } = props.room, token = props.token;
  try {
    const result = await api<components['schemas']['UploadResult']>(`${props.gamePath}/matches/${props.room.match_id}/score`, { method: 'POST', headers: { 'X-Room-Token': token },
      body: JSON.stringify({ nickname: boardName.value.trim() }) });
    if (props.room.solo) nickname.value = result.nickname;
    emit('uploaded', code, token);
    submittedName.value = result.nickname; sessionStorage.setItem(submissionKey, result.nickname);
    if (result.updated) message.success('已更新榜单成绩');
    else message.info('本次未超过最佳成绩，已保留原纪录');
  } catch (error) { message.error((error as Error).message); }
  finally { busy.value = false; }
}
</script>
<template>
  <section aria-labelledby="public-score-title" class="upload">
    <h2 id="public-score-title">公开成绩</h2>
    <p v-if="room.history && player.settled_rounds < room.settings.round_limit && room.history.range_days != null">
      公开榜按全部 {{ room.settings.round_limit }} 题计算平均偏差。剩余 {{ room.settings.round_limit - player.settled_rounds }} 题，每题计 {{ room.history.range_days / 2 }} 天偏差。
    </p>
    <strong v-if="!room.history && player.public_correct !== player.correct">房内答对 {{ player.correct }} 题 · 公开成绩 {{ player.public_correct }} 题</strong>
    <form @submit.prevent="upload"><label>上榜昵称<n-input :value="submittedName || boardName" :disabled="!!submittedName || busy" :maxlength="24" :input-props="{ autocomplete: 'nickname' }" @update:value="boardName = $event" /></label>
      <n-button attr-type="submit" :disabled="!!submittedName || !boardName.trim()" :loading="busy">{{ submittedName ? '成绩已提交' : '上传个人成绩' }}</n-button></form>
    <section v-if="submittedName" class="preview" aria-labelledby="preview-title"><h3 id="preview-title">榜单前五</h3>
      <p v-if="error" role="alert">{{ error }} <n-button @click="retry++">重试</n-button></p>
      <GameBoardRecords v-else-if="board" :board="board" :limit="5" :nickname="submittedName" />
      <p v-else role="status">正在读取榜单…</p>
    </section>
  </section>
</template>
<style scoped>
.upload { display: grid; gap: 12px; border-top: 1px solid var(--line); padding-top: 20px; margin-top: 24px; }
form { display: flex; align-items: end; flex-wrap: wrap; gap: 8px; }
label, .preview { display: grid; gap: 4px; }
label { width: min(16rem, 100%); }
.preview { margin-top: 8px; gap: 8px; }
@media (max-width: 599px) { label { flex: 1; min-width: min(10em, 100%); } }
</style>
