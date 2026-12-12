import { afterEach, expect, it, vi } from 'vitest';
import { ApiError } from '../src/api/api';
import { startRoomSync } from '../src/games/room/room-sync';

function pending(_snapshot: boolean, signal: AbortSignal) {
  return new Promise<boolean | 'unchanged'>((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), { once: true }));
}

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

it('paces immediate unchanged snapshots but follows new versions without delay', async () => {
  vi.useFakeTimers();
  const read = vi.fn(pending).mockResolvedValueOnce(true).mockResolvedValueOnce('unchanged').mockResolvedValueOnce(true);
  const report = vi.fn();
  const stop = startRoomSync(read, report);
  try {
    await vi.advanceTimersByTimeAsync(1999);
    expect(read.mock.calls.map(([snapshot]) => snapshot)).toEqual([true, false]);
    await vi.advanceTimersByTimeAsync(501);
    expect(read.mock.calls.map(([snapshot]) => snapshot)).toEqual([true, false, false, false]);
    expect(report.mock.calls.every(([status]) => status === '')).toBe(true);
  } finally { stop(); }
});

it('waits for Retry-After, fetches a snapshot, then resumes long polling', async () => {
  vi.useFakeTimers();
  const read = vi.fn(pending).mockRejectedValueOnce(new ApiError('繁忙', 503, 5)).mockResolvedValueOnce(true);
  const report = vi.fn();
  const stop = startRoomSync(read, report);
  try {
    await vi.advanceTimersByTimeAsync(4999);
    expect(read).toHaveBeenCalledTimes(1);
    expect(report.mock.lastCall?.[0]).toContain('繁忙');
    await vi.advanceTimersByTimeAsync(501);
    expect(read.mock.calls.map(([snapshot]) => snapshot)).toEqual([true, true, false]);
    expect(report.mock.lastCall).toEqual(['']);
  } finally { stop(); }
});

it('replaces a stalled poll and cancels pending retries when stopped', async () => {
  vi.useFakeTimers();
  const read = vi.fn(pending).mockResolvedValueOnce(true);
  const stop = startRoomSync(read, vi.fn());
  await vi.advanceTimersByTimeAsync(20000);
  expect(read.mock.calls.map(([snapshot]) => snapshot)).toEqual([true, false, true]);
  expect(read.mock.calls[1][1].aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(17500);
  stop();
  await vi.advanceTimersByTimeAsync(30000);
  expect(read).toHaveBeenCalledTimes(3);
});

it('waits offline and resyncs immediately when online or returning to the tab', async () => {
  vi.useFakeTimers();
  const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  const read = vi.fn(pending);
  const stop = startRoomSync(read, vi.fn());
  try {
    await vi.advanceTimersByTimeAsync(30000);
    expect(read).not.toHaveBeenCalled();
    online.mockReturnValue(true);
    window.dispatchEvent(new Event('online'));
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    document.dispatchEvent(new Event('visibilitychange'));
    expect(read.mock.calls.map(([snapshot]) => snapshot)).toEqual([true, true]);
    expect(read.mock.calls[0][1].aborted).toBe(true);
  } finally { stop(); }
});
