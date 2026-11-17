/**
 * Where the robot model comes from. The URDF and meshes stay in third_party/dobot/ros-6axis/
 * (Dobot, MIT, unmodified). The build step in tools/robot-model-plugin.ts copies them into the
 * build as hashed files (and serves them in place during development); they are never
 * duplicated in git.
 *
 * The URDF refers to meshes with ROS package URIs. Upstream, third_party/dobot/ros-6axis/ holds
 * the files of the `dobot_description` package, so
 *   package://dobot_description/<path>  →  third_party/dobot/ros-6axis/<path>
 */
import { MODEL_FILES, URDF_URL } from 'virtual:cr3-robot-model';

const PACKAGE_PREFIX = 'package://dobot_description/';

export const CR3_URDF_URL: string = URDF_URL;

/** Maps a mesh reference from the URDF to a URL the browser can fetch. */
export function resolveMeshUrl(uri: string): string {
  if (!uri.startsWith(PACKAGE_PREFIX)) {
    throw new Error(`unsupported mesh reference "${uri}" (expected ${PACKAGE_PREFIX}...)`);
  }
  const relative = uri.slice(PACKAGE_PREFIX.length);
  if (relative.split('/').some((part) => part === '..' || part === '.' || part === '')) {
    throw new Error(`mesh reference "${uri}" leaves the package`);
  }
  const url = MODEL_FILES[relative];
  if (url === undefined) throw new Error(`mesh "${uri}" is not part of the build`);
  return url;
}
