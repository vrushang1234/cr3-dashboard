import { useEffect, useState, type ReactElement, type Ref } from 'react';
import { Button, SegmentedControl, Select, Slider, Toggle } from '../components/controls.tsx';
import {
  Badge,
  Banner,
  BitGrid,
  Meter,
  NumericReadout,
  Panel,
  StatusPill,
} from '../components/display.tsx';
import { DataTable } from '../components/DataTable.tsx';
import { LogList, type LogEntry } from '../components/LogList.tsx';
import { ConfirmDialog } from '../components/ConfirmDialog.tsx';
import { HoldButton } from '../components/HoldButton.tsx';
import { StopButton } from '../shell/StopButton.tsx';
import { ThemeScopeContext } from '../shell/modal.ts';
import { LivePlot, type LivePlotHandle } from '../plot/LivePlot.tsx';
import { ArmViewer3D, type ArmViewer3DHandle } from '../arm/ArmViewer3D.tsx';
import { formatFixed } from '../lib/format.ts';
import { demoLogText, type DemoFeed } from './demoData.ts';

const JOINTS = ['J1', 'J2', 'J3', 'J4', 'J5', 'J6'] as const;
const SERIES = JOINTS.map((j) => ({ id: j, label: j }));
/** Demo limits only (deg); the real ones are read from the controller's configuration. */
const LIMITS: readonly (readonly [number, number])[] = [
  [-360, 360],
  [-135, 135],
  [-155, 155],
  [-360, 360],
  [-360, 360],
  [-360, 360],
];
const SOFT_MARGIN_DEG = 5;

export interface CatalogueProps {
  theme: 'light' | 'dark';
  feed: DemoFeed;
  angleRef: Ref<LivePlotHandle>;
  speedRef: Ref<LivePlotHandle>;
  armRef: Ref<ArmViewer3DHandle>;
  /** False mounts no WebGL view (gallery query `arm3d=off`), for tests that do not need one. */
  show3d?: boolean;
}

interface PoseRow {
  name: string;
  j: number[];
}

const TABLE_ROWS: PoseRow[] = Array.from({ length: 400 }, (_, i) => ({
  name: `Point ${String(i + 1).padStart(3, '0')}`,
  j: JOINTS.map((_j, k) => Math.sin(i * 0.37 + k) * 90),
}));

