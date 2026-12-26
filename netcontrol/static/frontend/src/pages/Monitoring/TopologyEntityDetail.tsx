// The detail view of one entity an integration reports (monitoring-ux rule
// 4), the same for every provider: Availability & SLA > Integrations with
// `?entity=<provider>:<org_ref>:<type>:<id>` (and `?days=`). It shows the
// state and why (the vendor's status, the root cause it is down behind, a
// missed SLA target by how much), the inventory device it is matched to, the
// mute, its outages and state changes over the period, what the vendor
// measures, and the alerts raised about it (its own and the vendor feeds').

import { useState } from 'react';
import { Link, useLocation } from 'react-router';

import {
  type TopologyAvailabilityEntity,
  type TopologyEntityRef,
  useTopologyAvailabilityOutages,
  useTopologyAvailabilityTransitions,
  useTopologyEntityDetail,
} from '@/api/monitoring';
import { Badge, SeverityBadge, StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DefinitionList } from '@/components/DefinitionList';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { MuteEntityModal } from '@/components/MuteEntityModal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertDetailLink } from '@/lib/healthReason';
import { vendorDownWord } from '@/lib/severity';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';
import { entityTypeLabel, muteBadgeTitle } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import { AVAILABILITY_DAYS_PARAM, formatUptime, formatUptimePct, slaStatusBadge, subjectAlertsPath } from './helpers';
import { formatSlaValue, slaMissFromOutages, slaMissLine } from './slaMiss';
import { ENTITY_PARAM, parseTopologyEntityKey, topologyEntityKey, topologyEntityReasons } from './topologyEntities';
import { TopologyEntityMeasurements } from './TopologyEntityMeasurements';
import { hasEntityMetrics } from './topologyMetrics';
import { notMonitoredTitle } from './topologyRules';
import { useEntityMuteAccess, useEntityUnmute } from './useEntityMute';

// Outages and state changes one detail lists, newest first.
const DETAIL_ROWS = 100;

/**
 * The detail of the entity the URL names (`?entity=`), or nothing. `lookup`:
 * the rows the page read, one of which shows while the detail loads. Close
 * drops the parameter. Mounted outside the table, so a filter that hides the
 * row (or a link from another page) still opens it.
 */
export function TopologyEntityDetailFromUrl({
  lookup,
  days,
}: {
  lookup: readonly TopologyAvailabilityEntity[];
  days: number;
}) {
  const [ref] = useParamFilter(ENTITY_PARAM, parseTopologyEntityKey);
  const setParams = useSetParams();
  if (!ref) return null;
  const key = topologyEntityKey(ref);
  return (
    <TopologyEntityDetail
      key={key}
      entity={ref}
      initial={lookup.find((e) => topologyEntityKey(e) === key) ?? null}
      days={days}
      onClose={() => setParams({ [ENTITY_PARAM]: null })}
    />
  );
}

