import { useEffect, useMemo, useRef, type ReactElement } from 'react';
import type { PlotMessage, RobotDescriptor } from '../../api/types.ts';
import { Panel } from '../../components/display.tsx';
import { useLiveStore } from '../../live/hooks.ts';
import { reportVisibility, useOnScreen } from '../../live/visibility.ts';
import { LivePlot, MAX_SERIES, type LivePlotHandle } from '../../plot/LivePlot.tsx';
import './plots.css';

export interface PlotsPanelProps {
  robot: RobotDescriptor;
}

interface PlotSpec {
  testid: string;
  title: string;
  unit: string;
  decimals: number;
  pick: (batch: PlotMessage) => number[][];
}

const SPECS: readonly PlotSpec[] = [
  {
    testid: 'plot-angle',
    title: 'Joint angles',
    unit: 'deg',
    decimals: 2,
    pick: (b) => b.joints_deg,
  },
  {
    testid: 'plot-speed',
    title: 'Joint speeds',
    unit: 'deg/s',
    decimals: 2,
    pick: (b) => b.joint_speeds_deg_s,
  },
  {
    testid: 'plot-current',
    title: 'Joint currents (raw controller value, unit not stated)',
    unit: 'raw',
    decimals: 2,
    pick: (b) => b.joint_currents,
  },
  {
    testid: 'plot-temperature',
    title: 'Joint temperatures',
    unit: 'deg C',
    decimals: 1,
    pick: (b) => b.joint_temperatures_c,
  },
];

/** A break in the line is drawn when no sample arrived for this long (seconds). */
const GAP_S = 0.1;

/** Four live plots, one series per joint, fed straight from the plot batches. */
export function PlotsPanel({ robot }: PlotsPanelProps): ReactElement {
  const store = useLiveStore();
  const robotId = robot.id;
  const rootRef = useRef<HTMLDivElement>(null);
  const onScreen = useOnScreen(rootRef);
  const handles = useRef<(LivePlotHandle | null)[]>([null, null, null, null]);
  const wrappers = useRef<(HTMLDivElement | null)[]>([null, null, null, null]);

  const series = useMemo(
    () => robot.joints.slice(0, MAX_SERIES).map((joint) => ({ id: joint.name, label: joint.name })),
    [robot.joints],
  );
  const seriesCount = series.length;

  // Plots are wanted while the panel is on screen and the document is visible.
  useEffect(() => {
    store.setPlotsWanted(`plots:${robotId}`, onScreen);
    return (): void => {
      store.setPlotsWanted(`plots:${robotId}`, false);
    };
  }, [store, robotId, onScreen]);

  useEffect(() => {
    reportVisibility(store, 'plots', onScreen);
    return (): void => {
      reportVisibility(store, 'plots', false);
    };
  }, [store, onScreen]);

  useEffect(() => {
    let samples = 0;
    let gaps = 0;
    let lastEndSeq: number | null = null;
    let wasStale = false;

    const publish = (): void => {
      for (const wrapper of wrappers.current) {
        wrapper?.setAttribute('data-samples', String(samples));
        wrapper?.setAttribute('data-gaps', String(gaps));
      }
    };
    publish();

    const unsubscribeStale = store.subscribe(`stale:${robotId}`, () => {
      if (store.isStale(robotId)) wasStale = true;
    });
    const unsubscribePlot = store.onPlot(robotId, (batch) => {
      // Stale data is not drawn; the plot shows a gap instead (nothing is repeated).
      if (store.isStale(robotId)) {
        wasStale = true;
        return;
      }
      const count = batch.t_ms.length;
      if (count === 0) return;
      const seqBreak = lastEndSeq !== null && batch.first_packet_seq !== lastEndSeq + 1;
      if (samples > 0 && (batch.gap_before || seqBreak || wasStale)) gaps += 1;
      wasStale = false;
      lastEndSeq = batch.first_packet_seq + count - 1;
      const timesS = batch.t_ms.map((t) => t / 1000);
      SPECS.forEach((spec, index) => {
        const rows = spec.pick(batch);
        const columns = Array.from({ length: seriesCount }, (_, j) =>
          rows.map((row) => row[j] ?? Number.NaN),
        );
        handles.current[index]?.appendBatch(timesS, columns);
      });
      samples += count;
      publish();
    });
    return (): void => {
      unsubscribeStale();
      unsubscribePlot();
    };
  }, [store, robotId, seriesCount]);

  return (
    <Panel title="Plots (last 60 s)" className="span-12" data-testid="panel-plots">
      <div className="plots-grid" ref={rootRef}>
        {SPECS.map((spec, index) => (
          <div
            key={spec.testid}
            data-testid={spec.testid}
            data-samples="0"
            data-gaps="0"
            ref={(element) => {
              wrappers.current[index] = element;
            }}
          >
            <LivePlot
              ref={(handle) => {
                handles.current[index] = handle;
              }}
              title={spec.title}
              series={series}
              unit={spec.unit}
              decimals={spec.decimals}
              windowS={60}
              gapS={GAP_S}
              heightPx={170}
            />
          </div>
        ))}
      </div>
    </Panel>
  );
}
