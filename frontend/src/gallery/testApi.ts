import type { HoldStopReason } from '../hold/holdToRun.ts';
import type { ArmViewer3DHandle } from '../arm/ArmViewer3D.tsx';
import type { LivePlotStats } from '../plot/LivePlot.tsx';

/**
 * The gallery's test interface, read by the Playwright tests. Development gallery only; the
 * production build has no such object.
 */
export interface HoldEvent {
  seq: number;
  type: 'start' | 'heartbeat' | 'stop';
  reason?: HoldStopReason;
  /** performance.now() when the callback ran. */
  atMs: number;
}

export interface GalleryTestApi {
  /** Every hold-to-run callback of the bench control, in order. */
  holdEvents: () => HoldEvent[];
  clearHoldEvents: () => void;
  /** Opens the bench ConfirmDialog, as a server event would. */
  openDialog: () => void;
  closeDialog: () => void;
  stopPresses: () => number;
  /** The 3D view in the light-theme column. */
  arm: () => ArmViewer3DHandle | null;
  /** Joint vectors sent to the 3D views by the demo stream so far. */
  armUpdates: () => number;
  setDemo: (on: boolean) => void;
  demoRunning: () => boolean;
  plotStats: () => LivePlotStats[];
}

declare global {
  interface Window {
    __cr3Gallery?: GalleryTestApi;
  }
}

/** Marker string present only in gallery code; the build check fails if it reaches dist/. */
export const GALLERY_MARKER = 'cr3-dev-gallery-only';
