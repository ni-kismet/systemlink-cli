import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: 'e2e',
  testMatch: '*.e2e.js',
  use: { baseURL: 'http://localhost:4300', viewport: { width: 1280, height: 800 } },
  webServer: {
    command: 'npm start -- --port 4300',
    url: 'http://localhost:4300',
    timeout: 120_000,
  },
});
