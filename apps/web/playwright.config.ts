import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "./tests",
  workers: 1,
  timeout: 25000,
  use: {
    baseURL: "http://127.0.0.1:4317",
    viewport: { width: 1280, height: 900 },
    serviceWorkers: "block",
    launchOptions: { executablePath: process.env.CHROMIUM_PATH },
  },
  webServer: [
    {
      command: "python3 ../../tools/mock_api.py --port 4318",
      url: "http://127.0.0.1:4318/api/v1/dashboard",
    },
    {
      command: "npm run dev -- --hostname 127.0.0.1 --port 4317",
      url: "http://127.0.0.1:4317",
      env: {
        FINANCE_API_ORIGIN: "http://127.0.0.1:4318",
        NEXT_TELEMETRY_DISABLED: "1",
      },
    },
  ],
});
