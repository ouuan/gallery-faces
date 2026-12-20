import { expect, test } from '@playwright/test';
import { groupColors } from '../../src/people/group-colors';

for (const scenario of [
  { name: 'only an automatic group in common', left: [1, 2], right: [1, 3], expected: 0, sharedNames: '组1' },
  { name: 'a shared explicit color after an automatic group', left: [1, 2], right: [1, 3, 2], expected: 2, sharedNames: '组1、组2' },
  { name: 'two shared manual colors in display order', left: [3, 2], right: [3, 2], expected: 3, sharedNames: '组3、组2' },
  { name: 'two shared automatic colors in display order', left: [4, 1], right: [4, 1], expected: 4, sharedNames: '组4、组1' },
  { name: 'multiple shared automatic groups and different manual colors', left: [4, 1, 2], right: [4, 1, 3], expected: 0, sharedNames: '组4、组1' },
  { name: 'only one person with an explicit color', left: [1, 2], right: [1], expected: 1, sharedNames: '组1' },
  { name: 'no shared groups', left: [2], right: [3], expected: 0, sharedNames: '' },
  { name: 'an ungrouped person', left: [], right: [1], expected: 0, sharedNames: '' },
]) {
  test(`styles relationship edges with ${scenario.name}`, async ({ page }) => {
    const groups = [null, '#aa3344', '#3355aa', null].map((color, index) => ({ id: index + 1, name: `组${index + 1}`, color }));
    const people = [scenario.left, scenario.right].map((ids, index) => ({
      id: index + 1, name: `人物${index + 1}`, photos: 10, groups: ids.map(id => groups[id - 1]),
    }));
    await page.emulateMedia({ colorScheme: 'light' });
    await page.route('**/api/v1/**', route => {
      const path = new URL(route.request().url()).pathname;
      return route.fulfill({ json: path.endsWith('/people') ? people : path.endsWith('/groups') ? groups : path.endsWith('/relationships')
        ? { nodes: people, edges: [{ first: 1, second: 2, score: 1, photos: 1, duos: 1, posts: 1 }] } : [] });
    });
    await page.goto('/relationships');
    for (const person of people) {
      const primary = person.groups.find(group => group.color) ?? person.groups[0];
      const node = page.locator('.node').filter({ hasText: person.name });
      const names = person.groups.map(group => group.name).join('、') || '未分组';
      await expect(node.locator('title')).toHaveText(`${person.name} · ${names} · 10 张`);
      await expect(node.locator('circle').last()).toHaveAttribute('fill', primary ? groupColors(groups, false).get(primary.id)! : 'var(--muted)');
    }
    const line = page.locator('line.ink');
    const groupLabel = scenario.sharedNames ? `共同分组：${scenario.sharedNames}` : '';
    await expect(page.locator('.edge title')).toHaveText(`人物1 × 人物2 · 1 张${groupLabel ? ` · ${groupLabel}` : ''}`);
    await expect(page.locator('.edge')).toHaveAccessibleName(`人物1与人物2，同框 1 张${groupLabel ? `，${groupLabel}` : ''}`);
    await expect(line).toHaveAttribute('stroke', groupColors(groups, false).get(scenario.expected) ?? 'var(--muted)');
    if (scenario.expected) await expect(line).not.toHaveAttribute('stroke-dasharray');
    else await expect(line).toHaveAttribute('stroke-dasharray', '5 4');
  });
}

test('flat relationship search follows the covering group’s order', async ({ page }) => {
  const group = { id: 1, name: '组1', person_ids: [2, 1] };
  const nodes = [1, 2].map(id => ({ id, name: `人物${id}`, photos: 10 - id, groups: [group] }));
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill({ json: path.endsWith('/people') ? nodes : path.endsWith('/groups') ? [group]
      : path.endsWith('/relationships') ? { nodes, edges: [] } : [] });
  });
  await page.goto('/relationships');
  await page.locator('.person-picker .n-base-selection').click();
  await expect(page.locator('.n-base-select-option')).toHaveText(['人物2', '人物1']);
});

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
