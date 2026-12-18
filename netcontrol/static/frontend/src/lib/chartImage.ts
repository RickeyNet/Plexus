import { downloadBlob, safeFileName } from './csv';
import { themeColor } from './themeColors';

/** The part of an ECharts instance a PNG export needs. */
export interface ImageChart {
  getDataURL: (opts: { type: 'png'; pixelRatio: number; backgroundColor: string }) => string;
}

// Twice the screen size, so the text stays sharp when the image is pasted into a report.
const PIXEL_RATIO = 2;
// Smaller than any real chart image: an empty canvas encodes to a few dozen bytes.
const MIN_PNG_BYTES = 200;
const PNG_PREFIX = 'data:image/png;base64,';

/**
 * The chart as PNG bytes on the page's own background, so the axis text stays
 * readable in the dark theme (a transparent image would show it on white).
 * Throws when the chart drew nothing.
 */
export function chartPngBlob(chart: ImageChart, background = themeColor('--bg-card', '#ffffff')): Blob {
  const url = chart.getDataURL({ type: 'png', pixelRatio: PIXEL_RATIO, backgroundColor: background });
  if (!url.startsWith(PNG_PREFIX)) throw new Error('The chart has no image to save.');
  const binary = atob(url.slice(PNG_PREFIX.length));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  if (bytes.length < MIN_PNG_BYTES) throw new Error('The chart has no image to save.');
  return new Blob([bytes], { type: 'image/png' });
}

/** Saves the chart as `<name>.png`. */
export function downloadChartPng(chart: ImageChart, name: string): void {
  downloadBlob(safeFileName([name], 'png'), chartPngBlob(chart));
}
