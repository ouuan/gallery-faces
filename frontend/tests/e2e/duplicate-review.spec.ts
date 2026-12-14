import { test, expect } from '@playwright/test';

test('selects a detection category and clears it within the same review scope', async ({ page }) => {
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/duplicates')) return route.fulfill({ json: { items: [], total: 0, page: 1 } });
    return route.fulfill({ json: /\/(session|site)$/.test(url.pathname) ? {} : [] });
  });
  await page.goto('/admin/duplicates?decision=excluded&image=12');
  const filter = page.locator('#duplicate-detection');
  await filter.click();
  await page.locator('.n-cascader-option').filter({ hasText: '不同图证据' }).locator('.n-checkbox').click();
  await expect.poll(() => new URL(page.url()).searchParams.getAll('detection').sort()).toEqual(['burst', 'distinct']);
  await page.keyboard.press('Escape');
  await filter.hover();
  await filter.locator('.n-base-clear').click();
  await expect.poll(() => new URL(page.url()).searchParams.has('detection')).toBe(false);
  expect(new URL(page.url()).searchParams.get('image')).toBe('12');
  expect(new URL(page.url()).searchParams.get('decision')).toBe('excluded');
});

test('round trips through member recognition links without losing the scoped pair', async ({ page }) => {
  const pairs = [[8, 20], [12, 30]];
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/admin/images')) return route.fulfill({ json: [{ id: 12, group_id: 2, member_ids: [8, 12], member_count: 2,
      pending_duplicate_count: pairs.length, width: 800, height: 600, faces: [], sources: [] }] });
    if (url.pathname.endsWith('/duplicates')) {
      expect(url.searchParams.getAll('decision')).toEqual(['pending']);
      if (!url.searchParams.has('image_id')) {
        return route.fulfill({ json: [] });
      }
      expect(url.searchParams.get('image_id')).toBe('12');
      return route.fulfill({ json: { scope_group_id: 2, total: pairs.length, page: 1, items: pairs.map(([a, b]) => ({ a, b,
        decision: 'pending', score: .9, images: [a, b].map(id => ({ id, group_id: id === a ? 2 : id,
          width: 800, height: 600, people: [], sources: [] })) })) } });
    }
    if (url.pathname.includes('/media/')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"/>' });
    if (url.pathname.endsWith('/feedback')) return route.fulfill({ json: { items: [], next_cursor: null } });
    return route.fulfill({ json: /\/(session|site)$/.test(url.pathname) ? { admin: true } : [] });
  });
  await page.goto('/admin/review?state=unknown&image=12');
  await page.getByRole('link', { name: /审核重复图片.*2 组待审/ }).click();
  await expect(page.getByText('同组版本', { exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: '#8', exact: true })).toHaveAttribute('href', '/admin/review?state=image&image=8');
  for (const [width, height] of [[1280, 900], [390, 844], [844, 390]]) {
    await page.setViewportSize({ width, height });
    await expect(page.getByRole('button', { name: '合并为一组' })).toBeInViewport();
    await page.screenshot({ path: `/tmp/gallery-faces/scoped-duplicates-${width}.png` });
  }
  await page.getByRole('button', { name: '下一组' }).click();
  await expect(page.getByText('当前图片', { exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: '#30' })).toHaveAttribute('href', '/admin/review?state=image&image=30');
  await page.getByRole('link', { name: '#12', exact: true }).click();
  await expect(page).toHaveURL(/state=image&image=12/);
  await page.goBack();
  await expect(page.locator('.duplicate-navigation')).toContainText('第 2 / 2 组');
  await page.getByRole('button', { name: '清除范围' }).click();
  await expect(page.getByText('当前状态下暂无重复图片候选')).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/review\?state=unknown&image=12/);
});

