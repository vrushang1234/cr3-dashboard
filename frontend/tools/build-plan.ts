/**
 * The steps of `npm run build`. `npm run build -- --outDir X` type-checks, builds into X and
 * verifies X; without the option the folder is `dist`.
 */
export interface BuildStep {
  command: string;
  args: string[];
}

export function parseOutDir(argv: readonly string[]): string {
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--outDir') {
      const value = argv[i + 1];
      if (value === undefined || value.startsWith('--')) throw new Error('--outDir needs a folder');
      return value;
    }
    if (arg?.startsWith('--outDir=') === true) return arg.slice('--outDir='.length);
  }
  return 'dist';
}

export function buildPlan(argv: readonly string[]): { outDir: string; steps: BuildStep[] } {
  const outDir = parseOutDir(argv);
  return {
    outDir,
    steps: [
      { command: 'node', args: ['node_modules/typescript/bin/tsc', '-p', 'tsconfig.json'] },
      { command: 'node', args: ['node_modules/typescript/bin/tsc', '-p', 'tsconfig.node.json'] },
      { command: 'node', args: ['node_modules/vite/bin/vite.js', 'build', '--outDir', outDir] },
      { command: 'node', args: ['tools/verify-build.ts', outDir] },
    ],
  };
}
