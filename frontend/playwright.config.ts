import { defineConfig } from '@playwright/test'

const standalone = Boolean(process.env.READER_HISTORY_OFFLINE_DIST)
const apiBase = process.env.PAPER_ASSISTANT_WEB_URL
const baseURL = apiBase || 'http://127.0.0.1:5173'

export default defineConfig({
  testDir: './tests',
  testMatch: '**/*.spec.ts',
  timeout: 60_000,
  workers: 1,
  webServer: standalone || apiBase ? undefined : {
    command: 'pnpm dev',
    url: baseURL,
    reuseExistingServer: !process.env.CI,
  },
  use: {
    baseURL,
    channel: process.env.PAPER_ASSISTANT_BROWSER_CHANNEL || undefined,
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
})