test('compares post IDs and previews both images in place', async ({ page }) => {
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.includes('/media/')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60"/>' });
    if (!path.endsWith('/duplicates')) return route.fulfill({ json: /\/(session|site)$/.test(path) ? {} : [] });
    return route.fulfill({ json: [[12, 11], [13], []].map((posts, index) => {
      const a = index * 2 + 1;
      return { a, b: a + 1, decision: 'pending', score: .9, ssim: .9, tags: index ? ['rotation'] : ['crop', 'rotation', 'flip'],
        overlap_rects: index ? [[0, 0, 80, 60], [0, 0, 60, 80]] : [[5, 0, 75, 60], [0, 0, 60, 70]], images: [[10, 11], posts].map((ids, side) => ({
        id: a + side, width: side ? 60 : 80, height: side ? 80 : 60, group_id: a + side, people: [],
        sources: ids.map(id => ({ id, platform: 'x', author: 'same-author' })),
      })) };
    }) });
  });
  await page.goto('/admin/duplicates');
  await expect(page.getByText('同一帖子', { exact: true })).toBeVisible();
  await expect(page.locator('.duplicate-summary')).toContainText('裁剪、旋转、翻转');
  await expect(page.locator('.duplicate-summary')).toContainText('重叠区域 SSIM 0.900');
  const compare = page.getByRole('button', { name: /按住对比/ });
  const left = page.getByAltText('重复图片候选 #1', { exact: true }), right = page.getByAltText('重复图片候选 #2');
  const sources = page.locator('.comparison-sources').first();
  const merge = page.getByRole('button', { name: '合并为一组' });
  const panel = page.locator('.duplicate-image').first();
  const initialHeight = (await panel.boundingBox())!.height;
  await expect(compare).toHaveAttribute('aria-keyshortcuts', 'c');
  await page.keyboard.down('c');
  await expect(left).toBeVisible(); await expect(right).toBeHidden();
  await page.keyboard.up('c');
  await expect(left).toBeHidden(); await expect(right).toBeVisible();
  await expect(left).toBeVisible(); await expect(right).toBeVisible();
  await compare.hover();
  await page.mouse.down();
  await expect(left).toBeVisible(); await expect(right).toBeHidden();
  await expect(sources).toBeHidden(); await expect(merge).toBeHidden();
  expect((await panel.boundingBox())!.height).toBeGreaterThan(initialHeight);
  const bounds = await left.boundingBox();
  await page.mouse.move(0, 0);
  await page.mouse.up();
  await expect(left).toBeHidden(); await expect(right).toBeVisible();
  expect(await right.boundingBox()).toEqual(bounds);
  await expect(left).toBeVisible({ timeout: 5000 }); await expect(right).toBeVisible();
  await expect(sources).toBeVisible(); await expect(merge).toBeVisible();
  await compare.focus(); await page.keyboard.down('Space');
  await expect(right).toBeHidden(); await page.keyboard.up('Space');
  await expect(left).toBeHidden();
  await page.keyboard.press('ArrowRight');
  await expect(page.getByText('不同帖子', { exact: true })).toBeVisible();
  await expect(page.locator('.duplicate-summary')).toContainText('整图 SSIM 0.900');
  await expect(page.locator('.duplicate-image:visible')).toHaveCount(2);
  await page.keyboard.press('ArrowRight');
  await expect(page.getByText('帖子未知', { exact: true })).toBeVisible();
});

