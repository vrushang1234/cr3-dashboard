/**
 * The `Point` model of `api.md` 5.5. `src/api/types.ts` has no alias for it yet (that file is not
 * in this package's files), so the shape is written out here exactly as the generated schema has
 * it; it moves to `src/api/types.ts` as `Point` when that file next changes.
 */
export interface PointView {
  point_id: string;
  robot_id: string;
  name: string;
  revision: number;
  joints_deg: number[];
  pose: number[];
  user_index: number;
  tool_index: number;
  user_frame: number[];
  tool_frame: number[];
  created_utc: string;
  updated_utc: string;
  frames_match: boolean | null;
  inside_limits?: boolean | null;
}

export type GotoPath = 'joint' | 'linear';
