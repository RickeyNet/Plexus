import { useMemo, useState } from 'react';

import {
  useTopologyAvailabilityOutages,
  useTopologyAvailabilitySummary,
  useTopologyAvailabilityTransitions,
} from '@/api/monitoring';
import { StatusBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { TabBar } from '@/components/TabBar';
import { type Tone } from '@/lib/severity';
import { useLinkedParam } from '@/lib/useLinkedParam';
import {
  AVAILABILITY_SOURCE_PARAM,
  AVAILABILITY_STATE_FILTERS,
  AVAILABILITY_STATE_PARAM,
  AVAILABILITY_TYPE_PARAM,
  TOPOLOGY_ENTITY_TYPES as ENTITY_TYPES,
  type AvailabilityStateFilter,
  entityTypeLabel,
  matchesAvailabilityState,
  parseAvailabilityEntityType,
  parseAvailabilitySource,
  parseAvailabilityState,
} from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';
import { formatBackendDateTime } from '@/lib/datetime';

import { AvailabilityPeriodSelect } from './AvailabilityPeriodSelect';
import {
  AVAILABILITY_TABLE_MAX_HEIGHT,
  AVAILABILITY_TABLE_VIEWS,
  type AvailabilityTableView,
  countTone,
  formatUptimePct,
} from './helpers';
import { SourceReadTimes } from './SourceReadTimes';
import { TopologyEntitiesView } from './TopologyEntitiesView';
import { TopologyOutagesTable } from './TopologyOutagesTable';
import { matchesEntitySearch, outagesEmptyMessage } from './topologyEntities';

/** Longest text the search box takes. */
const SEARCH_MAX = 200;

/**
 * Monitoring -> Availability & SLA -> Integrations
 * (/monitoring/availability/integrations): the availability of what the
 * integrations collect (Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate
 * SDP, OPNsense, AWS, Azure, GCP): devices, sites, uplinks, tunnels, VPN
 * connections, circuits, peerings and HA links, with uptime over the period
 * picked here.
 */
export function TopologyAvailabilityPanel() {
  const [days, setDays] = useState(7);
  // `?source=<provider>[:<org_ref>]`, `?type=<entity type>` and
  // `?state=<state>` (the Dashboard's integration cards and counts, the
  // Right now rows of Monitoring > Alerts) open the view filtered to them,
  // until another value is picked.
  const [linkedSource, clearLinkedSource] = useLinkedParam(AVAILABILITY_SOURCE_PARAM);
  const [provider, setProvider] = useState(() => parseAvailabilitySource(linkedSource)?.provider ?? '');
  const [orgRef, setOrgRef] = useState<number | null>(() => parseAvailabilitySource(linkedSource)?.orgRef ?? null);
  const [linkedType, clearLinkedType] = useLinkedParam(AVAILABILITY_TYPE_PARAM);
  const [entityType, setEntityType] = useState(() => parseAvailabilityEntityType(linkedType) ?? '');
  const [linkedState, clearLinkedState] = useLinkedParam(AVAILABILITY_STATE_PARAM);
  // Current state of the rows listed; the summary API has no state filter, so it applies to the table.
  const [stateFilter, setStateFilter] = useState<AvailabilityStateFilter | null>(() => parseAvailabilityState(linkedState));
  // Name, site or organization text the rows listed contain.
  const [search, setSearch] = useState('');
  // The Outages table leaves out the outages of what is muted unless asked.
  const [showMuted, setShowMuted] = useState(false);
  const [view, setView] = useState<AvailabilityTableView>('current');

  const filters = { provider: provider || null, orgRef, entityType: entityType || null, days };
  const summary = useTopologyAvailabilitySummary(filters);
  const outages = useTopologyAvailabilityOutages({ ...filters, limit: 200, includeMuted: showMuted });
  const transitions = useTopologyAvailabilityTransitions({ ...filters, limit: 500 });

  const s = summary.data;
  const entities = useMemo(
    () =>
      (s?.entities ?? []).filter(
        (e) => (!stateFilter || matchesAvailabilityState(e, stateFilter)) && matchesEntitySearch(e, search),
      ),
    [s, stateFilter, search],
  );
  const orgs = s?.orgs ?? [];
  // A linked provider stays listed while the summary loads (or has none of it).
  const providers = [...new Set([...orgs.map((o) => o.provider), ...(provider ? [provider] : [])])];
  const cards: { label: string; value: string | number; tone?: Tone }[] = [
    { label: 'Tracked', value: s?.entity_count ?? '-' },
    { label: 'Up', value: s?.up ?? '-', tone: countTone(s?.up, 'success') },
    { label: 'Degraded', value: s?.degraded ?? '-', tone: countTone(s?.degraded, 'warning') },
    { label: 'Down', value: s?.down ?? '-', tone: countTone(s?.down, 'danger') },
    ...(s?.muted ? [{ label: 'Muted', value: s.muted }] : []),
    { label: 'Avg Uptime', value: formatUptimePct(s?.avg_uptime_pct) },
    { label: `Outages (${days}d)`, value: s?.total_outages ?? '-' },
  ];

  return (
    <div>
      <div className="toolbar">
        <AvailabilityPeriodSelect id="topo-avail-period" days={days} onChange={setDays} />
        <label className="text-muted" htmlFor="topo-avail-provider">Source:</label>
        <select
          id="topo-avail-provider"
          className="form-select"
          value={provider}
          onChange={(e) => {
            setProvider(e.target.value);
            setOrgRef(null);
            clearLinkedSource();
          }}
        >
          <option value="">All sources</option>
          {providers.map((p) => (
            <option key={p} value={p}>{sourceTypeLabel(p)}</option>
          ))}
        </select>
        <label className="text-muted" htmlFor="topo-avail-org">Organization:</label>
        <select
          id="topo-avail-org"
          className="form-select"
          value={orgRef ?? ''}
          onChange={(e) => {
            setOrgRef(e.target.value ? parseInt(e.target.value, 10) : null);
            clearLinkedSource();
          }}
        >
          <option value="">All</option>
          {orgs
            .filter((o) => !provider || o.provider === provider)
            .map((o) => (
              <option key={`${o.provider}:${o.org_ref}`} value={o.org_ref}>
                {o.org_name || `${sourceTypeLabel(o.provider)} ${o.org_ref}`}
              </option>
            ))}
        </select>
        <label className="text-muted" htmlFor="topo-avail-type">Type:</label>
        <select
          id="topo-avail-type"
          className="form-select"
          value={entityType}
          onChange={(e) => {
            setEntityType(e.target.value);
            clearLinkedType();
          }}
        >
          <option value="">All types</option>
          {ENTITY_TYPES.map((t) => (
            <option key={t.key} value={t.key}>{t.label}</option>
          ))}
        </select>
        {view === 'current' && (
          <>
            <label className="text-muted" htmlFor="topo-avail-state">State:</label>
            <select
              id="topo-avail-state"
              className="form-select"
              value={stateFilter ?? ''}
              onChange={(e) => {
                setStateFilter(parseAvailabilityState(e.target.value));
                clearLinkedState();
              }}
            >
              <option value="">All states</option>
              {AVAILABILITY_STATE_FILTERS.map((f) => (
                <option key={f.key} value={f.key}>{f.label}</option>
              ))}
            </select>
            <label className="text-muted" htmlFor="topo-avail-search">Search:</label>
            <input
              id="topo-avail-search"
              className="form-input"
              type="search"
              placeholder="Name, site or organization"
              maxLength={SEARCH_MAX}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </>
        )}
        {view === 'outages' && (
          <label className="form-check">
            <input type="checkbox" checked={showMuted} onChange={(e) => setShowMuted(e.target.checked)} />
            Show muted
          </label>
        )}
      </div>

      <StatGrid compact>
        {cards.map((c) => (
          <StatTile key={c.label} center label={c.label} value={c.value} tone={c.tone} />
        ))}
      </StatGrid>

      <SourceReadTimes
        orgs={orgs.filter((o) => (!provider || o.provider === provider) && (orgRef == null || o.org_ref === orgRef))}
      />

      <TabBar
        tabs={AVAILABILITY_TABLE_VIEWS}
        active={view}
        onChange={setView}
        size="sm"
        aria-label="Integration availability views"
      />

      {view === 'current' && (
        summary.error && !s ? (
          <QueryError what="integration availability" query={summary} />
        ) : summary.isPending ? (
          <LoadingState />
        ) : !s?.entities.length ? (
          <EmptyState message="Nothing tracked yet - collect a topology source or run a cloud discovery." />
        ) : !entities.length ? (
          <EmptyState message="Nothing matches these filters." />
        ) : (
          <TopologyEntitiesView entities={entities} days={days} />
        )
      )}

      {view === 'outages' && (
        outages.error && !outages.data ? (
          <QueryError what="integration outages" query={outages} />
        ) : outages.isPending ? (
          <LoadingState />
        ) : !outages.data?.outages.length ? (
          <EmptyState message={outagesEmptyMessage(days, showMuted, s?.muted)} />
        ) : (
          <TopologyOutagesTable outages={outages.data.outages} />
        )
      )}

      {view === 'changes' && (
        transitions.error && !transitions.data ? (
          <QueryError what="integration state changes" query={transitions} />
        ) : transitions.isPending ? (
          <LoadingState />
        ) : !transitions.data?.transitions.length ? (
          <EmptyState message={`No state changes recorded in the last ${days} days.`} />
        ) : (
          <DataTable stickyHeader maxHeight={AVAILABILITY_TABLE_MAX_HEIGHT}>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Name</th>
                  <th>Source</th>
                  <th>Type</th>
                  <th>From</th>
                  <th>To</th>
                </tr>
              </thead>
              <tbody>
                {transitions.data.transitions.map((t) => (
                  <tr key={t.id}>
                    <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(t.transition_at)}</td>
                    <td>{t.name}</td>
                    <td>{sourceTypeLabel(t.provider)}</td>
                    <td>{entityTypeLabel(t.entity_type)}</td>
                    <td><StatusBadge status={t.old_state} /></td>
                    <td><StatusBadge status={t.new_state} /></td>
                  </tr>
                ))}
              </tbody>
          </DataTable>
        )
      )}
    </div>
  );
}