for (const outcome of ['success', 'failure', 'blocked']) {
  test(`merging with missing people waits for the save before loading review (${outcome})`, async ({ page, context }) => {
    const samePost = outcome === 'success';
    const names = ['张三', '李四', '很长的人物名称'.repeat(100)];
    const items = [1, 3].map(a => ({
      a, b: a + 1, decision: 'pending', score: .9, tags: ['whole'], merge_representative_id: 12,
      missing_people: names.map((name, id) => ({ id, name })),
      images: [a, a + 1].map(id => ({ id, group_id: id, width: 80, height: 60, people: [],
        sources: [{ id: samePost ? 7 : id, platform: 'x', author: 'author' }] })),
    }));
    let saves = 0, release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    const reviewed: string[] = [];
    await context.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith('/duplicates')) {
        if (route.request().method() === 'GET') return route.fulfill({ json: items });
        saves++;
        await pending;
        if (outcome === 'failure') return route.fulfill({ status: 409, json: { detail: '合并失败' } });
        return route.fulfill({ json: { ok: true, affected_groups: [1, 2] } });
      }
      if (url.pathname.endsWith('/admin/images')) reviewed.push(url.searchParams.get('image_id')!);
      if (url.pathname.includes('/media/')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg"/>' });
      return route.fulfill({ json: /\/(session|site)$/.test(url.pathname) ? { admin: true } : [] });
    });
    if (outcome === 'blocked') await page.addInitScript(() => { window.open = () => null; });
    await page.goto('/admin/duplicates?detection=whole');
    const dialog = page.getByRole('dialog');
    const confirm = dialog.getByRole('button', { name: '确认并打开审核页' });
    await page.getByRole('button', { name: '合并为一组' }).click();
    await expect(dialog).toHaveCount(1);
    await expect(dialog).toContainText(names.join('、'));
    await expect(dialog.getByText('两张图片来自同一帖子')).toHaveCount(samePost ? 1 : 0);
    if (samePost) {
      for (const [width, height] of [[1280, 900], [390, 844], [844, 390]]) {
        await page.setViewportSize({ width, height });
        await expect(confirm).toBeInViewport({ ratio: 1 });
        await expect(dialog.getByText(names.join('、'))).toHaveCSS('overflow-y', 'auto');
        await page.screenshot({ path: `/tmp/gallery-faces/merge-${width}.png` });
      }
    }
    await page.keyboard.press('m');
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    expect(saves).toBe(0);
    expect(context.pages()).toHaveLength(1);
    await page.keyboard.press('m');
    const popup = outcome === 'blocked' ? null : page.waitForEvent('popup');
    await confirm.click();
    const tab = await popup;
    await expect.poll(() => saves).toBe(1);
    if (tab) expect(tab.url()).toBe('about:blank');
    expect(reviewed).toEqual([]);
    release();
    const heading = page.locator('.duplicate-heading');
    if (outcome === 'failure') {
      await expect(page.getByText('合并失败')).toBeVisible();
      await expect.poll(() => tab!.isClosed()).toBe(true);
      await expect(heading).toContainText('#1 与 #2');
      return;
    }
    await expect(heading).toContainText('#3 与 #4');
    await expect(page).toHaveURL(/duplicates\?detection=whole$/);
    if (tab) await expect.poll(() => reviewed).toEqual(['12']);
    else await expect(page.getByRole('link', { name: '打开审核页' })).toHaveAttribute('href', '/admin/review?state=image&image=12');
  });
}

test('duplicate navigation fetches only the destination page', async ({ page }) => {
  const requested: number[] = [];
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url());
    if (!url.pathname.endsWith('/duplicates')) return route.fulfill({ json: /\/(session|site)$/.test(url.pathname) ? {} : [] });
    const number = Number(url.searchParams.get('page'));
    expect(url.searchParams.get('page_size')).toBe('50');
    requested.push(number);
    const items = Array.from({ length: number === 1 ? 50 : 1 }, (_, index) => ({
      a: 2 * (index + (number - 1) * 50) + 1, b: 2 * (index + (number - 1) * 50) + 2, decision: 'pending', score: .9, images: [],
    }));
    return route.fulfill({ json: { items, total: 51, page: number, page_size: 50 } });
  });
  await page.goto('/admin/duplicates');
  const nav = page.locator('.duplicate-navigation');
  await expect(nav).toContainText('第 1 / 51 组');
  for (let step = 0; step < 49; step++) await page.keyboard.press('ArrowRight');
  await expect(nav).toContainText('第 50 / 51 组');
  expect(requested).toEqual([1]);
  await page.keyboard.press('ArrowRight');
  await expect(nav).toContainText('第 51 / 51 组');
  await page.getByRole('button', { name: '上一组' }).click();
  await expect(nav).toContainText('第 50 / 51 组');
  expect(requested).toEqual([1, 2, 1]);
});

