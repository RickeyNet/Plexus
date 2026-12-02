import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  type RouteWatch,
  useHostRoutes,
  useRouteDiff,
  useRouteHistory,
  useRouteWatches,
  useSaveRouteWatches,
} from '@/api/routeMonitor';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useCanWriteGroup } from '@/lib/objectScope';
import { canWriteFeature } from '@/lib/tabGating';
import { useCanWriteHost } from '@/pages/Configuration/scopeGating';

import {
  DIFF_WINDOWS,
  type DiffWindow,
  blankWatch,
  changeBadge,
  changeText,
  distanceText,
  hopsText,
  prefixLabel,
  watchesToSave,
  windowStart,
} from './routeMonitor';

// Rows of the current table drawn at once; the filter narrows the rest.
const SHOWN_ROUTES = 500;

/**
 * The device page's Routes tab: the current route table (the newest
 * capture), the watched prefixes of the host and its group, the recent
 * per-prefix changes and the net diff over a window.
 */
export function RoutesTab({ hostId }: { hostId: number }) {
  const [prefix, setPrefix] = useState('');
  return (
    <div className="stack">
      <RouteWatches hostId={hostId} />
      <RouteTable hostId={hostId} onPick={setPrefix} />
      <RouteChanges hostId={hostId} prefix={prefix} onClear={() => setPrefix('')} />
      <RouteDiffSection hostId={hostId} />
    </div>
  );
}

