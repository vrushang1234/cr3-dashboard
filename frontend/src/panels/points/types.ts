import type { Point } from '../../api/types.ts';

/** A stored point as the server sends it (`api.md` 5.5). */
export type PointView = Point;

export type GotoPath = 'joint' | 'linear';
