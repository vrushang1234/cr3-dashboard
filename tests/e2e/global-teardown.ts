import { rmSync } from 'node:fs';

/** Removes the temporary data folder that holds the UI build made by `global-setup.ts`. */
export default function globalTeardown(): void {
  const data = process.env['CR3_E2E_UI_DATA'];
  if (data !== undefined && data !== '') {
    rmSync(data, { recursive: true, force: true });
  }
}
