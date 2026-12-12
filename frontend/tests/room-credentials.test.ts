// @vitest-environment jsdom
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { forgetRoomCredential, pruneRoomCredentials, readRoomCredential, refreshRoomCredential, roomCredentialKey, saveRoomCredential } from '../src/games/room/room-credentials';

const face = roomCredentialKey('face', 'ABCDEF'), history = roomCredentialKey('history', 'ABCDEF');
const day = 86_400_000;
beforeEach(() => { localStorage.clear(); sessionStorage.clear(); vi.useFakeTimers(); vi.setSystemTime(0); });
afterEach(() => vi.useRealTimers());

test('migrates only the requested legacy token and prefers the shared seat', () => {
  sessionStorage.setItem('face-room:ABCDEF', 'old');
  sessionStorage.setItem('history-room:ABCDEF', 'other');
  expect(readRoomCredential(face)).toBe('old');
  expect(sessionStorage.getItem('face-room:ABCDEF')).toBeNull();
  expect(sessionStorage.getItem('history-room:ABCDEF')).toBe('other');
  saveRoomCredential(history, 'shared');
  expect(readRoomCredential(history)).toBe('shared');
  expect(sessionStorage.getItem('history-room:ABCDEF')).toBeNull();
});

test('expires at exactly 24 hours since success, independently of reads or other rooms', () => {
  saveRoomCredential(face, 'old'); saveRoomCredential(history, 'active');
  vi.setSystemTime(day - 1);
  expect(readRoomCredential(face)).toBe('old');
  expect(refreshRoomCredential(history, 'active')).toBe(true);
  vi.setSystemTime(day);
  pruneRoomCredentials();
  expect(localStorage.getItem(face)).toBeNull();
  expect(refreshRoomCredential(face, 'old')).toBe(false);
  expect(readRoomCredential(history)).toBe('active');
});

test('a stale response cannot remove or refresh a replacement seat', () => {
  saveRoomCredential(face, 'new');
  forgetRoomCredential(face, 'old');
  expect(refreshRoomCredential(face, 'old')).toBe(false);
  expect(readRoomCredential(face)).toBe('new');
  forgetRoomCredential(face, 'new');
  expect(refreshRoomCredential(face, 'new')).toBe(false);
});
