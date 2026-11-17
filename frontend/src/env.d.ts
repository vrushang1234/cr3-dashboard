/** Unique id of this build, compiled in by Vite (see tools/build-info-plugin.ts). */
declare const __BUILD_ID__: string;

/** The vendor robot model, provided by tools/robot-model-plugin.ts. */
declare module 'virtual:cr3-robot-model' {
  /** URL of each model file, keyed by its path inside the model folder. */
  export const MODEL_FILES: Readonly<Record<string, string>>;
  export const URDF_URL: string;
}
