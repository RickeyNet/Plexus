// CSV built in the browser from rows already on the page, and the download
// of a file the page holds (text it built, or a blob it fetched). A
// server-made export with a plain URL uses an <a href> or an ExportMenu item.

/** One CSV cell: text, a number, a yes/no, or blank (null / undefined). */
export type CsvCell = string | number | boolean | null | undefined;

// A text cell a spreadsheet would read as a formula (=, +, -, @, tab, CR at
// the start) is prefixed with an apostrophe so opening the file never runs
// it. Numbers are written as numbers, so a negative value stays a number.
const FORMULA_START = /^[=+\-@\t\r]/;

function cellText(cell: CsvCell): string {
  if (cell === null || cell === undefined) return '';
  if (typeof cell === 'boolean') return cell ? 'yes' : 'no';
  if (typeof cell === 'number') return Number.isFinite(cell) ? String(cell) : '';
  const text = FORMULA_START.test(cell) ? `'${cell}` : cell;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** RFC 4180 text of `rows` (the first row is usually the header), CRLF line ends. */
export function toCsv(rows: readonly (readonly CsvCell[])[]): string {
  return rows.map((row) => row.map(cellText).join(',')).join('\r\n') + '\r\n';
}

/**
 * Saves `blob` as a file named `filename`. The object URL is released a
 * moment later: releasing it right after the click cancels the download in
 * some browsers.
 */
export function downloadBlob(filename: string, blob: Blob): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

/**
 * Saves `text` as a file named `filename`. CSV gets a byte order mark so a
 * spreadsheet opens it as UTF-8.
 */
export function downloadText(filename: string, text: string, mime = 'text/csv'): void {
  const body = mime === 'text/csv' ? `\ufeff${text}` : text;
  downloadBlob(filename, new Blob([body], { type: `${mime};charset=utf-8` }));
}

/** `parts` joined with `-`, spaces and unsafe characters made `-`; '' when nothing is left. */
export function safeFileStem(parts: readonly string[]): string {
  return parts
    .map((p) => p.trim().replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, ''))
    .filter(Boolean)
    .join('-');
}

/** A file name made of `parts` (spaces and unsafe characters become `-`), with `ext`. */
export function safeFileName(parts: readonly string[], ext: string): string {
  return `${safeFileStem(parts) || 'export'}.${ext}`;
}
