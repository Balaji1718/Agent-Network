import { defineConfig } from '@playwright/test';

const port = Number(process.env.AGENT_NETWORK_TEST_PORT ?? 4173);
const origin = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: './tests',
  use: { baseURL: origin, browserName: 'chromium', trace: 'off', screenshot: 'off', video: 'off' },
  webServer: {
    command: `npm run dev -- --host 127.0.0.1 --port ${port} --strictPort --bypass-lock`,
    url: origin,
    reuseExistingServer: false,
  },
});
