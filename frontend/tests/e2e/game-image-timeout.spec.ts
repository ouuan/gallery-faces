import { expect } from '@playwright/test';
import { test } from '../room-fixture';

for (const game of ['face-game?grid=off', 'face-game?grid=10x0.2', 'history-quiz']) {
  test(`${game} accepts an answer while the photo is still loading`, async ({ guests }) => {
    const page = guests[0]!;
    await page.goto(`/${game}`);
    await page.route('**/api/v1/**', route => {
      if (route.request().resourceType() !== 'image') return route.fallback();
    });
    await page.getByRole('button', { name: '开始游戏' }).click();
    const answer = page.getByRole('button', { name: game === 'history-quiz' ? '提交日期' : '都不是', exact: true });
    await expect(answer).toBeDisabled();
    await expect(answer).toBeEnabled({ timeout: 10_000 });
    await expect(page.locator('img[alt="题目照片"]')).toHaveJSProperty('complete', false);
    await answer.click();
    await expect(page.getByRole('heading', { name: /答案揭晓/ })).toBeVisible();
    await page.close();
  });
}
