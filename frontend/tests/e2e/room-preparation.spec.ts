import { expect } from '@playwright/test';
import { setNickname, test } from '../room-fixture';

test('only the background host receives a desktop notification for each new player', async ({ guests }) => {
  const [host, guest, newcomer] = guests;
  for (const page of guests) {
    await page.context().addInitScript(() => {
      Object.defineProperty(document, 'hasFocus', { value: () => sessionStorage.getItem('focused') === '1' });
      Object.defineProperty(window, 'Notification', { value: class {
        static permission = 'granted';
        constructor(title: string, { body }: NotificationOptions) {
          const messages = JSON.parse(localStorage.getItem('messages') || '[]');
          localStorage.setItem('messages', JSON.stringify([...messages, { title, body }]));
        }
        close() {}
      } });
    });
  }
  await host.goto('/face-game/rooms');
  await setNickname(host, '房主');
  await host.getByRole('button', { name: '创建并进入' }).click();
  await expect(host.getByText('房间成员')).toBeVisible();
  const path = new URL(host.url()).pathname;
  const copy = await host.context().newPage();
  await copy.goto(path);
  await expect(copy.getByText('房间成员')).toBeVisible();
  await host.evaluate(() => { sessionStorage.setItem('focused', '1'); window.dispatchEvent(new Event('focus')); });
  for (const page of [guest, newcomer]) {
    await page.goto(path);
    await setNickname(page, '同名玩家');
    await page.getByRole('button', { name: '进入房间' }).click();
    await expect(page.getByText('房间成员')).toBeVisible();
    if (page === guest) {
      for (const tab of [host, copy]) await expect(tab.getByText('同名玩家', { exact: true })).toBeVisible();
      await host.evaluate(() => { sessionStorage.removeItem('focused'); window.dispatchEvent(new Event('blur')); });
    }
  }
  const expected = [{ title: `认脸挑战 · 房间 ${path.split('/').pop()}`, body: '同名玩家（3号） 加入了房间' }];
  const messages = () => host.evaluate(() => JSON.parse(localStorage.getItem('messages') || '[]'));
  await expect.poll(messages).toEqual(expected);
  await host.reload();
  await expect(host.getByText('房间成员')).toBeVisible();
  expect(await messages()).toEqual(expected);
  for (const page of [guest, newcomer]) expect(await page.evaluate(() => localStorage.getItem('messages'))).toBeNull();
});

test('full room keeps actions visible and only notifies a seat with no focused tab', async ({ guests }, testInfo) => {
  const [host, guest, away] = guests;
  for (const page of guests) {
    await page.context().addInitScript(({ focused, allowed }) => {
      let permission = 'default';
      class DesktopNotification extends EventTarget {
        static get permission() { return permission; }
        static async requestPermission() { permission = allowed ? 'granted' : 'denied'; return permission; }
        onclick?: () => void;
        constructor() {
          super();
          localStorage.setItem('notifications', String(Number(localStorage.getItem('notifications')) + 1));
          window.addEventListener('test:click-notification', () => this.onclick?.(), { once: true });
        }
        close() { document.body.dataset.closed = 'true'; }
      }
      if (localStorage.getItem('game:notification-permission-requested')) permission = allowed ? 'granted' : 'denied';
      Object.defineProperty(window, 'Notification', { value: DesktopNotification });
      Object.defineProperty(document, 'visibilityState', { get: () => 'visible' });
      Object.defineProperty(document, 'hasFocus', { value: () => focused && !sessionStorage.getItem('background') });
      window.focus = () => { document.body.dataset.returned = 'true'; window.dispatchEvent(new Event('focus')); };
    }, { focused: page !== away, allowed: page !== host });
  }
  await host.setViewportSize({ width: 320, height: 568 });
  await host.goto('/face-game/rooms?grid=off&people=1-3');
  await setNickname(host, '房主');
  await host.getByRole('button', { name: '创建并进入' }).click();
  await expect(host.getByText('房间成员')).toBeVisible();
  const path = new URL(host.url()).pathname;
  for (const page of [guest, away]) {
    await page.goto(path);
    await setNickname(page, '一位昵称很长的玩家'.repeat(3));
    await page.getByRole('button', { name: '进入房间' }).click();
    await expect(page.getByText('房间成员')).toBeVisible();
  }
  const copies = await Promise.all([guest, away].map(async page => {
    const copy = await page.context().newPage();
    await copy.addInitScript(() => sessionStorage.setItem('background', '1'));
    await copy.goto(path);
    await expect(copy.getByText('房间成员')).toBeVisible();
    return copy;
  }));
  for (const [page, suffix] of [[host, 'mobile'], [guest, 'desktop']] as const) {
    await expect(page.getByRole('link', { name: '单人游戏' })).toHaveCount(0);
    await expect(page.getByRole('columnheader', { name: '正确' })).toHaveCount(0);
    await page.screenshot({ path: testInfo.outputPath(`room-lobby-${suffix}.png`) });
  }
  await host.evaluate(async path => {
    for (let index = 4; index <= 12; index++) {
      const response = await fetch(`/api/v1${path}/join`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Gallery-Request': '1' }, body: JSON.stringify({ nickname: `玩家${index}` }) });
      if (!response.ok) throw new Error(await response.text());
    }
  }, path);
  await host.getByRole('button', { name: '开始对战' }).click();
  const dialog = host.getByRole('dialog');
  await expect(dialog).toContainText('已准备 1 / 12 人');
  await expect(dialog.getByRole('button', { name: '直接开始' })).toBeFocused();
  await expect(dialog.getByRole('button', { name: '直接开始' })).toBeInViewport({ ratio: 1 });
  await expect(dialog.getByRole('list')).toHaveJSProperty('scrollLeft', 0);
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
  await host.screenshot({ path: testInfo.outputPath('ready-mobile.png') });
  await dialog.getByText('玩家12').scrollIntoViewIfNeeded();
  await expect(dialog.getByRole('button', { name: '直接开始' })).toBeInViewport({ ratio: 1 });
  await guest.getByRole('button', { name: '准备', exact: true }).click();
  await expect(dialog).toContainText('已准备 2 / 12 人');
  await guest.screenshot({ path: testInfo.outputPath('ready-desktop.png') });
  await expect.poll(() => away.evaluate(() => localStorage.getItem('notifications'))).toBe('1');
  for (const page of [host, guest]) expect(await page.evaluate(() => localStorage.getItem('notifications'))).toBeNull();
  for (const page of [away, copies[1]]) await page.evaluate(() => window.dispatchEvent(new Event('test:click-notification')));
  const returns = await Promise.all([away, copies[1]].map(page => page.evaluate(() => document.body.dataset.returned)));
  expect(returns.filter(Boolean)).toHaveLength(1);
  await expect(dialog).toContainText('已准备 2 / 12 人');
  await host.getByRole('button', { name: '直接开始' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(host.getByRole('heading', { level: 1 })).toBeFocused();
});