export function TopologyEntityDetail({
  entity: ref,
  initial,
  days,
  onClose,
}: {
  entity: TopologyEntityRef;
  initial?: TopologyAvailabilityEntity | null;
  days: number;
  onClose: () => void;
}) {
  const detail = useTopologyEntityDetail(ref, days);
  const filters = { provider: ref.provider, orgRef: ref.org_ref, entityType: ref.entity_type, entityId: ref.entity_id, days };
  const outages = useTopologyAvailabilityOutages({ ...filters, limit: DETAIL_ROWS, includeMuted: true });
  const transitions = useTopologyAvailabilityTransitions({ ...filters, limit: DETAIL_ROWS });
  const location = useLocation();
  const [muting, setMuting] = useState(false);
  const { canChange } = useEntityMuteAccess();
  const { handleUnmute, isUnmuting } = useEntityUnmute();

  const entity = detail.data?.entity ?? initial ?? null;
  const notFound = detail.error && !detail.data;
  const title = entity ? `${entity.name} (${entityTypeLabel(entity.entity_type).toLowerCase()})` : 'Tracked entity';
  // The same page over another period, this entity still open (an uptime target's window).
  const overDays = (n: number) => {
    const params = new URLSearchParams(location.search);
    params.set(AVAILABILITY_DAYS_PARAM, String(n));
    return `?${params.toString()}`;
  };

  return (
    <Modal isOpen onClose={onClose} title={title} size="large">
      {notFound && !entity ? (
        <QueryError what="this entity" query={detail} />
      ) : !entity ? (
        <LoadingState />
      ) : (
        <div className="stack">
          <section aria-label="State">
            <div style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center', flexWrap: 'wrap' }}>
              <StatusBadge status={entity.current_state}>
                {vendorDownWord(entity.provider, entity.raw_status, entity.current_state)?.toLowerCase()}
              </StatusBadge>
              {entity.muted && <Badge size="sm">Muted</Badge>}
              {entity.not_monitored && <Badge size="sm">Not monitored</Badge>}
              <span className="text-muted">
                {sourceTypeLabel(entity.provider)}
                {entity.org_name ? ` ${entity.org_name}` : ''} · {entityTypeLabel(entity.entity_type)}
                {entity.site ? ` · ${entity.site}` : ''}
              </span>
            </div>
            <Why entity={entity} />
            {entity.not_monitored && (
              <p>
                {notMonitoredTitle(entity.not_monitored)}. It raises no alert and is left out of the counts; the rule is
                under Monitoring &gt; Configure &gt; Not monitored.
              </p>
            )}
          </section>

          <DefinitionList
            label="Facts"
            rows={[
              ['Status reported', entity.raw_status || '-'],
              [
                'Inventory device',
                detail.data?.host ? (
                  <DeviceLink hostId={detail.data.host.id} name={detail.data.host.hostname} address={detail.data.host.ip_address} />
                ) : entity.host_id != null ? (
                  <DeviceLink hostId={entity.host_id} />
                ) : (
                  'Not matched to an inventory device'
                ),
              ],
              [`Uptime (${days}d)`, formatUptimePct(entity.uptime_pct)],
              ['State since', formatBackendDateTime(entity.last_change)],
              ['Model', entity.model || '-'],
              ['First seen', formatBackendDateTime(entity.first_seen)],
              ['Last seen', formatBackendDateTime(entity.last_seen)],
            ]}
          />

          <section aria-label="Mute">
            <h4>Mute</h4>
            {entity.muted && entity.mute ? (
              <p>
                Muted: {muteBadgeTitle(entity.mute)}
                {entity.mute.scope === 'site' ? ` (everything at site ${entity.mute.site || entity.site})` : ''}
                {entity.mute.through_device ? ` (through ${entity.mute.device_name || 'its device'})` : ''}. Its alerts are
                not raised and it is left out of the counts.
              </p>
            ) : (
              <p className="text-muted">Not muted: a change of state raises an alert.</p>
            )}
            {canChange(entity) &&
              (entity.muted && entity.mute ? (
                <BusyButton
                  className="btn btn-sm btn-secondary"
                  busy={isUnmuting(entity.mute.id)}
                  aria-label={`Unmute ${entity.name}`}
                  onClick={() => void handleUnmute(entity)}
                >
                  Unmute
                </BusyButton>
              ) : (
                <button type="button" className="btn btn-sm btn-secondary" aria-label={`Mute ${entity.name}`} onClick={() => setMuting(true)}>
                  Mute
                </button>
              ))}
          </section>

          {detail.data && detail.data.sla.length > 0 && (
            <section aria-label="SLA targets">
              <h4>SLA targets</h4>
              <ul className="stack stack-sm" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                {detail.data.sla.map((r) => {
                  const badge = slaStatusBadge(r.status);
                  const line = slaMissLine(r);
                  return (
                    <li key={r.target_id}>
                      <span className={badge.cls}>{badge.label}</span> {r.target_name}: {formatSlaValue(r.metric, r.value)}{' '}
                      <span className="text-muted">
                        (target {formatSlaValue(r.metric, r.target_value)}, {r.window_days} days)
                      </span>
                      {line && <div>{line}</div>}
                      {line && slaMissFromOutages(r) && (
                        <Link to={{ search: overDays(r.window_days) }}>Outages over the {r.window_days} days</Link>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          <section aria-label="Outages">
            <h4>Outages ({days}d)</h4>
            {outages.error && !outages.data ? (
              <QueryError what="outages" query={outages} />
            ) : outages.isPending ? (
              <LoadingState />
            ) : !outages.data?.outages.length ? (
              <EmptyState compact message={`No outages in the last ${days} days.`} />
            ) : (
              <DataTable>
                <thead>
                  <tr>
                    <th>Started</th>
                    <th>Ended</th>
                    <th style={{ textAlign: 'right' }}>Duration</th>
                  </tr>
                </thead>
                <tbody>
                  {outages.data.outages.map((o) => (
                    <tr key={o.started_at}>
                      <td>{formatBackendDateTime(o.started_at)}</td>
                      <td>{o.ended_at ? formatBackendDateTime(o.ended_at) : <span style={{ color: 'var(--danger)' }}>Ongoing</span>}</td>
                      <td style={{ textAlign: 'right' }}>{formatUptime(o.duration_seconds)}</td>
                    </tr>
                  ))}
                </tbody>
              </DataTable>
            )}
          </section>

          <section aria-label="State changes">
            <h4>State changes ({days}d)</h4>
            {transitions.error && !transitions.data ? (
              <QueryError what="state changes" query={transitions} />
            ) : transitions.isPending ? (
              <LoadingState />
            ) : !transitions.data?.transitions.length ? (
              <EmptyState compact message={`No state changes in the last ${days} days.`} />
            ) : (
              <DataTable>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>From</th>
                    <th>To</th>
                  </tr>
                </thead>
                <tbody>
                  {transitions.data.transitions.map((t) => (
                    <tr key={t.id}>
                      <td>{formatBackendDateTime(t.transition_at)}</td>
                      <td><StatusBadge status={t.old_state} /></td>
                      <td><StatusBadge status={t.new_state} /></td>
                    </tr>
                  ))}
                </tbody>
              </DataTable>
            )}
          </section>

          {hasEntityMetrics(entity) && (
            <section aria-label="Measurements">
              <h4>Measurements</h4>
              <TopologyEntityMeasurements entity={ref} days={days} />
            </section>
          )}

          <section aria-label="Related alerts">
            <h4>Related alerts</h4>
            {notFound ? (
              <QueryError what="related alerts" query={detail} />
            ) : !detail.data ? (
              <LoadingState />
            ) : !detail.data.alerts.length ? (
              <EmptyState compact message="No alert has been raised about it." />
            ) : (
              <ul className="stack stack-sm" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                {detail.data.alerts.map((a) => (
                  <li key={a.id}>
                    <SeverityBadge severity={a.severity} size="sm" /> <Link to={alertDetailLink(a.id)}>{a.message}</Link>{' '}
                    <span className="text-muted">
                      {formatBackendDateTime(a.created_at)}
                      {a.acknowledged ? ' · acknowledged' : ' · open'}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {/* Its state, failover, expiry and SLA alerts and the vendor feed alerts about it, every state, by its key. */}
            <p style={{ margin: 'var(--space-2) 0 0', fontSize: '0.85em' }}>
              <Link to={subjectAlertsPath('entity', topologyEntityKey(ref), entity.name)}>
                {`All alerts of ${entity.name || 'this entity'}`}
              </Link>
            </p>
          </section>
        </div>
      )}
      {muting && entity && <MuteEntityModal target={entity} onClose={() => setMuting(false)} />}
    </Modal>
  );
}

/** Why the entity is listed: one line per reason, or that nothing is wrong. */
function Why({ entity }: { entity: TopologyAvailabilityEntity }) {
  const reasons = topologyEntityReasons(entity);
  if (!reasons.length) return <p className="text-muted">Up: nothing wrong reported.</p>;
  return (
    <ul aria-label="Why" style={{ margin: 'var(--space-2) 0 0', paddingLeft: 'var(--space-4)' }}>
      {reasons.map((r) => (
        <li key={r}>{r}</li>
      ))}
    </ul>
  );
}
