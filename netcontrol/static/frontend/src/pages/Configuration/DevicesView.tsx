import { useId, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import {
  type ConfigBackup,
  type ConfigBackupSearchResult,
  useConfigBackupSearch,
  useLatestConfigBackupsPerHost,
} from '@/api/configuration';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';
import { useShowMore } from '@/lib/useShowMore';

import {
  CONFIG_SEARCH_MODES,
  type ConfigSearch,
  type ConfigSearchMode,
  searchPattern,
  splitMatches,
} from './configMatch';

/** Matching lines listed per device; View shows the rest in the full config. */
const LINES_PER_DEVICE = 8;
/** Devices a search returns (the server's cap). */
const SEARCH_LIMIT = 200;

const MODE_HINTS: Record<ConfigSearchMode, string> = {
  fulltext: 'Lines holding any of the words, e.g. snmp-server community',
  substring: 'Lines holding the exact text, e.g. ip access-list standard',
  regex: 'RE2 regex, e.g. ^snmp-server community\\s+\\w+\\s+RO$ (no lookarounds or backreferences)',
};

function parseMode(value: string | null): ConfigSearchMode {
  return CONFIG_SEARCH_MODES.some((m) => m.key === value) ? (value as ConfigSearchMode) : 'fulltext';
}

function matchesFilter(filter: string, ...fields: (string | null | undefined)[]): boolean {
  const q = filter.trim().toLowerCase();
  return !q || fields.some((f) => (f || '').toLowerCase().includes(q));
}

interface Props {
  /** The toolbar's device name / address filter. */
  filter: string;
  /** Open a backup in the viewer, with the search to highlight. */
  onView: (backupId: number, search?: ConfigSearch) => void;
}

/**
 * Every device's newest configuration. A config search (kept in the URL as
 * `?q=` and `?mode=`) narrows the list to the devices whose newest config
 * matches and lists their matching lines; View opens the whole config with
 * the matches highlighted, or from the top when nothing is searched.
 */
export function DevicesView({ filter, onView }: Props) {
  const fid = useId();
  const [params, setParams] = useSearchParams();
  const submitted: ConfigSearch | null = params.get('q')
    ? { query: params.get('q') as string, mode: parseMode(params.get('mode')) }
    : null;
  const [draft, setDraft] = useState(submitted?.query ?? '');
  const [mode, setMode] = useState<ConfigSearchMode>(submitted?.mode ?? 'fulltext');
  const invalidRegex = mode === 'regex' && draft.trim() !== '' && searchPattern({ query: draft, mode }) === null;

  // Back / Forward or a link changes the URL search: show it in the form.
  const submittedKey = submitted ? `${submitted.mode}|${submitted.query}` : '';
  const [shownKey, setShownKey] = useState(submittedKey);
  if (shownKey !== submittedKey) {
    setShownKey(submittedKey);
    setDraft(submitted?.query ?? '');
    if (submitted) setMode(submitted.mode);
  }

  const submit = (next: ConfigSearch | null) => {
    setParams(
      (current) => {
        const out = new URLSearchParams(current);
        if (next) {
          out.set('q', next.query);
          out.set('mode', next.mode);
        } else {
          out.delete('q');
          out.delete('mode');
        }
        return out;
      },
      { replace: true },
    );
  };

  const runSearch = () => {
    const q = draft.trim();
    if (!q || invalidRegex) return;
    submit({ query: q, mode });
  };

  return (
    <>
      <div className="toolbar" style={{ alignItems: 'flex-end' }}>
        <div style={{ flex: '1 1 320px', minWidth: 240 }}>
          <label className="form-label" htmlFor={`${fid}-q`}>Search configs</label>
          <input
            id={`${fid}-q`}
            className="form-input"
            type="search"
            style={{ width: '100%' }}
            value={draft}
            placeholder="e.g. snmp-server"
            onChange={(e) => {
              setDraft(e.target.value);
              if (!e.target.value && submitted) submit(null);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                runSearch();
              }
            }}
            aria-invalid={invalidRegex}
            aria-describedby={`${fid}-hint`}
          />
        </div>
        <div>
          <label className="form-label" htmlFor={`${fid}-mode`}>Match</label>
          <select
            id={`${fid}-mode`}
            className="form-select"
            value={mode}
            onChange={(e) => setMode(e.target.value as ConfigSearchMode)}
          >
            {CONFIG_SEARCH_MODES.map((m) => (
              <option key={m.key} value={m.key}>{m.label}</option>
            ))}
          </select>
        </div>
        <button type="button" className="btn btn-primary" disabled={!draft.trim() || invalidRegex} onClick={runSearch}>
          Search
        </button>
        {submitted && (
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => {
              setDraft('');
              submit(null);
            }}
          >
            Clear search
          </button>
        )}
      </div>
      <div id={`${fid}-hint`} className="text-muted" style={{ fontSize: '0.85em' }}>
        {invalidRegex ? 'Not a valid regex pattern.' : `${MODE_HINTS[mode]}. Searches each device's newest backup.`}
      </div>

      {submitted ? (
        <SearchResults search={submitted} filter={filter} onView={onView} />
      ) : (
        <DeviceList filter={filter} onView={onView} />
      )}
    </>
  );
}

