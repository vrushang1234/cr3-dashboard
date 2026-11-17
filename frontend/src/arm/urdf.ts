/**
 * A reader for the parts of URDF the 3D view needs: links with their visual meshes, and joints
 * with origin, axis and limits. Units are as in URDF: metres and radians.
 *
 * The kinematic chain is read from the file at load time; nothing about the CR3 is hard-coded.
 */

export type Vec3 = readonly [number, number, number];

export interface UrdfVisual {
  /** As written in the file, for example "package://dobot_description/meshes/cr3/Link1.STL". */
  meshFilename: string;
  meshScale: Vec3;
  originXyz: Vec3;
  originRpy: Vec3;
  /** RGBA 0..1 from an inline <material><color>, if any. */
  rgba: readonly [number, number, number, number] | null;
}

export interface UrdfLink {
  name: string;
  visuals: UrdfVisual[];
}

export type UrdfJointType =
  'revolute' | 'continuous' | 'prismatic' | 'fixed' | 'floating' | 'planar';

export interface UrdfJoint {
  name: string;
  type: UrdfJointType;
  parent: string;
  child: string;
  originXyz: Vec3;
  originRpy: Vec3;
  /** Unit vector; URDF's default is (1, 0, 0). */
  axis: Vec3;
  /** Radians (revolute) or metres (prismatic); null when absent. */
  limit: { lower: number; upper: number } | null;
}

export interface UrdfRobot {
  name: string;
  links: ReadonlyMap<string, UrdfLink>;
  joints: readonly UrdfJoint[];
}

export class UrdfError extends Error {
  override name = 'UrdfError';
}

const JOINT_TYPES: readonly UrdfJointType[] = [
  'revolute',
  'continuous',
  'prismatic',
  'fixed',
  'floating',
  'planar',
];

function parseVec3(text: string | null, fallback: Vec3, what: string): Vec3 {
  if (text === null || text.trim() === '') return fallback;
  const parts = text.trim().split(/\s+/).map(Number);
  if (parts.length !== 3 || parts.some((v) => !Number.isFinite(v))) {
    throw new UrdfError(`${what}: expected three numbers, got "${text}"`);
  }
  return [parts[0] as number, parts[1] as number, parts[2] as number];
}

/** Direct children with the given tag name (URDF nests <origin> in several places). */
function children(el: Element, tag: string): Element[] {
  return Array.from(el.children).filter((c) => c.tagName === tag);
}

function child(el: Element, tag: string): Element | null {
  return children(el, tag)[0] ?? null;
}

function parseOrigin(el: Element, what: string): { xyz: Vec3; rpy: Vec3 } {
  const o = child(el, 'origin');
  return {
    xyz: parseVec3(o?.getAttribute('xyz') ?? null, [0, 0, 0], `${what} origin xyz`),
    rpy: parseVec3(o?.getAttribute('rpy') ?? null, [0, 0, 0], `${what} origin rpy`),
  };
}

function requiredAttr(el: Element, attr: string, what: string): string {
  const v = el.getAttribute(attr);
  if (v === null || v === '') throw new UrdfError(`${what}: missing "${attr}"`);
  return v;
}

