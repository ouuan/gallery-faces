import { expect } from '@playwright/test';
import { setNickname, test } from '../room-fixture';

test('endless and single-life round options wrap together', async ({ guests }) => {
  const page = guests[0]!;
  await page.goto('/face-game');
  const options = page.getByRole('group', { name: '局数', exact: true });
  const first = options.getByText('15 题', { exact: true });
  const endless = options.getByText('无尽', { exact: true });
  const life = options.getByText('一命', { exact: true });
  await expect(life).toBeVisible();
  const row = options.locator('.round-options');
  await row.evaluate(element => { element.style.width = 'max-content'; });
  const firstBox = (await first.boundingBox())!;
  const endlessBox = (await endless.boundingBox())!;
  expect((await life.boundingBox())!.y).toBe(firstBox.y);
  await row.evaluate((element, width) => { element.style.width = `${width}px`; }, Math.ceil(endlessBox.x + endlessBox.width - firstBox.x));
  const wrapped = (await endless.boundingBox())!;
  expect(wrapped.y).toBeGreaterThan(firstBox.y);
  expect((await life.boundingBox())!.y).toBe(wrapped.y);
});

test('quick setup shares rules with the full editor and unions overlapping colored groups', async ({ guests }) => {
  const page = guests[0]!;
  await page.goto('/face-game');
  const begin = page.getByRole('button', { name: '开始挑战' });
  const first = page.getByRole('button', { name: '一组 2 人' });
  const second = page.getByRole('button', { name: '二组 2 人' });
  await expect(page.getByRole('radio', { name: /简单/ })).toBeChecked();
  await expect(page.getByRole('radio', { name: '25 题' })).toBeChecked();
  await expect(page.getByRole('button', { name: /其他/ })).toHaveCount(0);
  await expect(page.getByRole('link', { name: '返回图库' })).toHaveCount(0);
  await expect(page.locator('.setup-title')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await expect(page.locator('.setup-title')).toHaveCSS('background-image', 'none');
  await expect(page).toHaveURL(/people=1-3/);
  await expect(page.getByRole('heading', { name: '玩法设置' })).toBeVisible();
  const groups = page.getByRole('group', { name: '题库范围', exact: true });
  await groups.getByRole('button', { name: '取消全选' }).click();
  await expect(begin).toBeEnabled();
  await first.click();
  await groups.getByRole('button', { name: '全选', exact: true }).click();
  await expect(first).toHaveAttribute('aria-pressed', 'true');
  await expect(second).toHaveAttribute('aria-pressed', 'true');
  await expect(page).toHaveURL(/people=1-3/);
  await first.click(); await expect(page).toHaveURL(/people=2-3/);
  await second.click(); await expect(begin).toBeEnabled();
  await page.reload(); await expect(begin).toBeEnabled();
  await expect(page.getByLabel('开局摘要')).toContainText('不限人物');
  await first.click(); await expect(begin).toBeEnabled();
  await page.getByRole('tab', { name: '完整设置' }).click();
  const count = page.getByLabel('题数', { exact: true });
  await count.fill('30'); await count.press('Tab');
  const seconds = page.getByLabel('每题答题时间', { exact: true });
  await seconds.fill('20'); await seconds.press('Tab');
  const quickTab = page.getByRole('tab', { name: '快捷设置' });
  const fullTab = page.getByRole('tab', { name: '完整设置' });
  await quickTab.click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('丢弃无法表示的自定义设置');
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(fullTab).toHaveAttribute('aria-selected', 'true');
  await expect(count).toHaveValue('30');
  await expect(seconds).toHaveValue('20');
  await fullTab.press('Home');
  await dialog.getByRole('button', { name: '确认' }).click();
  await expect(page.getByRole('radio', { name: '25 题' })).toBeChecked();
  await page.getByText('15 题', { exact: true }).click();
  await expect(page.getByLabel('开局摘要')).toHaveText('简单 · 15 题 · 1 个分组');
  await expect(page).toHaveURL(/people=1-2&n=15&t=15/);
  await page.reload();
  await expect(quickTab).toHaveAttribute('aria-selected', 'true');
  await fullTab.click();
  await quickTab.click();
  await expect(quickTab).toHaveAttribute('aria-selected', 'true');
});

test('quick setup uses each team’s member order without changing filter IDs', async ({ guests }) => {
  const page = guests[0]!;
  await page.route('**/api/v1/groups', async route => {
    const response = await route.fetch();
    const groups = await response.json();
    groups[1].person_ids = [3, 2];
    await route.fulfill({ response, json: [groups[1], groups[0], groups[2]] });
  });
  for (const path of ['/face-game', '/history-quiz']) {
    await page.goto(path + '?people=2-3');
    await expect(page.locator('.team-options strong')).toHaveText(['二组', '一组']);
    await page.getByRole('button', { name: '选择人物' }).click();
    await expect(page.locator('.team-options button')).toHaveText(['人3', '人2']);
    await page.getByRole('button', { name: '选用整组' }).click();
    await expect(page).toHaveURL(/people=2-3(?:&|$)/);
    await page.goto(path + '?people=1-2');
    await page.getByRole('button', { name: '选择人物' }).click();
    await expect(page.locator('.team-options button')).toHaveText(['人1', '人2']);
  }
});

test('quick setup restores a partial selection on reload and selects the whole group on return', async ({ guests }) => {
  const page = guests[0]!;
  await page.goto('/face-game');
  const choose = page.getByRole('button', { name: '选择人物' });
  await expect(page.getByRole('button', { name: '取消全选' })).toBeVisible();
  await expect(choose).toHaveCount(0);
  await page.getByRole('button', { name: '一组 2 人' }).click();
  await choose.click();
  const members = page.getByRole('group', { name: '二组', exact: true });
  const second = members.getByRole('button', { name: '人2' });
  const third = members.getByRole('button', { name: '人3' });
  await expect(second).toHaveAttribute('aria-pressed', 'true');
  await expect(third).toHaveAttribute('aria-pressed', 'true');
  await members.getByRole('button', { name: '取消全选' }).click();
  await expect(page.getByRole('button', { name: '开始挑战' })).toBeEnabled();
  await members.getByRole('button', { name: '全选', exact: true }).click();
  await second.click();
  await expect(page).toHaveURL(/people=3(?:&|$)/);
  await page.reload();
  await expect(third).toHaveAttribute('aria-pressed', 'true');
  await expect(second).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByRole('button', { name: '开始挑战' })).toBeDisabled();
  await expect(page.getByText('请至少选择两位人物')).toBeVisible();
  await members.getByRole('button', { name: '选用整组' }).click();
  await expect(page.getByRole('button', { name: '开始挑战' })).toBeEnabled();
  await expect(page.getByRole('button', { name: '二组 2 人' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page).toHaveURL(/people=2-3/);
});

test('round hints follow the selected mode in both setup views', async ({ guests }) => {
  for (const page of guests.slice(0, 2)) {
    await page.goto('/face-game');
    const quick = page.getByRole('group', { name: '局数', exact: true });
    const endless = '不限题数，可随时结束，不参与公开排名';
    const life = '答错一题即淘汰';
    await quick.getByText('无尽', { exact: true }).click();
    await expect(quick.getByText(endless, { exact: true })).toBeVisible();
    await quick.getByText('一命', { exact: true }).click();
    await expect(quick.getByText(life, { exact: true })).toBeVisible();
    await page.getByRole('tab', { name: '完整设置' }).click();
    const full = page.locator('.round-limit');
    await expect(full.getByText(life, { exact: true })).toBeVisible();
    await full.getByText('无尽', { exact: true }).click();
    await expect(full.getByText(endless, { exact: true })).toBeVisible();
    await full.getByText('固定局数', { exact: true }).click();
    await expect(page.getByText(endless, { exact: true })).toHaveCount(0);
    await expect(page.getByText(life, { exact: true })).toHaveCount(0);
  }
});

test('expanding desktop filters preserves the height of the rules column', async ({ guests }) => {
  const page = guests[1]!;
  await page.goto('/history-quiz?n=25');
  const rules = page.locator('.room-settings');
  const toggle = page.getByRole('button', { name: /筛选照片/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  const expandedHeight = (await rules.boundingBox())!.height;
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect((await rules.boundingBox())!.height).toBe(expandedHeight);
});

test('custom people rules wait for the roster before showing an editor', async ({ guests }) => {
  const page = guests[0]!;
  let releaseGroups!: () => void;
  const groupsReady = new Promise<void>(resolve => { releaseGroups = resolve; });
  await page.route('**/api/v1/groups', async route => {
    await groupsReady;
    await route.continue();
  });
  try {
    await page.goto('/history-quiz?people=1,3');
    await expect(page.getByText('正在读取人物分组…')).toBeVisible();
    await expect(page.getByRole('tab', { selected: true })).toHaveCount(0);
    await expect(page.getByRole('tabpanel')).toHaveCount(0);
  } finally { releaseGroups(); }
  await expect(page.getByRole('tab', { name: '完整设置' })).toHaveAttribute('aria-selected', 'true');
});

test('opening shared rules chooses the editor that can express the settings', async ({ guests }) => {
  const page = guests[0]!;
  for (const [path, view] of [
    ['/face-game?people=1-3&n=50', '快捷设置'],
    ['/face-game?people=1-3&n=30', '完整设置'],
    ['/history-quiz?people=1', '快捷设置'],
    ['/history-quiz?people=1,3', '完整设置'],
    ['/history-quiz?n=25', '完整设置'],
    ['/history-quiz?people=1-2&crop=1', '快捷设置'],
    ['/history-quiz/rooms?people=1-2&next=0', '完整设置'],
  ] as const) {
    await page.goto(path);
    await expect(page.getByRole('tab', { name: view })).toHaveAttribute('aria-selected', 'true');
    if (path === '/history-quiz?people=1') await expect(page.getByRole('button', { name: '人1' })).toHaveAttribute('aria-pressed', 'true');
    else if (view === '快捷设置') await expect(page.getByRole('button', { name: '一组 2 人' })).toHaveAttribute('aria-pressed', 'true');
  }
});

test('switching to quick setup drops custom room rules and only replaces unsupported people selections', async ({ guests }) => {
  const page = guests[1]!;
  for (const [people, expected] of [['1,3', '1-3'], ['1', '1']]) {
    await page.goto(`/history-quiz/rooms?people=${people}&n=50&crop=1&next=0&join=0&match=subset`);
    await page.getByRole('tab', { name: '快捷设置' }).click();
    await page.getByRole('dialog').getByRole('button', { name: '确认' }).click();
    await expect(page).toHaveURL(new RegExp(`\\?people=${expected}&n=50&t=15&crop=1&next=10&join=1$`));
    await expect(page.getByRole('radio', { name: /困难/ })).toBeChecked();
    if (people === '1') await expect(page.getByRole('button', { name: '人1' })).toHaveAttribute('aria-pressed', 'true');
  }
});

test('an empty colored roster can play without a person filter', async ({ guests }) => {
  const page = guests[0]!;
  await page.route('**/api/v1/groups', route => route.fulfill({ json: [] }));
  await page.goto('/face-game/rooms');
  await expect(page.getByRole('radio', { name: /简单/ })).toBeChecked();
  await setNickname(page, '甲');
  await expect(page.getByText(/暂无已设色的人物分组/)).toBeVisible();
  const create = page.getByRole('button', { name: '创建并进入' });
  await expect(create).toBeEnabled();
});

test('keyboard answers work on narrow screens and share native preview and dialog guards', async ({ guests }) => {
  const page = guests[0]!;
  await page.goto('/face-game?grid=off&crop=0&n=3&people=1-2');
  await page.getByRole('button', { name: '开始挑战' }).click();
  const none = page.getByRole('button', { name: '都不是', exact: true });
  await expect(none).toBeEnabled();
  await none.dispatchEvent('pointerdown', { pointerType: 'touch' });
  const index = page.getByRole('button', { name: '人1', exact: true }).locator('.option-index');
  await expect(index).toBeVisible();
  await expect(index).toHaveText('1');
  const optionCount = await page.locator('.game-options button').count();
  await expect(none.locator('.option-index')).toHaveText(String(optionCount));
  await expect(none).toHaveCSS('font-weight', '600');
  await expect(page.locator('.round-bar')).toHaveCSS('border-bottom-width', '0px');
  const zoom = page.getByRole('button', { name: '按住放大人脸' });
  await zoom.focus(); await page.keyboard.press('Space'); await expect(none).toBeEnabled();
  await page.getByRole('button', { name: '结束本局' }).click();
  await page.keyboard.press('1'); await page.getByRole('button', { name: '取消', exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await page.getByRole('heading', { level: 1 }).focus();
  await page.keyboard.press('Space'); await expect(none).toHaveClass(/wrong/);
  await expect(none).toHaveCSS('font-weight', '600');
  await expect(index).toBeVisible();
  await expect(page.getByRole('button', { name: '下一题' })).toBeFocused();
  await page.keyboard.press('Enter');
  const first = page.getByRole('button', { name: '人1', exact: true });
  await expect(first).toBeEnabled(); await page.keyboard.press('1'); await expect(first).toHaveClass(/right/);
  await expect(page.getByRole('button', { name: '下一题' })).toBeFocused();
  await page.keyboard.press('Enter'); await expect(none).toBeEnabled();
  await page.keyboard.press(String(await page.locator('.game-options button').count()));
  await expect(none).toHaveClass(/wrong/);
});

test.describe('date keyboard controls', () => {
  test.use({ dateRange: true });
  test('steps within bounds, respects the focused slider and submits once', async ({ guests }) => {
    const page = guests[0]!;
    await page.goto('/history-quiz');
    await expect(page.getByRole('radio', { name: /简单/ })).toBeChecked();
    await page.getByRole('button', { name: '开始挑战' }).click();
    await expect(page.getByRole('button', { name: '提交日期' })).toBeEnabled();
    await expect(page.getByText('← → 调整日期 · Enter 提交')).toBeVisible();
    const slider = page.getByRole('slider');
    const initial = Number(await slider.inputValue());
    await page.keyboard.press('ArrowRight'); await expect(slider).toHaveValue(String(initial + 1));
    await slider.press('ArrowLeft'); await expect(slider).toHaveValue(String(initial));
    await page.getByRole('heading', { level: 1 }).focus();
    for (let step = 0; step < 10; step++) await page.keyboard.press('ArrowLeft');
    await expect(slider).toHaveValue((await slider.getAttribute('min'))!);
    await page.keyboard.press('Enter'); await expect(page.getByRole('button', { name: '下一题' })).toBeFocused();
    await page.keyboard.press('Enter'); await expect(page.getByRole('heading', { name: /第 2\/25 题/ })).toBeVisible();
  });
});
