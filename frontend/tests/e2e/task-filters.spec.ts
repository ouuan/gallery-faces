import { test, expect } from "@playwright/test";

test('public recognition shows worker timings separately from queue time', async ({ page }) => {
  const task = {
    kind: 'recognition', subtype: 'recognition', tier: 'interactive', status: 'done', stage: '已完成',
    payload: { network: 'a'.repeat(64) }, download_accounts: [], done: 0, total: 0, speed: 0,
    created_at: '2026-01-01T00:00:00Z', started_at: '2026-01-01T00:00:02Z', elapsed_seconds: 1,
  };
  const items = [
    { ...task, id: 3, result: { timings_ms: {
      candidate_verify: 1100, face_detection: 200, image_info: 0.2, candidate_search: 100, result_write: 10,
    }, duplicate_stats: {
      counts: { phash: 3, visual_words: 12, candidates: 13, prefiltered: 1, verified: 12, missing_features: 0 },
      timings_ms: { phash: 25, visual_words: 70, prefilter: 8, registration: 75, ssim: 853 },
    } } },
    { ...task, id: 2, status: 'failed', error: '识别计算超时', result: { timings_ms: { models: 250 } } },
    { ...task, id: 1, result: {} },
  ];
  await page.route('**/api/v1/**', route => route.fulfill({
    json: new URL(route.request().url()).pathname.endsWith('/tasks') ? { items, total: 3, page: 1 } : [],
  }));
  await page.goto('/admin/import');
  const rows = page.locator('.task-table tbody');
  await expect(rows.first()).toContainText('用时 1.41 秒');
  await expect(rows.first()).toContainText('人脸 200 毫秒 · 查重 1.20 秒');
  await rows.first().getByRole('button').click();
  const steps = page.getByLabel('各步骤用时');
  await expect(steps.locator('dt')).toHaveText(['排队等待', '读取图片信息', '检测人脸', '检索候选图片', '比对相似度', '写入结果']);
  await expect(steps.locator('dd')).toHaveText(['2.00 秒', '<1 毫秒', '200 毫秒', '100 毫秒', '1.10 秒', '10 毫秒']);
  const details = page.getByRole('region', { name: '查重明细' });
  await expect(details).toContainText('去重后候选 13 张');
  await expect(details).toContainText('预筛排除 1 张');
  await expect(details).toContainText('已比对 12 张');
  await expect(details).toContainText('缺失特征 0 张');
  await expect(details.locator('dt')).toHaveText(['pHash 检索', '视觉词检索', '特征预筛选', 'SIFT 配准', 'SSIM 计算']);
  await expect(details.locator('dd')).toHaveText(['3 张 · 25 毫秒', '12 张 · 70 毫秒', '8 毫秒', '75 毫秒', '853 毫秒']);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(steps).toBeVisible();
  expect(await steps.evaluate(el => el.getBoundingClientRect().right <= innerWidth && el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await details.evaluate(el => el.getBoundingClientRect().right <= innerWidth && el.scrollWidth <= el.clientWidth)).toBe(true);
  await rows.nth(1).getByRole('button').click();
  await expect(details).toHaveCount(0);
  await expect(steps.locator('dt')).toHaveText(['排队等待', '准备模型']);
  await rows.last().getByRole('button').click();
  await expect(steps).toHaveCount(0);
  await expect(rows.last()).toContainText('已运行 1 秒');
});

test("task filters combine multiple values and survive polling, actions, errors and import", async ({ page }) => {
  const tasks = Array.from({ length: 85 }, (_, i) => ({
    id: 85 - i, kind: i % 2 ? "download" : "import", subtype: i % 2 ? 'account' : 'import', tier: 'bulk', imported: i % 4, payload: {}, result: {}, download_accounts: [],
    status: i % 3 ? "failed" : "queued", stage: "等待处理", done: 0, total: 1, speed: 0,
  }));
  const queries: URLSearchParams[] = [];
  let failNext = false;
  let release: (() => void) | undefined;
  let delayNext = false;
  await page.clock.install();
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path.endsWith("/tasks")) {
      const q = url.searchParams;
      queries.push(q);
      if (failNext && q.get("page") === "2") {
        failNext = false;
        return route.fulfill({ status: 503, json: { detail: "测试网络错误" } });
      }
      const filtered = tasks.filter(t => ((!q.has("kind") && !q.has('subtype')) || q.getAll("kind").includes(t.kind) || q.getAll('subtype').includes(t.subtype))
        && (!q.has('tier') || q.getAll('tier').includes(t.tier)) && (!q.has('has_imported') || t.imported > 0)
        && (!q.has("status") || q.getAll("status").includes(t.status)));
      const current = Math.min(Number(q.get("page")), Math.max(1, Math.ceil(filtered.length / 20)));
      const data = { items: filtered.slice((current - 1) * 20, current * 20), total: filtered.length, page: current, page_size: 20 };
      if (delayNext) {
        delayNext = false;
        await new Promise<void>(resolve => { release = resolve; });
      }
      return route.fulfill({ json: data });
    }
    if (path.endsWith("/retry") || path.endsWith("/cancel")) {
      tasks.find(t => t.id === Number(path.split("/").at(-2)))!.status = path.endsWith("/retry") ? "queued" : "cancelled";
      return route.fulfill({ json: { ok: true } });
    }
    if (path.endsWith("/import")) return route.fulfill({ json: [{ value: "test", status: "queued" }] });
    if (path.endsWith("/session") || path.endsWith("/site") || path.endsWith("/settings")) return route.fulfill({ json: {} });
    return route.fulfill({ json: [] });
  });
  await page.goto("/admin/import");
  const rows = page.locator(".task-table tbody tr");
  const pagination = page.getByRole("navigation", { name: "任务记录分页" });
  const currentPage = pagination.locator('[aria-current="page"]');
  const select = async (name: string, label: string) => {
    await page.getByRole("group", { name, exact: true }).click();
    if (name === '任务类型') await page.locator('.n-tree-node').filter({ has: page.getByText(label, { exact: true }) }).getByRole('checkbox').click();
    else await page.locator(".n-base-select-option").filter({ hasText: label }).click();
    await page.keyboard.press("Escape");
  };
  await expect(rows).toHaveCount(20);
  await pagination.getByRole("button", { name: "下一页" }).click();
  await expect(currentPage).toHaveText("2");
  await select("任务类型", "目录导入");
  await expect(currentPage).toHaveText("1");
  await select("任务类型", "链接下载");
  await select("任务状态", "失败");
  await select("任务状态", "排队中");
  await expect.poll(() => queries.at(-1)!.getAll("status")).toEqual(["failed", "queued"]);
  const count = queries.length;
  await page.clock.fastForward(3000);
  await expect.poll(() => queries.length).toBeGreaterThan(count);
  expect(queries.at(-1)!.getAll("kind").sort()).toEqual(["download", "import"]);
  const cancelledId = await rows.first().innerText();
  await rows.first().getByRole("button", { name: "取消" }).click();
  await expect(rows.first()).not.toHaveText(cancelledId);
  await select("任务状态", "排队中"); // deselect, leaving failed only
  const retriedId = await rows.first().innerText();
  await rows.first().getByRole("button", { name: "重试" }).click();
  await expect(rows.first()).not.toHaveText(retriedId);
  await expect(rows).toHaveCount(20);
  await expect(page.getByText("正在加载任务记录…")).toHaveCount(0);
  failNext = true;
  await pagination.getByRole("button", { name: "下一页" }).click();
  await expect(page.getByText("测试网络错误")).toBeVisible();
  await page.getByRole("button", { name: "重新加载" }).click();
  await expect(currentPage).toHaveText("2");
  expect(queries.at(-1)!.getAll("status")).toEqual(["failed"]);
  await page.locator(".import-form textarea").fill("https://x.com/test/status/1");
  await page.getByRole("button", { name: "创建导入任务" }).click();
  await expect(page.getByText("已加入队列", { exact: true })).toBeVisible();
  await expect(currentPage).toHaveText("2");
  await expect(page.getByRole("group", { name: "任务状态" })).toContainText("失败");

  delayNext = true;
  await select("任务类型", "人脸检测");
  await expect.poll(() => !!release).toBe(true);
  await page.locator(".task-heading").getByRole("button", { name: "清空筛选" }).click();
  await expect(pagination).toContainText("共 85 条");
  release!();
  await page.clock.runFor(100);
  await expect(pagination).toContainText("共 85 条");
  await select("任务类型", "人脸检测");
  await expect(page.getByText("没有符合筛选条件的任务")).toBeVisible();
  await expect(pagination).toHaveCount(0);
  await page.reload();
  await expect(rows).toHaveCount(20);
  expect(queries.at(-1)!.has("kind")).toBe(false);
  await page.getByRole("group", { name: "任务类型", exact: true }).locator('[tabindex="0"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole('group', { name: '任务类型' }).getByRole('textbox')).toBeFocused();
  await page.keyboard.insertText("高分辨率重检");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await expect(page.getByText("没有符合筛选条件的任务")).toBeVisible();
});

