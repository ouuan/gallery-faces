import { expect, test } from '@playwright/test';

test('game settings switch columns without clipping either editor', async ({ page }) => {
  await page.route('**/api/v1/**', route => route.fulfill({ json: [] }));
  await page.goto('/face-game');
  for (const tab of ['快捷设置', '完整设置']) {
    await page.getByRole('tab', { name: tab }).click();
    for (const width of [767, 768]) {
      await page.setViewportSize({ width, height: 480 });
      const panes = page.locator('.setup-panes');
      expect(await panes.evaluate(element => getComputedStyle(element).gridTemplateColumns.split(' ').length)).toBe(width < 768 ? 1 : 2);
      expect(await panes.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1);
      await expect(page.getByRole('button', { name: '开始挑战' })).toBeVisible();
    }
  }
});

test('navigation and gallery filters stay accessible across viewport boundaries', async ({ page }) => {
  await page.route('**/api/v1/**', route => route.fulfill({ json: route.request().url().includes('/gallery?')
    ? { items: [], next_cursor: null, total: 0 } : [] }));
  await page.goto('/');
  const nav = page.getByRole('navigation', { name: '图库导航' });
  await page.setViewportSize({ width: 767, height: 900 });
  await expect(nav).toBeHidden();
  await expect(page.locator('.mobile-filter')).toBeVisible();
  await expect(page.locator('.desktop-filters')).toBeHidden();
  await page.locator('.drawer-trigger').click();
  await expect(nav).toBeVisible();
  await page.setViewportSize({ width: 768, height: 900 });
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(nav).toBeVisible();
  await expect(page.locator('.mobile-filter')).toBeHidden();
  await expect(page.locator('.desktop-filters')).toBeVisible();
  const label = nav.locator('a span').first();
  await expect(label).toBeHidden();
  await page.setViewportSize({ width: 1000, height: 900 });
  await expect(label).toBeVisible();
});
