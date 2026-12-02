import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  fullyParallel: false,
  workers: 1,
  reporter: "line",
  use: {
    baseURL: "http://127.0.0.1:4173",
    channel: "chrome",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "../backend/.venv/bin/python e2e/support_server.py",
      url: "http://127.0.0.1:8788/api/health",
      timeout: 30_000,
      reuseExistingServer: false,
    },
    {
      command: "ASCEND_API_URL=http://127.0.0.1:8788 VITE_USE_MOCKS=false pnpm exec vite --host 127.0.0.1 --port 4173",
      url: "http://127.0.0.1:4173",
      timeout: 30_000,
      reuseExistingServer: false,
    },
  ],
});
