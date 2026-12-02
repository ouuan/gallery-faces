import { expect } from '@playwright/test';
import { test } from '../room-fixture';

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
  await host.goto('/face-game/rooms?grid=off');
  await host.getByRole('textbox', { name: '昵称' }).fill('房主');
  await host.getByRole('button', { name: '创建并进入' }).click();
  await expect(host.getByText('房间成员')).toBeVisible();
  const path = new URL(host.url()).pathname;
  for (const page of [guest, away]) {
    await page.goto(path);
    await page.getByRole('textbox', { name: '昵称' }).fill('一位昵称很长的玩家'.repeat(3));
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
