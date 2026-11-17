import { existsSync } from 'node:fs';
import { chromium, defineConfig, devices } from '@playwright/test';

/**
 * Browser tests run against the built gallery (`vite build --mode gallery`), served by
 * `vite preview` on 127.0.0.1:5210, in a Chromium-family browser.
 *
 * Browser choice:
 * - CI (Ubuntu, Windows): Playwright's own Chromium, installed with
 *   `npx playwright install chromium`.
 * - Where Playwright's Chromium is not installed (for example a Linux distribution Playwright
 *   does not support), the locally installed Google Chrome is used (`channel: 'chrome'`).
 * - PW_CHANNEL overrides both, for example PW_CHANNEL=chrome or PW_CHANNEL=msedge.
 *
 * WebGL: headless Chrome often has no GPU. SwiftShader (a CPU implementation of WebGL that
 * ships with Chrome) is selected explicitly so the 3D test renders on any machine; recent
 * Chrome versions require --enable-unsafe-swiftshader to allow it.
 */
function bundledChromiumInstalled(): boolean {
  try {
    return existsSync(chromium.executablePath());
  } catch {
    return false;
  }
}

const channel = process.env.PW_CHANNEL ?? (bundledChromiumInstalled() ? undefined : 'chrome');
const PORT = 5210;

export default defineConfig({
  testDir: 'tests/e2e',
  // One worker: the timing test must not share the CPU with other browser tests.
  workers: 1,
  fullyParallel: false,
  forbidOnly: process.env.CI !== undefined,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: {
    baseURL: `http://127.0.0.1:${String(PORT)}`,
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        ...(channel !== undefined ? { channel } : {}),
        launchOptions: {
          args: [
            '--use-angle=swiftshader',
            '--enable-unsafe-swiftshader',
            '--ignore-gpu-blocklist',
          ],
        },
      },
    },
  ],
  webServer: {
    command: `node node_modules/vite/bin/vite.js preview --mode gallery --outDir build-gallery --host 127.0.0.1 --port ${String(PORT)} --strictPort`,
    url: `http://127.0.0.1:${String(PORT)}/gallery.html`,
    reuseExistingServer: false,
    timeout: 60_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