function RouteTable({ hostId, onPick }: { hostId: number; onPick: (prefix: string) => void }) {
  const routes = useHostRoutes(hostId);
  const [filter, setFilter] = useState('');
  const rows = useMemo(() => {
    const q = filter.trim().toLowerCase();
    const all = routes.data?.routes ?? [];
    if (!q) return all;
    return all.filter((r) => [r.prefix, r.vrf, r.protocol, ...r.next_hops].some((part) => part.toLowerCase().includes(q)));
  }, [routes.data?.routes, filter]);

  if (routes.isError && !routes.data) return <QueryError what="the route table of this device" query={routes} />;
  if (routes.isPending) return <LoadingState text="Loading the route table…" />;
  const data = routes.data;
  if (!data.applies)
    return (
      <EmptyState
        compact
        message="Route table not read for this platform"
        description="Its captures are stored for the path trace but not parsed, so only the route count is compared."
      />
    );
  if (!data.parsed)
    return (
      <EmptyState
        compact
        message="No route table yet"
        description="The table appears after the first full route read over SSH (Settings > Monitoring > Collect routes)."
      />
    );

  return (
    <section className="stack stack-sm" aria-label="Current route table">
      <h3>Current route table</h3>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        Read {formatBackendDateTime(data.captured_at)}; {data.total} prefixes. Select a prefix for its history.
      </div>
      {!data.enabled && (
        <Callout tone="info">Route table monitoring is off (Settings &gt; Monitoring): no history or alerts.</Callout>
      )}
      {!data.complete && (
        <Callout tone="warning">
          The capture was cut at its size limit: routes past it are not shown, and nothing is said about them.
        </Callout>
      )}
      <div className="form-group" style={{ maxWidth: 360 }}>
        <label className="form-label" htmlFor={`route-filter-${hostId}`}>
          Filter
        </label>
        <input
          id={`route-filter-${hostId}`}
          className="form-input"
          value={filter}
          placeholder="Prefix, VRF, protocol or next hop"
          onChange={(e) => setFilter(e.target.value)}
        />
      </div>
      {rows.length === 0 ? (
        <EmptyState compact message="No route matches the filter" />
      ) : (
        <DataTable compact aria-label="Routes of this device" maxHeight={420}>
          <thead>
            <tr>
              <th>Prefix</th>
              <th>VRF</th>
              <th>Protocol</th>
              <th>Next hops</th>
              <th>[AD/metric]</th>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, SHOWN_ROUTES).map((r) => (
              <tr key={`${r.vrf}|${r.prefix}`}>
                <td>
                  <button type="button" className="btn btn-sm btn-ghost" onClick={() => onPick(r.prefix)}>
                    <code>{r.prefix}</code>
                  </button>
                  {r.watched && <span className="badge badge-info">Watched</span>}
                </td>
                <td>{r.vrf || '-'}</td>
                <td>{r.protocol}</td>
                <td>{hopsText(r)}</td>
                <td>{distanceText(r) || '-'}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
      {rows.length > SHOWN_ROUTES && (
        <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          Showing {SHOWN_ROUTES} of {rows.length}; filter to narrow.
        </div>
      )}
    </section>
  );
}

function RouteChanges({ hostId, prefix, onClear }: { hostId: number; prefix: string; onClear: () => void }) {
  const history = useRouteHistory(hostId, prefix);
  const changes = history.data?.changes ?? [];
  return (
    <section className="stack stack-sm" aria-label="Recent route changes">
      <h3>
        Recent changes{prefix && <span className="text-muted"> of {prefix}</span>}
        {prefix && (
          <button type="button" className="btn btn-sm btn-secondary" style={{ marginLeft: 'var(--space-2)' }} onClick={onClear}>
            Show all prefixes
          </button>
        )}
      </h3>
      {history.isError && !history.data ? (
        <QueryError what="the route changes" query={history} />
      ) : history.isPending ? (
        <LoadingState text="Loading changes…" />
      ) : changes.length === 0 ? (
        <EmptyState
          compact
          message="No route changes"
          description="Changes between two reads of the table are kept for the monitoring retention."
        />
      ) : (
        <DataTable compact aria-label="Route changes" maxHeight={360}>
          <thead>
            <tr>
              <th>Time</th>
              <th>Prefix</th>
              <th>Change</th>
              <th>Detail</th>
            </tr>
          </thead>
          <tbody>
            {changes.map((c) => {
              const badge = changeBadge(c.change);
              return (
                <tr key={c.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(c.changed_at)}</td>
                  <td>
                    <code>{prefixLabel(c.prefix, c.vrf)}</code>
                  </td>
                  <td>
                    <span className={`badge ${badge.tone}`}>{badge.label}</span>
                  </td>
                  <td>{changeText(c.change, c.before, c.after)}</td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      )}
    </section>
  );
}

function RouteDiffSection({ hostId }: { hostId: number }) {
  const [span, setSpan] = useState<DiffWindow>('24h');
  // The window start is fixed when it is picked, so the query stays put.
  const [since, setSince] = useState(() => windowStart('24h', Date.now()));
  const diff = useRouteDiff(hostId, since, '');
  const items = diff.data?.diff ?? [];
  return (
    <section className="stack stack-sm" aria-label="Route table diff">
      <h3>Diff</h3>
      <div className="form-group" style={{ maxWidth: 260 }}>
        <label className="form-label" htmlFor={`route-diff-window-${hostId}`}>
          Table now against
        </label>
        <select
          id={`route-diff-window-${hostId}`}
          className="form-select"
          value={span}
          onChange={(e) => {
            const picked = e.target.value as DiffWindow;
            setSpan(picked);
            setSince(windowStart(picked, Date.now()));
          }}
        >
          {DIFF_WINDOWS.map((w) => (
            <option key={w.key} value={w.key}>
              {w.label}
            </option>
          ))}
        </select>
      </div>
      {diff.isError && !diff.data ? (
        <QueryError what="the route diff" query={diff} />
      ) : diff.isPending ? (
        <LoadingState text="Loading the diff…" />
      ) : items.length === 0 ? (
        <EmptyState compact message="No net change in this window" />
      ) : (
        <DataTable compact aria-label="Net route changes in the window" maxHeight={360}>
          <thead>
            <tr>
              <th>Prefix</th>
              <th>Change</th>
              <th>Before</th>
              <th>Now</th>
            </tr>
          </thead>
          <tbody>
            {items.map((d) => {
              const badge = changeBadge(d.change);
              return (
                <tr key={`${d.vrf}|${d.prefix}`}>
                  <td>
                    <code>{prefixLabel(d.prefix, d.vrf)}</code>
                  </td>
                  <td>
                    <span className={`badge ${badge.tone}`}>{badge.label}</span>
                  </td>
                  <td>{d.before ? `${hopsText(d.before)} (${d.before.protocol})` : '-'}</td>
                  <td>{d.after ? `${hopsText(d.after)} (${d.after.protocol})` : '-'}</td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      )}
    </section>
  );
}

function RouteWatches({ hostId }: { hostId: number }) {
  const watches = useRouteWatches(hostId);
  const canWriteHost = useCanWriteHost();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const groupId = watches.data?.group_id ?? null;
  const canWriteGroup = useCanWriteGroup(groupId);

  if (watches.isError && !watches.data) return <QueryError what="the watched prefixes" query={watches} />;
  if (watches.isPending) return <LoadingState text="Loading watched prefixes…" />;
  const data = watches.data;
  return (
    <section className="stack stack-sm" aria-label="Watched prefixes">
      <h3>Watched prefixes</h3>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        A watched prefix missing from the table raises a critical alert; one whose next hop is not the expected one
        (or, with none set, changed) raises a warning.
        {data.default_route_alert && ' A default route that is withdrawn alerts even when not watched.'}
      </div>
      <WatchEditor
        key={`host-${JSON.stringify(data.watches)}`}
        title="This device"
        rows={data.watches}
        canWrite={canWrite && canWriteHost(hostId)}
        hostId={hostId}
      />
      {groupId != null && (
        <WatchEditor
          key={`group-${JSON.stringify(data.group_watches)}`}
          title="Every device of its group"
          rows={data.group_watches}
          canWrite={canWrite && canWriteGroup}
          hostId={hostId}
          groupId={groupId}
        />
      )}
    </section>
  );
}

function WatchEditor({
  title,
  rows,
  canWrite,
  hostId,
  groupId,
}: {
  title: string;
  rows: RouteWatch[];
  canWrite: boolean;
  hostId: number;
  groupId?: number;
}) {
  const save = useSaveRouteWatches();
  const [draft, setDraft] = useState<RouteWatch[]>(() => rows.map((r) => ({ ...r })));
  const [error, setError] = useState('');
  const dirty = JSON.stringify(watchesToSave(draft)) !== JSON.stringify(watchesToSave(rows));
  const label = groupId != null ? 'group' : 'device';

  const update = (index: number, field: keyof RouteWatch, value: string) =>
    setDraft(draft.map((row, i) => (i === index ? { ...row, [field]: value } : row)));

  if (!canWrite && rows.length === 0) {
    return (
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        {title}: no watched prefix.
      </div>
    );
  }
  return (
    <div className="card-inset stack stack-sm" style={{ minWidth: 0 }}>
      <strong>{title}</strong>
      {error && <Callout tone="danger">{error}</Callout>}
      {draft.length > 0 && (
        <DataTable compact aria-label={`Watched prefixes of this ${label}`}>
          <thead>
            <tr>
              <th>Prefix</th>
              <th>VRF</th>
              <th>Expected next hop</th>
              <th>Note</th>
              {canWrite && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {draft.map((row, i) => (
              <tr key={i}>
                {(['prefix', 'vrf', 'expected_next_hop', 'note'] as const).map((field) => (
                  <td key={field}>
                    {canWrite ? (
                      <input
                        className="form-input"
                        aria-label={`${field.replace(/_/g, ' ')} of watch ${i + 1}`}
                        value={row[field]}
                        placeholder={field === 'prefix' ? '192.0.2.0/24 or default' : field === 'vrf' ? 'global' : ''}
                        onChange={(e) => update(i, field, e.target.value)}
                      />
                    ) : (
                      row[field] || '-'
                    )}
                  </td>
                ))}
                {canWrite && (
                  <td>
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Remove watch ${row.prefix || i + 1}`}
                      onClick={() => setDraft(draft.filter((_, j) => j !== i))}
                    >
                      Remove
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
      {canWrite && (
        <div style={{ display: 'flex', gap: 'var(--space-2)' }}>
          <button type="button" className="btn btn-sm btn-secondary" onClick={() => setDraft([...draft, blankWatch()])}>
            Add prefix
          </button>
          <BusyButton
            className="btn btn-sm btn-primary"
            busy={save.isPending}
            busyLabel="Saving…"
            disabled={!dirty}
            onClick={() => {
              setError('');
              save.mutate(
                { hostId, groupId, watches: watchesToSave(draft) },
                { onError: (err) => setError(`Watches not saved: ${err.message}`) },
              );
            }}
          >
            Save watches
          </BusyButton>
        </div>
      )}
    </div>
  );
}
