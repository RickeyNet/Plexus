import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { downloadChartCsv } from './chartCsv';
import { chartDownloadName } from './chartName';
import { downloadChartPng } from './chartImage';
import { chartTooltipFormatter, formatBpsTick, formatBpsValue } from './chartFormat';
import { chartStats, formatStat } from './chartStats';
import { setCursorGroup } from './chartSync';
import { ZOOM_TOOLBOX, keepZoom, outerRange, zoomComponent, zoomRangeFrom, type ZoomRange } from './chartZoom';
import { chartTime, hasLegend, linePoints, markAlign, markLabels, legendRight, resetZoomRoom, lineChartTop, showsSymbols } from './chartLayout';
import { maxOf, minOf } from './extent';
import { EVENT_CATEGORY_COLORS, SERIES_COLORS, resolveThemeVars, useThemeName } from './themeColors';
import { useEChart } from './useEChart';

export interface TimeSeriesPoint {
  time: string;
  value: number;
}

export interface TimeSeries {
  name: string;
  data: TimeSeriesPoint[];
  color?: string;
  /** Times at which nothing was read: the line breaks there instead of bridging them. */
  gaps?: string[];
  /** Dashed line, for projected or estimated values. */
  dashed?: boolean;
  /** Overrides the chart's `area` for this series. */
  area?: boolean;
  /** `second` plots the series on the chart's second value axis (`secondAxis`). */
  axis?: 'second';
  /** The times were moved forward from an earlier period (Compare with previous). */
  shifted?: boolean;
}

/** A second value axis, on the right, for series measured in another unit. */
export interface SecondAxis {
  name: string;
  /** Suffix of its tooltip values ("%", " ms"); `bps` formats a rate. */
  unit?: string;
}

/** A horizontal reference line at one y value (a capacity threshold, an SLA target). */
export interface ChartThreshold {
  value: number;
  label?: string;
}

/**
 * A shaded range of values over a span of time: the normal band learned
 * for a metric (`lib/baselineBand.ts`). Times are epoch ms.
 */
export interface ChartBand {
  start: number;
  end: number;
  lower: number;
  upper: number;
}

export interface ChartAnnotation {
  timestamp: string;
  category?: string;
  title?: string;
  action?: string;
}

const ANNOTATION_COLORS: Record<string, string> = EVENT_CATEGORY_COLORS;

interface TimeSeriesChartProps {
  series: TimeSeries[];
  area?: boolean;
  yAxisName?: string;
  /** Suffix of each tooltip value ("%", " ms"). */
  unit?: string;
  yMin?: number;
  yMax?: number;
  height?: number | string;
  annotations?: ChartAnnotation[];
  threshold?: ChartThreshold;
  /** Shaded value ranges drawn behind the first series (a learned normal band). */
  band?: readonly ChartBand[];
  /**
   * Formats the value axis ticks and the tooltip values ("1.2 GB"), in place
   * of the bps/number formatting and `unit`. Pass a stable (module-level)
   * function: a new one each render re-applies the chart option.
   */
  valueFormatter?: (value: number) => string;
  /** Axis for the series marked `axis: 'second'`. */
  secondAxis?: SecondAxis;
  /** Charts with the same group show one hover cursor and tooltip together. */
  syncGroup?: string;
  /** Fixed ends of the time axis (ms), so charts of one group line up. */
  timeWindow?: readonly [number, number];
  /** File name stem of the PNG the chart's download button saves ("cpu-edge-sw1"). */
  downloadName?: string;
  /** Hides the download button, for a chart too small to carry one. */
  noDownload?: boolean;
}

// Pixel height when the caller passes none. A string such as '100%' lets the
// chart fill a container that has its own height (custom dashboard panels).
const DEFAULT_HEIGHT = 240;

