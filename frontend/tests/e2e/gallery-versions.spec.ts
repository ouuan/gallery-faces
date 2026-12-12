import { expect, test } from '@playwright/test';

test.use({ hasTouch: true });

test('compares distinct files from the source heading or a specific resolution without leaving the photo', async ({ page }) => {
  const members = [101, 102, 103, 104].map((id, index) => ({ id, width: index === 1 ? 500 : 800, height: index === 1 ? 800 : 600,
    image_url: `/api/v1/media/full/${id}`, thumbnail_url: `/api/v1/media/thumb/${id}` }));
  const sources = [[101, 103], [101], [102], [104]].map((ids, index) => ({ id: index + 1, key: `x:${index + 1}`, platform: 'x', author: 'fixture',
    published_at: `2026-01-0${index + 1}T12:00:00Z`, url: `https://x.com/fixture/status/${index + 1}`, images: members.filter(member => ids.includes(member.id)).map(member => ({ ...member, image_id: member.id })) }));
  let count = 1;
  const reads: number[] = [];
  await page.route('**/api/v1/**', route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname);
    const active = members.slice(0, count);
    const posts = sources.map(source => ({ ...source, images: source.images.filter(image => active.some(member => member.id === image.image_id)) })).filter(source => source.images.length);
    const photo = { ...members[0], id: 7, image_id: 101, people: [], sources: posts, source_count: posts.length, members: active, alignments: count === 2 ? [{ a: 101, b: 102, matrix: [0, 1, -1, 0, 550, 0] }] : [], matched_source: posts[0] };
    if (path.endsWith('/gallery/7')) return route.fulfill({ json: photo });
    if (path.endsWith('/gallery')) return route.fulfill({ json: { items: [photo], next_cursor: null } });
    if (path.endsWith('/posts/x:2')) return route.fulfill({ json: { ...sources[1], post_text: '第二篇帖子的正文', coauthors: [], images: [photo] } });
    if (path.includes('/media/')) {
      const id = Number(path.split('/').pop());
      if (path.includes('/full/')) reads.push(id);
      if (path.endsWith('/full/104')) return route.fulfill({ status: 404 });
      const member = members.find(item => item.id === id)!;
      return route.fulfill({ contentType: 'image/svg+xml', body: `<svg xmlns="http://www.w3.org/2000/svg" width="${member.width}" height="${member.height}"><rect width="100%" height="100%" fill="#cad4df"/><circle cx="${member.width / 2}" cy="${member.height / 2}" r="${id - 30}" fill="#78899e"/></svg>` });
    }
    return route.fulfill({ json: /\/(site|session)$/.test(path) ? {} : [] });
  });
  await page.goto('/?photo=7');
  const entry = page.getByRole('button', { name: /对比来源图片/ });
  const compare = page.getByRole('dialog', { name: '来源图片对比' });
  await expect(page.getByText('来源 · 2')).toBeVisible();
  await expect(entry).toHaveCount(0);
  count = 2; await page.reload(); await entry.click();
  await expect(compare.getByRole('img')).toHaveCount(2);
  await expect(compare.getByRole('group', { name: /切换.*版本/ })).toHaveCount(0);
  const button = compare.getByRole('button', { name: /按住对比/ });
  await button.focus();
  await page.keyboard.down('Space');
  const visible = compare.locator('.aligned-view:visible');
  const marker = (x: number, y: number) => visible.locator('image').evaluate((image, [x, y]) => {
    const point = new DOMPoint(x, y).matrixTransform((image as SVGImageElement).getScreenCTM()!);
    return [point.x, point.y];
  }, [x, y]);
  await expect(visible).toHaveAccessibleName('来源图片 #101');
  await expect(visible).toHaveAttribute('viewBox', '0 0 800 600');
  const before = await marker(200, 100);
  await page.keyboard.up('Space');
  await expect(visible).toHaveAccessibleName('来源图片 #102');
  await expect(compare.locator('.alignment-label:visible')).toContainText('↺ 90.0°');
  const after = await marker(450, 200);
  expect(after[0]).toBeCloseTo(before[0], 5);
  expect(after[1]).toBeCloseTo(before[1], 5);
  await expect(visible).toHaveAttribute('viewBox', '0 0 800 600');
  const previewBounds = (await visible.locator('image').boundingBox())!;
  await page.waitForFunction(() => {
    const images = Array.from(document.querySelectorAll('.duplicate-image img'));
    const animations = images.flatMap(image => image.getAnimations());
    if (animations.length !== 2) return false;
    for (const animation of animations) {
      animation.pause();
      animation.currentTime = 0;
    }
    return true;
  });
  const images = compare.locator('.duplicate-image img');
  const [leftLayer, rightLayer] = await images.evaluateAll(nodes => nodes.map(node => Number(getComputedStyle(node).zIndex)));
  expect(rightLayer).toBeGreaterThan(leftLayer);
  const startSize = await images.nth(1).evaluate(node => {
    const img = node as HTMLImageElement;
    const style = getComputedStyle(img);
    const fit = Math.min(parseFloat(style.width) / img.naturalWidth, parseFloat(style.height) / img.naturalHeight, 1);
    const transform = new DOMMatrix(getComputedStyle(img).transform);
    // The right preview is rotated 90°, so the transformed axes swap.
    return [Math.abs(transform.c) * img.naturalHeight * fit, Math.abs(transform.b) * img.naturalWidth * fit];
  });
  expect(startSize[0]).toBeCloseTo(previewBounds.width, 0);
  expect(startSize[1]).toBeCloseTo(previewBounds.height, 0);
  await images.evaluateAll(nodes => nodes.forEach(node => node.getAnimations().forEach(animation => animation.play())));
  await page.keyboard.press('Escape'); await expect(entry).toBeFocused();

  count = 4; reads.length = 0; await page.reload();
  const resolution = page.getByRole('button', { name: '对比默认版本与 800 × 600（版本 3）' });
  await resolution.click();
  const left = compare.getByRole('group', { name: '切换左图版本' });
  const right = compare.getByRole('group', { name: '切换右图版本' });
  await expect(left).toHaveText('1/4'); await expect(right).toHaveText('3/4');
  await expect.poll(() => reads).toEqual([101, 103]);
  await left.getByRole('button', { name: '左图上一个版本' }).click();
  await expect(left).toHaveText('4/4');
  await expect(compare.getByText('图片加载失败')).toBeVisible();
  await expect(compare.getByAltText('来源图片 #104')).toHaveAttribute('src', '/api/v1/media/thumb/104');
  await right.getByRole('button', { name: '右图下一个版本' }).click();
  await expect(right).toHaveText('1/4');
  await left.getByRole('button', { name: '左图下一个版本' }).click();
  await expect(left).toHaveText('2/4');
  const source = compare.getByRole('button', { name: /X · fixture · 2026\/01\/02/ });
  await source.click();
  await expect(page.getByRole('dialog', { name: '帖子详情' })).toContainText('第二篇帖子的正文');
  await expect(page).toHaveURL(/\/\?photo=7$/);
  await page.keyboard.press('ArrowRight'); await page.keyboard.press('Escape');
  await expect(source).toBeFocused(); await expect(right).toHaveText('1/4');
  for (const size of [{ width: 1440, height: 900 }, { width: 390, height: 844 }, { width: 844, height: 390 }]) {
    await page.setViewportSize(size);
    const panels = await compare.locator('.duplicate-image').evaluateAll(elements => elements.map(el => el.getBoundingClientRect().toJSON()));
    expect(panels[0].right).toBeLessThan(panels[1].left); expect(panels[0].top).toBe(panels[1].top);
    await expect(compare.getByRole('button', { name: '右图下一个版本' })).toBeInViewport();
    await page.screenshot({ path: `/tmp/gallery-faces/versions-${size.width}.png` });
  }
  await button.focus();
  await page.keyboard.down('Enter'); await expect(compare.getByAltText('来源图片 #101')).toBeHidden();
  await expect(left).toBeHidden(); await expect(source).toBeHidden();
  await page.keyboard.up('Enter'); await expect(compare.getByAltText('来源图片 #102')).toBeHidden();
  await expect(right).toBeHidden();
  await expect(left).toBeVisible(); await expect(source).toBeVisible();
  await page.keyboard.press('Escape'); await expect(resolution).toBeFocused();
  await resolution.click(); await source.click();
  await page.getByRole('dialog', { name: '帖子详情' }).getByRole('link', { name: '查看照片 1' }).click();
  await expect(compare).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: '照片详情' })).toBeVisible();
  await resolution.click(); await source.click();
  await page.getByRole('dialog', { name: '帖子详情' }).getByRole('button', { name: '返回', exact: true }).click();
  await expect(source).toBeFocused();
  await compare.getByRole('button', { name: '返回', exact: true }).click();
  await expect(resolution).toBeFocused();
  await resolution.click(); await source.click();
  await page.getByRole('dialog', { name: '帖子详情' }).getByRole('button', { name: '关闭全部弹窗' }).click();
  await expect(page).toHaveURL('/');
  await expect(page.getByRole('dialog')).toHaveCount(0);
});
