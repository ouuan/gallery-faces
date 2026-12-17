import { test, expect, type Page } from "@playwright/test";

async function setup(page: Page) {
  const saved: { image: number; box: number[]; person_id: number | null }[] =
    [];
  let fail = true;
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.includes("/admin/media/") || path.endsWith("/crop"))
      return route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="600"><rect width="1200" height="600" fill="#8799aa"/></svg>',
      });
    if (/\/images\/\d+\/faces$/.test(path)) {
      if (fail) {
        fail = false;
        return route.fulfill({
          status: 409,
          json: { detail: "保存失败，请重试" },
        });
      }
      saved.push({
        image: Number(path.split("/").at(-2)),
        ...route.request().postDataJSON(),
      });
      return route.fulfill({ json: { ok: true } });
    }
    if (path.endsWith("/feedback"))
      return route.fulfill({ json: { items: [], next_cursor: null } });
    if (path.endsWith("/images"))
      return route.fulfill({
        json: [1, 2].map((id) => ({
          id,
          width: 1200,
          height: 600,
          faces: [11, 22, 33, 44].map((id, index) => ({
            id, box: [180 + index * 250, 90, 120, 120], candidates: [],
          })),
          sources: [],
        })),
      });
    if (path.endsWith("/people"))
      return route.fulfill({
        json: [{ id: 7, name: "测试人物", groups: [], accounts: [] }],
      });
    if (path.endsWith("/site"))
      return route.fulfill({ json: { timezone: "Asia/Shanghai" } });
    if (path.endsWith("/session")) return route.fulfill({ json: { ok: true } });
    if (path.endsWith("/settings"))
      return route.fulfill({ json: { cookies: {} } });
    return route.fulfill({ json: [] });
  });
  await page.goto("/admin/review");
  await expect(page.locator(".face-box-editor img")).toBeVisible();
  await expect
    .poll(() =>
      page
        .locator(".face-box-editor img")
        .evaluate((img: HTMLImageElement) => img.naturalWidth),
    )
    .toBe(1200);
  return saved;
}
async function drag(page: Page, start: number[], end: number[]) {
  const editor = page.locator(".face-box-editor");
  await editor.scrollIntoViewIfNeeded();
  const bounds = (await editor.boundingBox())!;
  await page.mouse.move(
    bounds.x + start[0]! * bounds.width,
    bounds.y + start[1]! * bounds.height,
  );
  await page.mouse.down();
  await page.mouse.move(
    bounds.x + end[0]! * bounds.width,
    bounds.y + end[1]! * bounds.height,
    { steps: 5 },
  );
  await page.mouse.up();
}

test("drag boxes scale to original pixels, retry, clamp, cancel and reset on image change", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const saved = await setup(page);
  const start = page.getByRole("button", { name: "框选人脸", exact: true });
  const save = page.getByRole("button", { name: "保存人脸框", exact: true });
  const cancel = page.getByRole("button", { name: "取消框选", exact: true });
  await expect(page.getByPlaceholder("补框：左,上,宽,高（像素）")).toHaveCount(
    0,
  );
  await drag(page, [0.5, 0.6], [0.25, 0.2]);
  await expect(page.locator(".draft-box")).toHaveCount(0);
  await start.click();
  await expect(cancel).toBeVisible();
  await page.keyboard.press("Escape");
  await start.click();
  await expect(save).toHaveCount(0);
  await drag(page, [0.5, 0.6], [0.25, 0.2]);
  await expect(page.locator(".draft-box")).toBeVisible();
  await page.screenshot({
    path: "/tmp/gallery-faces/drag-box-desktop.png",
    animations: "disabled",
    fullPage: true,
  });
  await page.locator('.review-box-controls .n-cascader .n-base-selection').click();
  await page.locator('.review-box-controls .n-cascader input').fill("测试");
  await page
    .locator(".n-base-select-option")
    .filter({ hasText: "测试人物" })
    .click();
  await save.click();
  await expect(
    page.getByText("保存失败，请重试", { exact: true }),
  ).toBeVisible();
  await expect(page.locator(".draft-box")).toBeVisible();
  await save.click();
  await expect(page.locator(".draft-box")).toHaveCount(0);
  await expect(start).toBeVisible();
  expect(saved).toEqual([
    { image: 1, box: [300, 120, 300, 240], person_id: 7 },
  ]);
  await start.click();
  await drag(page, [0.8, 0.8], [1.1, 1.1]);
  await save.click();
  expect(saved[1]).toEqual({
    image: 1,
    box: [960, 480, 240, 120],
    person_id: 7,
  });
  await start.click();
  await drag(page, [0.2, 0.2], [0.2, 0.2]);
  await expect(save).toHaveCount(0);
  await drag(page, [0.2, 0.2], [0.4, 0.4]);
  await expect(save).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(page.locator(".draft-box")).toHaveCount(0);
  await start.click();
  await drag(page, [0.2, 0.2], [0.4, 0.4]);
  await cancel.click();
  await expect(page.locator(".draft-box")).toHaveCount(0);
  await start.click();
  await drag(page, [0.2, 0.2], [0.4, 0.4]);
  await page.getByRole("button", { name: "下一张", exact: true }).click();
  await expect(page.locator(".draft-box")).toHaveCount(0);
  await expect(start).toBeVisible();
});

