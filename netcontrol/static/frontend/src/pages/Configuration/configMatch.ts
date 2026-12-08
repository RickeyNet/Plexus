// Which lines of a configuration match a config search, the same way the
// server's backup search picks them (routes/db/topology.py,
// _extract_config_backup_match_context): case-insensitive, one line at a
// time; full-text matches a line holding any of the query's words.

export type ConfigSearchMode = 'fulltext' | 'substring' | 'regex';

export const CONFIG_SEARCH_MODES: { key: ConfigSearchMode; label: string }[] = [
  { key: 'fulltext', label: 'Full-text' },
  { key: 'substring', label: 'Substring' },
  { key: 'regex', label: 'Regex' },
];

/** A query and how to read it. */
export interface ConfigSearch {
  query: string;
  mode: ConfigSearchMode;
}

/** The server's full-text word pattern. */
const WORD = /[A-Za-z0-9_.:/-]+/g;

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * A global, case-insensitive pattern that finds the matching text in a line,
 * or null when the query is empty or (regex mode) not a valid pattern.
 */
export function searchPattern({ query, mode }: ConfigSearch): RegExp | null {
  const q = query.trim();
  if (!q) return null;
  if (mode === 'regex') {
    try {
      return new RegExp(q, 'gi');
    } catch {
      return null;
    }
  }
  if (mode === 'substring') return new RegExp(escapeRegExp(q), 'gi');
  const words = q.match(WORD) ?? [q];
  // Longest first, so a word that holds another is marked whole.
  const sorted = [...new Set(words.map((w) => w.toLowerCase()))].sort((a, b) => b.length - a.length);
  return new RegExp(sorted.map(escapeRegExp).join('|'), 'gi');
}

/** The 0-based indexes of the lines `pattern` matches. */
export function matchingLines(lines: readonly string[], pattern: RegExp | null): number[] {
  if (!pattern) return [];
  const out: number[] = [];
  lines.forEach((line, i) => {
    pattern.lastIndex = 0;
    if (pattern.test(line)) out.push(i);
  });
  pattern.lastIndex = 0;
  return out;
}

/** A line cut into plain and matched pieces, for marking the matches. */
export function splitMatches(line: string, pattern: RegExp | null): { text: string; hit: boolean }[] {
  if (!pattern || !line) return [{ text: line, hit: false }];
  const parts: { text: string; hit: boolean }[] = [];
  let last = 0;
  pattern.lastIndex = 0;
  for (let m = pattern.exec(line); m; m = pattern.exec(line)) {
    if (m[0] === '') {
      // An empty match (e.g. `^`) marks nothing; step past it.
      pattern.lastIndex += 1;
      continue;
    }
    if (m.index > last) parts.push({ text: line.slice(last, m.index), hit: false });
    parts.push({ text: m[0], hit: true });
    last = m.index + m[0].length;
  }
  pattern.lastIndex = 0;
  if (last < line.length) parts.push({ text: line.slice(last), hit: false });
  return parts.length ? parts : [{ text: line, hit: false }];
}
