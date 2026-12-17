import type { Settings } from './room/use-game-room';
import { filterOnlyQuery, type Filter } from '../filters/filters';
import { defaultGrid } from './face-grid';

export const boardLabels = { current: '本局规则榜', filters: '同题库榜单', all: '全部榜单' };

export function boardUnavailable(settings: Settings, multiplayer: boolean) {
  if (!settings.single_life && !settings.round_limit) return '无尽模式不设榜单';
  return multiplayer && settings.grid ? '多人逐格模式不参与公开排名' : '';
}

export function ruleSummary(settings: Settings, history: boolean) {
  const mode = settings.single_life ? '一命' : settings.round_limit ? `固定 ${settings.round_limit} 题` : '无尽';
  const grid = !history && settings.grid;
  const crop = settings.cropped ? '仅截取人脸' : grid ? '人脸及周围' : '全图';
  if (grid) return `${mode} · ${crop} · 逐格 ${settings.grid_size}×${settings.grid_size} · 每格 ${settings.grid_seconds} 秒，揭开 ${settings.grid_cells} 格后限时 ${settings.answer_seconds} 秒`;
  return `${mode} · 每题 ${settings.answer_seconds} 秒 · ${crop}${history ? '' : ' · 直接显示'}`;
}

export function parseRules(query: Record<string, unknown>, history: boolean): Settings {
  function number(raw: unknown, fallback: number, min: number, max: number, integer = true) {
    const value = Number(raw);
    return typeof raw === 'string' && raw.trim() !== '' && Number.isFinite(value) && value >= min && value <= max && (!integer || Number.isInteger(value)) ? value : fallback;
  }
  const life = !history && query.n === 'life';
  const grid = typeof query.grid === 'string' && /^(\d+)x(\d+(?:\.\d+)?)$/.exec(query.grid);
  const size = number(grid && grid[1], 0, 2, 16);
  const seconds = number(grid && grid[2], 0, 0.1, 60, false);
  const useGrid = !history && size > 0 && seconds > 0;
  return { single_life: life, round_limit: life ? 0 : number(query.n, 25, 0, 999),
    answer_seconds: number(query.t, 15, 3, 300), cropped: history ? query.crop === '1' : query.crop !== '0',
    grid: useGrid, grid_size: useGrid ? size : defaultGrid.grid_size,
    grid_cells: useGrid ? number(query.cells, size ** 2, 1, size ** 2) : defaultGrid.grid_size ** 2,
    grid_seconds: useGrid ? seconds : defaultGrid.grid_seconds,
    continue_seconds: number(query.next, 10, 0, 300), allow_late_join: !life && query.join !== '0' };
}

export function ruleQuery(settings: Settings, filter: Filter, history: boolean, multiplayer = false) {
  const query = filterOnlyQuery(filter);
  query.n = !history && settings.single_life ? 'life' : String(settings.round_limit);
  query.t = String(settings.answer_seconds);
  if (!history || settings.cropped) query.crop = settings.cropped ? '1' : '0';
  if (history && settings.cropped) delete query.include_no_faces;
  if (!history) {
    query.grid = settings.grid ? `${settings.grid_size}x${settings.grid_seconds}` : 'off';
    if (settings.grid && settings.grid_cells !== settings.grid_size ** 2) query.cells = String(settings.grid_cells);
  }
  if (multiplayer) {
    query.next = String(settings.continue_seconds);
    if (!settings.single_life) query.join = settings.allow_late_join ? '1' : '0';
  }
  return query;
}
