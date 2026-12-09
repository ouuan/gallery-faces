import { expect, test } from '@playwright/test';

for (const width of [390, 1280]) {
  test(`account list and credential editor at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 680 });
    const account = { id: 1, alias: '采集 A', hint: '@a•••z', platform: 'x', enabled: true, proxy_id: 1,
      round_pause_minutes: 2, rate_limit_pause_minutes: 17, paused_until: new Date(Date.now() + 300_000).toISOString(), test_status: 'done', tested_at: 1700000000, test_result: { x: { message: '账号可用', milliseconds: 250 } } };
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
    await expect(rows.first().getByText(/暂停至/)).toBeVisible();
    const actions = await page.getByRole('button', { name: '测试', exact: true }).all();
    const [first, second] = await Promise.all(actions.map(action => action.boundingBox()));
    expect(first!.x).toBeCloseTo(second!.x, 0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    await rows.first().getByRole('button', { name: '编辑' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByRole('textbox', { name: '每轮下载结束后（分钟）' })).toHaveValue('2');
    await expect(dialog.getByRole('textbox', { name: '遇到平台限流后（分钟）' })).toHaveValue('17');
    await expect(dialog.getByRole('switch')).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: '删除' })).toBeVisible();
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

test('visible accounts can be selected, tested and deleted', async ({ page }) => {
  let accounts = [
    { id: 1, alias: '甲', enabled: true }, { id: 2, alias: '乙', enabled: false }, { id: 3, alias: '丙', enabled: true },
  ].map(row => ({ ...row, platform: 'x', round_pause_minutes: 1, rate_limit_pause_minutes: 15,
    paused_until: row.id === 3 ? new Date(Date.now() + 300_000).toISOString() : null }));
  const tested: number[] = [];
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/accounts')) return route.fulfill({ json: accounts });
    if (path.endsWith('/proxies')) return route.fulfill({ json: [] });
    const id = Number(path.match(/accounts\/(\d+)/)?.[1]);
    if (path.endsWith('/accounts/batch/pauses')) return route.fulfill({ json: { updated: 2 } });
    if (route.request().method() === 'PATCH') accounts.find(row => row.id === id)!.enabled = route.request().postDataJSON().enabled;
    if (path.endsWith('/test')) tested.push(id);
    if (route.request().method() === 'DELETE') {
      if (id === 3) return route.fulfill({ status: 409, json: { detail: '删除失败' } });
      accounts = accounts.filter(row => row.id !== id);
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/admin/accounts');
  const rows = page.locator('.account-row');
  await expect(rows).toHaveCount(2);
  await expect(rows.last().getByText('#3', { exact: true })).toBeVisible();
  await expect(rows.last().getByText(/暂停至/)).toBeVisible();
  await expect(rows.getByRole('button', { name: '删除' })).toHaveCount(0);
  await page.getByRole('switch', { name: '启用账号 甲 #1' }).click();
  await expect(rows).toHaveCount(1);
  const showDisabled = page.getByRole('checkbox', { name: /显示已停用账号/ });
  await showDisabled.check();
  await expect(rows).toHaveCount(3);
  await page.getByRole('switch', { name: '启用账号 乙 #2' }).click();
  await expect(page.getByRole('switch', { name: '启用账号 乙 #2' })).toBeChecked();
  await page.getByRole('checkbox', { name: '全选当前列表' }).check();
  await showDisabled.uncheck();
  await expect(page.getByText('已选 2 项')).toBeVisible();
  await page.getByRole('button', { name: '修改暂停时长' }).click();
  const batch = page.getByRole('dialog', { name: '批量修改暂停时长' });
  await expect(batch.getByRole('button', { name: '保存' })).toBeDisabled();
  await batch.getByRole('textbox', { name: '每轮下载结束后（分钟）' }).fill('0');
  const updatePauses = page.waitForRequest(request => request.url().endsWith('/accounts/batch/pauses'));
  await batch.getByRole('button', { name: '保存' }).click();
  expect((await updatePauses).postDataJSON()).toEqual({ ids: [2, 3], round_pause_minutes: 0, rate_limit_pause_minutes: null });
  await page.getByRole('button', { name: '批量测试' }).click();
  await expect.poll(() => tested).toEqual([2, 3]);
  await page.getByRole('checkbox', { name: '全选当前列表' }).check();
  await page.getByRole('button', { name: '批量删除' }).click();
  await page.getByRole('button', { name: '删除', exact: true }).click();
  await expect(rows).toHaveCount(1);
  await expect(page.getByText('已选 1 项')).toBeVisible();
  await expect(page.getByText('丙：删除失败')).toBeVisible();
  await showDisabled.check();
  await rows.first().getByRole('button', { name: '编辑' }).click();
  await page.getByRole('dialog', { name: '编辑账号' }).getByRole('button', { name: '删除' }).click();
  await page.getByRole('dialog').filter({ hasText: '删除「甲」？' }).getByRole('button', { name: '删除' }).click();
  await expect(rows).toHaveCount(1);
});
