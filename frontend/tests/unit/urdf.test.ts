import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { parseUrdf, serialChain, UrdfError } from '../../src/arm/urdf.ts';
import { CR3_URDF_PATH, EXPECTED } from './cr3Fixture.ts';

const xml = readFileSync(CR3_URDF_PATH, 'utf8');

describe('cr3_robot.urdf', () => {
  const robot = parseUrdf(xml);
  const chain = serialChain(robot, 6);

  it('is one serial chain from dummy_link to Link6', () => {
    expect(robot.name).toBe('cr3_robot');
    expect(chain.rootLink).toBe('dummy_link');
    expect(chain.tipLink).toBe('Link6');
    expect(chain.joints.map((j) => j.name)).toEqual([
      'dummy_joint',
      ...EXPECTED.map((e) => e.name),
    ]);
    expect(chain.joints[0]?.type).toBe('fixed');
  });

  it('has six revolute joints with the file’s origins, axes and limits', () => {
    expect(chain.revolute).toHaveLength(6);
    chain.revolute.forEach((j, i) => {
      const e = EXPECTED[i];
      expect(e).toBeDefined();
      if (e === undefined) return;
      expect(j.name).toBe(e.name);
      expect(j.type).toBe('revolute');
      expect(j.parent).toBe(e.parent);
      expect(j.child).toBe(e.child);
      expect(j.originXyz).toEqual(e.xyz);
      expect(j.originRpy).toEqual(e.rpy);
      expect(j.axis).toEqual([0, 0, 1]);
      expect(j.limit).toEqual({ lower: -e.lim, upper: e.lim });
    });
  });

  it('has one mesh per link, referenced by package URI', () => {
    const meshes = [...robot.links.values()].flatMap((l) => l.visuals.map((v) => v.meshFilename));
    expect(meshes).toEqual(
      ['base_link', 'Link1', 'Link2', 'Link3', 'Link4', 'Link5', 'Link6'].map(
        (n) => `package://dobot_description/meshes/cr3/${n}.STL`,
      ),
    );
    expect(robot.links.get('dummy_link')?.visuals).toEqual([]);
  });
});

describe('parser errors', () => {
  const wrap = (body: string): string => `<?xml version="1.0"?><robot name="t">${body}</robot>`;
  const link = (n: string): string => `<link name="${n}"/>`;
  const joint = (n: string, p: string, c: string, type = 'revolute'): string =>
    `<joint name="${n}" type="${type}"><parent link="${p}"/><child link="${c}"/><axis xyz="0 0 1"/></joint>`;

  it('rejects malformed XML and a non-robot root', () => {
    expect(() => parseUrdf('<robot><link name="a"></robot>')).toThrow(UrdfError);
    expect(() => parseUrdf('<model/>')).toThrow(/not <robot>/);
  });

  it('rejects a branching tree', () => {
    const r = parseUrdf(
      wrap(link('a') + link('b') + link('c') + joint('j1', 'a', 'b') + joint('j2', 'a', 'c')),
    );
    expect(() => serialChain(r, 2)).toThrow(/branches/);
  });

  it('rejects the wrong number of revolute joints', () => {
    const r = parseUrdf(wrap(link('a') + link('b') + joint('j1', 'a', 'b')));
    expect(() => serialChain(r, 6)).toThrow(/expected 6 revolute/);
  });

  it('rejects other movable joints and bad numbers', () => {
    const r = parseUrdf(wrap(link('a') + link('b') + joint('j1', 'a', 'b', 'prismatic')));
    expect(() => serialChain(r, 0)).toThrow(/movable/);
    expect(() =>
      parseUrdf(
        wrap(
          `${link('a')}${link('b')}<joint name="j" type="fixed"><parent link="a"/><child link="b"/><origin xyz="1 2"/></joint>`,
        ),
      ),
    ).toThrow(/three numbers/);
  });

  it('rejects joints that refer to missing links', () => {
    const r = parseUrdf(wrap(link('a') + joint('j1', 'a', 'zzz')));
    expect(() => serialChain(r, 1)).toThrow(UrdfError);
  });
});
