import { useEffect, useMemo, useRef, useState, type ReactElement } from 'react';
import { AppShell } from '../shell/AppShell.tsx';
import { StopButton } from '../shell/StopButton.tsx';
import { ThemeToggle } from '../shell/ThemeToggle.tsx';
import { Banner, StatusPill } from '../components/display.tsx';
import { Toggle } from '../components/controls.tsx';
import { ConfirmDialog } from '../components/ConfirmDialog.tsx';
import type { LivePlotHandle } from '../plot/LivePlot.tsx';
import type { ArmViewer3DHandle } from '../arm/ArmViewer3D.tsx';
import { DemoFeed } from './demoData.ts';
import { HoldBench, clearHoldEvents, holdEvents } from './HoldBench.tsx';
import { Catalogue } from './Catalogue.tsx';
import { GALLERY_MARKER } from './testApi.ts';
import './gallery.css';

/** Development gallery: every component in both themes, driven by local demo data. */
export function Gallery(): ReactElement {
  // `?arm3d=off` mounts no WebGL views: browser tests that do not test 3D use it, because
  // software-rendered WebGL starves the page on GPU-less Windows runners.
  const show3d = new URLSearchParams(window.location.search).get('arm3d') !== 'off';
  const feed = useMemo(() => new DemoFeed(), []);
  // `?demo=off` starts with the demo stream paused (tests that need a quiet page).
  const [demo, setDemo] = useState(
    () => new URLSearchParams(window.location.search).get('demo') !== 'off',
  );
  const [dialog, setDialog] = useState(false);
  const [stops, setStops] = useState(0);
  const stopsRef = useRef(0);
  const armUpdates = useRef(0);

  const lightAngles = useRef<LivePlotHandle>(null);
  const lightSpeeds = useRef<LivePlotHandle>(null);
  const darkAngles = useRef<LivePlotHandle>(null);
  const darkSpeeds = useRef<LivePlotHandle>(null);
  const lightArm = useRef<ArmViewer3DHandle>(null);
  const darkArm = useRef<ArmViewer3DHandle>(null);

  // Demo stream: plots get every 125 Hz sample in ~33 ms batches; the 3D views get the newest
  // joint vector once per batch (about 30 Hz).
  useEffect(() => {
    const off = feed.subscribe((b) => {
      for (const p of [lightAngles, darkAngles]) p.current?.appendBatch(b.timesS, b.joints);
      for (const p of [lightSpeeds, darkSpeeds]) p.current?.appendBatch(b.timesS, b.speeds);
      const latest = feed.latestJoints();
      lightArm.current?.setJointsDeg(latest);
      darkArm.current?.setJointsDeg(latest);
      armUpdates.current++;
    });
    return off;
  }, [feed]);

  useEffect(() => {
    if (demo) feed.start();
    else feed.stop();
    return () => {
      feed.stop();
    };
  }, [demo, feed]);

  useEffect(() => {
    window.__cr3Gallery = {
      holdEvents,
      clearHoldEvents,
      openDialog: () => {
        setDialog(true);
      },
      closeDialog: () => {
        setDialog(false);
      },
      stopPresses: () => stopsRef.current,
      arm: () => lightArm.current,
      armUpdates: () => armUpdates.current,
      setDemo,
      demoRunning: () => feed.running,
      plotStats: () =>
        [lightAngles, lightSpeeds, darkAngles, darkSpeeds].flatMap((p) =>
          p.current === null ? [] : [p.current.stats()],
        ),
    };
    return () => {
      delete window.__cr3Gallery;
    };
  }, [feed]);

  return (
    <AppShell
      title="Component gallery"
      status={
        <>
          <StatusPill status="info" label="Demo data" detail={demo ? 'running' : 'paused'} />
          <span className="gallery-stops" data-testid="stop-count">
            Stop presses: {stops}
          </span>
        </>
      }
      controls={
        <>
          <Toggle label="Demo data" checked={demo} onChange={setDemo} />
          <ThemeToggle />
        </>
      }
      stop={
        <StopButton
          data-testid="stop-button"
          onStop={() => {
            stopsRef.current++;
            setStops(stopsRef.current);
          }}
        />
      }
      banners={
        <Banner kind="info" title="Development gallery.">
          Demo data is generated in this page. Nothing here connects to a server or a robot.
        </Banner>
      }
    >
      <div className="span-12" data-gallery={GALLERY_MARKER} hidden />
      <HoldBench
        onOpenDialog={() => {
          setDialog(true);
        }}
      />
      <div className="span-6">
        <Catalogue
          theme="light"
          feed={feed}
          angleRef={lightAngles}
          speedRef={lightSpeeds}
          armRef={lightArm}
          show3d={show3d}
        />
      </div>
      <div className="span-6">
        <Catalogue
          theme="dark"
          feed={feed}
          angleRef={darkAngles}
          speedRef={darkSpeeds}
          armRef={darkArm}
          show3d={show3d}
        />
      </div>
      <ConfirmDialog
        open={dialog}
        title="Confirm drag mode"
        tone="warning"
        confirmLabel="Enter drag mode"
        onConfirm={() => {
          setDialog(false);
        }}
        onCancel={() => {
          setDialog(false);
        }}
      >
        <p>Keep a hand on the arm. In drag mode it moves when pushed.</p>
        <p>(Gallery: this dialog moves nothing. Opening it stopped any hold in progress.)</p>
      </ConfirmDialog>
    </AppShell>
  );
}
