import { describe, expect, it } from 'vitest';
import { buildPlan } from '../../tools/build-plan.ts';

describe('npm run build -- --outDir', () => {
  it('uses dist by default for build and verification', () => {
    const { outDir, steps } = buildPlan([]);
    expect(outDir).toBe('dist');
    expect(steps.map((s) => s.args.slice(-1)[0])).toEqual([
      'tsconfig.json',
      'tsconfig.node.json',
      'dist',
      'dist',
    ]);
  });

  it('builds into and verifies the given folder', () => {
    for (const argv of [['--outDir', '/tmp/x'], ['--outDir=/tmp/x']]) {
      const { steps } = buildPlan(argv);
      expect(steps[2]?.args.slice(1)).toEqual(['build', '--outDir', '/tmp/x']);
      expect(steps[3]?.args).toEqual(['tools/verify-build.ts', '/tmp/x']);
    }
  });

  it('rejects --outDir without a folder', () => {
    expect(() => buildPlan(['--outDir'])).toThrow();
  });
});
