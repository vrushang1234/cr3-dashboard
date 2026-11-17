/**
 * Independent forward kinematics for the tests: homogeneous transforms written out by hand from
 * URDF joint origins (xyz, fixed-axis rpy) and z-axis rotations. Plain arrays only; nothing from
 * src/ or three.js. Shared by the unit test and the browser test.
 */
export type M4 = number[][];

const I = (): M4 => [
  [1, 0, 0, 0],
  [0, 1, 0, 0],
  [0, 0, 1, 0],
  [0, 0, 0, 1],
];

function mul(a: M4, b: M4): M4 {
  const out = I();
  for (let r = 0; r < 4; r++) {
    for (let c = 0; c < 4; c++) {
      let s = 0;
      for (let k = 0; k < 4; k++) s += (a[r]?.[k] ?? 0) * (b[k]?.[c] ?? 0);
      (out[r] as number[])[c] = s;
    }
  }
  return out;
}

const rx = (t: number): M4 => [
  [1, 0, 0, 0],
  [0, Math.cos(t), -Math.sin(t), 0],
  [0, Math.sin(t), Math.cos(t), 0],
  [0, 0, 0, 1],
];
const ry = (t: number): M4 => [
  [Math.cos(t), 0, Math.sin(t), 0],
  [0, 1, 0, 0],
  [-Math.sin(t), 0, Math.cos(t), 0],
  [0, 0, 0, 1],
];
const rz = (t: number): M4 => [
  [Math.cos(t), -Math.sin(t), 0, 0],
  [Math.sin(t), Math.cos(t), 0, 0],
  [0, 0, 1, 0],
  [0, 0, 0, 1],
];
const tr = (x: number, y: number, z: number): M4 => [
  [1, 0, 0, x],
  [0, 1, 0, y],
  [0, 0, 1, z],
  [0, 0, 0, 1],
];

export interface JointSpec {
  xyz: readonly number[];
  rpy: readonly number[];
}

/**
 * T = Π_i [ Trans(xyz_i) · Rz(yaw_i) · Ry(pitch_i) · Rx(roll_i) · Rz(q_i) ] for joints whose
 * axis is +z (every CR3 joint). Returns the flange position in mm and rotation matrix.
 */
export function independentFlange(
  joints: readonly JointSpec[],
  qDeg: readonly number[],
): { p: [number, number, number]; R: number[][] } {
  let T = I();
  joints.forEach((j, i) => {
    const [x = 0, y = 0, z = 0] = j.xyz;
    const [roll = 0, pitch = 0, yaw = 0] = j.rpy;
    const q = ((qDeg[i] ?? 0) * Math.PI) / 180;
    T = mul(T, tr(x, y, z));
    T = mul(T, rz(yaw));
    T = mul(T, ry(pitch));
    T = mul(T, rx(roll));
    T = mul(T, rz(q));
  });
  const row = (r: number): number[] => T[r] ?? [];
  return {
    p: [(row(0)[3] ?? 0) * 1000, (row(1)[3] ?? 0) * 1000, (row(2)[3] ?? 0) * 1000],
    R: [0, 1, 2].map((r) => row(r).slice(0, 3)),
  };
}
