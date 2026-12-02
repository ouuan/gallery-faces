import type { LocationQuery, RouteRecordRaw } from 'vue-router';
import { decodeBase32, encodeBase32 } from './base32';
import { parseRules } from './game-rules';

const paths = ['/face-game', '/face-game/rooms', '/face-game/boards/current',
  '/history-quiz', '/history-quiz/rooms', '/history-quiz/boards/current'];
const filterFields = ['people', 'publishers', 'start', 'end'] as const;
const matches = ['', 'all', 'subset', 'exact'];
const encoder = new TextEncoder(), decoder = new TextDecoder('utf-8', { fatal: true });

export function compactQrRoute(path: string, query: LocationQuery) {
  const target = paths.indexOf(path);
  if (target < 0) throw new Error('Unknown game QR destination');
  const settings = parseRules(query, target >= 3), room = target % 3 === 1;
  const bytes = [target | (+settings.cropped << 3) | (+settings.grid << 4) | (+(room && settings.allow_late_join) << 5)];
  function integer(value: number) {
    while (value >= 128) { bytes.push(128 + value % 128); value = Math.floor(value / 128); }
    bytes.push(value);
  }
  function text(value: string) {
    const encoded = encoder.encode(value);
    integer(encoded.length);
    for (const byte of encoded) bytes.push(byte);
  }
  integer(settings.single_life ? 1000 : settings.round_limit);
  integer(settings.answer_seconds);
  if (settings.grid) {
    integer(settings.grid_size); integer(settings.grid_cells); text(String(settings.grid_seconds));
  }
  if (room) integer(settings.continue_seconds);
  const match = matches.indexOf(String(query.match || ''));
  bytes.push(filterFields.reduce((mask, key, index) => mask | (+!!query[key] << index),
    (Math.max(0, match) << 4) | (+(query.include_no_faces === 'true') << 6)));
  for (const key of filterFields) if (query[key]) text(String(query[key]));
  return { path: '/Q1/' + encodeBase32(bytes) };
}

function expand(payload: string) {
  if (payload.length > 3391) throw new Error('Oversized game QR');
  const bytes = decodeBase32(payload);
  let offset = 0;
  function integer(max: number) {
    let value = 0;
    for (let multiplier = 1; multiplier <= Math.max(1, max) && offset < bytes.length; multiplier *= 128) {
      const byte = bytes[offset++]!;
      value += (byte & 127) * multiplier;
      if (value > max) break;
      if (byte < 128) return value;
    }
    throw new Error('Invalid game QR field');
  }
  function text() {
    const length = integer(bytes.length);
    if (offset + length > bytes.length) throw new Error('Truncated game QR text');
    const start = offset; offset += length;
    return decoder.decode(bytes.subarray(start, offset));
  }
  const flags = integer(63), target = flags & 7, path = paths[target];
  if (!path) throw new Error('Unknown game QR destination');
  const rounds = integer(1000);
  const query: Record<string, string> = { n: rounds === 1000 ? 'life' : String(rounds), t: String(integer(300)) };
  if (target < 3 || flags & 8) query.crop = flags & 8 ? '1' : '0';
  if (target < 3) {
    query.grid = 'off';
    if (flags & 16) {
      const size = integer(16), cells = integer(size ** 2);
      query.grid = `${size}x${text()}`; query.cells = String(cells);
    }
  }
  if (target % 3 === 1) {
    query.next = String(integer(300));
    if (rounds !== 1000) query.join = flags & 32 ? '1' : '0';
  }
  const filters = integer(127), match = matches[(filters >> 4) & 3];
  if (match) query.match = match;
  if (filters & 64) query.include_no_faces = 'true';
  filterFields.forEach((key, index) => { if (filters & (1 << index)) query[key] = text(); });
  if (offset !== bytes.length) throw new Error('Unexpected game QR data');
  return { path, query };
}

export const gameQrRoutes: RouteRecordRaw[] = [{
  path: '/Q1/:payload', redirect: route => {
    try { return expand(String(route.params.payload)); }
    catch { return { path: '/', query: {} }; }
  },
}];