test("wheel zoom anchors the face and panning preserves annotation sizes and drawing coordinates", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const saved = await setup(page);
  const editor = page.locator(".face-box-editor");
  const photo = editor.locator("img");
  const face = editor.locator(".face-box").first();
  const label = face.locator(".box-number");
  await editor.scrollIntoViewIfNeeded();
  const view = (await editor.boundingBox())!;
  const original = (await face.boundingBox())!;
  const number = (await label.boundingBox())!;
  await face.hover();
  await page.mouse.wheel(0, -347);
  await expect.poll(async () => (await photo.boundingBox())!.width).toBeGreaterThan(view.width * 1.99);
  const enlarged = (await face.boundingBox())!;
  expect(enlarged.width / original.width).toBeCloseTo(2, 2);
  expect(Math.abs(enlarged.x + enlarged.width / 2 - original.x - original.width / 2)).toBeLessThan(2);
  await expect(face).toHaveCSS("border-top-width", "2px");
  await expect(label).toHaveCSS("font-size", "12px");
  expect(await label.boundingBox()).toMatchObject({ width: number.width, height: number.height });
  await drag(page, [0.2, 0.25], [0.65, 0.7]);
  await expect(face).toHaveAttribute("aria-pressed", "false");
  const moved = (await photo.boundingBox())!;
  expect(moved.x).toBeCloseTo(view.x);
  expect(moved.y).toBeCloseTo(view.y);
  expect((await face.boundingBox())!.x).toBeCloseTo(moved.x + moved.width * 0.15, 1);

  await page.getByRole("button", { name: "框选人脸", exact: true }).click();
  await drag(page, [0.2, 0.2], [0.6, 0.6]);
  const draft = editor.locator(".draft-box");
  await expect(draft.locator("span")).toHaveCSS("font-size", "12px");
  const draftLabel = (await draft.locator("span").boundingBox())!;
  await page.mouse.wheel(0, 2000);
  await expect.poll(() => photo.boundingBox()).toEqual(await editor.boundingBox());
  expect(await draft.locator("span").boundingBox()).toMatchObject({ width: draftLabel.width, height: draftLabel.height });
  const save = page.getByRole("button", { name: "保存人脸框", exact: true });
  await save.click();
  await expect(page.getByText("保存失败，请重试", { exact: true })).toBeVisible();
  await save.click();
  await expect(draft).toHaveCount(0);
  expect(saved[0].box).toEqual([120, 60, 240, 120]);

  await editor.hover();
  await page.mouse.wheel(0, -2000);
  await expect.poll(async () => (await photo.boundingBox())!.width).toBeCloseTo(view.width * 8, 0);
  await page.getByRole("button", { name: "下一张", exact: true }).click();
  await expect.poll(async () => (await photo.boundingBox())!.width).toBe(view.width);
});

