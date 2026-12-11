import { expect, test } from '@playwright/test';

for (const [mode, viewport] of [['random', 390], ['daily', 1280]] as const) {
  test(`${mode} configures a sized direct link without changing the displayed photo`, async ({ page, context }) => {
    await page.setViewportSize({ width: viewport, height: 844 });
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    const draws: string[] = [];
    let mediaRequests = 0;
    await page.route('**/api/v1/**', route => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith(`/${mode}`)) {
        draws.push(url.search);
        return route.fulfill({ json: { date: '2026-12-01', group_id: 7, image_url: '/api/v1/media/7' } });
      }
      if (url.pathname.endsWith('/media/7')) {
        mediaRequests++;
        return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20" />' });
      }
      return route.fulfill({ json: {} });
    });
    const imageLink = `/api/v1/gallery/${mode}/image?people=3`;
    const original = `/${mode}?people=3&width=20&height=20`;
    await page.goto(original);
    await expect(page.locator('.draw-picture')).toHaveAttribute('aria-busy', 'false');
    const directLink = page.getByRole('link', { name: '图片直链', exact: true });
    await expect(directLink).toHaveAttribute('href', imageLink);
    await directLink.focus();
    await directLink.press('Enter');
    const dialog = page.getByRole('dialog', { name: '直链目标尺寸' });
    const link = dialog.getByRole('link', { name: '打开图片直链' });
    const base = new URL(imageLink, page.url()).href;
    await expect(link).toHaveAttribute('href', base);
    const hint = dialog.locator('.size-hint');
    await expect(hint).toHaveText('未填写尺寸：返回原图，不裁剪、不缩放');
    const width = dialog.getByRole('textbox', { name: '宽度（px）' });
    const height = dialog.getByRole('textbox', { name: '高度（px）' });
    await width.fill('10001');
    await width.press('Tab');
    await expect(link).toHaveAttribute('href', `${base}&width=10000`);
    await expect(hint).toHaveText('宽度目标 10000 px：保留全图，按需缩小，不会放大');
    await height.fill('99.7');
    await dialog.getByRole('button', { name: '复制链接' }).click();
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(`${base}&width=10000&height=100`);
    await expect(hint).toHaveText('目标尺寸 10000 × 100 px：先按此比例裁剪，再按需缩小，不会放大');
    await width.fill('');
    await width.press('Enter');
    await expect(link).toHaveAttribute('href', `${base}&height=100`);
    await expect(hint).toHaveText('高度目标 100 px：保留全图，按需缩小，不会放大');
    await context.route('**/gallery/*/image?*', route => route.fulfill({ body: 'image' }));
    const opened = page.waitForEvent('popup');
    await link.click();
    const popup = await opened;
    await expect(popup).toHaveURL(`${base}&height=100`);
    await popup.close();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(directLink).toBeFocused();
    await expect(page).toHaveURL(original);
    await expect(page.getByRole('link', { name: '图片直链', exact: true })).toHaveAttribute('href', imageLink);
    expect(draws).toEqual(['?people=3']);
    expect(mediaRequests).toBe(1);
  });
}

test('a long direct link keeps the size controls visible and supports manual copying', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }));
  await page.route('**/api/v1/**', route => route.fulfill({ json: {} }));
  const filters = new URLSearchParams({ publishers: Array.from({ length: 100 }, (_, index) => `x:account_${index}`).join(',') });
  await page.goto(`/daily?${filters}`);
  await page.getByRole('link', { name: '图片直链', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '直链目标尺寸' });
  await dialog.getByRole('button', { name: '复制链接' }).click();
  await expect(page.getByText('复制失败，请检查浏览器剪贴板权限')).toBeVisible();
  await expect(dialog.getByRole('textbox', { name: '图片直链' })).toHaveCount(0);
  for (const name of ['宽度（px）', '高度（px）']) await expect(dialog.getByRole('textbox', { name })).toBeInViewport({ ratio: 1 });
  await expect(dialog.getByRole('link', { name: '打开图片直链' })).toBeInViewport({ ratio: 1 });
});

