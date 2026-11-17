import { spawnSync } from 'node:child_process';
import { buildPlan } from './build-plan.ts';

const { steps } = buildPlan(process.argv.slice(2));
for (const step of steps) {
  const result = spawnSync(step.command === 'node' ? process.execPath : step.command, step.args, {
    stdio: 'inherit',
  });
  if (result.status !== 0) process.exit(result.status ?? 1);
}
