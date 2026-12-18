// Drag zoom on the shared line charts. The outer range (the chart's
// `timeWindow`, or the span of its data) stays fixed on the time axis; a zoom
// only moves the dataZoom window inside it, so Reset returns to exactly the
// range the page selected.

export type ZoomRange = readonly [number, number];

/** A drag narrower than this many ms is a stray click, not a zoom. */
const MIN_SPAN_MS = 1000;

/**
 * The dataZoom component the drag-select toolbox acts on. It never zooms by
 * wheel or pan, so the page keeps scrolling; `filterMode: 'none'` keeps lines
 * whole at the zoom edges.
 */
export function zoomComponent(range: ZoomRange | null): Record<string, unknown>[] {
  return [
    {
      type: 'inside',
      xAxisIndex: 0,
      filterMode: 'none',
      zoomOnMouseWheel: false,
      moveOnMouseMove: false,
      moveOnMouseWheel: false,
      preventDefaultMouseMove: false,
      ...(range ? { startValue: range[0], endValue: range[1] } : { start: 0, end: 100 }),
    },
  ];
}

/**
 * Invisible toolbox that lets a drag on the plot select a time range. It must
 * stay `show: true`: echarts builds the drag-select handler only for a shown
 * toolbox. Its two buttons are empty shapes of no size with no tooltip, parked
 * on the top-left corner.
 */
export const ZOOM_TOOLBOX = {
  show: true,
  itemSize: 0,
  showTitle: false,
  left: 0,
  top: 0,
  feature: {
    dataZoom: {
      yAxisIndex: 'none',
      filterMode: 'none',
      icon: { zoom: 'path://M0,0', back: 'path://M0,0' },
      title: { zoom: '', back: '' },
    },
  },
};

/**
 * The zoomed range held by a chart option's dataZoom, clamped to the outer
 * range `[min, max]`; null when the view shows the whole outer range (or the
 * drag was too small to mean anything).
 */
export function zoomRangeFrom(
  dataZoom: unknown,
  outer: ZoomRange,
): ZoomRange | null {
  const first = Array.isArray(dataZoom) ? (dataZoom[0] as Record<string, unknown> | undefined) : undefined;
  const start = Number(first?.startValue);
  const end = Number(first?.endValue);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
  const lo = Math.max(outer[0], Math.min(start, end));
  const hi = Math.min(outer[1], Math.max(start, end));
  if (hi - lo < MIN_SPAN_MS) return null;
  if (lo <= outer[0] && hi >= outer[1]) return null;
  return [lo, hi];
}

/** The outer range of a chart: the fixed window, else the span of its data. */
export function outerRange(
  window: ZoomRange | undefined,
  times: readonly number[],
): ZoomRange | null {
  if (window) return window;
  let lo = Infinity;
  let hi = -Infinity;
  for (const t of times) {
    if (!Number.isFinite(t)) continue;
    if (t < lo) lo = t;
    if (t > hi) hi = t;
  }
  return lo < hi ? [lo, hi] : null;
}

/** A kept zoom still valid for a new outer range (it must overlap it), clamped. */
export function keepZoom(zoom: ZoomRange | null, outer: ZoomRange | null): ZoomRange | null {
  if (!zoom || !outer) return null;
  const lo = Math.max(zoom[0], outer[0]);
  const hi = Math.min(zoom[1], outer[1]);
  if (hi - lo < MIN_SPAN_MS) return null;
  return lo <= outer[0] && hi >= outer[1] ? null : [lo, hi];
}
