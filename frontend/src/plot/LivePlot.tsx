import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type ReactElement,
  type Ref,
} from 'react';
import { TimeSeriesRing } from '../lib/ringBuffer.ts';
import { formatFixed } from '../lib/format.ts';
import { cssVar, watchThemeChanges } from '../design/theme.ts';
import { DataTable, type DataColumn } from '../components/DataTable.tsx';
import { Button } from '../components/controls.tsx';
import { decimalsForStep, niceAxis } from './ticks.ts';
import './LivePlot.css';

/** The plot palette has six validated slots; more series need a second plot. */
export const MAX_SERIES = 6;

export interface PlotSeries {
  id: string;
  label: string;
}

export interface LivePlotStats {
  /** Samples currently held per series. */
  samples: number[];
  /** Samples refused (time went backwards) per series. */
  dropped: number[];
  /** Frames drawn since mount. */
  draws: number;
  /** Ring-buffer capacity per series. */
  capacity: number;
}

export interface LivePlotHandle {
  /** Appends one sample to one series. Time in seconds on any steadily increasing clock. */
  append: (seriesIndex: number, tS: number, value: number) => void;
  /** Appends samples for every series at shared times: values[series][i] belongs to timesS[i]. */
  appendBatch: (timesS: ArrayLike<number>, values: readonly ArrayLike<number>[]) => void;
  clear: () => void;
  stats: () => LivePlotStats;
}

export interface LivePlotProps {
  /** Names the plot for assistive technology and captions its table view. */
  title: string;
  series: readonly PlotSeries[];
  /** Unit of the single y-axis, for example "deg". */
  unit: string;
  decimals?: number;
  /** Width of the sliding window. Default 60 s. */
  windowS?: number;
  /** Highest sample rate per series that the buffers are sized for. Default 125 Hz. */
  maxRateHz?: number;
  /** Fixed y range; otherwise the axis fits the visible data. */
  yRange?: readonly [number, number];
  heightPx?: number;
  /** A gap in the data longer than this breaks the line instead of bridging it. */
  gapS?: number;
  ref?: Ref<LivePlotHandle>;
}

const MARGIN = { left: 52, right: 10, top: 10, bottom: 22 };
const MIN_FRAME_MS = 33; // draw at most ~30 times a second

interface Colours {
  surface: string;
  grid: string;
  axis: string;
  tick: string;
  crosshair: string;
  series: string[];
}

interface TableRow {
  i: number;
  t: number;
  values: (number | null)[];
}

/**
 * A streaming line plot with one y-axis. Samples go into fixed-size ring buffers through the
 * imperative handle; React does not re-render per sample. Drawing happens on animation frames,
 * only when something changed, at most ~30 frames a second, decimated to min/max per pixel
 * column so the cost does not grow with the sample rate.
 */