test('task subtype and tier filters retain focus across polling on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  const queries: URLSearchParams[] = [];
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url());
    if (!url.pathname.endsWith('/tasks')) return route.fulfill({ json: [] });
    queries.push(url.searchParams);
    return route.fulfill({ json: { items: [], total: 0, page: 1 } });
  });
  await page.goto('/admin/import');
  const type = page.getByRole('group', { name: '任务类型' });
  await type.click();
  await type.getByRole('textbox').fill('账号／媒体页下载');
  await page.locator('.n-tree-node').filter({ hasText: '账号／媒体页下载' }).getByRole('checkbox').click();
  await page.keyboard.press('Escape');
  await page.getByRole('checkbox', { name: '有新入库' }).check();
  const tiers = page.getByRole('group', { name: '调度档' });
  await tiers.click();
  await page.locator('.n-base-select-option').getByText('定时监控', { exact: true }).click();
  await page.locator('.n-base-select-option').getByText('批量处理', { exact: true }).click();
  await page.keyboard.press('Escape');
  await expect(tiers).toContainText('定时监控');
  await expect(tiers).toContainText('+1');
  const last = queries.at(-1)!;
  expect(last.getAll('tier')).toEqual(['scheduled', 'bulk']);
  expect(last.get('has_imported')).toBe('true');
  expect(last.get('subtype')).toBe('account');
  const trigger = tiers.locator('[tabindex="0"]').first();
  await trigger.focus();
  const before = queries.length;
  await expect.poll(() => queries.length).toBeGreaterThan(before);
  await expect(trigger).toBeFocused();
  await page.addStyleTag({ content: '.task-filters, .task-filters .field-label, .task-filters .n-tag {font-size: 150%}' });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.locator('.task-heading button').click();
  await expect(tiers).toContainText('全部档位');
  await expect(page.getByRole('checkbox', { name: '有新入库' })).not.toBeChecked();
});