test("holding the hide button previews the photo without losing selection", async ({ page }) => {
  await setup(page);
  const hide = page.getByRole("button", { name: "隐藏人脸框", exact: true });
  const photo = page.locator(".face-box-editor img");
  const visible = page.locator(".face-box:visible");
  await visible.first().click();
  await hide.hover();
  const bounds = await photo.boundingBox();
  await page.mouse.down();
  await expect(visible).toHaveCount(0);
  expect(await photo.boundingBox()).toEqual(bounds);
  await page.mouse.move(0, 0);
  await page.mouse.up();
  await expect(visible).toHaveCount(4);
  await hide.focus();
  for (const key of ["Space", "Enter"]) {
    await page.keyboard.down(key);
    await expect(visible).toHaveCount(0);
    await page.keyboard.up(key);
    await expect(visible).toHaveCount(4);
  }
  await expect(visible.first()).toHaveAttribute("aria-pressed", "true");
});

test("each face click toggles batch selection and reveals the row", async ({ page }) => {
  await setup(page);
  const boxes = page.locator(".face-box");
  const first = page.getByRole("checkbox", { name: "人脸 #1", exact: true });
  const last = page.getByRole("checkbox", { name: "人脸 #4", exact: true });
  await boxes.first().click();
  await boxes.last().click();
  await expect(first).toBeChecked();
  await expect(last).toBeChecked();
  const row = page.locator(".face-review").last();
  await expect(row).toBeFocused();
  await expect(row).toBeInViewport();
  await first.uncheck();
  await expect(boxes.first()).toHaveAttribute("aria-pressed", "false");
  await boxes.last().click();
  await expect(last).not.toBeChecked();
  await expect(row).toBeFocused();
  await expect(row).toBeInViewport();
});

test("jumping between faces keeps the desktop preview pinned", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  await setup(page);
  const preview = page.locator(".review-preview");
  const stickyTop = await preview.evaluate(el => parseFloat(getComputedStyle(el).top));
  const rows = page.locator(".face-review");
  for (const index of [0, 1, 3, 0]) {
    await page.locator(".face-box").nth(index).click();
    const row = rows.nth(index);
    await expect(row).toBeFocused();
    await expect(row).toBeInViewport();
    expect(Math.abs((await preview.boundingBox())!.y - stickyTop)).toBeLessThan(1);
    if (index === 0) {
      expect(Math.abs((await row.boundingBox())!.y - stickyTop)).toBeLessThan(1);
    }
  }
});

test("only hovering a face crop highlights its box without changing selection", async ({ page }) => {
  await setup(page);
  const rows = page.locator(".face-review");
  const boxes = page.locator(".face-box");
  const first = rows.first().getByRole("checkbox");
  await first.check();
  await rows.nth(1).locator(".face-crop").hover();
  await expect(boxes.nth(1)).toHaveClass(/hovered/);
  await expect(boxes.nth(1)).toHaveAttribute("aria-pressed", "false");
  await rows.first().locator(".face-crop").hover();
  await expect(boxes.first()).toHaveClass(/hovered/);
  await expect(boxes.nth(1)).not.toHaveClass(/hovered/);
  await first.hover();
  await expect(page.locator(".face-box.hovered")).toHaveCount(0);
  await expect(boxes.first()).toHaveClass(/selected/);
  await expect(first).toBeChecked();
});

