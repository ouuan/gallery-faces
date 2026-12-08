import { expect, type Page } from '@playwright/test';
import { roomAction, setNickname, test } from '../room-fixture';

async function expectFaceOnly(page: Page) {
  await expect(page.getByRole('heading', { name: '这是谁？' })).toBeVisible();
  await expect(page.getByLabel('要辨认的人脸')).toHaveCount(0);
  const image = (await page.locator('.game-frame img').boundingBox())!;
  const frame = (await page.locator('.game-frame').boundingBox())!;
  expect(frame.x).toBeCloseTo(image.x + image.width * 0.1, 1);
  expect(frame.y).toBeCloseTo(image.y + image.height * 0.1, 1);
  expect(frame.width).toBeCloseTo(image.width * 0.4, 1);
  expect(frame.height).toBeCloseTo(image.height * 0.3, 1);
}

test('the covered grid masks photo edges at fractional pixel boundaries', async ({ guests }) => {
  const [page] = guests;
  await page.goto('/face-game?people=1,2&crop=0&grid=3x60');
  await page.getByRole('button', { name: '开始挑战' }).click();
  await expect(page.getByLabel('要辨认的人脸')).toBeVisible();
  await expect(page.getByAltText('题目照片')).toBeVisible();
  await expect(page.locator('.grid-mask .covered')).toHaveCount(9);
  await page.addStyleTag({ content: '.game-frame { position: absolute; left: 0.5px; width: 97px !important; }' });
  const bounds = (await page.locator('.game-frame').boundingBox())!;
  const clip = { x: Math.floor(bounds.x + bounds.width) - 2, y: Math.ceil(bounds.y) + 5, width: 4, height: Math.floor(bounds.height) - 10 };
  const masked = await page.screenshot({ clip });
  expect(await page.screenshot({ clip, style: '.game-frame img { visibility: hidden; }' })).toEqual(masked);
});

test('grid players can retry privately and see all attempted options after the race', async ({ guests }, info) => {
  const [host, guest, late] = guests;
  await host.goto('/face-game/rooms?people=1,2');
  await host.getByRole('tab', { name: '完整设置' }).click();
  await host.getByText('逐格显示', { exact: true }).click();
  await expect(host.getByRole('radio', { name: '一命模式' })).toBeVisible();
  await expect(host.getByLabel('每题答题时间', { exact: true })).toBeVisible();
  await setNickname(host, '甲');
  await host.getByRole('button', { name: '创建并进入' }).click();
  await expect(host.getByRole('heading', { name: /等待开局/ })).toBeVisible();
  await expect(host.getByRole('region', { name: '对战规则' })).toContainText('仅截取人脸 · 逐格显示');
  const path = new URL(host.url()).pathname;
  async function join(player: typeof host, name: string) {
    await player.goto(path);
    await expect(player.getByRole('region', { name: '对战规则' })).toContainText('仅截取人脸 · 逐格显示');
    await setNickname(player, name);
    await player.getByRole('button', { name: '进入房间' }).click();
  }
  await join(guest, '乙');
  let releaseImage!: () => void;
  const delayedImage = new Promise<void>(resolve => { releaseImage = resolve; });
  await guest.route('**/api/v1/**', async route => {
    if (route.request().resourceType() === 'image') await delayedImage;
    await route.fallback();
  });
  const hostLoaded = host.waitForResponse(response => response.request().postDataJSON()?.action === 'image_loaded');
  await host.getByRole('button', { name: '开始对战' }).click();
  await host.getByRole('button', { name: '直接开始' }).click();
  expect((await (await hostLoaded).json()).phase).toBe('loading');
  await expect(host.getByRole('heading', { name: /等待玩家加载照片/ })).toBeVisible();
  await expect(host.locator('.grid-progress')).toHaveCount(0);
  await expect(host.locator('.grid-mask .covered')).toHaveCount(100);
  await expect(host.locator('.game-options button:enabled')).toHaveCount(0);
  const guestLoaded = guest.waitForResponse(response => response.request().postDataJSON()?.action === 'image_loaded');
  releaseImage();
  expect((await (await guestLoaded).json()).phase).toBe('answer');
  await expect(guest.locator('.grid-mask')).toBeVisible();
  await expectFaceOnly(guest);
  const wrong = host.getByRole('button', { name: '人2', exact: true });
  await wrong.click();
  await expect(host.getByRole('button', { name: /人2/ })).toBeDisabled();
  await expect(guest.getByRole('button', { name: '人2', exact: true })).toBeEnabled();
  await host.reload();
  await expect(host.getByRole('button', { name: /人2/ })).toHaveClass(/wrong/);
  await expect(guest.locator('.option-tally, .game-options .wrong')).toHaveCount(0);
  await guest.getByRole('button', { name: '人2', exact: true }).click();
  await guest.screenshot({ path: info.outputPath('grid-desktop.png') });
  await join(late, '丙');
  await late.getByRole('button', { name: '人1', exact: true }).click();
  await expect(host.getByRole('button', { name: /人1.*丙/ })).toHaveAccessibleDescription('正确答案');
  await expect(late.getByRole('button', { name: /人1.*丙/ })).toHaveAccessibleDescription('你答对了');
  await expect(host.getByRole('button', { name: /人2.*2 人/ })).toBeVisible();
  const review = host.getByRole('button', { name: '按住查看答对时的格子' });
  await review.focus(); await host.keyboard.down('Space');
  await expect(host.locator('.grid-mask')).toBeVisible();
  await expectFaceOnly(host);
  await host.keyboard.up('Space');
  await expect(host.locator('.grid-mask')).toHaveCount(0);
  await expect(host.getByRole('button', { name: '都不是', exact: true }).locator('.option-tally')).toHaveCount(0);
  for (const player of [host, guest, late]) await roomAction(player, '结束我的游戏', '本局将不再接受你的作答');
  await expect(late.getByRole('group', { name: '我的战绩' })).toContainText('第 1 名');
  await expect(late.getByRole('group', { name: '我的战绩' })).not.toContainText('每边');
  await expect(late.getByText(/本局规则 看图认人/)).toContainText('逐格 10×10');
  await expect(host.getByRole('group', { name: '我的战绩' })).toContainText('并列第 2 名');
  await expect(guest.getByRole('table').getByRole('columnheader')).toHaveText(['名次', '玩家', '分数', '正确', '错误', '平均格数']);
  expect(await host.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
