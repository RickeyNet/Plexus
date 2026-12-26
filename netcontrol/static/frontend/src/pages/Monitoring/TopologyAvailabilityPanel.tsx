import { useMemo, useState } from 'react';

import { useTopologyAvailabilityOutages, useTopologyAvailabilitySummary } from '@/api/monitoring';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { type Tone } from '@/lib/severity';
import { useLinkedParam, useParamFilter } from '@/lib/useLinkedParam';
import {
  AVAILABILITY_SOURCE_PARAM,
  AVAILABILITY_STATE_FILTERS,
  AVAILABILITY_STATE_PARAM,
  AVAILABILITY_TYPE_PARAM,
  TOPOLOGY_ENTITY_TYPES as ENTITY_TYPES,
  type AvailabilityStateFilter,
  matchesAvailabilityState,
  parseAvailabilityEntityType,
  parseAvailabilitySource,
  parseAvailabilityState,
} from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import { AvailabilityPeriodSelect } from './AvailabilityPeriodSelect';
import { AVAILABILITY_DAYS_PARAM, countTone, formatUptimePct, parseAvailabilityDays } from './helpers';
import { SourceReadTimes } from './SourceReadTimes';
import { TopologyBreakdown } from './TopologyBreakdown';
import { groupRulePrefill } from './topologyBreakdownGroups';
import { TopologyEntitiesView } from './TopologyEntitiesView';
import { TopologyEntityDetailFromUrl } from './TopologyEntityDetail';
import { TopologyOutagesTable } from './TopologyOutagesTable';
import { TopologyRuleModal } from './TopologyRuleModal';
import { matchesEntitySearch, outagesEmptyMessage } from './topologyEntities';
import { type RuleFormValues, rulePrefill } from './topologyRules';
import { useEntityMuteAccess } from './useEntityMute';

/** Longest text the search box takes. */
const SEARCH_MAX = 200;

/**
 * Monitoring -> Availability & SLA -> Integrations
 * (/monitoring/availability/integrations): the availability of what the
 * integrations collect (Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate
 * SDP, OPNsense, AWS, Azure, GCP): devices, sites, uplinks, tunnels, VPN
 * connections, circuits, peerings and HA links, with uptime over the period
 * picked here (`?days=`). One page, no table tabs: the current state table
 * with the period's outages under it; a row opens the entity's detail
 * (`?entity=`: its state and why, outages, state changes, measurements,
 * mute, alerts and inventory device).
 */
export function TopologyAvailabilityPanel() {
  const [daysParam, setDaysParam] = useParamFilter(AVAILABILITY_DAYS_PARAM, parseAvailabilityDays);
  const days = daysParam ?? 7;
  const setDays = (n: number) => setDaysParam(String(n));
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
  // The rule form, filled in from the filters as they were when it was opened.
  const [ruleForm, setRuleForm] = useState<{ values: RuleFormValues; note: string } | null>(null);
  const access = useEntityMuteAccess();

  const filters = { provider: provider || null, orgRef, entityType: entityType || null, days };
  const summary = useTopologyAvailabilitySummary(filters);
  const outages = useTopologyAvailabilityOutages({ ...filters, limit: 200, includeMuted: showMuted });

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
    ...(s?.not_monitored ? [{ label: 'Not monitored', value: s.not_monitored }] : []),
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
        {/* A rule reaches beyond inventory groups: not for an account limited to some. */}
        {access.canWrite && !access.restricted && (
          <button
            type="button"
            className="btn btn-secondary"
            disabled={!s}
            onClick={() =>
              setRuleForm(rulePrefill({ provider, orgRef, entityType, stateFilter, search }, s?.entities ?? [], entities))
            }
          >
            Stop monitoring these
          </button>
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

      {s && (
        <TopologyBreakdown
          entities={entities}
          onStop={
            access.canWrite && !access.restricted
              ? (chosen) => {
                  const base = rulePrefill({ provider, orgRef, entityType, stateFilter, search }, s.entities, entities);
                  setRuleForm(groupRulePrefill(base.values, chosen));
                }
              : undefined
          }
        />
      )}

      {summary.error && !s ? (
        <QueryError what="integration availability" query={summary} />
      ) : summary.isPending ? (
        <LoadingState />
      ) : !s?.entities.length ? (
        <EmptyState message="Nothing tracked yet - collect a topology source or run a cloud discovery." />
      ) : !entities.length ? (
        <EmptyState message="Nothing matches these filters." />
      ) : (
        <TopologyEntitiesView entities={entities} />
      )}

      <section aria-labelledby="topo-avail-outages" className="stack stack-sm" style={{ marginTop: 'var(--space-4)' }}>
        <div className="toolbar">
          <h3 id="topo-avail-outages" style={{ margin: 0 }}>Outages in the last {days} days</h3>
          <label className="form-check">
            <input type="checkbox" checked={showMuted} onChange={(e) => setShowMuted(e.target.checked)} />
            Show muted
          </label>
        </div>
        {outages.error && !outages.data ? (
          <QueryError what="integration outages" query={outages} />
        ) : outages.isPending ? (
          <LoadingState />
        ) : !outages.data?.outages.length ? (
          <EmptyState message={outagesEmptyMessage(days, showMuted, s?.muted)} />
        ) : (
          <TopologyOutagesTable outages={outages.data.outages} />
        )}
      </section>

      {ruleForm && (
        <TopologyRuleModal initial={ruleForm.values} note={ruleForm.note} onClose={() => setRuleForm(null)} />
      )}

      <TopologyEntityDetailFromUrl lookup={s?.entities ?? []} days={days} />
    </div>
  );
}
