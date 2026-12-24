import { useMemo, type ReactNode } from 'react';
import { Link } from 'react-router';

import type { AlertFeedSource } from '@/api/vendorAlerts';
import { Badge, SeverityBadge } from '@/components/Badge';
import { DeviceLink } from '@/components/DeviceLink';
import { LoadingState } from '@/components/LoadingState';
import { QueryError, type FailedQuery } from '@/components/QueryError';
import { SortableTh } from '@/components/SortableTh';
import { formatBackendDateTime } from '@/lib/datetime';
import { useTableSort, type SortState } from '@/lib/useTableSort';

import {
  EMPTY_FEED_FILTER,
  FEED_COMPARATORS,
  FEED_FIRST_DIR,
  alertViaText,
  feedCountText,
  feedFilterActive,
  feedSourceOptions,
  feedTieBreak,
  feedTotal,
  filterFeedRows,
  type AlertFeedFilter,
  type AlertFeedRow,
  type FeedSortKey,
} from './alertFeed';
import { topologyEntityKeyPath } from './helpers';

// Open alerts first, most severe first: the order the server sends.
const INITIAL_SORT: SortState<FeedSortKey> = { key: 'severity', dir: 'asc' };
const SORT_OPTIONS = { firstDir: FEED_FIRST_DIR, tieBreak: feedTieBreak };

interface AlertFeedQuery extends FailedQuery {
  isPending: boolean;
}

interface AlertFeedPanelProps {
  title: string;
  description: ReactNode;
  /** What the alerts are called in an error message ("Meraki alerts"). */
  what: string;
  emptyText: string;
  /** The alerts the server sent: already searched and filtered there. */
  rows: AlertFeedRow[] | undefined;
  /** How many alerts match on the server, past the rows sent (absent from older servers). */
  total?: number;
  /** Every organization or account with alerts, the search and filters aside. */
  sources?: AlertFeedSource[];
  /** The toolbar, kept by the feed panel (``useAlertFeedFilter``). */
  filter: AlertFeedFilter;
  onFilterChange: (filter: AlertFeedFilter) => void;
  query: AlertFeedQuery;
  includeResolved: boolean;
  onIncludeResolved: (value: boolean) => void;
  /** Column headings that differ per feed. */
  subjectHeading?: string;
  sourceHeading?: string;
  viaHeading?: string;
}

/**
 * One feed's own entries, under the Alerts list while its Source is picked:
 * raised on the server like other monitoring alerts (info ones listed only),
 * listed here with how Plexus alerted. Shared by the Meraki alerts and the
 * vendor alert feeds (Cato, AWS, Azure); the settings and Poll Now are under
 * Monitoring > Configure > Rules (Kind: Vendor alert feeds).
 * The search, severity and organization filters run on the server over every
 * stored alert (and narrow the alerts loaded at once while it answers); Show
 * muted and the column sorts work on the alerts loaded.
 */