// Options are written with theme tokens and resolved to concrete colors by
// resolveThemeVars() just before setOption: the canvas renderer ignores a
// color it cannot parse, and it cannot parse var(). Each chart re-applies its
// option when the theme changes (useThemeName in the effect dependencies).
const TEXT_COLOR = 'var(--text)';
const AXIS_COLOR = 'var(--text-muted)';
const SPLIT_COLOR = 'var(--border)';
// The learned normal band (`band`).
const BAND_COLOR = 'var(--success)';

export function TimeSeriesChart({
  series,
  area,
  yAxisName,
  unit,
  yMin,
  yMax,
  height = DEFAULT_HEIGHT,
  annotations,
  threshold,
  band,
  valueFormatter: formatAxisValue,
  secondAxis,
  syncGroup,
  timeWindow,
  downloadName,
  noDownload = false,
}: TimeSeriesChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  // One instance per mount, resized with its container, disposed on unmount.
  const chartRef = useEChart(ref);
  const theme = useThemeName();
  const canSave = !noDownload && series.some((s) => s.data.length > 0);
  // The real width of the buttons on the top right, so the legend always ends
  // before them whatever their style; 0 until measured.
  const buttonsRef = useRef<HTMLDivElement>(null);
  const [buttonWidth, setButtonWidth] = useState(0);
  useLayoutEffect(() => {
    const el = buttonsRef.current;
    if (!el) {
      setButtonWidth(0);
      return;
    }
    const measure = () => setButtonWidth(el.getBoundingClientRect().width);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [canSave]);
  // Drag zoom: the zoomed range, or null for the whole outer range. The outer
  // range (timeWindow or the data span) never changes on zoom, so Reset and a
  // data refresh both land back on the range the page selected.
  const [zoom, setZoom] = useState<ZoomRange | null>(null);
  // The Reset zoom button's real width, so the legend ends before it too.
  const resetRef = useRef<HTMLButtonElement>(null);
  const [resetWidth, setResetWidth] = useState(0);
  const zoomed = zoom !== null;
  useLayoutEffect(() => {
    const el = resetRef.current;
    if (!el) {
      setResetWidth(0);
      return;
    }
    const measure = () => setResetWidth(el.getBoundingClientRect().width);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [zoomed]);
  const outerRef = useRef<ZoomRange | null>(null);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const onZoom = () => {
      const outer = outerRef.current;
      const next = outer ? zoomRangeFrom((chart.getOption() as { dataZoom?: unknown }).dataZoom, outer) : null;
      // A drag too small to count: put the axis back on the whole range.
      if (!next) chart.dispatchAction({ type: 'dataZoom', start: 0, end: 100 }, { silent: true });
      setZoom(next);
    };
    chart.on('datazoom', onZoom);
    return () => {
      chart.off('datazoom', onZoom);
    };
  }, [chartRef]);

  // Cursor group: set once the instance exists (declared after useEChart, so
  // it runs after the instance is created, before the first option).
  useEffect(() => {
    const chart = chartRef.current;
    if (chart) setCursorGroup(chart, syncGroup);
  }, [chartRef, syncGroup]);

  // Data effect: reuse the retained instance via setOption (no re-init).
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;

    const isBpsAxis = yAxisName === 'bps';

    // Legacy parity: overlay deployment/config/alert markers on series[0]
    // as a silent dashed markLine (PlexusChart.addAnnotations).
    const outer = outerRange(
      timeWindow,
      series.flatMap((s) => s.data.map((p) => Number(chartTime(p.time)))),
    );
    outerRef.current = outer;
    const activeZoom = keepZoom(zoom, outer);
    const marks = (annotations ?? []).filter((e) => e.timestamp);
    const shown = activeZoom ?? outer;
    const from = shown?.[0] ?? 0;
    const to = shown?.[1] ?? 0;
    const plotPx = chart.getWidth() * 0.85;
    const labels = markLabels(
      marks.map((e) => ({ time: chartTime(e.timestamp), title: e.title || e.action || '' })),
      from,
      to,
      plotPx,
    );
    const markLineData: Record<string, unknown>[] = marks.map((e, i) => {
      const color = ANNOTATION_COLORS[e.category ?? 'default'] ?? ANNOTATION_COLORS.default;
      return {
        xAxis: chartTime(e.timestamp),
        label: {
          formatter: labels[i],
          position: 'start' as const,
          // Under the time labels, which end about 20px below the plot.
          distance: 22,
          align: markAlign(chartTime(e.timestamp), labels[i], from, to, plotPx),
          fontSize: 9,
          color,
        },
        lineStyle: { color, type: 'dashed' as const, width: 1 },
      };
    });
    if (threshold) {
      markLineData.push({
        yAxis: threshold.value,
        label: {
          formatter: threshold.label ?? '',
          position: 'insideEndTop' as const,
          fontSize: 10,
          color: 'var(--danger)',
        },
        lineStyle: { color: 'var(--danger)', type: 'dashed' as const, width: 1 },
      });
    }

    const valueFormatterFor = (axisUnit: string | undefined, axisBps: boolean) => {
      const formatValue = chartTooltipFormatter(formatAxisValue ?? (axisBps ? 'bps' : 'number'));
      return axisUnit && !formatAxisValue
        ? (value: unknown) => {
            const text = formatValue(value);
            return text === '-' ? text : text + axisUnit;
          }
        : formatValue;
    };
    const valueFormatter = valueFormatterFor(unit, isBpsAxis);
    const secondBps = secondAxis?.unit === 'bps';
    const secondFormatter = secondAxis
      ? valueFormatterFor(secondBps ? undefined : secondAxis.unit, secondBps)
      : undefined;
    const hasSecond = !!secondAxis && series.some((s) => s.axis === 'second');

    chart.setOption(
      resolveThemeVars({
        animation: false,
        color: SERIES_COLORS,
        toolbox: ZOOM_TOOLBOX,
        dataZoom: zoomComponent(activeZoom),
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'cross' },
          valueFormatter,
        },
        // Scroll legend: one line with a pager, so long or many series names
        // never wrap down over the plot. On the top edge, where lineChartTop
        // keeps its line free: ECharts 6 puts a legend with no `top` at the
        // bottom, over the time labels.
        legend:
          hasLegend(series.length)
            ? {
                type: 'scroll',
                data: series.map((s) => s.name),
                top: 0,
                left: 8,
                right: 8,
                padding: [0, legendRight(canSave, buttonWidth) + resetZoomRoom(!!zoom, resetWidth), 0, 0],
                textStyle: { color: TEXT_COLOR },
                pageIconColor: TEXT_COLOR,
                pageIconInactiveColor: SPLIT_COLOR,
                pageTextStyle: { color: AXIS_COLOR },
              }
            : undefined,
        grid: {
          left: 50,
          right: hasSecond ? 50 : 16,
          top: lineChartTop(series.length, yAxisName, canSave),
          bottom: 30,
          containLabel: true,
        },
        xAxis: {
          type: 'time',
          min: timeWindow?.[0],
          max: timeWindow?.[1],
          axisLabel: { color: AXIS_COLOR },
          axisLine: { lineStyle: { color: SPLIT_COLOR } },
          splitLine: { show: false },
        },
        yAxis: [
          {
            type: 'value',
            name: yAxisName,
            nameTextStyle: { color: AXIS_COLOR },
            min: yMin,
            max: yMax,
            axisLabel: {
              color: AXIS_COLOR,
              formatter: formatAxisValue ?? (isBpsAxis ? formatBpsTick : undefined),
            },
            splitLine: { lineStyle: { color: SPLIT_COLOR } },
          },
          ...(hasSecond && secondAxis
            ? [
                {
                  type: 'value',
                  position: 'right',
                  name: secondAxis.name,
                  nameTextStyle: { color: AXIS_COLOR },
                  axisLabel: { color: AXIS_COLOR, formatter: secondBps ? formatBpsTick : undefined },
                  splitLine: { show: false },
                },
              ]
            : []),
        ],
        series: series.map((s, i) => ({
          name: s.name,
          type: 'line',
          yAxisIndex: s.axis === 'second' && hasSecond ? 1 : 0,
          tooltip: s.axis === 'second' && secondFormatter ? { valueFormatter: secondFormatter } : undefined,
          // A value between two gaps has no line to either side: its symbol shows it.
          showSymbol: showsSymbols(s.data) || Boolean(s.gaps?.length),
          smooth: false,
          sampling: 'lttb',
          itemStyle: s.color ? { color: s.color } : undefined,
          lineStyle: { width: 1.5, type: s.dashed ? ('dashed' as const) : ('solid' as const) },
          areaStyle: (s.area ?? area) ? { opacity: 0.2 } : undefined,
          data: linePoints(s.data, s.gaps),
          markLine:
            i === 0 && markLineData.length
              ? { silent: true, symbol: 'none', data: markLineData }
              : undefined,
          markArea:
            i === 0 && band?.length
              ? {
                  silent: true,
                  itemStyle: { color: BAND_COLOR, opacity: 0.15 },
                  data: band.map((b) => [
                    { xAxis: b.start, yAxis: b.lower },
                    { xAxis: b.end, yAxis: b.upper },
                  ]),
                }
              : undefined,
        })),
      }),
      // Fully replace: series/legend count varies with input, so a merge
      // would leave stale series/legend entries behind.
      { notMerge: true },
    );
    // A drag on the plot selects a time range to zoom to.
    chart.dispatchAction({ type: 'takeGlobalCursor', key: 'dataZoomSelect', dataZoomSelectActive: true });
  }, [chartRef, zoom, series, area, yAxisName, unit, yMin, yMax, annotations, threshold, band, formatAxisValue, secondAxis, timeWindow, canSave, buttonWidth, resetWidth, theme]);

  const [saveError, setSaveError] = useState(false);
  const [csvError, setCsvError] = useState(false);
  const [showStats, setShowStats] = useState(false);
  const savePng = () => {
    const chart = chartRef.current;
    try {
      if (!chart) throw new Error('no chart');
      downloadChartPng(chart, chartDownloadName(downloadName, series, yAxisName));
      setSaveError(false);
    } catch {
      setSaveError(true);
    }
  };

  const saveCsv = () => {
    try {
      downloadChartCsv(series, chartDownloadName(downloadName, series, yAxisName));
      setCsvError(false);
    } catch {
      setCsvError(true);
    }
  };

  // A numeric height is the plot's own: opening Stats adds the table below it
  // instead of squeezing a short chart to a sliver. A text height (100%) fills a
  // fixed box, so there the plot gives up room to the table.
  const growForStats = showStats && canSave && typeof height === 'number';
  // The plot div keeps its place in the tree whether or not the button shows:
  // useEChart is bound to that element once, at mount.
  return (
    <div style={{ position: 'relative', width: '100%', height: growForStats ? undefined : height, display: 'flex', flexDirection: 'column' }}>
      <div ref={ref} style={growForStats ? { width: '100%', height, flex: '0 0 auto' } : { width: '100%', flex: '1 1 0', minHeight: 80 }} />
      {zoom && (
        <button
          ref={resetRef}
          type="button"
          className="btn btn-sm btn-ghost"
          style={{ position: 'absolute', top: 0, right: canSave ? legendRight(true, buttonWidth) : 0, opacity: 0.7 }}
          aria-label="Reset chart zoom"
          title="Back to the selected time range"
          onClick={() => setZoom(null)}
        >
          Reset zoom
        </button>
      )}
      {canSave && (
        <div ref={buttonsRef} style={{ position: 'absolute', top: 0, right: 0, display: 'flex', gap: 2, opacity: 0.7 }}>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            aria-label="Download chart as PNG"
            title={saveError ? 'The chart could not be saved. Click to try again.' : 'Download chart as PNG'}
            onClick={savePng}
          >
            PNG
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            aria-label="Download chart data as CSV"
            title={csvError ? 'The data could not be saved. Click to try again.' : 'Download chart data as CSV'}
            onClick={saveCsv}
          >
            CSV
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            aria-label="Show chart statistics"
            aria-pressed={showStats}
            title="Minimum, average, maximum and 95th percentile per series"
            onClick={() => setShowStats((v) => !v)}
          >
            Stats
          </button>
        </div>
      )}
      {canSave && showStats && (
        <div
          style={{
            flex: '0 1 auto', margin: '4px 8px 0', maxHeight: 160, overflow: 'auto',
            background: 'var(--surface, var(--bg))', border: '1px solid var(--border)', borderRadius: 6,
            padding: '4px 8px', fontSize: 12,
          }}
        >
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={{ textAlign: 'left' }}>Series</th>
                <th style={{ textAlign: 'right' }}>Min</th>
                <th style={{ textAlign: 'right' }}>Avg</th>
                <th style={{ textAlign: 'right' }}>Max</th>
                <th style={{ textAlign: 'right' }}>95th</th>
              </tr>
            </thead>
            <tbody>
              {chartStats(series).map((r, i) => {
                const second = series[i]?.axis === 'second' && !!secondAxis;
                const statBps = second ? secondAxis?.unit === 'bps' : yAxisName === 'bps';
                const statUnit = second ? (statBps ? undefined : secondAxis?.unit) : unit;
                const fmt = (v: number) => formatStat(v, formatAxisValue ?? (statBps ? formatBpsValue : undefined)) + (statUnit && !formatAxisValue ? statUnit : '');
                return (
                  <tr key={i}>
                    <td>{r.name}</td>
                    {r.stats ? (
                      <>
                        <td style={{ textAlign: 'right' }}>{fmt(r.stats.min)}</td>
                        <td style={{ textAlign: 'right' }}>{fmt(r.stats.avg)}</td>
                        <td style={{ textAlign: 'right' }}>{fmt(r.stats.max)}</td>
                        <td style={{ textAlign: 'right' }}>{fmt(r.stats.p95)}</td>
                      </>
                    ) : (
                      <td colSpan={4} style={{ textAlign: 'right' }}>No data</td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

interface GaugeChartProps {
  value: number;
  title?: string;
  min?: number;
  max?: number;
  height?: number | string;
}

export function GaugeChart({ value, title, min = 0, max = 100, height = DEFAULT_HEIGHT }: GaugeChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  // One instance per mount, resized with its container, disposed on unmount.
  const chartRef = useEChart(ref);
  const theme = useThemeName();

  // Data effect: reuse the retained instance via setOption (no re-init).
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;

    chart.setOption(
      resolveThemeVars({
        animation: false,
        color: SERIES_COLORS,
        series: [
          {
            type: 'gauge',
            min,
            max,
            progress: { show: true, width: 14 },
            axisLine: { lineStyle: { width: 14, color: [[1, SPLIT_COLOR]] } },
            pointer: { show: false },
            axisTick: { show: false },
            splitLine: { show: false },
            axisLabel: { show: false },
            detail: {
              valueAnimation: false,
              formatter: '{value}',
              fontSize: 22,
              color: TEXT_COLOR,
              offsetCenter: [0, '10%'],
            },
            title: {
              show: !!title,
              offsetCenter: [0, '70%'],
              color: AXIS_COLOR,
              fontSize: 12,
            },
            data: [{ value: Math.round(value * 10) / 10, name: title ?? '' }],
          },
        ],
      }),
      { notMerge: true },
    );
  }, [chartRef, value, title, min, max, theme]);

  return <div ref={ref} style={{ width: '100%', height }} />;
}

interface HeatmapChartProps {
  xLabels: string[];
  yLabels: string[];
  data: [number, number, number][];
  height?: number | string;
}

export function HeatmapChart({ xLabels, yLabels, data, height = DEFAULT_HEIGHT }: HeatmapChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  // One instance per mount, resized with its container, disposed on unmount.
  const chartRef = useEChart(ref);
  const theme = useThemeName();

  // Data effect: reuse the retained instance via setOption (no re-init).
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;

    const values = data.map((d) => d[2]);
    // Not Math.min(...values): a wide heatmap has more cells than a call takes arguments.
    const dataMin = minOf(values, 0);
    const dataMax = maxOf(values, 1);

    chart.setOption(
      resolveThemeVars({
        animation: false,
        color: SERIES_COLORS,
        tooltip: { position: 'top' },
        grid: { left: 60, right: 16, top: 24, bottom: 60, containLabel: true },
        xAxis: {
          type: 'category',
          data: xLabels,
          splitArea: { show: true },
          axisLabel: { color: AXIS_COLOR, rotate: 45 },
          axisLine: { lineStyle: { color: SPLIT_COLOR } },
        },
        yAxis: {
          type: 'category',
          data: yLabels,
          splitArea: { show: true },
          axisLabel: { color: AXIS_COLOR },
          axisLine: { lineStyle: { color: SPLIT_COLOR } },
        },
        visualMap: {
          min: dataMin,
          max: dataMax,
          calculable: true,
          orient: 'horizontal',
          left: 'center',
          bottom: 0,
          textStyle: { color: AXIS_COLOR },
          inRange: { color: ['var(--border)', 'var(--info)', 'var(--warning)', 'var(--danger)'] },
        },
        series: [
          {
            name: 'value',
            type: 'heatmap',
            data,
            label: { show: false },
          },
        ],
      }),
      { notMerge: true },
    );
  }, [chartRef, xLabels, yLabels, data, theme]);

  return <div ref={ref} style={{ width: '100%', height }} />;
}

interface BarChartProps {
  categories: string[];
  values: number[];
  rotateLabels?: number;
  height?: number | string;
  /**
   * Bars run left to right with the categories down the side, first category
   * on top. For ranked lists with long names, which rotated labels squash.
   */
  horizontal?: boolean;
  /** Formats the value axis ticks and the tooltip value ("1.2 GB", "42%"). */
  valueFormatter?: (value: number) => string;
}

// Widest category label of a horizontal bar chart before it is truncated.
const HORIZONTAL_LABEL_WIDTH = 200;

export function BarChart({
  categories,
  values,
  rotateLabels = 0,
  height = DEFAULT_HEIGHT,
  horizontal = false,
  valueFormatter,
}: BarChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  // One instance per mount, resized with its container, disposed on unmount.
  const chartRef = useEChart(ref);
  const theme = useThemeName();

  // Data effect: reuse the retained instance via setOption (no re-init).
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;

    const categoryAxis = {
      type: 'category' as const,
      data: categories,
      inverse: horizontal,
      axisLabel: horizontal
        ? {
            color: AXIS_COLOR,
            interval: 0,
            width: HORIZONTAL_LABEL_WIDTH,
            overflow: 'truncate' as const,
          }
        : { color: AXIS_COLOR, rotate: rotateLabels, interval: 0 },
      axisLine: { lineStyle: { color: SPLIT_COLOR } },
    };
    const valueAxis = {
      type: 'value' as const,
      axisLabel: { color: AXIS_COLOR, formatter: valueFormatter },
      splitLine: { lineStyle: { color: SPLIT_COLOR } },
    };

    chart.setOption(
      resolveThemeVars({
        animation: false,
        color: SERIES_COLORS,
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'shadow' },
          valueFormatter: valueFormatter
            ? (value: unknown) => (value == null ? '-' : valueFormatter(Number(value)))
            : undefined,
        },
        grid: horizontal
          ? { left: 16, right: 24, top: 8, bottom: 8, containLabel: true }
          : { left: 40, right: 16, top: 16, bottom: rotateLabels ? 60 : 30, containLabel: true },
        xAxis: horizontal ? valueAxis : categoryAxis,
        yAxis: horizontal ? categoryAxis : valueAxis,
        series: [
          {
            type: 'bar',
            data: values,
            itemStyle: { color: 'var(--info)' },
          },
        ],
      }),
      { notMerge: true },
    );
  }, [chartRef, categories, values, rotateLabels, horizontal, valueFormatter, theme]);

  return <div ref={ref} style={{ width: '100%', height }} />;
}