test('reviews a filtered batch locally and restores its sorted position on reload', async ({ page }) => {
  const queries: URLSearchParams[] = [];
  const row = (a: number, group = a) => ({
    a, b: a + 1, decision: 'merge', score: .7, ssim: .8, tags: ['whole'],
    images: [a, a + 1].map(id => ({ id, group_id: id === a ? group : id, width: 80, height: 60, people: [], sources: [] })),
  });
  let saves = 0;
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.includes('/media/')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60"/>' });
    if (!url.pathname.endsWith('/duplicates')) return route.fulfill({ json: /\/(session|site)$/.test(url.pathname) ? {} : [] });
    if (route.request().method() === 'POST') {
      const { a, b } = route.request().postDataJSON();
      saves++;
      return route.fulfill({ json: { ok: true, affected_groups: [a, b] } });
    }
    queries.push(url.searchParams);
    const batch = [
      { items: [row(1, 3), row(3), row(5, 3), row(7), row(9)], offset: 50, index: 1, total: 55 },
      { items: [row(11), row(13), row(15)], offset: 48, index: 2, total: 51 },
      { items: [row(13), row(15)], offset: 52, index: 1, total: 54 },
    ][queries.length - 1]!;
    return route.fulfill({ json: { ...batch, page: 2, page_size: 50 } });
  });
  await page.goto('/admin/duplicates?decision=merge&detection=whole');
  const heading = page.locator('.duplicate-heading');
  await expect(heading).toContainText('#3 与 #4');
  await page.keyboard.press('m');
  await expect(heading).toContainText('#7 与 #8');
  await expect(page.locator('.duplicate-navigation')).toContainText('第 51 / 约 52 组');
  await page.keyboard.press('m');
  await expect(heading).toContainText('#9 与 #10');
  expect(queries).toHaveLength(1);
  await page.keyboard.press('m');
  await expect(heading).toContainText('#15 与 #16');
  expect(queries).toHaveLength(2);
  expect(queries[1]!.get('direction')).toBe('advance');
  expect(queries[1]!.getAll('pair')).toEqual(['9', '10']);
  await page.keyboard.press('ArrowLeft');
  await expect(heading).toContainText('#13 与 #14');
  await page.keyboard.press('ArrowRight');
  await expect(heading).toContainText('#15 与 #16');
  await page.reload();
  await expect(page.locator('.duplicate-navigation')).toContainText('第 54 / 54 组');
  await expect(heading).toContainText('#15 与 #16');
  expect(queries).toHaveLength(3);
  expect(queries[2]!.get('direction')).toBe('restore');
  expect(queries[2]!.getAll('pair')).toEqual(['15', '16']);
  for (const query of queries.slice(1)) {
    expect(query.get('anchor_score')).toBe('0.8');
    expect(query.get('decision')).toBe('merge');
    expect(query.get('detection')).toBe('whole');
  }
  expect(saves).toBe(3);
});

test('switching duplicate groups cancels unfinished image downloads', async ({ page }) => {
  const started = new Set<number>(), cancelled = new Set<number>();
  page.on('requestfailed', request => {
    const match = new URL(request.url()).pathname.match(/\/admin\/media\/(\d+)$/);
    if (match) cancelled.add(Number(match[1]));
  });
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const match = path.match(/\/admin\/media\/(\d+)$/);
    if (match) {
      const id = Number(match[1]);
      started.add(id);
      if (id <= 2) return; // Keep the first group's downloads pending.
      return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"/>' });
    }
    if (path.endsWith('/duplicates')) return route.fulfill({ json: [1, 3].map(a => ({
      a, b: a + 1, decision: 'pending', score: .9,
      images: [a, a + 1].map(id => ({ id, width: 800, height: 600, group_id: id, people: [], sources: [] })),
    })) });
    return route.fulfill({ json: /\/(session|site)$/.test(path) ? {} : [] });
  });
  await page.goto('/admin/duplicates');
  await expect.poll(() => [...started].sort()).toEqual([1, 2]);
  await page.getByRole('button', { name: '下一组' }).click();
  await expect.poll(() => [...cancelled].sort()).toEqual([1, 2]);
  await expect(page.locator('.duplicate-image img')).toHaveCount(2);
  await expect(page.getByText('图片加载失败', { exact: true })).toHaveCount(0);
  await expect(page.locator('.duplicate-heading')).toContainText('#3 与 #4');
});

