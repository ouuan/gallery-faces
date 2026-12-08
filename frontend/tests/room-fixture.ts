import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { expect, test as base, type BrowserContext, type Page } from '@playwright/test';

export async function setNickname(page: Page, name: string) {
  await page.getByRole('button', { name: /^修改昵称/ }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('textbox', { name: '昵称' }).fill(name);
  await dialog.getByRole('button', { name: '保存' }).click();
}

export async function roomAction(page: Page, action: string, message: string, decision: '确认' | '取消' = '确认') {
  await page.getByRole('button', { name: action, exact: true }).click();
  await page.getByRole('dialog').filter({ hasText: message }).getByRole('button', { name: decision, exact: true }).click();
}

export const test = base.extend<{ guests: Page[]; dateRange: boolean }>({
  dateRange: [false, { option: true }],
  guests: async ({ browser, dateRange, timezoneId }, use) => {
    const server = spawn('.venv/bin/python', ['tests/serve_room_fixture.py'], { cwd: '../backend', env: { ...process.env, PYTHONPATH: '.', FIXTURE_DATE_RANGE: dateRange ? '1' : '0' }, stdio: ['ignore', 'pipe', 'inherit'] });
    const exited = new Promise(resolve => server.once('exit', resolve));
    const contexts: BrowserContext[] = [];
    try {
      let origin = '';
      for await (const line of createInterface({ input: server.stdout })) {
        if (line.startsWith('ROOM_ORIGIN=')) { origin = line.slice(12); break; }
      }
      expect(origin).toBeTruthy();
      await expect.poll(async () => fetch(origin + '/api/v1/health').then(response => response.ok).catch(() => false)).toBe(true);
      for (const viewport of [{ width: 375, height: 667 }, { width: 1280, height: 860 }, { width: 390, height: 844 }])
        contexts.push(await browser.newContext({ baseURL: origin, viewport, timezoneId }));
      await use(await Promise.all(contexts.map(context => context.newPage())));
    } finally {
      try {
        await Promise.all(contexts.map(context => context.close()));
      } finally {
        server.kill(); await exited;
      }
    }
  },
});
