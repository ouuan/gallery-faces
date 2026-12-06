import { computed, h, onScopeDispose, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useMessage } from 'naive-ui';
import { api, ApiError } from './api';
import { filterOnlyQuery, fromQuery } from './filters';
import { forgetRoomCredential, pruneRoomCredentials, readRoomCredential, refreshRoomCredential, roomCredentialKey, saveRoomCredential } from './room-credentials';
import RoomPlayerName from './RoomPlayerName.vue';
import type { components } from './schema';

type Schema = components['schemas'];
export type RoomView = Schema['RoomView'];
export type LiveRoomView = Schema['LiveRoomView'];
type FilterInput = Partial<Schema['GameFilters']>;
type RoomAction = Omit<Schema['RoomAction'], 'filters'> & { filters?: FilterInput };
export type Settings = RoomView['settings'];

export function useGameRoom(history = false, solo = false) {
  const message = useMessage();
  const base = history ? '/history-quiz/rooms' : '/face-game/rooms';
  const key = (code: string) => roomCredentialKey(history ? 'history' : 'face', code);
  const route = useRoute(), router = useRouter();
  const code = computed(() => String(route.params.code || '').toUpperCase());
  const token = ref(''), room = ref<LiveRoomView | null>(null), busy = ref(false), error = ref(''), syncError = ref('');
  const now = ref(Date.now()), deadline = ref<number | null>(null);
  const gridStarted = ref<number | null>(null);
  const seconds = computed(() => {
    if (deadline.value === null) return null;
    const remaining = Math.max(0, Math.ceil((deadline.value - now.value) / 1000));
    return room.value?.grid && room.value.phase === 'answer' && remaining > room.value.settings.answer_seconds ? null : remaining;
  });
  const timer = window.setInterval(() => { now.value = Date.now(); }, 250);
  function readCredential() {
    if (code.value) token.value = readRoomCredential(key(code.value));
    else pruneRoomCredentials();
  }
  function storageChanged(event: StorageEvent) {
    if (event.storageArea !== localStorage || !code.value) return;
    if (event.key === null || event.key === key(code.value)) token.value = readRoomCredential(key(code.value), false);
  }
  window.addEventListener('storage', storageChanged);
  window.addEventListener('focus', readCredential);
  onScopeDispose(() => {
    clearInterval(timer);
    window.removeEventListener('storage', storageChanged);
    window.removeEventListener('focus', readCredential);
  });
  watch(code, () => {
    token.value = '';
    readCredential();
    error.value = ''; syncError.value = '';
  }, { immediate: true });

  function refresh(current: string, credential: string) {
    const valid = refreshRoomCredential(key(current), credential);
    if (!valid && code.value === current && token.value === credential) readCredential();
    return valid;
  }
  function invalidate(current: string, credential: string, reason: string) {
    forgetRoomCredential(key(current), credential);
    if (code.value !== current || token.value !== credential) return;
    readCredential();
    if (!token.value) error.value = reason;
  }

  function apply(view: LiveRoomView) {
    if (view.code !== code.value || (room.value && view.version < room.value.version)) return;
    if (view.grid && room.value?.grid && view.version === room.value.version && view.grid.elapsed < room.value.grid.elapsed) return;
    const started = view.grid && view.phase !== 'loading' ? performance.now() - view.grid.elapsed * 1000 : null;
    gridStarted.value = started !== null && gridStarted.value !== null && view.stage === room.value?.stage
      ? Math.min(started, gridStarted.value) : started;
    room.value = view;
    now.value = Date.now();
    deadline.value = view.remaining === null ? null : now.value + view.remaining * 1000;
  }
  watch([code, token], ([current, credential], _, cleanup) => {
    const controller = new AbortController();
    cleanup(() => controller.abort());
    room.value = null; deadline.value = null; syncError.value = '';
    if (!current || !credential) return;
    async function sync() {
      while (!controller.signal.aborted) {
        try {
          readCredential();
          if (token.value !== credential || code.value !== current) return;
          const after = room.value ? `?after=${room.value.version}` : '';
          const view = await api<LiveRoomView>(`${base}/${current}${after}`, { signal: controller.signal, headers: { 'X-Room-Token': credential } });
          if (controller.signal.aborted || !refresh(current, credential)) return;
          error.value = ''; syncError.value = ''; apply(view);
        } catch (cause) {
          if (controller.signal.aborted) return;
          if (cause instanceof ApiError && [403, 404].includes(cause.status)) {
            invalidate(current, credential, cause.message); return;
          }
          syncError.value = '连接中断，正在重新连接…';
          await new Promise(resolve => window.setTimeout(resolve, 1500));
        }
      }
    }
    void sync();
  }, { immediate: true });

  async function enter(nickname: string, target: string, create?: { settings: Settings; filters: FilterInput }) {
    if (busy.value) return;
    busy.value = true; error.value = '';
    try {
      async function membership() {
        const existing = target && readRoomCredential(key(target));
        if (existing) return { code: target, token: existing };
        if (!solo && !nickname) throw new Error('请填写昵称');
        const member = await api<Schema['Membership']>(create ? base : `${base}/${encodeURIComponent(target)}/join`, {
          method: 'POST', body: JSON.stringify({ nickname, ...create, solo }),
        });
        saveRoomCredential(key(member.code), member.token);
        return member;
      }
      const member = target && navigator.locks ? await navigator.locks.request(key(target), membership) : await membership();
      if (member.code === code.value) token.value = member.token;
      else await router.push({ path: `${solo ? base.replace('/rooms', '/play') : base}/${member.code}`, query: create ? filterOnlyQuery(fromQuery(create.filters)) : route.query });
    } catch (cause) { error.value = (cause as Error).message; }
    finally { busy.value = false; }
  }
  async function act(action: RoomAction['action'], fields: Partial<RoomAction> = {}) {
    const view = room.value;
    const credential = token.value;
    const background = action === 'image_loaded';
    if (!view || (background ? view.phase !== 'loading' : busy.value)) return;
    readCredential();
    if (!credential || token.value !== credential) return;
    if (!background) { busy.value = true; error.value = ''; }
    try {
      const result = await api<LiveRoomView>(`${base}/${view.code}/actions`, { method: 'POST', headers: { 'X-Room-Token': credential },
        body: JSON.stringify({ ...fields, action, stage: view.stage, match_id: view.match_id }) });
      if (action === 'leave' && !result.players.some(player => player.id === result.me)) forgetRoomCredential(key(view.code), credential);
      else refresh(view.code, credential);
      if (view.code !== code.value) return;
      if (action === 'leave') {
        if (!token.value || token.value === credential) {
          await router.push({ path: solo ? base.replace('/rooms', '') : base, query: filterOnlyQuery(fromQuery(view.filters)) });
        }
      } else {
        if (token.value !== credential) return;
        apply(result);
      }
      return result;
    } catch (cause) {
      if (view.code !== code.value || token.value !== credential) return;
      if (cause instanceof ApiError) {
        if (cause.status === 404 || (cause.status === 403 && ['你已被房主移出房间', '请重新加入房间'].includes(cause.message))) {
          invalidate(view.code, credential, cause.message);
          return;
        }
        const winnerId = cause.headers?.get('X-Room-Player-Id');
        const players = room.value?.players ?? view.players;
        const winner = winnerId && players.find(player => player.id === Number(winnerId));
        if (action === 'answer' && winner) {
          message.error(() => h('span', [h(RoomPlayerName, { player: winner, players }), '已抢先答对']));
          return;
        }
      }
      if (!background) message.error((cause as Error).message);
    }
    finally { if (!background) busy.value = false; }
  }
  return { code, token, room, busy, error, syncError, seconds, gridStarted, enter, act, refresh };
}