test('duplicate review fits the viewport and advances to the next pair', async ({ page }) => {
  const image = (id: number, width: number, height: number) => ({
    id, width, height, group_id: id,
    people: [{ name: '很长的人物名称'.repeat(30) }],
    sources: Array.from({ length: 30 }, (_, i) => ({ id: i, key: `x:${i}`, platform: 'x', author: 'source', author_name: '发布者姓名', published_at: '2026-01-01T12:00:00Z', url: `https://x.com/source/status/${i}` })),
  });
  let rows = [
    { a: 1, b: 2, decision: 'pending', score: 0.95, missing_people: [], images: [image(1, 600, 3000), image(2, 3000, 600)] },
    { a: 3, b: 4, decision: 'pending', score: 0, images: [image(3, 40, 30), image(4, 800, 600)] },
  ];
  const original = [...rows];
  let fail = false, empty = false, reads = 0;
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (decodeURIComponent(path).endsWith('/posts/x:1')) return route.fulfill({ json: { ...rows[0]!.images[0]!.sources[1], coauthors: [], images: [], post_text: '这是第二篇帖子' } });
    if (path.includes('/media/')) {
      const photo = original.flatMap(r => r.images).find(i => path.endsWith('/' + i.id))!;
      return route.fulfill({ contentType: 'image/svg+xml', body: `<svg xmlns="http://www.w3.org/2000/svg" width="${photo.width}" height="${photo.height}"><rect width="100%" height="100%" fill="#8799aa"/><rect x="1" y="1" width="${photo.width - 2}" height="${photo.height - 2}" fill="none" stroke="#20242b" stroke-width="2"/></svg>` });
    }
    if (path.endsWith('/duplicates')) {
      if (route.request().method() === 'POST') {
        expect(route.request().postDataJSON()).toEqual({ a: 1, b: 2, action: 'merge' });
        if (fail) return route.fulfill({ status: 503, json: { detail: '测试提交失败' } });
        rows = [original[1], { ...original[0], decision: 'merge' }];
        return route.fulfill({ json: { ok: true, affected_groups: [1, 2] } });
      }
      reads++;
      return route.fulfill({ json: empty ? [] : rows.filter(row => { const states = new URL(route.request().url()).searchParams.getAll('decision'); return !states.length || states.includes(row.decision); }) });
    }
    if (path.endsWith('/tasks')) return route.fulfill({ json: { items: [], total: 0, page: 1 } });
    if (/\/(session|settings|site)$/.test(path)) return route.fulfill({ json: {} });
    return route.fulfill({ json: [] });
  });
  await page.goto('/admin/duplicates');
  await expect(page.locator('.duplicate-image img')).toHaveCount(2);
  const posts = page.locator('.comparison-sources').first().getByRole('button', { name: /X · 发布者姓名 · 2026\/01\/01/ });
  await expect(posts).toHaveCount(30);
  for (const size of [{ width: 1440, height: 900 }, { width: 1280, height: 720 }, { width: 390, height: 844 }, { width: 844, height: 390 }]) {
    await page.setViewportSize(size);
    await expect(page.locator('.duplicate-image img').first()).toBeVisible();
    const geometry = await page.evaluate(() => ({
      width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight,
      elements: [...document.querySelectorAll('.duplicate-image, .duplicate-image img, .duplicate-actions button')].map(el => {
        const r = el.getBoundingClientRect();
        return { x: r.x, y: r.y, right: r.right, bottom: r.bottom, width: r.width, height: r.height, overflow: el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1 };
      }),
    }));
    expect(geometry.width).toBeLessThanOrEqual(size.width);
    expect(geometry.height).toBeLessThanOrEqual(size.height);
    const compareBounds = (await page.getByRole('button', { name: /按住对比/ }).boundingBox())!;
    const actionBounds = (await page.getByRole('button', { name: '合并为一组' }).boundingBox())!;
    expect(compareBounds.y + compareBounds.height).toBeLessThanOrEqual(actionBounds.y);
    for (const r of geometry.elements) {
      expect(r.x).toBeGreaterThanOrEqual(0); expect(r.y).toBeGreaterThanOrEqual(0);
      expect(r.right).toBeLessThanOrEqual(size.width); expect(r.bottom).toBeLessThanOrEqual(size.height);
      expect(r.width).toBeGreaterThan(0); expect(r.height).toBeGreaterThan(0); expect(r.overflow).toBe(false);
    }
    await expect(page.locator('.duplicate-image img').first()).toHaveCSS('object-fit', 'scale-down');
    await page.screenshot({ path: `/tmp/gallery-faces/duplicates-${size.width}.png` });
  }
  await page.setViewportSize({ width: 390, height: 844 });
  const source = posts.nth(1);
  await source.click();
  await expect(page.getByRole('dialog', { name: '帖子详情' })).toContainText('这是第二篇帖子');
  await page.keyboard.press('ArrowRight'); await page.keyboard.press('m');
  await expect(page.locator('.duplicate-heading')).toContainText('#1 与 #2');
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(source).toBeFocused();
  const prev = page.getByRole('button', { name: '上一组' });
  const next = page.getByRole('button', { name: '下一组' });
  await expect(prev).toBeDisabled(); await next.click(); await expect(next).toBeDisabled();
  await expect(page.locator('.duplicate-heading')).toContainText('0.000');
  await prev.click();
  fail = true; await page.getByRole('button', { name: '合并为一组' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('两张图片来自同一帖子');
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(dialog).toHaveCount(0);
  await page.keyboard.press('m');
  await dialog.getByRole('button', { name: '确认合并' }).click();
  await expect(page.getByText('测试提交失败')).toBeVisible();
  await expect(page.locator('.duplicate-heading')).toContainText('#1 与 #2');
  fail = false; await page.getByRole('button', { name: '合并为一组' }).click();
  await dialog.getByRole('button', { name: '确认合并' }).click();
  await expect(page.locator('.duplicate-navigation')).toContainText('第 1 / 约 1 组');
  await expect(page.locator('.duplicate-heading')).toContainText('#3 与 #4');
  await page.emulateMedia({ colorScheme: 'dark' });
  expect(reads).toBe(1);
  await page.screenshot({ path: '/tmp/gallery-faces/duplicates-dark.png' });
  empty = true; await page.reload();
  await expect(page.getByText('当前状态下暂无重复图片候选')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight)).toBe(true);
});

