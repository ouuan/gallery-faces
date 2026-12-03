import { mkdirSync } from "node:fs";
mkdirSync("/tmp/gallery-faces", { recursive: true });
import { defineConfig } from "@playwright/test";
const apiOrigin = "http://127.0.0.1:8013";
export default defineConfig({
  testDir: "./tests/e2e",
  webServer: process.env.PLAYWRIGHT_BASE_URL ? undefined : {
    cwd: "../backend",
    command: ".venv/bin/python -m tests.serve_workflow_fixture",
    url: `${apiOrigin}/api/v1/health`,
    gracefulShutdown: { signal: "SIGINT", timeout: 5000 },
  },
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || apiOrigin,
    headless: true,
    launchOptions: process.env.CHROMIUM_PATH
      ? { executablePath: process.env.CHROMIUM_PATH }
      : {},
  },
  workers: 1,
  reporter: "list",
});
