/** The layout and time decisions of the line chart wrapper (`TimeSeriesChart` in `echart.tsx`). */

import { parseBackendDate } from './datetime';

// Room above the plot, in pixels: for the y axis name, which ECharts writes
// above the end of the axis (12px high, ending 15px over the plot), and for
// one line of legend above that.
const BARE_TOP = 16;
const AXIS_NAME_ROOM = 32;
const LEGEND_ROW = 24;

/** Whether the chart has a legend: only with several series. */
export function hasLegend(seriesCount: number): boolean {
  return seriesCount > 1;
}

/**
 * Space above the plot in pixels. The legend sits on the top edge and the y
 * axis name under it, each on a line of its own: on one line the name is
 * written over the first legend entry, and in less room the edge of the chart
 * cuts the name off. With the download buttons on the top right, a chart with
 * no legend or name still keeps one button row free, so a peak at the end of
 * the line is not hidden under them.
 */
export function lineChartTop(seriesCount: number, yAxisName?: string, hasButtons = false): number {
  if (!hasLegend(seriesCount)) return yAxisName || hasButtons ? AXIS_NAME_ROOM : BARE_TOP;
  return yAxisName ? LEGEND_ROW + AXIS_NAME_ROOM : AXIS_NAME_ROOM;
}

// Used until the buttons on the top right have been measured (and where
// nothing can be measured): the width of the PNG, CSV and Stats buttons.
const DOWNLOAD_BUTTON_ROOM = 140;
// Air between the legend and the buttons.
const BUTTON_GAP = 4;

/**
 * The legend's right padding in pixels. With the PNG button on the top right
 * the legend ends before it, so the button never covers the legend's page
 * arrows or its last entry. `measuredWidth` is the buttons' real width when
 * known, so a restyled or wider button still gets its room. (A `right` margin
 * does not narrow a scroll legend that also has `left`; padding does.)
 */
export function legendRight(hasDownloadButton: boolean, measuredWidth = 0): number {
  if (!hasDownloadButton) return 0;
  return measuredWidth > 0 ? Math.ceil(measuredWidth) + BUTTON_GAP : DOWNLOAD_BUTTON_ROOM;
}

// Used until the Reset zoom button has been measured: its usual width.
const RESET_ZOOM_ROOM = 84;

/**
 * Room in pixels the legend leaves for the Reset zoom button while a chart is
 * zoomed: 0 when it is not shown, its measured width plus a gap once known.
 */
export function resetZoomRoom(shown: boolean, measuredWidth = 0): number {
  if (!shown) return 0;
  return measuredWidth > 0 ? Math.ceil(measuredWidth) + BUTTON_GAP : RESET_ZOOM_ROOM;
}

/** Whether a line shows a symbol at its samples: only a lone one, which draws no line. */
export function showsSymbols(samples: readonly unknown[]): boolean {
  return samples.length === 1;
}

/**
 * A backend time as the time axis takes it: milliseconds since the epoch.
 * The backend's times are UTC, many with no zone (`2026-01-01 12:00:00`), and
 * ECharts reads text with no zone as the viewer's local time, which moved
 * every such sample by the viewer's UTC offset. A bare day stays that
 * calendar day, and text that is not a time is passed on as it is.
 */
export function chartTime(time: string): number | string {
  return parseBackendDate(time)?.getTime() ?? time;
}

/**
 * The points of one line as ECharts takes them. Without `gaps` the points
 * are passed on in their own order. With `gaps` (times at which nothing was
 * read) each one is a point with no value, placed in time order among the
 * values, so the line breaks there instead of bridging it.
 */
export function linePoints(
  data: readonly { time: string; value: number }[],
  gaps?: readonly string[],
): [number | string, number | null][] {
  const points: [number | string, number | null][] = data.map((p) => [chartTime(p.time), p.value]);
  if (!gaps?.length) return points;
  for (const time of gaps) points.push([chartTime(time), null]);
  return points.sort((a, b) => Number(a[0]) - Number(b[0]));
}

/** Rough printed width (px) of a 9px mark label. */
function markLabelWidth(text: string): number {
  return text.length * 5.5 + 6;
}

// Canvas past each end of the plot that a label may run into: the y axis
// labels on the left, the grid's right margin on the right.
const MARK_LEFT_SPILL = 40;
const MARK_RIGHT_SPILL = 16;

/**
 * How a mark's label sits on its line: centred, unless that would cut it off at
 * the edge of the chart (an alert just raised is at the right end), where it
 * ends or starts at the line instead. Arguments as for `markLabels`.
 */
export function markAlign(
  time: number | string,
  text: string,
  from: number,
  to: number,
  plotPx: number,
): 'left' | 'center' | 'right' {
  if (typeof time !== 'number' || !(to > from) || !(plotPx > 0) || time < from || time > to) return 'center';
  const x = ((time - from) / (to - from)) * plotPx;
  const half = markLabelWidth(text) / 2;
  if (plotPx - x + MARK_RIGHT_SPILL < half) return 'right';
  return x + MARK_LEFT_SPILL < half ? 'left' : 'center';
}

/**
 * The text to print for each mark (same order as `marks`; '' prints nothing).
 * A mark whose label would touch the last printed one (widths from the text
 * length, placed as `markAlign` says) prints nothing
 * and is counted on that one ("Raised cpu (critical) +2"); its line still
 * draws. `from`/`to` is the time shown (the zoomed range when zoomed, so
 * zooming in spreads a run and prints each title) and `plotPx` the plot's
 * pixel width. A mark outside the range is left alone.
 */
export function markLabels(
  marks: readonly { time: number | string; title: string }[],
  from: number,
  to: number,
  plotPx: number,
): string[] {
  const labels = marks.map((m) => m.title);
  if (!(to > from) || !(plotPx > 0)) return labels;
  const msPerPx = (to - from) / plotPx;
  const order = marks
    .map((m, i) => ({ i, t: typeof m.time === 'number' ? m.time : NaN }))
    .filter((m) => m.t >= from && m.t <= to)
    .sort((a, b) => a.t - b.t);
  // Where a label starts and ends, in pixels from the left of the plot.
  const span = (time: number, text: string) => {
    const width = markLabelWidth(text);
    const align = markAlign(time, text, from, to, plotPx);
    const before = align === 'left' ? 0 : align === 'right' ? width : width / 2;
    const start = (time - from) / msPerPx - before;
    return { start, end: start + width };
  };
  let head = -1;
  let count = 0;
  const close = () => {
    if (head >= 0 && count > 0) labels[order[head].i] += ` +${count}`;
  };
  for (let k = 0; k < order.length; k++) {
    const title = labels[order[k].i];
    if (head >= 0) {
      const prev = labels[order[head].i] + (count > 0 ? ` +${count + 1}` : ' +1');
      if (title && labels[order[head].i] && span(order[k].t, title).start < span(order[head].t, prev).end) {
        labels[order[k].i] = '';
        count++;
        continue;
      }
    }
    close();
    head = k;
    count = 0;
  }
  close();
  return labels;
}
