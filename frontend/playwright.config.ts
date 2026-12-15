import { defineConfig } from "@playwright/test";

declare const process: { env: { CI?: string } };

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  use: {
    browserName: "chromium",
    headless: true,
    acceptDownloads: true,
    locale: "en-US",
  },
});
