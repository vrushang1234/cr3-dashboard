import { existsSync } from 'node:fs';
import { GLOBAL_CAP_MS, slow } from './slow.ts';
import { chromium, defineConfig, devices, type PlaywrightTestProject } from '@playwright/test';

/**
 * End-to-end tests of the dashboard: a real server (`python -m backend.api --sim`) on localhost,
 * started by each test through `fixtures.ts`, with the UI built by `global-setup.ts` through the
 * documented tool (`backend.tools.ui_build`). Servers use ports 8200-8299.
 *
 * Browser choice is the same as in `frontend/playwright.config.ts`: Playwright's Chromium when it
 * is installed (CI), otherwise the local Google Chrome; PW_CHANNEL overrides. Projects: `software`
 * runs every test without `@gpu` with the GPU disabled; `gpu-software` runs the `@gpu` tests on
 * SwiftShader (not on a Windows CI runner); `gpu-hardware` (PW_HW_GPU=1) uses the real GPU.
 * PW_SKIP_GPU=1 drops `gpu-software`; PW_GPU_SOFTWARE=1 forces it back on.
 */
function bundledChromiumInstalled(): boolean {
  try {
    return existsSync(chromium.executablePath());
  } catch {
    return false;
  }
}

const channel = process.env.PW_CHANNEL ?? (bundledChromiumInstalled() ? 'chromium' : 'chrome');
const hardwareGpu = process.env.PW_HW_GPU === '1';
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
    use: {
      ...devices['Desktop Chrome'],
      channel,
      viewport: { width: 1280, height: 720 },
      launchOptions: { args },
    },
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
  testDir: '.',
  testMatch: /.*\.spec\.ts/,
  // One worker: the tests measure rates and gaps and must not share the CPU.
  workers: 1,
  fullyParallel: false,
  forbidOnly: process.env.CI !== undefined,
  retries: 0,
  timeout: slow(60_000),
  globalTimeout: process.env.CI === undefined ? 0 : GLOBAL_CAP_MS,
  expect: { timeout: slow(10_000) },
  reporter: [['list']],
  globalSetup: './global-setup.ts',
  globalTeardown: './global-teardown.ts',
  use: { trace: process.env.CI === undefined ? 'retain-on-failure' : 'off', actionTimeout: slow(10_000), navigationTimeout: slow(30_000) },
  projects,
});
