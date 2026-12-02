import { computed, watch, type Ref } from 'vue';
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
    let notification: Notification | undefined;
    function close() {
      notification?.close();
      notification = undefined;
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
    syncFocus();
    window.addEventListener('focus', syncFocus);
    window.addEventListener('blur', clearFocus);
    window.addEventListener('pageshow', syncFocus);
    window.addEventListener('pagehide', clearFocus);
    window.addEventListener('storage', storage);
    document.addEventListener('visibilitychange', syncFocus);
    const stop = watch(() => room.value?.phase === 'preparing' ? `${room.value.match_id}:${room.value.stage}` : '', (stage, _, invalidate) => {
      if (!stage || Notification.permission !== 'granted') return;
      let active = true;
      invalidate(() => { active = false; close(); });
      async function notify() {
        if (!active || localStorage.getItem(key) === stage) return;
        localStorage.setItem(key, stage);
        const hasFocusedTab = navigator.locks ? (await navigator.locks.query()).held?.some(lock => lock.name === focusKey) : localStorage.getItem(focusKey);
        if (!active || focused() || hasFocusedTab) return;
        try {
          notification = new Notification(`${gameName}即将开始`, { body: `返回房间 ${room.value!.code} 查看准备情况`, tag: key });
          notification.onclick = () => { window.focus(); close(); };
        } catch { return; }
      }
      if (navigator.locks) void navigator.locks.request(key, notify);
      else notify();
    }, { immediate: true });
    cleanup(() => {
      stop(); clearFocus(); close();
      window.removeEventListener('focus', syncFocus);
      window.removeEventListener('blur', clearFocus);
      window.removeEventListener('pageshow', syncFocus);
      window.removeEventListener('pagehide', clearFocus);
      window.removeEventListener('storage', storage);
      document.removeEventListener('visibilitychange', syncFocus);
    });
  }, { immediate: true });
}