export function LivePlot({
  title,
  series,
  unit,
  decimals = 2,
  windowS = 60,
  maxRateHz = 125,
  yRange,
  heightPx = 200,
  gapS = 0.5,
  ref,
}: LivePlotProps): ReactElement {
  if (series.length < 1 || series.length > MAX_SERIES) {
    throw new RangeError(
      `LivePlot takes 1..${String(MAX_SERIES)} series, got ${String(series.length)}`,
    );
  }
  const capacity = Math.ceil(windowS * maxRateHz * 1.1) + 16;
  const seriesCount = series.length;
  // One ring per series, allocated once; new ones only if the series count or capacity changes.
  const buffers = useMemo(
    () => ({ rings: Array.from({ length: seriesCount }, () => new TimeSeriesRing(capacity)) }),
    [seriesCount, capacity],
  );

  const [hidden, setHidden] = useState<ReadonlySet<number>>(() => new Set());
  const [view, setView] = useState<'chart' | 'table'>('chart');
  const [table, setTable] = useState<TableRow[]>([]);

  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const tipRef = useRef<HTMLDivElement>(null);
  const state = useRef<{
    raf: number;
    lastDraw: number;
    draws: number;
    hoverX: number | null;
    colours: Colours | null;
    hidden: ReadonlySet<number>;
    cssW: number;
    cssH: number;
  }>({
    raf: 0,
    lastDraw: -Infinity,
    draws: 0,
    hoverX: null,
    colours: null,
    hidden: new Set<number>(),
    cssW: 0,
    cssH: 0,
  });

  const draw = useCallback((): void => {
    const s = state.current;
    const canvas = canvasRef.current;
    const bufs = buffers.rings;
    if (canvas === null) return;
    const ctx = canvas.getContext('2d');
    if (ctx === null || s.cssW <= 0 || s.cssH <= 0) return;
    s.colours ??= readColours(canvas, series.length);
    const c = s.colours;
    const dpr = window.devicePixelRatio || 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = c.surface;
    ctx.fillRect(0, 0, s.cssW, s.cssH);

    const plotW = s.cssW - MARGIN.left - MARGIN.right;
    const plotH = s.cssH - MARGIN.top - MARGIN.bottom;
    if (plotW <= 4 || plotH <= 4) return;

    let now = -Infinity;
    for (const b of bufs) {
      const last = b.times.last();
      if (last !== undefined && last > now) now = last;
    }
    const hasData = Number.isFinite(now);
    const t0 = hasData ? now - windowS : 0;

    // y range: fixed, or fitted to the visible samples of the visible series
    let lo = Infinity;
    let hi = -Infinity;
    if (yRange !== undefined) {
      [lo, hi] = yRange;
    } else if (hasData) {
      bufs.forEach((b, k) => {
        if (s.hidden.has(k)) return;
        for (let i = b.lowerBound(t0); i < b.length; i++) {
          const v = b.values.get(i);
          if (v < lo) lo = v;
          if (v > hi) hi = v;
        }
      });
    }
    const axis = niceAxis(lo, hi, Math.max(2, Math.round(plotH / 40)));
    const yOf = (v: number): number =>
      MARGIN.top + plotH - ((v - axis.min) / (axis.max - axis.min)) * plotH;
    const xOf = (t: number): number => MARGIN.left + ((t - t0) / windowS) * plotW;

    // grid and y ticks
    ctx.lineWidth = 1;
    ctx.font = '12px system-ui, sans-serif';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'right';
    const yDec = decimalsForStep(axis.step);
    for (const v of axis.ticks) {
      const y = Math.round(yOf(v)) + 0.5;
      ctx.strokeStyle = c.grid;
      ctx.beginPath();
      ctx.moveTo(MARGIN.left, y);
      ctx.lineTo(MARGIN.left + plotW, y);
      ctx.stroke();
      ctx.fillStyle = c.tick;
      ctx.fillText(formatFixed(v, yDec), MARGIN.left - 6, y);
    }
    // x ticks: seconds before the newest sample
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    const xStep = windowS >= 30 ? 10 : windowS >= 10 ? 5 : 1;
    for (let ago = 0; ago <= windowS + 1e-9; ago += xStep) {
      const x = Math.round(MARGIN.left + plotW - (ago / windowS) * plotW) + 0.5;
      ctx.strokeStyle = c.grid;
      ctx.beginPath();
      ctx.moveTo(x, MARGIN.top);
      ctx.lineTo(x, MARGIN.top + plotH);
      ctx.stroke();
      ctx.fillStyle = c.tick;
      // The newest tick sits at the right edge: right-align it so it is never clipped.
      ctx.textAlign = ago === 0 ? 'right' : 'center';
      ctx.fillText(ago === 0 ? 'now' : `${formatFixed(-ago, 0)} s`, x, MARGIN.top + plotH + 5);
    }
    // axes
    ctx.strokeStyle = c.axis;
    ctx.beginPath();
    ctx.moveTo(MARGIN.left + 0.5, MARGIN.top);
    ctx.lineTo(MARGIN.left + 0.5, MARGIN.top + plotH);
    ctx.lineTo(MARGIN.left + plotW, MARGIN.top + plotH + 0.5);
    ctx.stroke();

    // series, clipped to the plot area
    ctx.save();
    ctx.beginPath();
    ctx.rect(MARGIN.left, MARGIN.top, plotW, plotH);
    ctx.clip();
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    if (hasData) {
      bufs.forEach((b, k) => {
        if (s.hidden.has(k)) return;
        ctx.strokeStyle = c.series[k] ?? c.axis;
        drawDecimated(ctx, b, b.lowerBound(t0), xOf, yOf, gapS);
      });
    }
    ctx.restore();

    // crosshair and tooltip
    const tip = tipRef.current;
    if (s.hoverX !== null && hasData && tip !== null) {
      const tHover = t0 + ((s.hoverX - MARGIN.left) / plotW) * windowS;
      const ref = bufs.findIndex((b, k) => !s.hidden.has(k) && b.length > 0);
      const refBuf = ref >= 0 ? bufs[ref] : undefined;
      if (refBuf !== undefined) {
        const idx = refBuf.nearest(tHover);
        const tSnap = refBuf.times.get(idx);
        const x = Math.round(xOf(tSnap)) + 0.5;
        ctx.strokeStyle = c.crosshair;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, MARGIN.top);
        ctx.lineTo(x, MARGIN.top + plotH);
        ctx.stroke();
        const rows = bufs.map((b, k) => {
          if (s.hidden.has(k) || b.length === 0) return null;
          const j = b.nearest(tSnap);
          return { k, value: b.values.get(j) };
        });
        fillTooltip(tip, tSnap - now, rows, series, c, unit, decimals);
        const tipW = tip.offsetWidth;
        const left = x + 12 + tipW > s.cssW ? x - 12 - tipW : x + 12;
        tip.style.transform = `translate(${String(Math.max(0, left))}px, ${String(MARGIN.top)}px)`;
        tip.hidden = false;
      } else {
        tip.hidden = true;
      }
    } else if (tip !== null) {
      tip.hidden = true;
    }
    s.draws++;
  }, [buffers, series, windowS, yRange, gapS, unit, decimals]);

  const requestDraw = useCallback((): void => {
    const s = state.current;
    if (s.raf !== 0) return;
    const frame = (ts: number): void => {
      s.raf = 0;
      if (ts - s.lastDraw < MIN_FRAME_MS) {
        s.raf = requestAnimationFrame(frame);
        return;
      }
      s.lastDraw = ts;
      draw();
    };
    s.raf = requestAnimationFrame(frame);
  }, [draw]);

  useImperativeHandle(
    ref,
    (): LivePlotHandle => ({
      append(seriesIndex, tS, value) {
        const b = buffers.rings[seriesIndex];
        if (b === undefined) throw new RangeError(`no series ${String(seriesIndex)}`);
        b.push(tS, value);
        requestDraw();
      },
      appendBatch(timesS, values) {
        const bufs = buffers.rings;
        if (values.length !== bufs.length) {
          throw new RangeError(
            `appendBatch: ${String(values.length)} value arrays for ${String(bufs.length)} series`,
          );
        }
        for (let i = 0; i < timesS.length; i++) {
          const t = timesS[i] as number;
          for (let k = 0; k < bufs.length; k++) {
            (bufs[k] as TimeSeriesRing).push(t, (values[k] as ArrayLike<number>)[i] as number);
          }
        }
        requestDraw();
      },
      clear() {
        for (const b of buffers.rings) b.clear();
        requestDraw();
      },
      stats() {
        const bufs = buffers.rings;
        return {
          samples: bufs.map((b) => b.length),
          dropped: bufs.map((b) => b.dropped),
          draws: state.current.draws,
          capacity,
        };
      },
    }),
    [buffers, requestDraw, capacity],
  );

  // Size the canvas to its box and the device pixel ratio.
  useEffect(() => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (wrap === null || canvas === null) return undefined;
    const resize = (): void => {
      const r = wrap.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      state.current.cssW = r.width;
      state.current.cssH = r.height;
      canvas.width = Math.max(1, Math.round(r.width * dpr));
      canvas.height = Math.max(1, Math.round(r.height * dpr));
      draw(); // immediately, so a resize never shows a stretched frame
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(wrap);
    return () => {
      ro.disconnect();
    };
  }, [draw, view]);

  // Theme changes: re-read colours.
  useEffect(
    () =>
      watchThemeChanges(() => {
        state.current.colours = null;
        requestDraw();
      }),
    [requestDraw],
  );

  // Hidden series affect drawing; keep the draw state in step and redraw.
  useEffect(() => {
    state.current.hidden = hidden;
    requestDraw();
  }, [hidden, requestDraw]);

  useEffect(() => {
    const s = state.current;
    return () => {
      if (s.raf !== 0) cancelAnimationFrame(s.raf);
      s.raf = 0;
    };
  }, []);

  const snapshotTable = useCallback((): void => {
    const bufs = buffers.rings;
    let now = -Infinity;
    for (const b of bufs) now = Math.max(now, b.times.last() ?? -Infinity);
    const refIdx = bufs.findIndex((b, k) => !hidden.has(k) && b.length > 0);
    const refBuf = bufs[refIdx];
    if (refBuf === undefined || !Number.isFinite(now)) {
      setTable([]);
      return;
    }
    const rows: TableRow[] = [];
    for (let i = refBuf.lowerBound(now - windowS); i < refBuf.length; i++) {
      const t = refBuf.times.get(i);
      rows.push({
        i,
        t: t - now,
        values: bufs.map((b, k) => {
          if (hidden.has(k) || b.length === 0) return null;
          return b.values.get(b.nearest(t));
        }),
      });
    }
    setTable(rows);
  }, [buffers, hidden, windowS]);

  const columns: DataColumn<TableRow>[] = [
    {
      key: 't',
      header: 'Time (s)',
      align: 'right',
      width: '7em',
      render: (r) => formatFixed(r.t, 3),
    },
    ...series.flatMap((sr, k): DataColumn<TableRow>[] =>
      hidden.has(k)
        ? []
        : [
            {
              key: sr.id,
              header: `${sr.label} (${unit})`,
              align: 'right',
              render: (r) => {
                const v = r.values[k];
                return v === null || v === undefined ? '—' : formatFixed(v, decimals);
              },
            },
          ],
    ),
  ];

  return (
    <figure className="liveplot" aria-label={title}>
      <div className="liveplot__title">{title}</div>
      <div className="liveplot__bar">
        {series.length >= 2 ? (
          <ul className="liveplot__legend" aria-label={`${title} series`}>
            {series.map((sr, k) => (
              <li key={sr.id}>
                <button
                  type="button"
                  data-press-free=""
                  className="liveplot__legend-item"
                  aria-pressed={!hidden.has(k)}
                  onClick={() => {
                    setHidden((prev) => {
                      const next = new Set(prev);
                      if (next.has(k)) next.delete(k);
                      else next.add(k);
                      return next;
                    });
                  }}
                >
                  <span
                    className="liveplot__key"
                    style={{ background: `var(--series-${String(k + 1)})` }}
                    aria-hidden="true"
                  />
                  {sr.label}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <span className="liveplot__single">{series[0]?.label}</span>
        )}
        <span className="liveplot__unit">{unit}</span>
        <Button
          size="sm"
          variant="ghost"
          data-press-free=""
          aria-pressed={view === 'table'}
          onClick={() => {
            if (view === 'chart') snapshotTable();
            setView(view === 'chart' ? 'table' : 'chart');
          }}
        >
          {view === 'chart' ? 'Table view' : 'Chart view'}
        </Button>
        {view === 'table' && (
          <Button size="sm" variant="ghost" data-press-free="" onClick={snapshotTable}>
            Refresh
          </Button>
        )}
      </div>
      {view === 'chart' ? (
        <div
          ref={wrapRef}
          className="liveplot__canvas-wrap"
          style={{ height: `${String(heightPx)}px` }}
          onPointerMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            state.current.hoverX = e.clientX - r.left;
            requestDraw();
          }}
          onPointerLeave={() => {
            state.current.hoverX = null;
            requestDraw();
          }}
        >
          <canvas
            ref={canvasRef}
            className="liveplot__canvas"
            role="img"
            aria-label={`${title}, last ${String(windowS)} seconds. Use Table view for values.`}
          />
          <div ref={tipRef} className="liveplot__tip" hidden />
        </div>
      ) : (
        <DataTable
          caption={`${title}: visible window, snapshot`}
          columns={columns}
          rows={table}
          rowKey={(r) => r.i}
          maxHeightPx={heightPx}
          hideCaption
          emptyText="No samples in the window"
        />
      )}
    </figure>
  );
}

