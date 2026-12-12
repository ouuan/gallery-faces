import { ApiError } from '../../api/api';

export function startRoomSync(read: (snapshot: boolean, signal: AbortSignal) => Promise<boolean | 'unchanged'>, report: (status: string) => void) {
  let active: AbortController | undefined;
  let retry: number | undefined;
  let failures = 0;
  let stopped = false;

  function cancel() {
    clearTimeout(retry);
    active?.abort();
    active = undefined;
  }

  async function poll(snapshot: boolean) {
    if (stopped) return;
    if (!navigator.onLine) { report('网络已断开，恢复后会自动重连'); return; }
    const request = new AbortController();
    const started = performance.now();
    active = request;
    const timeout = window.setTimeout(() => request.abort(), 18000);
    try {
      const proceed = await read(snapshot, request.signal);
      if (active !== request) return;
      if (!proceed) { stop(); return; }
      failures = 0;
      report('');
      const delay = proceed === 'unchanged' ? 2000 + Math.random() * 500 - (performance.now() - started) : 0;
      if (delay > 0) retry = window.setTimeout(() => void poll(false), delay);
      else void poll(false);
    } catch (cause) {
      if (active !== request) return;
      const busy = cause instanceof ApiError && [429, 503].includes(cause.status);
      report(busy ? `${cause.message}（${cause.status}），正在重试同步…` : '连接中断，正在重新连接…');
      const backoff = Math.min(8000, 1000 * 2 ** Math.min(failures++, 3));
      const delay = Math.max(backoff, busy ? cause.retryAfter * 1000 : 0) + Math.random() * 500;
      retry = window.setTimeout(() => void poll(true), delay);
    } finally {
      clearTimeout(timeout);
      if (active === request) active = undefined;
    }
  }

  function resume() { cancel(); void poll(true); }
  function visible() { if (document.visibilityState === 'visible') resume(); }
  function stop() {
    stopped = true;
    cancel();
    window.removeEventListener('online', resume);
    window.removeEventListener('offline', resume);
    document.removeEventListener('visibilitychange', visible);
  }
  window.addEventListener('online', resume);
  window.addEventListener('offline', resume);
  document.addEventListener('visibilitychange', visible);
  void poll(true);
  return stop;
}
