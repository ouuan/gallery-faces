import { expect, test } from '@playwright/test';

test('stores the focused person in the URL and restores it on reload', async ({ page }) => {
  const nodes = [
    { id: 1, name: '人物1', photos: 10 },
    { id: 2, name: '人物2', photos: 8 },
  ];
  await page.route('**/api/v1/**', route => route.fulfill({ json: route.request().url().includes('/gallery/relationships')
    ? { nodes, edges: [{ first: 1, second: 2, score: 1, photos: 1, duos: 1, posts: 1 }] } : [] }));
  await page.goto('/relationships');

  await page.getByRole('button', { name: '人物1，入镜 10 张' }).click();
  await expect(page).toHaveURL(/person=1/);
  await expect(page.getByRole('heading', { name: '同框伙伴' })).toBeVisible();

  await page.reload();
  await expect(page.getByRole('heading', { name: '同框伙伴' })).toBeVisible();
  await expect(page.locator('.person-picker')).toContainText('人物1');

  await page.getByRole('button', { name: '恢复初始总览' }).click();
  await expect(page).not.toHaveURL(/person=/);
});

for (const scenario of [
  { action: 'click the center', width: 1280, id: 26 },
  { action: 'clear the picker', width: 390, id: 12 },
]) {
  test(`${scenario.action} returns to the person's first overview layer`, async ({ page }) => {
    await page.setViewportSize({ width: scenario.width, height: 900 });
    const nodes = Array.from({ length: 30 }, (_, index) => ({ id: index + 1, name: `人物${index + 1}`, photos: 30 - index }));
    await page.route('**/api/v1/**', route => route.fulfill({ json: route.request().url().includes('/gallery/relationships')
      ? { nodes, edges: [] } : [] }));
    await page.goto('/relationships');
    const picker = page.locator('.person-picker');
    const node = nodes[scenario.id - 1];
    await picker.click();
    await picker.locator('input').fill(node.name);
    await page.getByText(node.name, { exact: true }).click();
    const person = page.getByRole('button', { name: `${node.name}，入镜 ${node.photos} 张` });
    await expect(page.getByRole('heading', { name: '同框伙伴' })).toBeVisible();
    await expect(person).toBeVisible();
    await page.getByRole('button', { name: '放大', exact: true }).click();
    await page.getByRole('button', { name: '放大', exact: true }).click();
    await expect(page.locator('.zoom span')).toHaveText('200%');
    const transition = await person.evaluateHandle(element => {
      const map = element.closest('.map-frame')!;
      const snapshots: string[] = [];
      const label = element.getAttribute('aria-label');
      const observer = new MutationObserver(() => {
        const visible = map.querySelector(`.node[aria-label="${label}"]`);
        snapshots.push(visible ? map.querySelector('.zoom span')!.textContent! : 'missing');
      });
      observer.observe(map, { subtree: true, attributes: true, characterData: true, childList: true });
      return { snapshots, observer };
    });
    if (scenario.action === 'click the center') await person.click();
    else {
      await picker.hover();
      await picker.locator('.n-base-clear').click();
    }
    await expect(page.getByRole('heading', { name: '同框伙伴' })).toHaveCount(0);
    await expect(page.locator('.zoom span')).toHaveText('150%');
    const intermediate = await transition.evaluate(({ observer, snapshots }) => {
      observer.disconnect();
      return [...new Set(snapshots)];
    });
    expect(intermediate).toContain('150%');
    expect(intermediate.filter(scale => scale !== '200%' && scale !== '150%')).toEqual([]);
    await expect.poll(() => person.evaluate(element => {
      const circle = element.querySelector('circle')!.getBoundingClientRect();
      const viewport = element.closest('svg')!.getBoundingClientRect();
      return Math.hypot(circle.x + circle.width / 2 - viewport.x - viewport.width / 2,
        circle.y + circle.height / 2 - viewport.y - viewport.height / 2);
    })).toBeLessThan(1);
    await page.getByRole('button', { name: '恢复初始总览' }).click();
    await expect(page.locator('.zoom span')).toHaveText('100%');
    await expect(person).toHaveCount(0);
  });
}