function DeviceList({ filter, onView }: Props) {
  const latest = useLatestConfigBackupsPerHost();
  const rows = useMemo(
    () => (latest.data || []).filter((b) => matchesFilter(filter, b.hostname, b.ip_address)),
    [latest.data, filter],
  );
  const { visible, hiddenCount, showMore } = useShowMore(rows, 100);

  if (latest.isError && !latest.data) return <QueryError what="devices" query={latest} />;
  if (latest.isPending) return <LoadingState text="Loading devices…" />;
  if (!rows.length) {
    return (
      <EmptyState
        compact
        message={filter.trim() ? 'No devices match the filter.' : 'No devices have been backed up yet.'}
        description={filter.trim() ? undefined : 'Create a policy under Policies, then run it.'}
      />
    );
  }

  return (
    <div className="stack stack-sm">
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>Device</th>
              <th>Newest config</th>
              <th>Size</th>
              <th>Last attempt</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {visible.map((b) => (
              <DeviceRow key={b.host_id ?? b.id} backup={b} onView={onView} />
            ))}
          </tbody>
        </table>
      </div>
      <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ alignSelf: 'flex-start' }} />
    </div>
  );
}

function DeviceRow({ backup: b, onView }: { backup: ConfigBackup; onView: Props['onView'] }) {
  const lastOk = b.last_success_id ?? (b.status === 'success' ? b.id : null);
  const lastOkAt = b.last_success_at ?? (b.status === 'success' ? b.captured_at : null);
  const failed = b.status !== 'success';
  return (
    <tr>
      <td>
        <strong>{b.hostname || b.ip_address || '?'}</strong>
        {b.hostname && b.ip_address && (
          <span className="text-muted" style={{ marginLeft: '0.5rem', fontSize: '0.85em' }}>{b.ip_address}</span>
        )}
      </td>
      <td title={lastOkAt ? formatBackendDateTime(lastOkAt, '') : undefined}>
        {lastOkAt ? formatRelativeTime(lastOkAt) : <span className="text-muted">None</span>}
      </td>
      <td>{!failed && b.config_length != null ? `${(b.config_length / 1024).toFixed(1)} KB` : '-'}</td>
      <td>
        {failed ? (
          <span style={{ color: 'var(--danger)' }} title={b.error_message || undefined}>
            Failed {formatRelativeTime(b.captured_at)}
          </span>
        ) : (
          <span style={{ color: 'var(--success)' }}>Succeeded</span>
        )}
      </td>
      <td style={{ textAlign: 'right' }}>
        <button
          type="button"
          className="btn btn-sm btn-secondary"
          disabled={lastOk == null}
          title={lastOk == null ? 'No successful backup of this device yet' : undefined}
          onClick={() => lastOk != null && onView(lastOk)}
        >
          View config
        </button>
      </td>
    </tr>
  );
}

function SearchResults({ search, filter, onView }: Props & { search: ConfigSearch }) {
  const found = useConfigBackupSearch({
    query: search.query,
    mode: search.mode,
    limit: SEARCH_LIMIT,
    contextLines: 0,
    latestOnly: true,
    maxMatches: LINES_PER_DEVICE,
  });
  const pattern = useMemo(() => searchPattern(search), [search]);
  const rows = useMemo(
    () => (found.data?.results || []).filter((r) => matchesFilter(filter, r.hostname, r.ip_address)),
    [found.data, filter],
  );

  if (found.isError) {
    return <QueryError what="the config search" query={found} />;
  }
  if (found.isPending) return <LoadingState text="Searching configs…" />;
  if (!rows.length) {
    return (
      <EmptyState
        compact
        message={found.data.results.length ? 'No matching devices pass the filter.' : 'No device config matches.'}
        description={found.data.results.length ? undefined : 'Try Full-text, a shorter query, or another word.'}
      />
    );
  }

  return (
    <div className="stack stack-sm">
      <div className="text-muted" role="status" style={{ fontSize: '0.85em' }}>
        {rows.length} device{rows.length === 1 ? '' : 's'} match
        {found.data.has_more ? ` (the first ${SEARCH_LIMIT}; narrow the search to see the rest)` : ''}.
      </div>
      {rows.map((r) => (
        <ResultCard key={r.backup_id} result={r} pattern={pattern} onView={() => onView(r.backup_id, search)} />
      ))}
    </div>
  );
}

function ResultCard({
  result: r,
  pattern,
  onView,
}: {
  result: ConfigBackupSearchResult;
  pattern: RegExp | null;
  onView: () => void;
}) {
  const matches = r.matches?.length
    ? r.matches
    : r.match_line_number
      ? [{ line_number: r.match_line_number, line: r.match_line || '' }]
      : [];
  const total = Math.max(r.match_count ?? matches.length, matches.length);
  const more = total - matches.length;
  return (
    <div className="card">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
        <div>
          <strong>{r.hostname || r.ip_address || 'Unknown host'}</strong>
          {r.hostname && r.ip_address && (
            <span className="text-muted" style={{ marginLeft: '0.5rem', fontSize: '0.85em' }}>{r.ip_address}</span>
          )}
          <span className="text-muted" style={{ marginLeft: '0.75rem', fontSize: '0.85em' }}>
            {total} matching line{total === 1 ? '' : 's'}
            {r.matched_in === 'full' ? ' in the config with defaults' : ''} · captured{' '}
            {formatRelativeTime(r.captured_at)}
          </span>
        </div>
        <button type="button" className="btn btn-sm btn-secondary" onClick={onView}>
          View config
        </button>
      </div>
      <pre className="drift-diff-viewer config-viewer config-match-lines" style={{ marginTop: '0.5rem' }}>
        {matches.map((m) => (
          <span key={m.line_number} className="config-line" data-line={m.line_number}>
            <span className="config-line-no" aria-hidden="true">{m.line_number}</span>
            {splitMatches(m.line, pattern).map((part, j) =>
              part.hit ? <mark key={j}>{part.text}</mark> : part.text,
            )}
            {'\n'}
          </span>
        ))}
      </pre>
      {more > 0 && (
        <button type="button" className="btn btn-sm btn-ghost" style={{ marginTop: '0.25rem' }} onClick={onView}>
          View all {total} matching lines
        </button>
      )}
    </div>
  );
}
