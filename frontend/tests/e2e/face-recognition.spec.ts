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
  await page.route('**/api/v1/face-recognition/status', route => route.fulfill({ json: { status: 'done', faces: [] } }));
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
