import { createHash, randomBytes } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import type { Plugin } from 'vite';
import { API_SCHEMA_SHA256 } from '../src/api/generated/meta.ts';

/**
 * A build id unique to one build: UTC time plus random bits. It is compiled into the UI
 * (`__BUILD_ID__`) and written to `build-info.json`, so the server can later compare the UI it
 * serves with the UI that is running in the browser (version handshake, M3).
 */
export function makeBuildId(): string {
  const stamp = new Date()
    .toISOString()
    .replace(/[-:]/g, '')
    .replace(/\.\d+Z$/, 'Z');
  return `${stamp}-${randomBytes(4).toString('hex')}`;
}

function gitCommit(): string | null {
  try {
    return execFileSync('git', ['rev-parse', 'HEAD'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
    }).trim();
  } catch {
    return null;
  }
}

export interface BuildInfo {
  buildId: string;
  builtAt: string;
  gitCommit: string | null;
  /** SHA-256 over every emitted file name and content, in name order. */
  /** Hash of the API schema the UI's types were generated from (api.md 9). */
  apiSchemaSha256: string;
  contentSha256: string;
  files: string[];
}

/** Files under the public folder, relative to it, with `/` separators. Vite copies them verbatim. */
function listPublicFiles(dir: string, prefix = ''): string[] {
  if (!existsSync(dir)) return [];
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const name = `${prefix}${entry.name}`;
    if (entry.isDirectory()) out.push(...listPublicFiles(path.join(dir, entry.name), `${name}/`));
    else out.push(name);
  }
  return out;
}

/** Writes `build-info.json` next to `index.html` in every production build. */
export function buildInfoPlugin(buildId: string): Plugin {
  let publicDir = '';
  return {
    name: 'cr3-build-info',
    apply: 'build',
    // Run after every other plugin has emitted its files, so the list is complete.
    enforce: 'post',
    configResolved(config) {
      publicDir = config.publicDir;
    },
    generateBundle(_options, bundle) {
      // Public files are copied into the build after the bundle is generated, so they are not in
      // `bundle`; list and hash them here so `files` names everything the build contains.
      const publicNames = publicDir === '' ? [] : listPublicFiles(publicDir);
      const names = [...Object.keys(bundle), ...publicNames].sort();
      const hash = createHash('sha256');
      for (const name of names) {
        const item = bundle[name];
        hash.update(name);
        if (item !== undefined) hash.update(item.type === 'chunk' ? item.code : item.source);
        else hash.update(readFileSync(path.join(publicDir, name)));
      }
      const info: BuildInfo = {
        buildId,
        builtAt: new Date().toISOString(),
        gitCommit: gitCommit(),
        apiSchemaSha256: API_SCHEMA_SHA256,
        contentSha256: hash.digest('hex'),
        files: names,
      };
      this.emitFile({
        type: 'asset',
        fileName: 'build-info.json',
        source: `${JSON.stringify(info, null, 2)}\n`,
      });
    },
  };
}