test('retrying a failed refresh advances in the original order without resubmitting', async ({ page }) => {
  const makeRow = (a: number) => ({ a, b: a + 1, decision: 'pending', score: .9,
    images: [a, a + 1].map(id => ({ id, width: 800, height: 600, group_id: id, people: [], sources: [] })) });
  let rows = [1, 3, 5].map(makeRow), posts = 0, failRefresh = false;
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname;
    if (path.includes('/media/')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"/>' });
    if (path.endsWith('/duplicates')) {
      if (route.request().method() === 'POST') {
        posts++;
        expect(route.request().postDataJSON()).toEqual({ a: 1, b: 2, action: 'separate' });
        rows = [5, 1, 3].map(makeRow);
        failRefresh = true;
        return route.fulfill({ json: { ok: true } });
      }
      if (failRefresh) return route.fulfill({ status: 503, json: { detail: '刷新失败测试' } });
      return route.fulfill({ json: rows });
    }
    if (/\/(session|site)$/.test(path)) return route.fulfill({ json: {} });
    return route.fulfill({ json: [] });
  });
  await page.goto('/admin/duplicates');
  const heading = page.locator('.duplicate-heading');
  await expect(heading).toContainText('#1 与 #2');
  const response = page.waitForResponse(r => r.url().includes('/duplicates?') && !r.url().includes('decision='));
  await page.locator('#duplicate-status').click();
  await page.getByText('全部状态', { exact: true }).click();
  await response;
  await page.getByRole('button', { name: '不是重复', exact: true }).click();
  await expect(page.getByText(/已保存，列表刷新失败/)).toBeVisible();
  await expect(page.getByRole('button', { name: '不是重复', exact: true })).toBeDisabled();
  failRefresh = false;
  await page.getByRole('button', { name: '重试加载' }).click();
  await expect(heading).toContainText('#3 与 #4');
  expect(posts).toBe(1);
});