test.describe("touch gestures", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("pinch and pan without selecting a face or replacing a draft", async ({ page }) => {
    await setup(page);
    const editor = page.locator(".face-box-editor");
    const photo = editor.locator("img");
    const cdp = await page.context().newCDPSession(page);
    await editor.scrollIntoViewIfNeeded();
    let view = (await editor.boundingBox())!;
    const touch = (type: "touchStart" | "touchMove" | "touchEnd" | "touchCancel", ...points: number[][]) =>
      cdp.send("Input.dispatchTouchEvent", {
        type,
        touchPoints: points.map(([x, y], id) => ({ id, x: view.x + x * view.width, y: view.y + y * view.height })),
      });
    await touch("touchStart", [0.2, 0.25], [0.6, 0.25]);
    await touch("touchMove", [0.1, 0.25], [0.9, 0.25]);
    await touch("touchEnd");
    const enlarged = (await photo.boundingBox())!;
    expect(enlarged.width / view.width).toBeCloseTo(2, 1);
    expect((enlarged.x - view.x) / view.width).toBeCloseTo(-0.3, 1);
    await touch("touchStart", [0.1, 0.25]);
    await touch("touchMove", [0.3, 0.25]);
    await touch("touchEnd");
    expect(((await photo.boundingBox())!.x - view.x) / view.width).toBeCloseTo(-0.1, 1);
    await expect(editor.locator(".selected")).toHaveCount(0);

    await page.getByRole("button", { name: "框选人脸", exact: true }).click();
    await expect(editor).toHaveClass(/drawing/);
    await editor.scrollIntoViewIfNeeded();
    view = (await editor.boundingBox())!;
    await touch("touchStart", [0.2, 0.2]);
    await touch("touchMove", [0.4, 0.5]);
    await touch("touchEnd");
    const draft = editor.locator(".draft-box");
    const first = await draft.getAttribute("style");
    await touch("touchStart", [0.3, 0.3]);
    await touch("touchMove", [0.4, 0.6]);
    await touch("touchStart", [0.4, 0.6], [0.6, 0.6]);
    await touch("touchMove", [0.2, 0.6], [0.8, 0.6]);
    await touch("touchCancel");
    await expect(draft).toHaveAttribute("style", first!);
    expect((await photo.boundingBox())!.width).toBeGreaterThan(enlarged.width);
  });
});

test("mobile touch drawing and pointer cancellation", async ({ browser, baseURL }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    baseURL,
  });
  const page = await context.newPage();
  try {
    await setup(page);
    const box = page.locator(".face-box").last();
    await box.tap();
    await expect(page.locator(".face-review").last()).toBeFocused();
    await expect(page.locator(".face-review").last()).toBeInViewport();
    await expect(box).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "框选人脸", exact: true }).tap();
    const editor = page.locator(".face-box-editor");
    await editor.scrollIntoViewIfNeeded();
    const bounds = (await editor.boundingBox())!;
    const cdp = await context.newCDPSession(page);
    const touch = (type: string, x?: number, y?: number) =>
      cdp.send("Input.dispatchTouchEvent", {
        type,
        touchPoints: x === undefined ? [] : [{ x, y }],
      });
    await touch(
      "touchStart",
      bounds.x + bounds.width * 0.2,
      bounds.y + bounds.height * 0.2,
    );
    await touch(
      "touchMove",
      bounds.x + bounds.width * 0.6,
      bounds.y + bounds.height * 0.7,
    );
    await touch("touchEnd");
    await expect(page.locator(".draft-box")).toBeVisible();
    const first = await page.locator(".draft-box").getAttribute("style");
    await touch(
      "touchStart",
      bounds.x + bounds.width * 0.1,
      bounds.y + bounds.height * 0.1,
    );
    await touch(
      "touchMove",
      bounds.x + bounds.width * 0.8,
      bounds.y + bounds.height * 0.8,
    );
    await touch("touchCancel");
    await expect(page.locator(".draft-box")).toHaveAttribute("style", first!);
    const hide = page.getByRole("button", { name: "隐藏人脸框", exact: true });
    await hide.scrollIntoViewIfNeeded();
    const button = (await hide.boundingBox())!;
    await touch("touchStart", button.x + button.width / 2, button.y + button.height / 2);
    await expect(page.locator(".face-box:visible")).toHaveCount(0);
    await touch("touchCancel");
    await expect(page.locator(".face-box:visible")).toHaveCount(5);
    await expect(page.locator(".draft-box")).toHaveAttribute("style", first!);
    await expect(
      page.getByRole("button", { name: "保存人脸框", exact: true }),
    ).toBeEnabled();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await page.screenshot({
      path: "/tmp/gallery-faces/drag-box-mobile.png",
      animations: "disabled",
      fullPage: true,
    });
  } finally {
    await context.close();
  }
});
