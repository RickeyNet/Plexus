import { safeFileName } from '@/lib/csv';
import { serverFieldErrors } from '@/lib/serverFieldErrors';

/** The file name an exported dashboard is saved under. */
export function dashboardFileName(name: string): string {
  return safeFileName(['dashboard', name], 'json');
}

/**
 * The content of a dashboard file chosen for import: a JSON object. The
 * server checks everything else (format, panels, hosts) before storing, so
 * this only refuses a file that cannot be sent as one.
 */
export function parseDashboardFile(text: string): Record<string, unknown> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text.replace(/^\ufeff/, ''));
  } catch {
    throw new Error('This file is not a dashboard file: it is not valid JSON.');
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('This file is not a dashboard file: it does not hold one dashboard.');
  }
  return parsed as Record<string, unknown>;
}

/** Why an import was refused: the server's message, then each field it named (at most 8). */
export function importErrorText(err: unknown): string {
  const base = err instanceof Error ? err.message.replace(/^\d+\s+/, '') : 'The import failed.';
  const lines = Object.entries(serverFieldErrors(err)).map(([field, message]) => `${field}: ${message}`);
  const shown = lines.slice(0, 8);
  if (lines.length > shown.length) shown.push(`and ${lines.length - shown.length} more`);
  return shown.length ? `${base}\n${shown.join('\n')}` : base;
}