for (const [action, label, targets] of [
  ['delete_a', '仅左图 #1', '左图 #1'], ['delete_b', '仅右图 #2', '右图 #2'], ['delete_both', '两张都删', '左图 #1 和右图 #2'],
]) test(`duplicate review confirms the exact images for ${action}`, async ({ page }) => {
  if (action !== 'delete_a') await page.setViewportSize({ width: 390, height: 844 });
  const posts: unknown[] = [];
  let refreshFailed = false;
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/duplicates')) {
      if (route.request().method() === 'POST') {
        posts.push(route.request().postDataJSON());
        refreshFailed = true;
        return route.fulfill({ json: { ok: true } });
      }
      if (refreshFailed) return route.fulfill({ status: 503, json: { detail: '暂时不可用' } });
      return route.fulfill({ json: (posts.length ? [3] : [1, 3]).map(a => ({ a, b: a + 1, decision: 'pending', score: .9, images: [] })) });
    }
    return route.fulfill({ json: /\/(session|site)$/.test(path) ? {} : [] });
  });
  await page.goto('/admin/duplicates');
  const menu = page.getByRole('button', { name: '移入回收站' });
  const dialog = page.getByRole('dialog');
  await menu.click();
  await page.getByText(label, { exact: true }).click();
  await expect(dialog).toContainText(`将${targets}移入回收站`);
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual([]);
  await expect(page.locator('.duplicate-heading')).toContainText('#1 与 #2');
  await menu.click();
  await page.getByText(label, { exact: true }).click();
  await dialog.getByRole('button', { name: '确认', exact: true }).click();
  await expect(page.getByText(/已保存，列表刷新失败/)).toBeVisible();
  await expect(menu).toBeDisabled();
  refreshFailed = false;
  await page.getByRole('button', { name: '重试加载' }).click();
  await expect(page.locator('.duplicate-heading')).toContainText('#3 与 #4');
  expect(posts).toEqual([{ a: 1, b: 2, action }]);
});

test('duplicate status changes ignore stale responses', async ({ page }) => {
  let release: (() => void) | undefined;
  let initialDone: (() => void) | undefined;
  const done = new Promise<void>(resolve => { initialDone = resolve; });
  const row = (a: number) => ({ a, b: a + 1, decision: 'pending', score: .9, images: [] });
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/duplicates')) {
      if (url.searchParams.has('decision')) {
        await new Promise<void>(resolve => { release = resolve; });
        await route.fulfill({ json: [row(1)] }); initialDone!(); return;
      }
      return route.fulfill({ json: [row(3)] });
    }
    return route.fulfill({ json: /\/(session|site)$/.test(url.pathname) ? {} : [] });
  });
  await page.goto('/admin/duplicates');
  await expect.poll(() => !!release).toBe(true);
  await page.locator('#duplicate-status').click();
  await page.getByText('全部状态', { exact: true }).click();
  await expect(page.locator('.duplicate-heading')).toContainText('#3 与 #4');
  release!(); await done;
  await expect(page.getByText('正在加载候选…')).toHaveCount(0);
  await expect(page.locator('.duplicate-heading')).toContainText('#3 与 #4');
});
