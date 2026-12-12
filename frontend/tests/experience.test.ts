import { describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { dateLabel } from "../src/api/api";
import { clearFilters, emptyFilter, hasFilters } from "../src/filters/filters";
import { useLibrary } from "../src/shared/store";

describe("gallery experience", () => {
  it("clears effective filters while preserving sort", () => {
    const sorted = { ...emptyFilter(), sort: "oldest" as const, match: "all" as const };
    expect(hasFilters(sorted)).toBe(false);
    expect(hasFilters({ ...sorted, include_no_faces: true })).toBe(true);
    expect(clearFilters({ ...sorted, people: [1] })).toEqual({ ...emptyFilter(), sort: "oldest" });
  });
  it("formats times in the browser timezone independently of site settings", () => {
    const date = "2026-01-01T15:04:59Z";
    const expected = new Intl.DateTimeFormat("zh-CN", {
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).format(new Date(date));
    expect(dateLabel(date)).toBe(expected);
    expect(dateLabel(null)).toBe("缺少日期");
  });
  it("shares concurrent reads and reuses empty public lists until expiry", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {} }));
    const fetch = vi.fn(async (url: string) => ({
      ok: true, json: async () => url.endsWith("/site") ? { timezone: "UTC" } : [],
    }));
    vi.stubGlobal("fetch", fetch);
    setActivePinia(createPinia());
    const store = useLibrary();
    await Promise.all([store.loadSite(), store.loadSite(), store.load(), store.load()]);
    expect(fetch).toHaveBeenCalledTimes(3);
    await store.loadSite();
    expect(fetch).toHaveBeenCalledTimes(3);
    await Promise.all([store.loadPublisherCandidates(), store.loadPublisherCandidates()]);
    expect(fetch).toHaveBeenCalledTimes(4);
    await Promise.all([store.load(), store.loadPublisherCandidates()]);
    expect(fetch).toHaveBeenCalledTimes(4);
    vi.advanceTimersByTime(5 * 60_000);
    await Promise.all([store.load(), store.loadPublisherCandidates(), store.loadSite()]);
    expect(fetch).toHaveBeenCalledTimes(7);
    await store.loadSite(true);
    expect(fetch).toHaveBeenCalledTimes(8);
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
  it("retries failed reads and ignores a response invalidated by a group edit", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {} }));
    const stale = Promise.withResolvers<Response>();
    const fetch = vi.fn(async (url: string) => Response.json(url.endsWith('/groups') ? [{ id: 1, name: '更新' }] : []))
      .mockRejectedValueOnce(new Error('offline'));
    vi.stubGlobal("fetch", fetch);
    setActivePinia(createPinia());
    const store = useLibrary();
    await expect(store.load()).rejects.toThrow('offline');
    fetch.mockReturnValueOnce(stale.promise);
    const previous = store.load();
    store.mergeGroups([{ id: 1, name: '更新' }]);
    await store.load();
    stale.resolve(Response.json([{ id: 99, name: '旧数据' }]));
    await previous;
    await store.load();
    expect(store.people).toEqual([]);
    expect(store.groups).toEqual([{ id: 1, name: '更新' }]);
    expect(fetch).toHaveBeenCalledTimes(6);
    vi.unstubAllGlobals();
  });
});