/** Every component, pinned to one theme. Rendered twice by the gallery: light and dark. */
export function Catalogue({
  theme,
  feed,
  angleRef,
  speedRef,
  armRef,
  show3d = true,
}: CatalogueProps): ReactElement {
  const [toggle, setToggle] = useState(true);
  const [speed, setSpeed] = useState(25);
  const [frame, setFrame] = useState<'base' | 'tool'>('base');
  const [step, setStep] = useState<'1' | '5' | '10'>('5');
  const [dialog, setDialog] = useState(false);
  const [joints, setJoints] = useState<number[]>(() => feed.latestJoints());
  const [stale, setStale] = useState(false);
  const [log, setLog] = useState<LogEntry[]>([]);
  const [bits, setBits] = useState(0x0000_0000_0000_0005n);

  // Readouts and meters refresh at 10 Hz; the plots and the 3D view take the full stream.
  useEffect(() => {
    let lastChange = performance.now();
    let prev = '';
    const id = window.setInterval(() => {
      const j = feed.latestJoints();
      const key = j.map((v) => v.toFixed(3)).join();
      if (key !== prev) lastChange = performance.now();
      prev = key;
      setJoints(j);
      setStale(performance.now() - lastChange > 500);
    }, 100);
    return () => {
      window.clearInterval(id);
    };
  }, [feed]);

  useEffect(() => {
    let i = 0;
    const id = window.setInterval(() => {
      const [level, text] = demoLogText(i);
      const entry: LogEntry = { seq: i, timeMs: Date.now(), level, text };
      i++;
      setLog((l) => [...l.slice(-1999), entry]);
      setBits((b) => (b ^ (1n << BigInt(i % 64))) & 0xffff_ffff_ffff_ffffn);
    }, 400);
    return () => {
      window.clearInterval(id);
    };
  }, []);

  return (
    <ThemeScopeContext.Provider value={theme}>
      <div className="gallery-column" data-theme={theme} data-testid={`catalogue-${theme}`}>
        <h2 className="gallery-column__title">
          {theme === 'light' ? 'Light theme' : 'Dark theme'}
        </h2>

        <Panel
          title="Controls"
          actions={<Badge>Button · Toggle · Slider · Select · Segmented</Badge>}
        >
          <div className="gallery-row">
            <Button variant="primary">Enable</Button>
            <Button>Clear errors</Button>
            <Button variant="ghost">Details</Button>
            <Button disabled>Disabled</Button>
            <Button size="sm">Small</Button>
          </div>
          <div className="gallery-row">
            <Toggle label="Drag mode" checked={toggle} onChange={setToggle} />
            <Toggle label="Unavailable" checked={false} onChange={() => undefined} disabled />
          </div>
          <div className="gallery-row">
            <Slider label="Speed" value={speed} min={1} max={100} unit="%" onChange={setSpeed} />
            <Select
              label="Frame"
              value={frame}
              options={[
                { value: 'base', label: 'Base axes' },
                { value: 'tool', label: 'Gripper axes' },
              ]}
              onChange={setFrame}
            />
            <SegmentedControl
              label="Step"
              value={step}
              options={[
                { value: '1', label: '1 mm' },
                { value: '5', label: '5 mm' },
                { value: '10', label: '10 mm' },
              ]}
              onChange={setStep}
            />
          </div>
        </Panel>

        <Panel title="Status" actions={<Badge tone="accent">StatusPill · Badge · Banner</Badge>}>
          <div className="gallery-row">
            <StatusPill status="good" label="Connected" />
            <StatusPill status="warning" label="Feedback late" detail="41 ms" />
            <StatusPill status="serious" label="Stop latched" />
            <StatusPill status="critical" label="Alarm" detail="2 active" />
            <StatusPill status="info" label="Mode" detail="5 enabled" />
            <StatusPill status="neutral" label="Disabled" />
          </div>
          <div className="gallery-row">
            <Badge>robot 1</Badge>
            <Badge tone="accent">read-only</Badge>
          </div>
          <div className="gallery-stack">
            <Banner kind="info" title="Another tab holds control.">
              This tab is read-only. Take Over halts the arm first.
            </Banner>
            <Banner kind="warning" title="Feedback is late.">
              Values are marked stale until packets arrive again.
            </Banner>
            <Banner
              kind="critical"
              title="Not in TCP/IP mode."
              actions={<Button size="sm">Retry</Button>}
            >
              The controller closed the connection. Switch it to TCP/IP mode in DobotStudio Pro,
              then close DobotStudio Pro.
            </Banner>
          </div>
        </Panel>

        <Panel title="Joints" actions={<Badge>NumericReadout · Meter</Badge>}>
          <div className="gallery-readouts">
            {JOINTS.map((j, k) => (
              <NumericReadout
                key={j}
                label={j}
                value={joints[k] ?? null}
                unit="°"
                decimals={2}
                stale={stale}
              />
            ))}
            <NumericReadout label="No data" value={null} unit="mm" decimals={1} />
            <NumericReadout label="Stale" value={209.441} unit="mm" decimals={1} stale />
          </div>
          <div className="gallery-stack">
            {JOINTS.map((j, k) => {
              const [lo, hi] = LIMITS[k] as readonly [number, number];
              return (
                <Meter
                  key={j}
                  label={j}
                  value={joints[k] ?? null}
                  min={lo}
                  max={hi}
                  softMin={lo + SOFT_MARGIN_DEG}
                  softMax={hi - SOFT_MARGIN_DEG}
                  unit="°"
                  stale={stale}
                />
              );
            })}
            <Meter
              label="Lim"
              value={132.4}
              min={-135}
              max={135}
              softMin={-130}
              softMax={130}
              unit="°"
            />
            <Meter
              label="Out"
              value={140}
              min={-135}
              max={135}
              softMin={-130}
              softMax={130}
              unit="°"
            />
          </div>
        </Panel>

        <Panel title="Digital I/O" actions={<Badge>BitGrid</Badge>}>
          <div className="gallery-stack">
            <BitGrid
              title="Digital inputs"
              prefix="DI"
              bits={bits}
              names={{ 0: 'E-stop chain OK' }}
            />
            <BitGrid title="Digital outputs" prefix="DO" bits={0x8000_0000_0000_0003n} stale />
          </div>
        </Panel>

        <Panel title="Live plots" actions={<Badge>LivePlot</Badge>}>
          <div className="gallery-stack">
            <LivePlot ref={angleRef} title="Joint angles" series={SERIES} unit="deg" />
            <LivePlot
              ref={speedRef}
              title="Joint speeds"
              series={SERIES}
              unit="deg/s"
              heightPx={160}
            />
          </div>
        </Panel>

        <Panel title="3D view" actions={<Badge>ArmViewer3D</Badge>}>
          <div data-testid={`arm-viewer-${theme}`}>
            {show3d ? (
              <ArmViewer3D ref={armRef} label={`Robot arm, 3D view (${theme})`} />
            ) : (
              <p>3D view not mounted (arm3d=off).</p>
            )}
          </div>
        </Panel>

        <Panel title="Tables and log" actions={<Badge>DataTable · LogList</Badge>}>
          <div className="gallery-stack">
            <DataTable
              caption="Saved points (demo, 400 rows)"
              rows={TABLE_ROWS}
              rowKey={(r) => r.name}
              maxHeightPx={200}
              columns={[
                { key: 'name', header: 'Name', render: (r) => r.name, width: '8em' },
                ...JOINTS.map((j, k) => ({
                  key: j,
                  header: `${j} (°)`,
                  align: 'right' as const,
                  render: (r: PoseRow) => formatFixed(r.j[k] ?? 0, 2),
                })),
              ]}
            />
            <LogList entries={log} label="Demo log" heightPx={180} />
          </div>
        </Panel>

        <Panel
          title="Dialog, hold and Stop"
          actions={<Badge>ConfirmDialog · HoldButton · StopButton</Badge>}
        >
          <div className="gallery-row">
            <Button
              onClick={() => {
                setDialog(true);
              }}
            >
              Open confirm dialog
            </Button>
            <HoldButton
              onStart={() => undefined}
              onHeartbeat={() => undefined}
              onStop={() => undefined}
            >
              J3 +
            </HoldButton>
            <HoldButton
              disabled
              onStart={() => undefined}
              onHeartbeat={() => undefined}
              onStop={() => undefined}
            >
              J3 −
            </HoldButton>
            <div className="gallery-stop-preview">
              <StopButton
                caption="preview"
                onStop={() => undefined}
                data-testid={`stop-preview-${theme}`}
              />
            </div>
          </div>
          <ConfirmDialog
            open={dialog}
            title="Enable the robot?"
            tone="warning"
            confirmLabel="Enable"
            onConfirm={() => {
              setDialog(false);
            }}
            onCancel={() => {
              setDialog(false);
            }}
          >
            <p>The brakes release and the arm holds its position under power.</p>
            <p>Payload 1.3 kg at (0, 0, 60) mm is sent with the enable.</p>
          </ConfirmDialog>
        </Panel>
      </div>
    </ThemeScopeContext.Provider>
  );
}
