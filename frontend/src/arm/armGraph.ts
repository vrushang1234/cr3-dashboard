import { Euler, Group, Matrix4, Quaternion, Vector3, type Object3D } from 'three';
import type { SerialChain, UrdfLink, Vec3 } from './urdf.ts';

/**
 * The arm as a three.js scene graph built from a URDF chain, without meshes.
 *
 *   root (URDF base frame, Z up, metres)
 *     └ origin of joint 1 (fixed transform from the URDF)
 *         └ motion of joint 1 (rotation about its axis)  ← link group of the child link
 *             └ origin of joint 2 ...
 *
 * Meshes are attached to the link groups by the viewer. Forward kinematics is read from the
 * same graph that is drawn, so the number the viewer reports is the pose it shows.
 */
export interface ArmGraph {
  root: Group;
  /** One group per link, by link name; visual meshes go here. */
  links: ReadonlyMap<string, Group>;
  /** The six revolute joints' motion groups, base to flange. */
  motions: readonly { group: Group; axis: Vector3 }[];
  /** The flange: the tip link's frame. */
  tip: Group;
}

/** URDF rpy is fixed-axis X, then Y, then Z: R = Rz(yaw)·Ry(pitch)·Rx(roll). */
export function rpyToQuaternion(rpy: Vec3): Quaternion {
  return new Quaternion().setFromEuler(new Euler(rpy[0], rpy[1], rpy[2], 'ZYX'));
}

export function buildArmGraph(chain: SerialChain): ArmGraph {
  const root = new Group();
  root.name = `urdf:${chain.rootLink}`;
  const links = new Map<string, Group>([[chain.rootLink, root]]);
  const motions: { group: Group; axis: Vector3 }[] = [];
  let parent: Object3D = root;
  for (const j of chain.joints) {
    const origin = new Group();
    origin.name = `joint-origin:${j.name}`;
    origin.position.set(...j.originXyz);
    origin.quaternion.copy(rpyToQuaternion(j.originRpy));
    parent.add(origin);
    const motion = new Group();
    motion.name = `link:${j.child}`;
    origin.add(motion);
    if (j.type === 'revolute') {
      motions.push({ group: motion, axis: new Vector3(...j.axis).normalize() });
    }
    links.set(j.child, motion);
    parent = motion;
  }
  const tip = links.get(chain.tipLink);
  if (tip === undefined) throw new Error('chain tip missing');
  return { root, links, motions, tip };
}

/** Sets joint angles in degrees. Throws unless given one finite number per revolute joint. */
export function setJointAngles(graph: ArmGraph, jointsDeg: readonly number[]): void {
  if (jointsDeg.length !== graph.motions.length || !jointsDeg.every(Number.isFinite)) {
    throw new RangeError(
      `expected ${String(graph.motions.length)} finite joint angles, got [${jointsDeg.join(', ')}]`,
    );
  }
  graph.motions.forEach((m, i) => {
    m.group.quaternion.setFromAxisAngle(m.axis, ((jointsDeg[i] as number) * Math.PI) / 180);
  });
}

/** The flange pose in the URDF base frame, as a 4x4 matrix in metres. */
export function flangeMatrix(graph: ArmGraph): Matrix4 {
  graph.root.updateWorldMatrix(true, true);
  const rootInv = graph.root.matrixWorld.clone().invert();
  return rootInv.multiply(graph.tip.matrixWorld);
}

/** The flange position in the URDF base frame, millimetres. */
export function flangePositionMm(graph: ArmGraph): [number, number, number] {
  const p = new Vector3().setFromMatrixPosition(flangeMatrix(graph));
  return [p.x * 1000, p.y * 1000, p.z * 1000];
}

export type { UrdfLink };
