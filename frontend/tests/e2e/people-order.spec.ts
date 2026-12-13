import { expect, test } from "@playwright/test";

test.use({ hasTouch: true });

test("independent member and group ordering survives reload", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 850 });
  await page.goto("/admin/people");
  await page.getByPlaceholder("输入管理员密码").fill("test-password");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  await button("登录工作台").click();
  await expect(button("添加人物")).toBeVisible();
  const created = new Set<string>();
  const headers = { "X-Gallery-Request": "1" };
  for (const name of ["排序甲", "排序乙", "未归类"]) {
    const response = await page.request.post("/api/v1/admin/people", {
      headers,
      data: { name, new_groups: name === "未归类" ? [] : ["排序一组", "排序二组"] },
    });
    expect(response.ok()).toBeTruthy();
    const result = await response.json();
    created.add("people/" + result.id);
    for (const group of result.groups) created.add("groups/" + group.id);
  }
  await page.reload();
  const expand = () => page.getByRole("button", { name: /^排序一组 / }).click();
  await expand();
  await button("排序").click();
  await expect(page.getByRole("button", { name: /^未分组 / })).toHaveCount(0);
  await expect(button("上移 排序甲")).toBeDisabled();
  await button("下移 排序甲").press("Enter");
  const names = page.locator(".order-name");
  await expect(names).toHaveText(["排序乙", "排序甲"]);
  await button("取消").click();
  await button("排序").click();
  await expect(names).toHaveText(["排序甲", "排序乙"]);
  await page.screenshot({ path: testInfo.outputPath("desktop.png") });
  await page.locator(".grip").first().dragTo(page.locator(".grip").last(), {
    targetPosition: { x: 20, y: 39 },
  });
  await expect(names).toHaveText(["排序乙", "排序甲"]);
  await page.route("**/admin/people/order", route => route.fulfill({
    status: 409, json: { detail: "排序失败" },
  }), { times: 1 });
  await button("保存排序").click();
  await expect(page.getByText("排序失败")).toBeVisible();
  await expect(names).toHaveText(["排序乙", "排序甲"]);
  await button("保存排序").click();
  await expect(button("排序")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await button("分组").click();
  await page.locator(".person-row").filter({ hasText: "排序一组" }).getByText("编辑").click();
  await page.getByRole("dialog").locator(".n-base-selection").click();
  await expect(page.locator(".n-base-select-option").filter({ hasText: /^排序/ })).toHaveText(["排序乙", "排序甲"]);
  await page.keyboard.press("Escape");
  await button("取消").click();
  await button("排序").click();
  const grip = page.locator(".order-row").filter({ hasText: "排序二组" }).locator(".grip");
  const box = (await grip.boundingBox())!;
  const session = await page.context().newCDPSession(page);
  const point = { x: box.x + 20, y: box.y + 22 };
  await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
  await session.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ ...point, y: point.y - 72 }] });
  await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await session.detach();
  await page.screenshot({ path: testInfo.outputPath("mobile.png") });
  await expect(names.filter({ hasText: "排序" })).toHaveText(["排序二组", "排序一组"]);
  await button("保存排序").click();
  await expect(button("排序")).toBeVisible();
  await page.reload();
  await expect(page.locator(".group-toggle").filter({ hasText: "排序" })).toHaveText([/排序二组/, /排序一组/]);
  await expand();
  await page.getByRole("button", { name: /^排序二组 / }).click();
  await button("排序").click();
  await expect(names).toHaveText(["排序甲", "排序乙", "排序乙", "排序甲"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  for (const path of created) await page.request.delete("/api/v1/admin/" + path, { headers });
});
