/**
 * Forward kinematics of the viewer's chain (the three.js graph that is drawn) against an
 * independent calculation: plain 4x4 matrices composed directly from the URDF numbers, with no
 * three.js and no code from src/.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { parseUrdf, serialChain } from '../../src/arm/urdf.ts';
import {
  buildArmGraph,
  flangeMatrix,
  flangePositionMm,
  setJointAngles,
} from '../../src/arm/armGraph.ts';
import { CR3_URDF_PATH, EXPECTED } from './cr3Fixture.ts';
import { independentFlange } from './independentFk.ts';

const graph = buildArmGraph(serialChain(parseUrdf(readFileSync(CR3_URDF_PATH, 'utf8')), 6));

const VECTORS: readonly (readonly number[])[] = [
  [0, 0, 0, 0, 0, 0],
  [30, -45, 60, 15, -90, 120],
  [-120, 20, -100, 170, 45, -30],
  [90, 90, 90, 90, 90, 90],
  [12.5, -33.3, 77.7, -150, 10, 359],
];

describe('viewer chain forward kinematics', () => {
  it.each(VECTORS)('flange position for %j matches within 1e-6 mm', (...q) => {
    setJointAngles(graph, q);
    const got = flangePositionMm(graph);
    const want = independentFlange(EXPECTED, q);
    for (let i = 0; i < 3; i++)
      expect(Math.abs((got[i] as number) - (want.p[i] as number))).toBeLessThan(1e-6);
  });

  it.each(VECTORS)('flange orientation for %j matches within 1e-9', (...q) => {
    setJointAngles(graph, q);
    const m = flangeMatrix(graph).elements; // column-major
    const want = independentFlange(EXPECTED, q).R;
    for (let r = 0; r < 3; r++) {
      for (let c = 0; c < 3; c++) {
        expect(Math.abs((m[c * 4 + r] as number) - (want[r]?.[c] as number))).toBeLessThan(1e-9);
      }
    }
  });

  it('zero pose: the arm points straight up (worked by hand from the URDF)', () => {
    setJointAngles(graph, [0, 0, 0, 0, 0, 0]);
    const [x, y, z] = flangePositionMm(graph);
    // Up: base 128.3 + upper arm 274 + forearm 230 + wrist 116. Sideways (-Y): the elbow
    // offset 128.3 and the wrist offset 105. The URDF writes pi/2 as 1.5708, hence 0.5 mm.
    expect(x).toBeCloseTo(0, 0);
    expect(y).toBeCloseTo(-(128.3 + 105), 0);
    expect(z).toBeCloseTo(128.3 + 274 + 230 + 116, 0);
  });

  it('refuses the wrong number of angles or non-finite angles', () => {
    expect(() => setJointAngles(graph, [0, 0, 0])).toThrow(RangeError);
    expect(() => setJointAngles(graph, [0, 0, 0, 0, 0, Number.NaN])).toThrow(RangeError);
  });
});
