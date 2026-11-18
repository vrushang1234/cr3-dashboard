import { spawnSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

/**
 * Builds the UI once for the whole run, the way the product does: `backend.tools.ui_build`
 * (`npm ci`, `npm run build` into a temporary folder, validation, swap). The resulting build
 * folder is passed to the workers in CR3_E2E_UI_DIR.
 *
 * CR3_E2E_UI_DIR already set (to a valid build folder) skips the build; for quick local reruns.
 */
export default function globalSetup(): void {
  if (process.env['CR3_E2E_UI_DIR'] !== undefined && process.env['CR3_E2E_UI_DIR'] !== '') {
    return;
  }
  const root = resolve(import.meta.dirname, '..', '..');
  const python = process.env['CR3_PYTHON'] ?? 'python';
  const dataDir = mkdtempSync(join(tmpdir(), 'cr3-e2e-ui-'));
  const result = spawnSync(python, [join('tests', 'e2e', 'build_ui.py'), dataDir], {
    cwd: root,
    encoding: 'utf-8',
    maxBuffer: 64 * 1024 * 1024,
  });
  if (result.status !== 0) {
    throw new Error(
      `The UI build failed (exit ${String(result.status)}):\n${result.stdout}\n${result.stderr}`,
    );
  }
  const lines = result.stdout.trim().split(/\r?\n/);
  const folder = lines[lines.length - 1];
  if (folder === undefined || folder === '') throw new Error('build_ui.py printed no folder');
  process.env['CR3_E2E_UI_DIR'] = folder;
  process.env['CR3_E2E_UI_DATA'] = dataDir;
}
