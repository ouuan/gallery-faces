import { test, expect } from '@playwright/test';

test('粘贴剪贴板图片后预览并手动提交', async ({ page, context }) => {
  let uploads = 0;
  await page.route('**/api/v1/face-recognition', route => {
    uploads++;
    expect(route.request().headers()['content-type']).toBe('image/png');
    return route.fulfill({ status: 202, json: { token: 'test-ticket' } });
  });
  await page.goto('/face-recognition');
  await page.getByRole('heading', { name: '人脸识别' }).click();
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.evaluate(async () => {
    const canvas = document.createElement('canvas');
    const png = await new Promise<Blob>(resolve => canvas.toBlob(blob => resolve(blob!)));
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': png })]);
  });
  await page.keyboard.press('ControlOrMeta+v');
  await expect(page.getByRole('img', { name: '待识别照片' })).toBeVisible();
  expect(uploads).toBe(0);
  await page.getByRole('button', { name: '开始识别' }).click();
  await expect.poll(() => uploads).toBe(1);
});

test('选定分组后提交范围，清空后恢复全部人物', async ({ page }) => {
  const group = { id: 1, name: '朋友' };
  await page.route('**/api/v1/groups', route => route.fulfill({ json: [group] }));
  await page.route('**/api/v1/people', route => route.fulfill({ json: [
    { id: 3, name: '人物甲', groups: [group] }, { id: 5, name: '人物乙', groups: [group] }, { id: 7, name: '人物丙', groups: [] },
  ] }));
  const scopes: string[][] = [];
  await page.route(/\/api\/v1\/face-recognition(?:\?|$)/, route => {
    scopes.push(new URL(route.request().url()).searchParams.getAll('person_id'));
    return route.fulfill({ status: 202, json: { token: 'test-ticket' } });
  });
  await page.route('**/api/v1/face-recognition/status', route => route.fulfill({ json: { status: 'done', faces: [], duplicates: [] } }));
  await page.goto('/face-recognition');
  const picker = page.getByLabel('匹配范围');
  await picker.click();
  await page.locator('.people-cascader-menu .n-cascader-option').filter({ hasText: '朋友' }).locator('.n-checkbox').click();
  await page.getByRole('heading', { name: '人脸识别' }).click();
  await expect(page.getByText('已选 2 位人物')).toBeVisible();
  await page.getByLabel('选择图片').setInputFiles({ name: 'photo.png', mimeType: 'image/png',
    buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+kvVEAAAAASUVORK5CYII=', 'base64') });
  const submit = page.getByRole('button', { name: '开始识别' });
  await submit.click();
  await expect(page.getByRole('heading', { name: '识别结果' })).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole('button', { name: /相似图片/ })).toHaveCount(0);
  await picker.hover();
  await picker.locator('.n-base-clear').click();
  await expect(page.getByRole('heading', { name: '识别结果' })).toBeHidden();
  await submit.click();
  await expect.poll(() => scopes).toEqual([['3', '5'], []]);
});

for (const width of [390, 1280]) {
  test(`识别上传后轮询并按人脸编号展示 (${width})`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    let uploads = 0;
    await page.route('**/api/v1/face-recognition', async route => {
      uploads++;
      await route.fulfill({ status: 202, json: { token: 'test-ticket' } });
    });
    await page.route('**/api/v1/face-recognition/status', async route => {
      expect(route.request().headers().authorization).toBe('Bearer test-ticket');
      await route.fulfill({ json: { status: 'done', faces: [
        { box: [0, 0, .8, .4], candidates: [] },
        { box: [.1, .5, .2, .4], candidates: [{ person_id: 1, name: '人物甲', score: .76 }, { person_id: 2, name: '人物乙', score: .65 }] },
      ] } });
    });
    await page.goto('/face-recognition');
    await page.getByLabel('选择图片').setInputFiles({ name: 'photo.png', mimeType: 'image/png',
      buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+kvVEAAAAASUVORK5CYII=', 'base64') });
    await page.getByRole('button', { name: '开始识别' }).click();
    await expect(page.getByRole('img', { name: '人脸 2 的局部照片' })).toBeVisible({ timeout: 10000 });
    await expect(page.locator('.identity small')).toHaveText(['人脸 1 最像', '人脸 2']);
    await expect(page.getByText('匹配度 0.760', { exact: true })).toBeVisible();
    await expect(page.locator('.person-name')).toHaveCSS('font-weight', '700');
    if (width === 390) {
      const comparison = await page.locator('.comparison').first().boundingBox();
      const name = await page.locator('.person-name').boundingBox();
      expect(name!.x).toBeGreaterThanOrEqual(comparison!.x + comparison!.width);
      expect(name!.y).toBeLessThan(comparison!.y + comparison!.height);
    }
    const boxes = page.locator('.face-box');
    await expect(boxes.locator('.box-number')).toHaveText(['#1', '#2']);
    await expect(boxes.first()).toHaveAttribute('style', /left: 10%/);
    const trigger = page.getByRole('button', { name: '查看人脸 1 的完整候选排名' });
    for (const viewport of [720, 721, width]) {
      await page.setViewportSize({ width: viewport, height: 900 });
      const distance = await trigger.evaluate(button => {
        const text = button.closest('.summary')!.querySelector('.person-name')!;
        const range = document.createRange();
        range.selectNodeContents(text);
        return button.getBoundingClientRect().left - range.getBoundingClientRect().right;
      });
      expect(distance).toBeGreaterThanOrEqual(0);
      expect(distance).toBeLessThan(64);
    }
    const ranking = page.getByRole('list', { name: '完整候选排名' });
    const items = ranking.getByRole('listitem');
    await expect(ranking).toBeHidden();
    if (width === 1280) {
      await page.getByText('人物甲').hover();
      await expect(ranking).toBeHidden();
      await trigger.hover();
      await expect(items).toHaveText(['人物甲0.760', '人物乙0.650']);
      await page.mouse.move(0, 0);
      await expect(page.getByText('人物乙')).toBeHidden();
    }
    await trigger.click();
    await expect(items).toHaveText(['人物甲0.760', '人物乙0.650']);
    const topColor = await page.locator('.score span').evaluate(element => getComputedStyle(element).color);
    await expect(items.first().getByText('人物甲', { exact: true })).toHaveCSS('font-weight', '400');
    await expect(items.last().getByText('人物乙', { exact: true })).toHaveCSS('font-weight', '400');
    await expect(items.first().getByText('0.760', { exact: true })).toHaveCSS('color', topColor);
    await expect(items.last().getByText('0.650', { exact: true })).not.toHaveCSS('color', topColor);
    await trigger.press('Enter');
    await expect(page.getByText('人物乙')).toBeHidden();
    await expect(page.getByText('没有可匹配的人物')).toBeVisible();
    expect(uploads).toBe(1);
    const originalCrop = await page.locator('.crop image').first().getAttribute('href');
    if (width === 390) {
      await page.getByLabel('选择图片').setInputFiles({ name: 'next.png', mimeType: 'image/png',
        buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+kvVEAAAAASUVORK5CYII=', 'base64') });
      await expect(boxes).toHaveCount(0);
      await expect(page.getByRole('heading', { name: '识别结果' })).toHaveCount(0);
    }
    await page.route('**/api/v1/face-recognition', route => route.fulfill({ status: 503,
      headers: { 'Retry-After': '3' }, body: width === 390 ? '' : '<html>Service Unavailable</html>' }));
    await page.getByRole('button', { name: '开始识别' }).click();
    await expect(page.getByText('识别服务繁忙，请在 3 秒后重试')).toBeVisible();
    if (width === 390) {
      await expect(page.locator('.person-name')).toHaveCount(0);
    } else {
      await expect(page.locator('.person-name')).toHaveText('人物甲');
      await expect(page.locator('.crop image').first()).toHaveAttribute('href', originalCrop!);
    }
  });
}

for (const width of [390, 768, 1280, 1440]) {
  test(`相似图片按需对比并返回识别结果 (${width})`, async ({ page }) => {
    await page.setViewportSize({ width, height: 850 });
    await page.emulateMedia({ colorScheme: width === 768 || width === 1440 ? 'dark' : 'light' });
    const loaded = new Set<string>();
    const duplicates = [1, 2].map(id => ({
      sources: [{ key: 'x:' + id, platform: 'x', author: 'alice' + id, published_at: '2026-01-01T12:00:00Z',
        url: 'https://x.com/alice' + id + '/status/' + id }],
      group_id: id + 10, image_id: id, width: 600, height: 400,
      image_url: `/candidate/${id}`, thumbnail_url: `/candidate/${id}-thumb`,
      alignment: [1, 0, 0, 1, 0, 0], ssim: id === 1 ? 1 : .93,
    }));
    await page.route('**/candidate/**', route => {
      loaded.add(new URL(route.request().url()).pathname);
      return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400"><rect width="600" height="400" fill="#abc"/></svg>' });
    });
    await page.route('**/api/v1/face-recognition', route => route.fulfill({ status: 202, json: { token: 'ticket' } }));
    await page.route('**/api/v1/face-recognition/status', route => route.fulfill({
      json: { status: 'done', faces: [], duplicates, duplicates_incomplete: width === 768 },
    }));
    await page.route('**/api/v1/posts/x%3A2', route => route.fulfill({
      json: { ...duplicates[1].sources[0], coauthors: [], images: [] },
    }));
    await page.goto('/face-recognition');
    const buffer = await page.evaluate(() => {
      const canvas = document.createElement('canvas');
      canvas.width = 600;
      canvas.height = 400;
      const context = canvas.getContext('2d')!;
      context.fillStyle = '#abc';
      context.fillRect(0, 0, 600, 400);
      return canvas.toDataURL().split(',')[1];
    });
    const upload = { name: 'photo.png', mimeType: 'image/png', buffer: Buffer.from(buffer, 'base64') };
    await page.getByLabel('选择图片').setInputFiles(upload);
    await page.getByRole('button', { name: '开始识别' }).click();
    const entry = page.getByRole('button', { name: '相似图片（2）' });
    await expect(entry).toBeVisible({ timeout: 10000 });
    if (width === 768) await expect(page.getByText('部分图片未能比对，可重新识别')).toBeVisible();
    expect(loaded.size).toBe(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await entry.click();
    const dialog = page.getByRole('dialog', { name: '相似图片对比' });
    await expect(dialog.locator('header').getByText('SSIM 1.000')).toBeVisible();
    await expect(dialog.locator('.caption strong')).toHaveText(['上传图片', '图库图片']);
    await expect(dialog.getByText('图库详情')).toHaveCount(0);
    await expect(dialog.getByRole('link', { name: /X · alice1/ })).toBeVisible();
    expect(await dialog.locator('header').evaluate(el => el.clientHeight)).toBeLessThanOrEqual(60);
    await expect.poll(() => loaded.has('/candidate/1')).toBeTruthy();
    expect(loaded.has('/candidate/2')).toBeFalsy();
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBeTruthy();
    const compare = dialog.getByRole('button', { name: /按住对比/ });
    await compare.focus();
    await page.keyboard.down('Space');
    await expect(dialog.locator('.aligned-view').first()).toBeVisible();
    await page.keyboard.up('Space');
    await dialog.getByRole('button', { name: '下一张' }).click();
    await expect(dialog.getByText('SSIM 0.930')).toBeVisible();
    await dialog.getByRole('link', { name: /X · alice2/ }).click();
    const detail = page.getByRole('dialog', { name: '帖子详情' });
    await expect(detail.getByText('@alice2')).toBeVisible();
    await detail.getByRole('button', { name: '返回' }).click();
    await expect(detail).toBeHidden();
    await expect(dialog.getByText('2 / 2')).toBeVisible();
    await dialog.getByRole('button', { name: '上一张' }).click();
    await expect(dialog.getByText('1 / 2')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(entry).toBeFocused();
    await page.getByLabel('选择图片').setInputFiles({ ...upload, name: 'next.png' });
    await expect(entry).toBeHidden();
  });
}
