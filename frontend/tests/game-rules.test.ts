import { describe, expect, it } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { compactQrRoute, gameQrRoutes } from '../src/games/game-qr-routes';
import { decodeBase32, encodeBase32 } from '../src/games/base32';
import { emptyFilter, fromQuery } from '../src/filters/filters';
import { parseRules, ruleQuery } from '../src/games/game-rules';

describe('game sharing links', () => {
  it('round-trips QR-only routes with default and custom settings', async () => {
    for (const history of [false, true]) for (const suffix of ['', '/rooms', '/boards/current']) {
      const path = (history ? '/history-quiz' : '/face-game') + suffix;
      const router = createRouter({ history: createMemoryHistory(), routes: [...gameQrRoutes, { path, component: {} }] });
      for (const input of [{}, { people: '1-3', publishers: 'x:alice', n: history ? '5' : 'life', crop: '1', grid: '10x0.2', cells: '32', next: '0', t: '30' }]) {
        const query = ruleQuery(parseRules(input, history), fromQuery(input), history, suffix === '/rooms');
        const compact = compactQrRoute(path, query);
        expect(compact.path).toMatch(/^\/Q1\/[A-Z2-7]+$/);
        await router.push(compact);
        expect(router.currentRoute.value.path).toBe(path);
        const expected = { ...query };
        if (query.grid && query.grid !== 'off') expected.cells = String(parseRules(query, history).grid_cells);
        expect(router.currentRoute.value.query).toEqual(expected);
      }
    }
  });

  it('keeps the Q1 wire format stable and rejects broken links', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [...gameQrRoutes,
      { path: '/', component: {} }, { path: '/history-quiz', component: {} }] });
    const query = { n: '25', t: '15' };
    expect(compactQrRoute('/history-quiz', query).path).toBe('/Q1/AMMQ6AA');
    await router.push('/Q1/AMMQ6AA');
    expect(router.currentRoute.value.query).toEqual(query);
    for (const invalid of ['1', 'AMMQ6AB', 'AMMQ', 'AMMQ6AAAAA']) {
      await router.push('/Q1/' + invalid);
      expect(router.currentRoute.value.path).toBe('/');
    }
    const bytes = [...new TextEncoder().encode('foobar')];
    expect(encodeBase32(bytes)).toBe('MZXW6YTBOI');
    expect([...decodeBase32('MZXW6YTBOI')]).toEqual(bytes);
  });

  it('writes every effective rule even when starting with the defaults', () => {
    for (const history of [false, true]) for (const multiplayer of [false, true]) {
      const settings = parseRules({}, history);
      const encoded = ruleQuery(settings, emptyFilter(), history, multiplayer);
      expect(encoded).toEqual({ n: '25', t: '15', ...(!history && { crop: '1', grid: 'off' }),
        ...(multiplayer && { next: '10', join: '1' }) });
      expect(parseRules(encoded, history)).toEqual(settings);
    }
  });

  it('round-trips custom room rules and filters', () => {
    const query = { people: '1-3', n: '0', t: '20', crop: '0', grid: '8x0.25', cells: '32', next: '0', join: '0' };
    const settings = parseRules(query, false);
    expect(settings).toMatchObject({ round_limit: 0, answer_seconds: 20, cropped: false, grid_size: 8, grid_seconds: 0.25,
      grid_cells: 32, continue_seconds: 0, allow_late_join: false });
    expect(ruleQuery(settings, fromQuery(query), false, true)).toEqual(query);
  });

  it('uses the full grid for old links and invalid display counts', () => {
    for (const cells of [undefined, '0', '65', '1.5']) {
      expect(parseRules({ grid: '8x0.25', cells }, false).grid_cells).toBe(64);
    }
  });

  it('encodes direct display and one-life without inactive grid or join options', () => {
    const query = { n: 'life', t: '3', crop: '1', grid: 'off', next: '0' };
    const settings = parseRules(query, false);
    expect(settings).toMatchObject({ single_life: true, round_limit: 0, grid: false, allow_late_join: false });
    expect(ruleQuery(settings, emptyFilter(), false, true)).toEqual(query);
    expect(parseRules({ n: '-1', t: '999', grid: '17x0' }, false)).toEqual(parseRules({}, false));
  });
});
