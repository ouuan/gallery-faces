import { computed, watch, type Ref } from 'vue';
import { playerLabel } from './room-player';
import type { RoomView } from './use-game-room';

export function requestRoomNotifications() {
  if (!window.isSecureContext || !('Notification' in window) || Notification.permission !== 'default') return;
  const key = 'game:notification-permission-requested';
  if (localStorage.getItem(key)) return;
  localStorage.setItem(key, '1');
  void Notification.requestPermission().catch(() => {});
}

export function useRoomNotifications(room: Ref<RoomView | null>, gameName: string) {
  const seat = computed(() => room.value && !room.value.solo ? `game:notify:${room.value.code}:${room.value.me}` : '');
  watch(seat, (key, _, cleanup) => {
    if (!key || !window.isSecureContext || !('Notification' in window)) return;
    const focusKey = `${key}:focus`;
    const tab = crypto.randomUUID();
    let releaseFocus: (() => void) | undefined;
    const notifications = new Set<Notification>();
    let active = true;
    function close() {
      for (const notification of notifications) notification.close();
      notifications.clear();
    }
    function focused() { return document.visibilityState === 'visible' && document.hasFocus(); }
    function clearFocus() {
      releaseFocus?.();
      releaseFocus = undefined;
      if (localStorage.getItem(focusKey) === tab) localStorage.removeItem(focusKey);
    }
    function syncFocus() {
      if (focused()) {
        if (navigator.locks && !releaseFocus) {
          const holding = new Promise<void>(resolve => { releaseFocus = resolve; });
          void navigator.locks.request(focusKey, { mode: 'shared' }, () => holding);
        }
        localStorage.setItem(focusKey, tab);
        close();
      } else clearFocus();
    }
    function storage(event: StorageEvent) {
      if (event.key === focusKey && event.newValue) close();
    }
    async function notify(tag: string, title: string, body: string, claim: () => boolean, current: () => boolean) {
      if (Notification.permission !== 'granted') return;
      async function show() {
        if (!active || !current() || !claim()) return;
        const hasFocusedTab = navigator.locks ? (await navigator.locks.query()).held?.some(lock => lock.name === focusKey) : localStorage.getItem(focusKey);
        if (!active || !current() || focused() || hasFocusedTab) return;
        try {
          const notification = new Notification(title, { body, tag });
          notifications.add(notification);
          notification.onclose = () => notifications.delete(notification);
          notification.onclick = () => { window.focus(); close(); };
          return notification;
        } catch { return; }
      }
      return navigator.locks ? navigator.locks.request(key, show) : show();
    }
    syncFocus();
    window.addEventListener('focus', syncFocus);
    window.addEventListener('blur', clearFocus);
    window.addEventListener('pageshow', syncFocus);
    window.addEventListener('pagehide', clearFocus);
    window.addEventListener('storage', storage);
    document.addEventListener('visibilitychange', syncFocus);
    const stopPreparing = watch(() => room.value?.phase === 'preparing' ? `${room.value.match_id}:${room.value.stage}` : '', (stage, _, invalidate) => {
      if (!stage) return;
      let current = true;
      const pending = notify(key, `${gameName}即将开始`, `返回房间 ${room.value!.code} 查看准备情况`, () => {
        if (localStorage.getItem(key) === stage) return false;
        localStorage.setItem(key, stage);
        return true;
      }, () => current);
      invalidate(() => { current = false; void pending.then(notification => notification?.close()); });
    }, { immediate: true });
    const joinKey = `${key}:join`;
    const stopJoins = watch(room, (view, previous) => {
      if (!view || !previous || view.me !== view.host) return;
      const known = new Set(previous.players.map(player => player.id));
      for (const player of view.players) {
        if (player.id === view.me || known.has(player.id)) continue;
        void notify(`${joinKey}:${player.id}`, `${gameName} · 房间 ${view.code}`, `${playerLabel(player, view.players)} 加入了房间`, () => {
          if (Number(localStorage.getItem(joinKey)) >= player.id) return false;
          localStorage.setItem(joinKey, String(player.id));
          return true;
        }, () => room.value?.host === view.me);
      }
    });
    cleanup(() => {
      active = false;
      stopJoins(); stopPreparing(); clearFocus(); close();
      window.removeEventListener('focus', syncFocus);
      window.removeEventListener('blur', clearFocus);
      window.removeEventListener('pageshow', syncFocus);
      window.removeEventListener('pagehide', clearFocus);
      window.removeEventListener('storage', storage);
      document.removeEventListener('visibilitychange', syncFocus);
    });
  }, { immediate: true });
}
