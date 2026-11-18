/**
 * The reasons the page gives for a release are exactly the server's list (ruling 99 with 103(c)).
 * The server's list is the `reason` enum of `MotionStop` in `backend/api/openapi.json`.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { HOLD_STOP_REASONS } from '../../../src/hold/holdToRun.ts';

interface Schema {
  components: { schemas: Record<string, { properties: Record<string, unknown> }> };
}

function serverReasons(): string[] {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const file = path.resolve(here, '../../../../backend/api/openapi.json');
  const document = JSON.parse(readFileSync(file, 'utf-8')) as Schema;
  const reason = document.components.schemas.MotionStop?.properties.reason as
    { enum?: string[] } | undefined;
  return reason?.enum ?? [];
}

describe('the release reasons', () => {
  it('the server lists reasons at all', () => {
    expect(serverReasons().length).toBeGreaterThan(5);
  });

  it('are the same set on the page and on the server', () => {
    expect([...HOLD_STOP_REASONS].sort()).toEqual([...serverReasons()].sort());
  });

  it('are each named once on the page', () => {
    expect(new Set(HOLD_STOP_REASONS).size).toBe(HOLD_STOP_REASONS.length);
  });
});
