/** Which rows of a fixed-row-height list are visible, with some overscan. Pure. */
export interface RowWindow {
  first: number; // inclusive
  last: number; // exclusive
  padTopPx: number;
  padBottomPx: number;
}

export function visibleRows(
  rowCount: number,
  rowHeightPx: number,
  scrollTopPx: number,
  viewportPx: number,
  overscan = 8,
): RowWindow {
  if (rowCount <= 0 || rowHeightPx <= 0) {
    return { first: 0, last: 0, padTopPx: 0, padBottomPx: 0 };
  }
  const first = Math.max(0, Math.floor(scrollTopPx / rowHeightPx) - overscan);
  const visible = Math.ceil(Math.max(viewportPx, rowHeightPx) / rowHeightPx);
  const last = Math.min(rowCount, first + visible + 2 * overscan);
  return {
    first,
    last,
    padTopPx: first * rowHeightPx,
    padBottomPx: (rowCount - last) * rowHeightPx,
  };
}
