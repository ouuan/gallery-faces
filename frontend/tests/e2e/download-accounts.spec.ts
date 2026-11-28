import { expect, test } from '@playwright/test';

for (const width of [390, 768, 1280]) {
  test(`account list and credential editor at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 680 });
    const account = { id: 1, alias: '采集 A', hint: '@a•••z', platform: 'x', enabled: true, proxy_id: 1,
      test_status: 'done', tested_at: 1700000000, test_result: { x: { message: '账号可用', milliseconds: 250 } } };
    const proxy = { id: 1, alias: '出口 B', hint: 'p•••t', references_count: 2, test_status: 'done', tested_at: 1700000000,
      test_result: { x: { message: '连接成功', milliseconds: 10 }, instagram: { message: '连接超时', milliseconds: 15000 } } };
    await page.route('**/api/v1/**', route => {
      const path = new URL(route.request().url()).pathname;
      const json = path.endsWith('/accounts') ? [account, { ...account, id: 2, alias: 'Z'.repeat(80) }] : path.endsWith('/proxies') ? [proxy] : {};
      return route.fulfill({ json });
    });
    await page.goto('/admin/accounts');
    const rows = page.locator('.account-row');
    await expect(rows).toHaveCount(2);
    const actions = await page.getByRole('button', { name: '测试账号' }).all();
    const [first, second] = await Promise.all(actions.map(action => action.boundingBox()));
    expect(first!.x).toBeCloseTo(second!.x, 0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    await rows.first().getByRole('button', { name: '编辑' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('粘贴内容').check();
    await expect(dialog.getByLabel('Cookie 内容')).toHaveValue('');
    await dialog.getByLabel('Cookie 内容').fill('Cookie: auth_token=sample');
    await expect(dialog.getByRole('button', { name: '保存' })).toBeInViewport();
    const update = page.waitForRequest(request => request.url().endsWith('/admin/accounts/1') && request.method() === 'PUT');
    await dialog.getByRole('button', { name: '保存' }).click();
    expect((await update).postData()).toContain('auth_token=sample');
    await expect(dialog).toBeHidden();
    await page.getByRole('link', { name: '代理管理' }).click();
    await expect(page.getByText(/Instagram · 连接超时/)).toBeVisible();
    await page.reload();
    await expect(page.getByRole('button', { name: '测试代理' })).toBeVisible();
    await page.getByRole('button', { name: '编辑' }).click();
    await expect(dialog.getByPlaceholder('留空保留原地址和认证信息')).toHaveValue('');
  });
}
