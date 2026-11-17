import { useState, type ReactElement, type ReactNode } from 'react';
import { visibleRows } from '../lib/virtualRows.ts';
import './DataTable.css';

export interface DataColumn<Row> {
  key: string;
  header: string;
  /** Cell content. Numbers should already be formatted with fixed decimals. */
  render: (row: Row) => ReactNode;
  align?: 'left' | 'right';
  /** CSS width, for example "6em". */
  width?: string;
}

export interface DataTableProps<Row> {
  caption: string;
  columns: readonly DataColumn<Row>[];
  rows: readonly Row[];
  rowKey: (row: Row, index: number) => string | number;
  /** Height of the scrolling area. The header stays in view while the body scrolls. */
  maxHeightPx?: number;
  /** Fixed row height; rows are virtualised when there are more than `virtualiseAbove`. */
  rowHeightPx?: number;
  virtualiseAbove?: number;
  hideCaption?: boolean;
  emptyText?: string;
  /** Extra attributes for a row, for example `data-testid` (used by tests and by styling). */
  rowAttributes?: (row: Row) => Readonly<Record<`data-${string}`, string>>;
}

/** A dense table with a sticky header. Large tables only render the rows in view. */
export function DataTable<Row>({
  caption,
  columns,
  rows,
  rowKey,
  maxHeightPx = 320,
  rowHeightPx = 24,
  virtualiseAbove = 200,
  hideCaption = false,
  emptyText = 'No rows',
  rowAttributes,
}: DataTableProps<Row>): ReactElement {
  const [scrollTop, setScrollTop] = useState(0);
  const virtual = rows.length > virtualiseAbove;
  const win = virtual
    ? visibleRows(rows.length, rowHeightPx, scrollTop, maxHeightPx)
    : { first: 0, last: rows.length, padTopPx: 0, padBottomPx: 0 };
  const shown = rows.slice(win.first, win.last);
  return (
    <div
      className="datatable"
      style={{ maxHeight: `${String(maxHeightPx)}px` }}
      tabIndex={0}
      role="region"
      aria-label={caption}
      onScroll={
        virtual
          ? (e) => {
              setScrollTop(e.currentTarget.scrollTop);
            }
          : undefined
      }
    >
      <table className="datatable__table" aria-rowcount={rows.length + 1}>
        <caption className={hideCaption ? 'visually-hidden' : 'datatable__caption'}>
          {caption}
        </caption>
        <colgroup>
          {columns.map((c) => (
            <col key={c.key} style={c.width !== undefined ? { width: c.width } : undefined} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key} scope="col" className={c.align === 'right' ? 'is-right' : undefined}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {win.padTopPx > 0 && (
            <tr aria-hidden="true" style={{ height: `${String(win.padTopPx)}px` }} />
          )}
          {shown.map((row, i) => (
            <tr
              key={rowKey(row, win.first + i)}
              aria-rowindex={win.first + i + 2}
              style={virtual ? { height: `${String(rowHeightPx)}px` } : undefined}
              {...rowAttributes?.(row)}
            >
              {columns.map((c) => (
                <td key={c.key} className={c.align === 'right' ? 'is-right' : undefined}>
                  {c.render(row)}
                </td>
              ))}
            </tr>
          ))}
          {win.padBottomPx > 0 && (
            <tr aria-hidden="true" style={{ height: `${String(win.padBottomPx)}px` }} />
          )}
          {rows.length === 0 && (
            <tr>
              <td className="datatable__empty" colSpan={columns.length}>
                {emptyText}
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
