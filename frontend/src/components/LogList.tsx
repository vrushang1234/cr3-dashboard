import { useLayoutEffect, useRef, useState, type ReactElement } from 'react';
import { visibleRows } from '../lib/virtualRows.ts';
import { formatClock } from '../lib/format.ts';
import { StatusIcon, type StatusLevel } from './icons.tsx';
import './LogList.css';

export type LogLevel = 'command' | 'reply' | 'info' | 'warning' | 'error';

export interface LogEntry {
  /** Unique and increasing; used as the React key and to count unseen entries. */
  seq: number;
  /** Wall-clock time of the entry, Unix ms. */
  timeMs: number;
  level: LogLevel;
  text: string;
  /** Extra attributes for the entry's row, for example `data-testid` and `data-seq`. */
  attributes?: Readonly<Record<`data-${string}`, string>>;
}

export interface LogListProps {
  entries: readonly LogEntry[];
  label: string;
  heightPx?: number;
  rowHeightPx?: number;
}

const LEVEL_WORD: Record<LogLevel, string> = {
  command: 'CMD',
  reply: 'RPL',
  info: 'INF',
  warning: 'WRN',
  error: 'ERR',
};

const LEVEL_STATUS: Partial<Record<LogLevel, StatusLevel>> = {
  warning: 'warning',
  error: 'critical',
};

/**
 * A virtualised list of timestamped entries. It stays pinned to the newest entry unless the
 * user scrolls up; then it holds position and offers a button to jump back to the newest.
 */
export function LogList({
  entries,
  label,
  heightPx = 240,
  rowHeightPx = 22,
}: LogListProps): ReactElement {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [pinned, setPinned] = useState(true);
  const [seenSeq, setSeenSeq] = useState(-Infinity);
  const programmatic = useRef(false);

  const total = entries.length * rowHeightPx;
  const newestSeq = entries.at(-1)?.seq ?? -Infinity;

  // While pinned, follow the newest entry after every change.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el === null || !pinned) return;
    const target = Math.max(0, total - el.clientHeight);
    if (Math.abs(el.scrollTop - target) > 0.5) {
      programmatic.current = true;
      el.scrollTop = target;
    }
    setScrollTop(el.scrollTop);
    setSeenSeq(newestSeq);
  }, [pinned, total, newestSeq]);

  const win = visibleRows(entries.length, rowHeightPx, scrollTop, heightPx);
  const unseen = pinned ? 0 : entries.filter((e) => e.seq > seenSeq).length;

  return (
    <div className="loglist" style={{ height: `${String(heightPx)}px` }}>
      <div
        ref={scrollRef}
        className="loglist__scroll"
        role="log"
        aria-label={label}
        aria-live="off"
        tabIndex={0}
        onScroll={(e) => {
          const el = e.currentTarget;
          setScrollTop(el.scrollTop);
          if (programmatic.current) {
            programmatic.current = false;
            return;
          }
          const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - rowHeightPx / 2;
          setPinned(atBottom);
        }}
      >
        <div style={{ height: `${String(total)}px`, position: 'relative' }}>
          <ol
            className="loglist__rows"
            style={{ transform: `translateY(${String(win.padTopPx)}px)` }}
          >
            {entries.slice(win.first, win.last).map((e) => {
              const status = LEVEL_STATUS[e.level];
              return (
                <li
                  key={e.seq}
                  className={`loglist__row loglist__row--${e.level}`}
                  style={{ height: `${String(rowHeightPx)}px` }}
                  {...e.attributes}
                >
                  <time className="loglist__time" dateTime={new Date(e.timeMs).toISOString()}>
                    {formatClock(e.timeMs)}
                  </time>
                  <span className="loglist__level">
                    {status !== undefined && <StatusIcon status={status} size={12} />}
                    {LEVEL_WORD[e.level]}
                  </span>
                  <span className="loglist__text">{e.text}</span>
                </li>
              );
            })}
          </ol>
        </div>
      </div>
      {!pinned && (
        <button
          type="button"
          data-press-free=""
          className="loglist__jump"
          onClick={() => {
            setPinned(true);
          }}
        >
          Jump to newest{unseen > 0 ? ` (${String(unseen)} new)` : ''}
        </button>
      )}
    </div>
  );
}
