/**
 * Checks the production build in dist/ after `vite build` (run by `npm run build`):
 *
 * - build-info.json exists, has a build id, and lists exactly the files that were built;
 * - every asset under assets/ has a content hash in its name;
 * - no gallery code reached the build;
 * - there are no source maps, and no file contains an absolute local path;
 * - the robot model files are present and byte-identical to third_party/.
 *
 * Exits with status 1 and a list of problems if any check fails.
 */
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { API_SCHEMA_SHA256 } from '../src/api/generated/meta.ts';

const frontendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoDir = path.resolve(frontendDir, '..');
const distDir = path.resolve(process.argv[2] ?? path.join(frontendDir, 'dist'));
const modelDir = path.join(repoDir, 'third_party', 'dobot', 'ros-6axis');

/** Strings that only gallery code contains. */
const GALLERY_STRINGS = [
  'cr3-dev-gallery-only',
  '__cr3Gallery',
  'Component gallery',
  'gallery.html',
];
const TEXT_EXT = new Set(['.html', '.js', '.css', '.json', '.svg', '.txt', '.urdf', '.map']);

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = path.join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

const sha = (buf: Buffer): string => createHash('sha256').update(buf).digest('hex');

const problems: string[] = [];
let files: string[] = [];
try {
  files = walk(distDir);
} catch {
  problems.push(`${distDir} does not exist; run vite build first`);
}
const rel = (p: string): string => path.relative(distDir, p).split(path.sep).join('/');
const relFiles = files.map(rel).sort();

// build-info.json
const infoPath = path.join(distDir, 'build-info.json');
try {
  const info = JSON.parse(readFileSync(infoPath, 'utf8')) as {
    buildId?: unknown;
    files?: unknown;
    apiSchemaSha256?: unknown;
  };
  if (info.apiSchemaSha256 !== API_SCHEMA_SHA256) {
    problems.push('build-info.json apiSchemaSha256 does not equal API_SCHEMA_SHA256');
  }
  if (typeof info.buildId !== 'string' || info.buildId.length < 8) {
    problems.push('build-info.json has no usable buildId');
  }
  const listed = Array.isArray(info.files) ? [...(info.files as string[])].sort() : [];
  const expected = relFiles.filter((f) => f !== 'build-info.json');
  if (JSON.stringify(listed) !== JSON.stringify(expected)) {
    problems.push('build-info.json "files" does not match the files in dist/');
  }
  const idInBundle = files.some(
    (f) =>
      f.endsWith('.js') &&
      typeof info.buildId === 'string' &&
      readFileSync(f, 'utf8').includes(info.buildId),
  );
  if (!idInBundle) problems.push('the build id is not compiled into the JavaScript bundle');
} catch {
  problems.push('build-info.json is missing or not valid JSON');
}

if (!relFiles.includes('index.html')) {
  problems.push('index.html is missing');
} else {
  const html = readFileSync(path.join(distDir, 'index.html'), 'utf8');
  const tokens = html.split('__CR3_SESSION_TOKEN__').length - 1;
  if (tokens !== 1) {
    problems.push(`index.html contains __CR3_SESSION_TOKEN__ ${String(tokens)} times, not once`);
  }
}

// hashed asset names
for (const f of relFiles) {
  if (!f.startsWith('assets/')) continue;
  if (!/-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+$/.test(f))
    problems.push(`asset without a content hash: ${f}`);
}

// gallery, source maps, absolute paths
const forbiddenPaths = [
  frontendDir,
  repoDir,
  homedir(),
  frontendDir.split(path.sep).join('/'),
  repoDir.split(path.sep).join('/'),
].filter((p) => p.length > 3);
for (const f of files) {
  const r = rel(f);
  if (r.endsWith('.map')) problems.push(`source map in the build: ${r}`);
  if (r.toLowerCase().includes('gallery')) problems.push(`gallery file in the build: ${r}`);
  if (!TEXT_EXT.has(path.extname(f).toLowerCase())) continue;
  const text = readFileSync(f, 'utf8');
  for (const s of GALLERY_STRINGS) {
    if (text.includes(s)) problems.push(`gallery code in ${r} (contains "${s}")`);
  }
  if (text.includes('sourceMappingURL')) problems.push(`source map reference in ${r}`);
  for (const p of forbiddenPaths) {
    if (text.includes(p)) problems.push(`absolute local path in ${r}: ${p}`);
  }
  if (text.includes('file:///')) problems.push(`file:// URL in ${r}`);
}

// robot model: present and unmodified
const builtBySha = new Map(
  files.filter((f) => /\.(stl|urdf)$/i.test(f)).map((f) => [sha(readFileSync(f)), rel(f)] as const),
);
const sources = [
  path.join(modelDir, 'cr3_robot.urdf'),
  ...readdirSync(path.join(modelDir, 'meshes', 'cr3')).map((n) =>
    path.join(modelDir, 'meshes', 'cr3', n),
  ),
];
for (const src of sources) {
  if (!builtBySha.has(sha(readFileSync(src)))) {
    problems.push(
      `robot model file missing from the build or modified: ${path.relative(repoDir, src)}`,
    );
  }
}

if (problems.length > 0) {
  console.error(`verify-build: ${String(problems.length)} problem(s) in ${distDir}`);
  for (const p of problems) console.error(`  - ${p}`);
  process.exitCode = 1;
} else {
  console.log(
    `verify-build: OK (${String(relFiles.length)} files; build-info.json present; no gallery code, source maps or local paths; ${String(sources.length)} robot model files unmodified)`,
  );
}
