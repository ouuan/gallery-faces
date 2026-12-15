import { test, expect } from "@playwright/test";

test("detection threshold can be saved and restored", async ({ page }) => {
  let settings = {
    site_title: "Gallery Faces", detection_threshold: "0.5", face_game_threshold: "0.3",
    publisher_threshold: "0.45", threshold: "0.5", publisher_margin: "0.1", margin: "0.1", phash_distance: "4",
    aspect_tolerance: "0.01", ssim_threshold: "0.98",
    timezone: "Asia/Shanghai", cookies: {}, models_ready: true,
  };
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/session")) return route.fulfill({ json: { admin: true } });
    if (path.endsWith("/site")) return route.fulfill({ json: { site_title: settings.site_title } });
    if (path.endsWith("/admin/settings")) {
      if (route.request().method() === "PUT") {
        settings = route.request().postDataJSON();
        return route.fulfill({ json: { ok: true } });
      }
      return route.fulfill({ json: settings });
    }
    if (path.endsWith("/admin/tasks")) return route.fulfill({ json: { items: [], total: 0, page: 1 } });
    return route.fulfill({ json: [] });
  });
  await page.goto("/admin/settings");
  const thresholds = page.getByRole('group', { name: '最低匹配度' });
  await thresholds.getByRole('slider').first().press('ArrowLeft');
  await thresholds.getByRole('slider').last().press('ArrowRight');
  await expect(thresholds).toContainText('发布者 0.44 / 普通 0.51');
  const margins = page.getByRole('group', { name: '领先第二人选的差值' });
  await expect(margins).toContainText('发布者 0.10 / 普通 0.10');
  await margins.getByRole('slider').first().press('ArrowLeft');
  await margins.getByRole('slider').last().press('ArrowRight');
  await expect(margins).toContainText('发布者 0.09 / 普通 0.11');
  await expect(page.getByRole('textbox', { name: '每轮下载结束后（分钟）' })).toHaveCount(0);
  const input = page.getByRole("textbox", { name: "人脸检测阈值" });
  await expect(input).toHaveValue("0.5");
  const game = page.getByRole("textbox", { name: "出题最低匹配度" });
  await expect(game).toHaveValue("0.3");
  await game.fill("");
  await game.blur();
  await expect(page.getByRole("button", { name: "保存设置" })).toBeDisabled();
  await game.fill("0");
  await game.blur();
  const autoMerge = page.getByRole("textbox", { name: "自动合并 SSIM 下限" });
  await autoMerge.fill("0.97");
  await autoMerge.blur();
  await input.fill("");
  await input.blur();
  await expect(page.getByRole("button", { name: "保存设置" })).toBeDisabled();
  await input.fill("0.3");
  await input.blur();
  await page.getByRole("button", { name: "保存设置" }).click();
  await expect.poll(() => Number(settings.detection_threshold)).toBe(0.3);
  expect(Number(settings.ssim_threshold)).toBe(0.97);
  expect(Number(settings.publisher_margin)).toBe(0.09);
  expect(Number(settings.margin)).toBe(0.11);
  await page.reload();
  await expect(thresholds).toContainText('发布者 0.44 / 普通 0.51');
  await expect(margins).toContainText('发布者 0.09 / 普通 0.11');
  const apply = page.getByRole('button', { name: '应用达标的候选结果' });
  const endpoint = '**/api/v1/admin/settings/apply-above-threshold';
  await page.route(endpoint, route => route.fulfill({ json: { faces: 3, image_ids: [7, 19], has_more: true } }));
  await apply.click();
  await expect(page.getByRole('status')).toContainText('本次已应用 3 张人脸，涉及 2 张图片。仍有达标图片');
  await expect(page.getByRole('link', { name: '#19' })).toHaveAttribute('href', '/admin/review?state=image&image=19');
  await page.route(endpoint, route => route.fulfill({ json: { faces: 0, image_ids: [], has_more: false } }));
  await apply.click();
  await expect(page.getByRole('status')).toHaveText('本次已应用 0 张人脸，涉及 0 张图片');
  await expect(page.getByRole('link', { name: '#19' })).toHaveCount(0);
  await expect(autoMerge).toHaveValue("0.97");
  await expect(input).toHaveValue("0.3");
  await expect(game).toHaveValue("0");
});
