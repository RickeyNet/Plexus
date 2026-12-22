import { chartTime } from './chartLayout';
import { downloadText, safeFileName, toCsv, type CsvCell } from './csv';

/** The part of a chart series a CSV export needs. */
export interface CsvSeries {
  name: string;
  data: readonly { time: string; value: number }[];
  /** Its times were moved forward (the period before, shown over this range). */
  shifted?: boolean;
}

/** A time as the chart read it: UTC ISO text for a real time, the original text otherwise. */
function timeKey(time: string): { sort: number; text: string } {
  const t = chartTime(time);
  if (typeof t === 'number' && Number.isFinite(t)) return { sort: t, text: new Date(t).toISOString() };
  return { sort: Number.POSITIVE_INFINITY, text: time };
}

/** Series names made unique ("cpu", "cpu (2)"), blank ones numbered, so no two columns share a header. */
function columnNames(series: readonly CsvSeries[]): string[] {
  const seen = new Map<string, number>();
  const used = new Set<string>();
  return series.map((s, i) => {
    const named = s.name.trim() || `Series ${i + 1}`;
    const base = s.shifted ? `${named} - time moved forward` : named;
    let n = seen.get(base) ?? 0;
    let name: string;
    do {
      n += 1;
      name = n === 1 ? base : `${base} (${n})`;
    } while (used.has(name));
    seen.set(base, n);
    used.add(name);
    return name;
  });
}

/**
 * The series a chart shows as rows: a `Time (UTC)` column, then one column per
 * series. A row is one timestamp that any series has; a series with no sample
 * there leaves the cell blank (never 0). Rows are in time order. A timestamp
 * that is not a time is kept as written and listed after the real ones.
 */
export function chartSeriesRows(series: readonly CsvSeries[]): CsvCell[][] {
  const rows = new Map<string, { sort: number; cells: CsvCell[] }>();
  series.forEach((s, col) => {
    for (const p of s.data) {
      const { sort, text } = timeKey(p.time);
      let row = rows.get(text);
      if (!row) {
        row = { sort, cells: new Array<CsvCell>(series.length).fill(null) };
        rows.set(text, row);
      }
      row.cells[col] = p.value;
    }
  });
  const body = [...rows.entries()]
    .sort((a, b) => a[1].sort - b[1].sort || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
    .map(([text, row]) => [text, ...row.cells]);
  return [['Time (UTC)', ...columnNames(series)], ...body];
}

/** CSV text of the series a chart shows. */
export function chartSeriesCsv(series: readonly CsvSeries[]): string {
  return toCsv(chartSeriesRows(series));
}

/** Saves the series a chart shows as `<name>.csv`. */
export function downloadChartCsv(series: readonly CsvSeries[], name: string): void {
  downloadText(safeFileName([name], 'csv'), chartSeriesCsv(series));
}
