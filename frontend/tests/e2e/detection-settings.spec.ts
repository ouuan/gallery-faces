import { test, expect } from "@playwright/test";

test("detection threshold can be saved and restored", async ({ page }) => {
  let settings = {
    site_title: "Gallery Faces", detection_threshold: "0.5", face_game_threshold: "0.3",
    download_round_pause_minutes: '1', download_rate_limit_pause_minutes: '15',
    threshold: "0.5", margin: "0.1", phash_distance: "4",
    aspect_tolerance: "0.01", ssim_threshold: "0.98", review_ssim_threshold: "0.5",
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
  const roundPause = page.getByRole('textbox', { name: '每轮下载结束后（分钟）' });
  const limitPause = page.getByRole('textbox', { name: '遇到平台限流后（分钟）' });
  await expect(roundPause).toHaveValue('1');
  await expect(limitPause).toHaveValue('15');
  await roundPause.fill('3');
  await limitPause.fill('0');
  await limitPause.blur();
  const input = page.getByRole("textbox", { name: "人脸检测阈值" });
  await expect(input).toHaveValue("0.5");
  const game = page.getByRole("textbox", { name: "出题最低相似度" });
  await expect(game).toHaveValue("0.3");
  await game.fill("");
  await game.blur();
  await expect(page.getByRole("button", { name: "保存设置" })).toBeDisabled();
  await game.fill("0");
  await game.blur();
  const lower = page.getByRole("slider", { name: "待审核 SSIM 下限" });
  const upper = page.getByRole("slider", { name: "自动合并 SSIM 下限" });
  await lower.focus(); await page.keyboard.press("ArrowRight");
  await upper.focus(); await page.keyboard.press("ArrowLeft");
  await input.fill("");
  await input.blur();
  await expect(page.getByRole("button", { name: "保存设置" })).toBeDisabled();
  await input.fill("0.3");
  await input.blur();
  await page.getByRole("button", { name: "保存设置" }).click();
  await expect.poll(() => Number(settings.detection_threshold)).toBe(0.3);
  expect(Number(settings.review_ssim_threshold)).toBe(0.51);
  expect(Number(settings.ssim_threshold)).toBe(0.97);
  await page.reload();
  await expect(roundPause).toHaveValue('3');
  await expect(limitPause).toHaveValue('0');
  await expect(lower).toHaveAttribute("aria-valuenow", "0.51");
  await expect(input).toHaveValue("0.3");
  await expect(game).toHaveValue("0");
});
