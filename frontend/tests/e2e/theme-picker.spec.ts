import { expect, test } from '@playwright/test';

test('the theme menu restores focus and follows system appearance after switching back', async ({ page }) => {
  await page.goto('/');
  const trigger = page.getByRole('button', { name: /^主题：/ });
  await trigger.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('menuitemradio', { name: '跟随系统' })).toBeChecked();
  await page.keyboard.press('Escape');
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await trigger.click();
  await page.getByRole('menuitemradio', { name: '浅色' }).click();
  await expect(trigger.locator('.lucide-sun')).toBeVisible();
  await trigger.click();
  await page.getByRole('menuitemradio', { name: '跟随系统' }).click();
  for (const colorScheme of ['dark', 'light'] as const) {
    await page.emulateMedia({ colorScheme });
    await expect(page.locator('html')).toHaveAttribute('data-theme', colorScheme);
  }
});