export function AlertFeedPanel({
  title,
  description,
  what,
  emptyText,
  rows: allRows,
  total,
  sources,
  filter,
  onFilterChange,
  query,
  includeResolved,
  onIncludeResolved,
  subjectHeading = 'Device / network',
  sourceHeading = 'Organization',
  viaHeading = 'Via',
}: AlertFeedPanelProps) {
  const loaded = useMemo(() => allRows ?? [], [allRows]);
  const unmuted = useMemo(() => (filter.showMuted ? loaded : loaded.filter((a) => !a.muted)), [loaded, filter.showMuted]);
  const filtered = useMemo(() => filterFeedRows(loaded, filter), [loaded, filter]);
  const options = useMemo(() => feedSourceOptions(sources, loaded, filter.orgRef), [sources, loaded, filter.orgRef]);
  const { rows, sort, toggle } = useTableSort(filtered, FEED_COMPARATORS, INITIAL_SORT, SORT_OPTIONS);
  const narrowed = feedFilterActive(filter);
  const sourceNounPlural = `${sourceHeading.toLowerCase()}s`;
  const countText = feedCountText({
    shown: rows.length,
    returned: loaded.length,
    total,
    // An older server does not filter: the rows loaded are the whole feed.
    feedTotal: feedTotal(sources) ?? unmuted.length,
    narrowed,
  });

  function setField<K extends keyof AlertFeedFilter>(key: K, value: AlertFeedFilter[K]) {
    onFilterChange({ ...filter, [key]: value });
  }

  function clearFilters() {
    onFilterChange({ ...EMPTY_FEED_FILTER, showMuted: filter.showMuted });
  }

  return (
    <section aria-label={title} style={{ marginTop: '1.5rem' }}>
      <h3 style={{ marginBottom: '0.5rem' }}>{title}</h3>
      <p className="text-muted" style={{ marginTop: 0, fontSize: '0.85em' }}>
        {description}
      </p>
      <div className="toolbar">
        <input
          type="search"
          className="form-input form-input-sm"
          placeholder={`Search ${what}: name, ${subjectHeading.toLowerCase()}, ${sourceHeading.toLowerCase()}…`}
          aria-label={`Search ${what}`}
          value={filter.search}
          onChange={(e) => setField('search', e.target.value)}
          maxLength={200}
          style={{ flex: 1, minWidth: 220 }}
        />
        <select
          className="form-select form-select-sm"
          aria-label={`Filter ${what} by severity`}
          value={filter.severity}
          onChange={(e) => setField('severity', e.target.value)}
        >
          <option value="">All severities</option>
          <option value="critical">Critical</option>
          <option value="warning">Warning</option>
          <option value="info">Info</option>
        </select>
        {(options.length > 1 || filter.orgRef != null) && (
          <select
            className="form-select form-select-sm"
            aria-label={`Filter ${what} by ${sourceHeading.toLowerCase()}`}
            value={filter.orgRef ?? ''}
            onChange={(e) => setField('orgRef', e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">All {sourceNounPlural}</option>
            {options.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        )}
        <label className="text-muted" style={{ display: 'flex', gap: '0.3rem', alignItems: 'center' }}>
          <input type="checkbox" checked={includeResolved} onChange={(e) => onIncludeResolved(e.target.checked)} />
          Show resolved
        </label>
        <label className="text-muted" style={{ display: 'flex', gap: '0.3rem', alignItems: 'center' }}>
          <input type="checkbox" checked={filter.showMuted} onChange={(e) => setField('showMuted', e.target.checked)} />
          Show muted
        </label>
        {narrowed && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={clearFilters}>
            Clear filters
          </button>
        )}
      </div>

      {query.error && !allRows ? (
        <QueryError what={what} query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : !loaded.length ? (
        <div className="empty-state">{narrowed ? 'No alert matches the search and filters.' : emptyText}</div>
      ) : !unmuted.length ? (
        <div className="empty-state">Every alert listed is muted - tick Show muted to see them.</div>
      ) : !rows.length ? (
        <div className="empty-state">No alert matches the search and filters.</div>
      ) : (
        <>
          {countText && (
            <p className="text-muted" style={{ margin: '0 0 var(--space-2)', fontSize: '0.85em' }}>
              {countText}
            </p>
          )}
          <div style={{ maxHeight: 520, overflow: 'auto' }}>
            <table className="data-table">
              <thead>
                <tr>
                  <SortableTh sortKey="severity" sort={sort} onSort={toggle}>Severity</SortableTh>
                  <SortableTh sortKey="title" sort={sort} onSort={toggle}>Alert</SortableTh>
                  <SortableTh sortKey="subject" sort={sort} onSort={toggle}>{subjectHeading}</SortableTh>
                  <SortableTh sortKey="source" sort={sort} onSort={toggle}>{sourceHeading}</SortableTh>
                  <SortableTh sortKey="started" sort={sort} onSort={toggle}>Started</SortableTh>
                  <SortableTh sortKey="last" sort={sort} onSort={toggle}>Last seen</SortableTh>
                  <th>{viaHeading}</th>
                  <th>Plexus</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((a) => (
                  <tr key={a.key} style={a.status === 'resolved' ? { opacity: 0.6 } : undefined}>
                    <td>
                      <SeverityBadge severity={a.severity} />
                      {a.status === 'resolved' && <span className="text-muted" style={{ fontSize: '0.8em', marginLeft: '0.3rem' }}>resolved</span>}
                    </td>
                    <td style={{ minWidth: 220 }}>
                      {a.title}
                      {a.message && a.message !== a.title && (
                        <div className="text-muted" style={{ fontSize: '0.85em' }}>{a.message}</div>
                      )}
                      {a.note && <div style={{ fontSize: '0.85em' }}>{a.note}</div>}
                    </td>
                    <td>
                      {/* The inventory device the entry was matched to opens its page; else the entity it is about its detail. */}
                      {a.hostId != null ? (
                        <DeviceLink hostId={a.hostId} name={a.subject} />
                      ) : a.entityKey ? (
                        <Link to={topologyEntityKeyPath(a.entityKey)}>{a.subject}</Link>
                      ) : (
                        a.subject
                      )}
                      <span className="text-muted" style={{ fontSize: '0.85em' }}> {a.where}</span>
                      {a.hostId != null && a.entityKey && (
                        <div style={{ fontSize: '0.85em' }}>
                          <Link to={topologyEntityKeyPath(a.entityKey)}>{`Availability of ${a.subject}`}</Link>
                        </div>
                      )}
                    </td>
                    <td>{a.source}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(a.startedAt)}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(a.lastAt)}</td>
                    <td>{a.via}</td>
                    <td style={{ fontSize: '0.85em' }}>
                      {alertViaText(a.alertVia, a.severity)}
                      {/* Raised before its device, site or network was muted. */}
                      {a.muted && a.alertVia !== 'muted' && (
                        <Badge size="sm" style={{ marginLeft: 'var(--space-1)' }}>
                          Muted
                        </Badge>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
