import { expect, test } from '@playwright/test';

test('confirm only outstanding sources, recheck changed tasks, and replace selected jobs', async ({ page }) => {
  const post = async (path: string, data: unknown) => {
    const response = await page.request.post('/api/v1/' + path, { data, headers: { 'X-Gallery-Request': '1' } });
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  await post('login', { password: 'test-password' });
  const alice = 'https://x.com/compare_a', bob = 'https://x.com/compare_b';
  const [a, b] = await post('admin/import', { urls: [alice, bob], hashtags: ['live'], start: '2025-01-01T00:00:00Z' });
  const monitor = await post('admin/monitors', { username: 'compare_a', platform: 'x' });
  const calls: any[] = [];
  page.on('request', request => {
    if (request.url().endsWith('/admin/import') && request.method() === 'POST') calls.push(request.postDataJSON());
  });
  await page.goto('/admin/import');
  await page.locator('.import-form textarea').fill([alice, bob, 'https://x.com/compare_c'].join('\n'));
  await page.getByRole('button', { name: '创建导入任务' }).click();
  const dialog = page.getByRole('dialog', { name: '任务冲突' });
  const confirm = dialog.getByRole('button', { name: '确认选择' });
  await expect(dialog).toContainText('#live');
  await expect(dialog).toContainText('已入库 0');
  await dialog.getByRole('button', { name: '全部替换' }).click();
  await dialog.getByText('保留原任务并新建').first().click();
  const [extra] = await post('admin/import', {
    urls: [alice], resolutions: { [alice]: { confirmed_ids: [a.task_id], replace_ids: [] } },
  });
  await confirm.click();
  await expect(dialog).toContainText('活动任务已变化');
  await expect(dialog).not.toContainText(bob);
  expect(calls[1].urls).toEqual([alice, bob]);
  expect(calls[1].resolutions[bob].replace_ids).toEqual([b.task_id]);
  await dialog.getByText('替换原任务').click();
  await dialog.getByText('替换 #' + extra.task_id, { exact: true }).click();
  await confirm.click();
  await expect(dialog).not.toBeVisible();
  expect(calls[2].urls).toEqual([alice]);
  expect(calls[2].resolutions[alice].replace_ids).toEqual([a.task_id]);
  await page.reload();
  const retry = page.locator('.task-table .record').filter({ hasText: '#' + a.task_id });
  await retry.getByRole('button', { name: '重试' }).click();
  await expect(dialog).toContainText('本次重试 #' + a.task_id);
  await dialog.getByText('保留原任务并新建').click();
  await confirm.click();
  await expect(retry).toContainText('已重试 1 次');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.goto('/admin/monitors');
  const actions = page.getByRole('group', { name: '@compare_a 操作' });
  await actions.getByRole('button', { name: '立刻更新' }).click();
  await expect(dialog).toContainText('#' + monitor.task_id);
  await expect(dialog.getByText('保留原任务并新建')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(dialog).not.toBeVisible();
  await actions.getByRole('button', { name: '更多' }).click();
  await page.getByRole('menuitem', { name: '单次下载' }).click();
  await page.getByRole('button', { name: '确认下载' }).click();
  await expect(dialog).toContainText('#' + extra.task_id);
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
  await dialog.getByText('保留原任务并新建').click();
  await confirm.click();
  await expect(page.locator('.monitor-manager')).toContainText('已提交');
});
