import { useEffect, useId, useMemo, useRef, useState } from 'react';

import {
  CONFIG_SEARCH_MODES,
  type ConfigSearch,
  type ConfigSearchMode,
  matchingLines,
  searchPattern,
  splitMatches,
} from './configMatch';

interface Props {
  text: string;
  /** What to find when the viewer opens; empty shows the config from the top. */
  initialSearch?: ConfigSearch;
}

/**
 * A configuration with line numbers and a find bar: the lines that match are
 * highlighted, the first one is scrolled into view, and Previous / Next (or
 * Enter / Shift+Enter in the box) step through the rest.
 */
export function ConfigViewer({ text, initialSearch }: Props) {
  const fid = useId();
  const [query, setQuery] = useState(initialSearch?.query ?? '');
  const [mode, setMode] = useState<ConfigSearchMode>(initialSearch?.mode ?? 'substring');
  // The current match, kept with the search and text it belongs to: a new
  // search (or the other config text) starts again at its first match.
  const searchKey = `${mode}|${query}|${text.length}`;
  const [position, setPosition] = useState({ key: searchKey, index: 0 });
  const current = position.key === searchKey ? position.index : 0;
  const viewerRef = useRef<HTMLPreElement>(null);

  const lines = useMemo(() => text.split(/\r?\n/), [text]);
  const pattern = useMemo(() => searchPattern({ query, mode }), [query, mode]);
  const hits = useMemo(() => matchingLines(lines, pattern), [lines, pattern]);
  const hitSet = useMemo(() => new Set(hits), [hits]);
  const shown = hits.length ? Math.min(current, hits.length - 1) : -1;
  const currentLine = shown >= 0 ? hits[shown] : -1;
  const invalid = mode === 'regex' && query.trim() !== '' && pattern === null;

  useEffect(() => {
    if (currentLine < 0) return;
    const el = viewerRef.current?.querySelector<HTMLElement>(`[data-line="${currentLine + 1}"]`);
    el?.scrollIntoView?.({ block: 'center' });
  }, [currentLine]);

  const step = (by: number) => {
    if (!hits.length) return;
    setPosition({ key: searchKey, index: (shown + by + hits.length) % hits.length });
  };

  let status = '';
  if (invalid) status = 'Not a valid pattern';
  else if (query.trim() && !hits.length) status = 'No matching lines';
  else if (hits.length) status = `${shown + 1} of ${hits.length} matching line${hits.length === 1 ? '' : 's'}`;

  return (
    <>
      <div className="toolbar config-viewer-find">
        <label className="sr-only" htmlFor={`${fid}-find`}>Find in config</label>
        <input
          id={`${fid}-find`}
          className="form-input form-input-sm"
          type="search"
          placeholder="Find in config"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              step(e.shiftKey ? -1 : 1);
            }
          }}
          aria-invalid={invalid}
          style={{ flex: '1 1 220px', maxWidth: 360 }}
        />
        <label className="sr-only" htmlFor={`${fid}-mode`}>Match</label>
        <select
          id={`${fid}-mode`}
          className="form-select form-select-sm"
          value={mode}
          onChange={(e) => setMode(e.target.value as ConfigSearchMode)}
        >
          {CONFIG_SEARCH_MODES.map((m) => (
            <option key={m.key} value={m.key}>{m.label}</option>
          ))}
        </select>
        <button type="button" className="btn btn-sm btn-secondary" disabled={hits.length < 2} onClick={() => step(-1)}>
          Previous
        </button>
        <button type="button" className="btn btn-sm btn-secondary" disabled={hits.length < 2} onClick={() => step(1)}>
          Next
        </button>
        <span className="text-muted" role="status" style={{ fontSize: '0.85em' }}>{status}</span>
      </div>
      <pre ref={viewerRef} className="drift-diff-viewer config-viewer">
        {text === ''
          ? '(empty)'
          : lines.map((line, i) => {
              const hit = hitSet.has(i);
              const cls = `config-line${hit ? ' config-line-hit' : ''}${i === currentLine ? ' config-line-current' : ''}`;
              return (
                <span key={i} className={cls} data-line={i + 1}>
                  <span className="config-line-no" aria-hidden="true">{i + 1}</span>
                  {hit
                    ? splitMatches(line, pattern).map((part, j) =>
                        part.hit ? <mark key={j}>{part.text}</mark> : part.text,
                      )
                    : line}
                  {'\n'}
                </span>
              );
            })}
      </pre>
    </>
  );
}
