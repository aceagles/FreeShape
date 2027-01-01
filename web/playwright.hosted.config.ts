import { defineConfig, devices } from '@playwright/test'

// The specs that run against `python -m freeshape serve --hosted`: web/e2e/h<n>_*.spec.ts and v<n>_*.spec.ts (scripts/web/e2e-hosted.sh sets
// FS_BASE_URL to the server it started). Same browser as playwright.serve.config.ts: WebKit, 1024 x 768, touch. A spec
// makes one browser context per person with `asPerson` (e2e/hosted.ts), so no storage state or extra headers are set here.
const baseURL = process.env.FS_BASE_URL ?? 'http://127.0.0.1:8765'

export default defineConfig({
  testDir: 'e2e',
  testMatch: /\/[hv]\d+_[^/]*\.spec\.ts$/,
  // The server and its database are shared by every spec, so they run one after another.
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  reporter: 'list',
  outputDir: 'test-results/hosted',
  use: { baseURL, trace: 'retain-on-failure' },
  projects: [
    { name: 'webkit', use: { ...devices['Desktop Safari'], viewport: { width: 1024, height: 768 }, hasTouch: true } },
  ],
})
