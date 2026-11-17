import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import type { Plugin } from 'vite';

/**
 * The build step that brings the vendor robot model into the UI.
 *
 * The URDF and STL meshes stay in third_party/dobot/ros-6axis/ (Dobot, MIT): never duplicated in
 * git, never edited. This plugin
 *
 * - in `vite build`: copies them byte for byte into dist/assets/cr3-model/ with a content hash
 *   in each name;
 * - in `vite` (dev): serves them in place under /@cr3-model/;
 * - in both: provides the module `virtual:cr3-robot-model`, which maps each file's path
 *   relative to the model folder (as the URDF's package URIs give it) to its URL.
 */
export const VIRTUAL_ID = 'virtual:cr3-robot-model';
const RESOLVED_ID = `\0${VIRTUAL_ID}`;
const DEV_PREFIX = '/@cr3-model/';

export function listModelFiles(modelDir: string): string[] {
  const meshes = readdirSync(path.join(modelDir, 'meshes', 'cr3'))
    .filter((n) => n.toLowerCase().endsWith('.stl'))
    .sort()
    .map((n) => `meshes/cr3/${n}`);
  return ['cr3_robot.urdf', ...meshes];
}

function hashedName(rel: string, content: Buffer): string {
  const ext = path.extname(rel);
  const stem = path.basename(rel, ext);
  const hash = createHash('sha256').update(content).digest('hex').slice(0, 10);
  return `assets/cr3-model/${stem}-${hash}${ext}`;
}

export function robotModelPlugin(modelDir: string): Plugin {
  const files = listModelFiles(modelDir);
  let command: 'build' | 'serve' = 'serve';
  let base = '/';
  const read = (rel: string): Buffer => readFileSync(path.join(modelDir, ...rel.split('/')));

  return {
    name: 'cr3-robot-model',
    configResolved(config) {
      command = config.command;
      base = config.base;
    },
    resolveId(id) {
      return id === VIRTUAL_ID ? RESOLVED_ID : null;
    },
    load(id) {
      if (id !== RESOLVED_ID) return null;
      const urls: Record<string, string> = {};
      for (const rel of files) {
        urls[rel] = command === 'build' ? base + hashedName(rel, read(rel)) : DEV_PREFIX + rel;
      }
      return [
        `export const MODEL_FILES = Object.freeze(${JSON.stringify(urls)});`,
        `export const URDF_URL = MODEL_FILES[${JSON.stringify('cr3_robot.urdf')}];`,
      ].join('\n');
    },
    buildStart() {
      if (command !== 'build') return;
      for (const rel of files) {
        const content = read(rel);
        this.emitFile({ type: 'asset', fileName: hashedName(rel, content), source: content });
      }
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = req.url ?? '';
        if (!url.startsWith(DEV_PREFIX)) {
          next();
          return;
        }
        const rel = decodeURIComponent(url.slice(DEV_PREFIX.length).split('?')[0] ?? '');
        if (!files.includes(rel)) {
          res.statusCode = 404;
          res.end('not part of the robot model');
          return;
        }
        res.setHeader(
          'Content-Type',
          rel.endsWith('.urdf') ? 'application/xml' : 'application/octet-stream',
        );
        res.end(read(rel));
      });
    },
  };
}
