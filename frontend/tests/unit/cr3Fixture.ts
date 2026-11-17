import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));

/** The vendor URDF, read in place. */
export const CR3_URDF_PATH = path.resolve(
  here,
  '..',
  '..',
  '..',
  'third_party',
  'dobot',
  'ros-6axis',
  'cr3_robot.urdf',
);

/** The six joints as read by eye from cr3_robot.urdf (metres, radians). */
export const EXPECTED = [
  {
    name: 'joint1',
    parent: 'base_link',
    child: 'Link1',
    xyz: [0, 0, 0.1283],
    rpy: [0, 0, 0],
    lim: 6.28,
  },
  {
    name: 'joint2',
    parent: 'Link1',
    child: 'Link2',
    xyz: [0, 0, 0],
    rpy: [1.5708, 1.5708, 0],
    lim: 6.28,
  },
  {
    name: 'joint3',
    parent: 'Link2',
    child: 'Link3',
    xyz: [-0.274, 0, 0],
    rpy: [0, 0, 0],
    lim: 2.705,
  },
  {
    name: 'joint4',
    parent: 'Link3',
    child: 'Link4',
    xyz: [-0.23, 0, 0.1283],
    rpy: [0, 0, -1.5708],
    lim: 6.28,
  },
  {
    name: 'joint5',
    parent: 'Link4',
    child: 'Link5',
    xyz: [0, -0.116, 0],
    rpy: [1.5708, 0, 0],
    lim: 6.28,
  },
  {
    name: 'joint6',
    parent: 'Link5',
    child: 'Link6',
    xyz: [0, 0.105, 0],
    rpy: [-1.5708, 0, 0],
    lim: 6.28,
  },
] as const;
