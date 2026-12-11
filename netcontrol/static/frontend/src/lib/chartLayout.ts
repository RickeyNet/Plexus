/** The layout decisions of the line chart wrapper (`TimeSeriesChart` in `echart.tsx`). */

/**
 * Space above the plot in pixels: more with several series, and with a y axis
 * name. ECharts writes the name above the end of the axis, so in less room the
 * edge of the chart cuts it off.
 */
export function lineChartTop(seriesCount: number, yAxisName?: string): number {
  return seriesCount > 1 || yAxisName ? 32 : 16;
}

/** Whether a line shows a symbol at its samples: only a lone one, which draws no line. */
export function showsSymbols(samples: readonly unknown[]): boolean {
  return samples.length === 1;
}
