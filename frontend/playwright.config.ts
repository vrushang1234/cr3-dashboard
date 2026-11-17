import { existsSync } from 'node:fs';
import { chromium, defineConfig, devices, type PlaywrightTestProject } from '@playwright/test';

/**
 * Browser tests run against the built gallery (`vite build --mode gallery`), served by
 * `vite preview` on 127.0.0.1:5210, in a Chromium-family browser.
 *
 * Browser choice:
 * - CI (Ubuntu, Windows): Playwright's own Chromium (full build, new headless mode), installed
 *   with `npx playwright install chromium`.
 * - Where Playwright's Chromium is not installed (for example a Linux distribution Playwright
 *   does not support), the locally installed Google Chrome is used (`channel: 'chrome'`).
 * - PW_CHANNEL overrides both, for example PW_CHANNEL=chrome or PW_CHANNEL=msedge.
 *
 * Projects (tests tagged `@gpu` in their title need WebGL and real-time rendering speed):
 * - `software`: every test without `@gpu`. GPU disabled (`--disable-gpu`): the page is drawn by
 *   Chrome's software compositor. Forcing SwiftShader for the whole browser, as before, made
 *   every page slow on GPU-less Windows runners even with no 3D view mounted.
 * - `gpu-software`: the `@gpu` tests with WebGL on SwiftShader (a CPU implementation of WebGL;
 *   recent Chrome needs --enable-unsafe-swiftshader). Runs on Linux CI and on a developer
 *   machine, NOT on a Windows runner in CI (no GPU: it takes tens of minutes there).
 * - `gpu-hardware`: the `@gpu` tests with the real GPU. Only with PW_HW_GPU=1, which is what
 *   `npm run e2e:gpu` sets; that is the command for the Windows PC with its GPU.
 * Override: PW_SKIP_GPU=1 drops `gpu-software`; PW_GPU_SOFTWARE=1 forces it back on.
 */
function bundledChromiumInstalled(): boolean {
  try {
    return existsSync(chromium.executablePath());
  } catch {
    return false;
  }
}

// 'chromium' selects the full bundled Chromium in "new headless" mode. Playwright's default is
// the separate chrome-headless-shell, which has no window focus model: switching to another
// page never blurs the first, so the window-blur test cannot work there.
const channel = process.env.PW_CHANNEL ?? (bundledChromiumInstalled() ? 'chromium' : 'chrome');
const PORT = 5210;
const hardwareGpu = process.env.PW_HW_GPU === '1';
// A Windows CI runner has no GPU: software WebGL there is far too slow for the @gpu tests.
const skipSoftwareGpu =
  process.env.PW_SKIP_GPU === '1' ||
  (process.env.CI !== undefined &&
    process.platform === 'win32' &&
    process.env.PW_GPU_SOFTWARE !== '1');

function chromeProject(
  name: string,
  args: string[],
  extra: Partial<PlaywrightTestProject>,
): PlaywrightTestProject {
  return {
    name,
    ...extra,
    use: { ...devices['Desktop Chrome'], channel, launchOptions: { args } },
  };
}

const SWIFTSHADER = [
  '--use-angle=swiftshader',
  '--enable-unsafe-swiftshader',
  '--ignore-gpu-blocklist',
];
const projects: PlaywrightTestProject[] = hardwareGpu
  ? [chromeProject('gpu-hardware', ['--ignore-gpu-blocklist'], { grep: /@gpu/ })]
  : [
      chromeProject('software', ['--disable-gpu'], { grepInvert: /@gpu/ }),
      ...(skipSoftwareGpu ? [] : [chromeProject('gpu-software', SWIFTSHADER, { grep: /@gpu/ })]),
    ];

export default defineConfig({
  testDir: 'tests/e2e',
  // One worker: the timing test must not share the CPU with other browser tests.
  workers: 1,
  fullyParallel: false,
  forbidOnly: process.env.CI !== undefined,
  retries: 0,
  // A hang fails fast with a report: 60 s per test (timing.spec.ts sets its own 120 s), and on CI
  // the whole run stops after 8 minutes or 5 failures.
  timeout: 60_000,
  globalTimeout: process.env.CI === undefined ? 0 : 8 * 60_000,
  maxFailures: process.env.CI === undefined ? 0 : 5,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: {
    baseURL: `http://127.0.0.1:${String(PORT)}`,
    trace: 'retain-on-failure',
  },
  projects,
  webServer: {
    command: `node node_modules/vite/bin/vite.js preview --mode gallery --outDir build-gallery --host 127.0.0.1 --port ${String(PORT)} --strictPort`,
    url: `http://127.0.0.1:${String(PORT)}/gallery.html`,
    reuseExistingServer: false,
    timeout: 60_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
