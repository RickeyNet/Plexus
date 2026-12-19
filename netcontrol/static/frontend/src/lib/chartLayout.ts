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