for (const [mode, label, width] of [['daily', '每日一图', 390], ['random', '随机图片', 1280]] as const) {
  test(`${mode} links preserve the selected filters at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const imagePath = '/api/v1/media/42';
    const requests: string[] = [];
    await page.route('**/api/v1/**', route => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith(`/${mode}`)) {
        requests.push(url.search);
        return route.fulfill({ json: { date: '2026-11-22', group_id: mode === 'random' ? requests.length : 7, image_url: imagePath } });
      }
      if (url.pathname === imagePath) return route.fulfill({ contentType: 'image/png',
        body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jAscAAAAASUVORK5CYII=', 'base64') });
      if (url.pathname.endsWith('/gallery')) return route.fulfill({ json: { items: [], total: 0, next_cursor: null } });
      return route.fulfill({ json: /\/(groups|people)$/.test(url.pathname) ? [] : {} });
    });
    await page.goto('/?sort=oldest');
    if (width < 600) await page.getByRole('button', { name: '筛选', exact: true }).click();
    await page.getByRole('checkbox', { name: '包含无人脸图片' }).check();
    if (width < 600) {
      await page.getByRole('button', { name: '应用筛选' }).click();
      await page.getByRole('button', { name: '图库菜单' }).click();
    }
    const entry = page.getByRole('navigation', { name: '图库导航' }).getByRole('link', { name: '随机图片', exact: true });
    await expect(entry).toBeVisible();
    await entry.click();
    await expect(page).toHaveURL('/random?include_no_faces=true');
    const tabs = page.getByRole('navigation', { name: '图片模式' });
    if (mode === 'daily') await tabs.getByRole('link', { name: label }).click();
    await expect(tabs.getByRole('link', { name: label })).toHaveAttribute('aria-current', 'page');
    await expect(page).toHaveURL(new RegExp(`/${mode}\\?include_no_faces=true$`));
    const details = page.getByRole('link', { name: '查看图片详情' });
    await expect(details).toHaveAttribute('href', `/${mode}?include_no_faces=true&photo=${mode === 'random' ? 1 : 7}`);
    await page.reload();
    await expect(page.getByRole('img', { name: mode === 'daily' ? `2026-11-22 的${label}` : label, exact: true })).toBeVisible();
    const date = page.getByText('2026-11-22', { exact: true });
    if (mode === 'daily') await expect(date).toBeVisible();
    else await expect(date).toHaveCount(0);
    await expect(page.locator('.draw-picture')).toHaveAttribute('aria-busy', 'false');
    await expect(page.getByRole('link', { name: '图片直链' })).toHaveAttribute('href', `/api/v1/gallery/${mode}/image?include_no_faces=true`);
    await expect(details).toHaveAttribute('href', `/${mode}?include_no_faces=true&photo=${mode === 'random' ? 2 : 7}`);
    expect(requests).toEqual(['?include_no_faces=true', '?include_no_faces=true']);
    if (mode === 'random') {
      await page.getByRole('button', { name: '换一张' }).click();
      await expect(details).toHaveAttribute('href', '/random?include_no_faces=true&photo=3');
      expect(requests.at(-1)).toBe('?include_no_faces=true&previous=2');
      await tabs.getByRole('link', { name: '每日一图' }).click();
      await expect(page).toHaveURL('/daily?include_no_faces=true');
    }
    await expect(page.getByRole('button', { name: '换一张' })).toHaveCount(0);
    if (width < 600) {
      await page.getByRole('button', { name: '图库菜单' }).click();
      await page.getByRole('link', { name: '图库', exact: true }).click();
    } else await page.locator('.site-header .brand').click();
    await expect(page).toHaveURL(/\/\?include_no_faces=true$/);
  });
}

test('browses related posts and photos without losing the original draw', async ({ page }) => {
  const original = '/random?people=3&title=Favorites';
  const media = '/image.svg';
  const source = { id: 4, key: 'x:4', platform: 'x', author: 'alice', url: 'https://x.com/alice/status/4', published_at: '2026-01-01', images: [] };
  const photo = (id: number) => ({ id, image_id: id, width: 100, height: 100, people: [], sources: [source], source_count: 1, image_url: media, thumbnail_url: media });
  let draws = 0;
  await page.route('**/image.svg', route => route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"/>' }));
  await page.route('**/api/v1/**', route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname);
    if (path.endsWith('/random')) return route.fulfill({ json: { group_id: ++draws, image_url: media } });
    if (/\/gallery\/[12]$/.test(path)) return route.fulfill({ json: photo(Number(path.at(-1))) });
    if (path.endsWith('/posts/x:4')) return route.fulfill({ json: { ...source, coauthors: [], images: [photo(2)] } });
    return route.fulfill({ json: /\/(people|groups)$/.test(path) ? [] : {} });
  });
  await page.goto(original);
  await page.getByRole('link', { name: '查看图片详情' }).click();
  const details = page.getByRole('dialog', { name: '照片详情' });
  await details.getByRole('link', { name: 'X · alice' }).click();
  const post = page.getByRole('dialog', { name: '帖子详情' });
  await expect(post).toBeVisible();
  await expect(page).toHaveURL(`${original}&post=x:4`);
  await post.getByRole('link', { name: '查看照片 1' }).click();
  await expect(page).toHaveURL(`${original}&photo=2`);
  await details.getByRole('button', { name: '返回', exact: true }).click();
  await post.getByRole('button', { name: '返回', exact: true }).click();
  await expect(page).toHaveURL(`${original}&photo=1`);
  await details.getByRole('link', { name: 'X · alice' }).click();
  await post.getByRole('link', { name: '查看照片 1' }).click();
  await details.getByRole('button', { name: '关闭全部弹窗' }).click();
  await expect(page).toHaveURL(original);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByRole('img', { name: 'Favorites' })).toBeVisible();
  await expect(page).toHaveTitle(/ · Favorites$/);
  expect(draws).toBe(1);
});

test('draw filters apply, carry over to random, and clear', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/v1/**', route => route.fulfill({ json: /\/(people|groups)$/.test(route.request().url()) ? [] : {} }));
  await page.goto('/daily');
  await page.getByRole('button', { name: '筛选', exact: true }).click();
  await page.getByRole('checkbox', { name: '包含无人脸图片' }).check();
  await expect(page).toHaveURL('/daily');
  await page.mouse.click(375, 420);
  await expect(page).toHaveURL('/daily?include_no_faces=true');
  await page.getByRole('navigation', { name: '图片模式' }).getByRole('link', { name: '随机图片' }).click();
  await expect(page.getByRole('link', { name: '图片直链' })).toHaveAttribute('href', '/api/v1/gallery/random/image?include_no_faces=true');
  await page.getByRole('button', { name: '已筛选' }).click();
  await page.getByRole('button', { name: '清空', exact: true }).click();
  await expect(page).toHaveURL('/random?include_no_faces=true');
  await page.keyboard.press('Escape');
  await expect(page).toHaveURL('/random');
  await expect(page.getByRole('link', { name: '图片直链' })).toHaveAttribute('href', '/api/v1/gallery/random/image');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('随机图片');
});

test('detail link stays visible and in place during initial load and redraw', async ({ page }) => {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/v1/gallery/random', async route => {
    await pending;
    await route.fulfill({ json: { date: '2026-11-22', group_id: 7, image_url: '/favicon.svg' } });
  });
  await page.route('**/api/v1/gallery/random?previous=7', () => {});
  await page.goto('/random');
  const link = page.getByRole('link', { name: '查看图片详情' });
  await expect(link).toBeVisible();
  await expect(link).toBeDisabled();
  const position = await link.boundingBox();
  release();
  await expect(link).toHaveAttribute('href', '/random?photo=7');
  expect(await link.boundingBox()).toEqual(position);
  await page.getByRole('button', { name: '换一张' }).click();
  await expect(link).toBeDisabled();
  expect(await link.boundingBox()).toEqual(position);
});

test('daily page retries temporary failures and preserves filters for empty results', async ({ page }) => {
  let temporary = true;
  await page.route('**/api/v1/gallery/daily?*', route => route.fulfill({ status: temporary ? 503 : 404,
    json: { detail: temporary ? '图片暂不可用，请稍后重试' : '当前筛选下没有可展示的照片' } }));
  await page.goto('/daily?people=3');
  await expect(page.getByText('图片暂不可用，请稍后重试')).toBeVisible();
  temporary = false;
  await page.getByRole('button', { name: '重试' }).click();
  await expect(page.getByText('当前筛选下没有可展示的照片')).toBeVisible();
  await expect(page.getByRole('link', { name: '返回图库' })).toHaveAttribute('href', '/?people=3');
});

test('custom titles hide mode and filter controls without changing the draw', async ({ page }) => {
  let search: string | undefined;
  await page.route(/\/api\/v1\/gallery\/(daily|random)\?/, route => {
    search = new URL(route.request().url()).search;
    return route.fulfill({ json: { date: '2026-11-22', group_id: 7, image_url: '/favicon.svg' } });
  });
  await page.route('**/favicon.svg', route => route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>' }));
  for (const [mode, value, title] of [['daily', '  精选 & 合照  ', '精选 & 合照'], ['random', '精选', '精选'], ['daily', '   ', '每日一图']]) {
    await page.goto(`/${mode}?` + new URLSearchParams({ people: '3', title: value }));
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(title);
    await expect(page).toHaveTitle(new RegExp(` · ${title}$`));
    await expect(page.getByRole('img', { name: mode === 'daily' ? `2026-11-22 的${title}` : title })).toBeVisible();
    await expect(page.getByRole('navigation', { name: '图片模式' })).toHaveCount(value.trim() ? 0 : 1);
    await expect(page.getByRole('button', { name: /筛选/ })).toHaveCount(value.trim() ? 0 : 1);
    if (mode === 'random') await expect(page.getByRole('button', { name: '换一张' })).toBeEnabled();
    await expect(page.getByRole('link', { name: '图片直链' })).toHaveAttribute('href', `/api/v1/gallery/${mode}/image?people=3`);
    expect(search).toBe('?people=3');
  }
});
