/**
 * Runs the `@gpu` browser tests (3D rendering, real-time rendering budget) on a machine with a
 * real GPU, using the GPU instead of SwiftShader. Used by `npm run e2e:gpu`; works on Windows
 * and Linux (a plain `VAR=1 cmd` prefix does not work in Windows shells, hence this script).
 */
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';

const cli = createRequire(import.meta.url).resolve('@playwright/test/cli');
const r = spawnSync(process.execPath, [cli, 'test', ...process.argv.slice(2)], {
  stdio: 'inherit',
  env: { ...process.env, PW_HW_GPU: '1' },
});
process.exit(r.status ?? 1);