function readColours(el: Element, n: number): Colours {
  const series: string[] = [];
  for (let k = 1; k <= n; k++) series.push(cssVar(el, `--series-${String(k)}`));
  return {
    surface: cssVar(el, '--color-surface'),
    grid: cssVar(el, '--color-grid'),
    axis: cssVar(el, '--color-axis'),
    tick: cssVar(el, '--color-text-muted'),
    crosshair: cssVar(el, '--color-text-secondary'),
    series,
  };
}

/** Draws samples from index `start` on, one min/max column per CSS pixel. */
function drawDecimated(
  ctx: CanvasRenderingContext2D,
  b: TimeSeriesRing,
  start: number,
  xOf: (t: number) => number,
  yOf: (v: number) => number,
  gapS: number,
): void {
  const n = b.length;
  if (start >= n) return;
  ctx.beginPath();
  let col = Number.NaN;
  let first = 0;
  let last = 0;
  let min = 0;
  let max = 0;
  let prevT = Number.NaN;
  let penDown = false;
  const flush = (): void => {
    if (Number.isNaN(col)) return;
    const x = col + 0.5;
    if (!penDown) {
      ctx.moveTo(x, yOf(first));
      penDown = true;
    } else {
      ctx.lineTo(x, yOf(first));
    }
    if (min !== max) {
      ctx.lineTo(x, yOf(min));
      ctx.lineTo(x, yOf(max));
    }
    ctx.lineTo(x, yOf(last));
  };
  for (let i = start; i < n; i++) {
    const t = b.times.get(i);
    const v = b.values.get(i);
    if (!Number.isNaN(prevT) && t - prevT > gapS) {
      flush();
      col = Number.NaN;
      penDown = false;
    }
    prevT = t;
    const c = Math.floor(xOf(t));
    if (c !== col) {
      flush();
      col = c;
      first = v;
      min = v;
      max = v;
    } else {
      if (v < min) min = v;
      if (v > max) max = v;
    }
    last = v;
  }
  flush();
  ctx.stroke();
}

function fillTooltip(
  tip: HTMLDivElement,
  agoS: number,
  rows: ({ k: number; value: number } | null)[],
  series: readonly PlotSeries[],
  c: Colours,
  unit: string,
  decimals: number,
): void {
  // Built with DOM APIs and textContent: labels are data, never markup.
  const frag = document.createDocumentFragment();
  const head = document.createElement('div');
  head.className = 'liveplot__tip-time';
  head.textContent = agoS > -0.0005 ? 'now' : `${formatFixed(agoS, 3)} s`;
  frag.append(head);
  for (const r of rows) {
    if (r === null) continue;
    const row = document.createElement('div');
    row.className = 'liveplot__tip-row';
    const key = document.createElement('span');
    key.className = 'liveplot__key';
    key.style.background = c.series[r.k] ?? c.axis;
    const val = document.createElement('strong');
    val.textContent = `${formatFixed(r.value, decimals)} ${unit}`;
    const name = document.createElement('span');
    name.className = 'liveplot__tip-name';
    name.textContent = series[r.k]?.label ?? '';
    row.append(key, val, name);
    frag.append(row);
  }
  tip.replaceChildren(frag);
}