/** Parses URDF text. Needs a DOMParser (browser, or jsdom in tests). */
export function parseUrdf(xml: string): UrdfRobot {
  const doc = new DOMParser().parseFromString(xml, 'application/xml');
  const err = doc.getElementsByTagName('parsererror')[0];
  if (err !== undefined) throw new UrdfError(`not valid XML: ${err.textContent}`);
  const root = doc.documentElement;
  if (root.tagName !== 'robot')
    throw new UrdfError(`root element is <${root.tagName}>, not <robot>`);

  const links = new Map<string, UrdfLink>();
  for (const l of children(root, 'link')) {
    const name = requiredAttr(l, 'name', 'link');
    const visuals: UrdfVisual[] = [];
    for (const v of children(l, 'visual')) {
      const mesh = child(child(v, 'geometry') ?? v, 'mesh');
      if (mesh === null) continue; // only mesh geometry is drawn
      const { xyz, rpy } = parseOrigin(v, `link ${name} visual`);
      const colour = child(child(v, 'material') ?? v, 'color')?.getAttribute('rgba') ?? null;
      let rgba: UrdfVisual['rgba'] = null;
      if (colour !== null) {
        const p = colour.trim().split(/\s+/).map(Number);
        if (p.length === 4 && p.every(Number.isFinite)) {
          rgba = [p[0] as number, p[1] as number, p[2] as number, p[3] as number];
        }
      }
      visuals.push({
        meshFilename: requiredAttr(mesh, 'filename', `link ${name} mesh`),
        meshScale: parseVec3(mesh.getAttribute('scale'), [1, 1, 1], `link ${name} mesh scale`),
        originXyz: xyz,
        originRpy: rpy,
        rgba,
      });
    }
    if (links.has(name)) throw new UrdfError(`duplicate link "${name}"`);
    links.set(name, { name, visuals });
  }

  const joints: UrdfJoint[] = [];
  for (const j of children(root, 'joint')) {
    const name = requiredAttr(j, 'name', 'joint');
    const typeText = requiredAttr(j, 'type', `joint ${name}`);
    const type = JOINT_TYPES.find((t) => t === typeText);
    if (type === undefined) throw new UrdfError(`joint ${name}: unknown type "${typeText}"`);
    const parentEl = child(j, 'parent');
    const childEl = child(j, 'child');
    if (parentEl === null || childEl === null) {
      throw new UrdfError(`joint ${name}: needs <parent> and <child>`);
    }
    const { xyz, rpy } = parseOrigin(j, `joint ${name}`);
    const axisRaw = parseVec3(
      child(j, 'axis')?.getAttribute('xyz') ?? null,
      [1, 0, 0],
      `joint ${name} axis`,
    );
    const n = Math.hypot(...axisRaw);
    if (type !== 'fixed' && !(n > 0)) throw new UrdfError(`joint ${name}: zero-length axis`);
    const axis: Vec3 = n > 0 ? [axisRaw[0] / n, axisRaw[1] / n, axisRaw[2] / n] : axisRaw;
    const limitEl = child(j, 'limit');
    let limit: UrdfJoint['limit'] = null;
    if (limitEl !== null) {
      const lower = Number(limitEl.getAttribute('lower') ?? '0');
      const upper = Number(limitEl.getAttribute('upper') ?? '0');
      if (!Number.isFinite(lower) || !Number.isFinite(upper) || lower > upper) {
        throw new UrdfError(`joint ${name}: bad limits`);
      }
      limit = { lower, upper };
    }
    joints.push({
      name,
      type,
      parent: requiredAttr(parentEl, 'link', `joint ${name} parent`),
      child: requiredAttr(childEl, 'link', `joint ${name} child`),
      originXyz: xyz,
      originRpy: rpy,
      axis,
      limit,
    });
  }

  return { name: root.getAttribute('name') ?? '', links, joints };
}

/** A serial chain from the root link to the tip, as an ordered list of joints. */
export interface SerialChain {
  rootLink: string;
  tipLink: string;
  /** Every joint from root to tip, fixed ones included, in order. */
  joints: readonly UrdfJoint[];
  /** The movable joints, in order (base to flange). */
  revolute: readonly UrdfJoint[];
}

/**
 * Follows the robot from its root link to its tip, requiring a single unbranched chain with
 * exactly `expectedRevolute` revolute joints and no other movable joints.
 */
export function serialChain(robot: UrdfRobot, expectedRevolute = 6): SerialChain {
  const childLinks = new Set(robot.joints.map((j) => j.child));
  const roots = [...robot.links.keys()].filter((l) => !childLinks.has(l));
  if (roots.length !== 1 || roots[0] === undefined) {
    throw new UrdfError(`expected one root link, found ${String(roots.length)}`);
  }
  const rootLink = roots[0];
  const byParent = new Map<string, UrdfJoint[]>();
  for (const j of robot.joints) {
    if (!robot.links.has(j.parent) || !robot.links.has(j.child)) {
      throw new UrdfError(`joint ${j.name} refers to a missing link`);
    }
    const list = byParent.get(j.parent) ?? [];
    list.push(j);
    byParent.set(j.parent, list);
  }
  const joints: UrdfJoint[] = [];
  let link = rootLink;
  const seen = new Set<string>([link]);
  for (;;) {
    const next = byParent.get(link) ?? [];
    if (next.length === 0) break;
    if (next.length > 1) throw new UrdfError(`link ${link} branches; not a serial chain`);
    const j = next[0] as UrdfJoint;
    if (seen.has(j.child)) throw new UrdfError(`loop at link ${j.child}`);
    seen.add(j.child);
    joints.push(j);
    link = j.child;
  }
  if (seen.size !== robot.links.size) {
    throw new UrdfError('some links are not on the chain from the root');
  }
  const movable = joints.filter((j) => j.type !== 'fixed');
  const revolute = movable.filter((j) => j.type === 'revolute');
  if (movable.length !== revolute.length || revolute.length !== expectedRevolute) {
    throw new UrdfError(
      `expected ${String(expectedRevolute)} revolute joints and no other movable joints, found ${String(revolute.length)} revolute of ${String(movable.length)} movable`,
    );
  }
  return { rootLink, tipLink: link, joints, revolute };
}
