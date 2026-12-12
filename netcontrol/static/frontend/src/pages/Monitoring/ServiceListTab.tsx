import { useId, useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useDeleteService, useEvaluateServices, useServices, type Service } from '@/api/serviceMonitoring';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { SummaryStrip } from '@/components/SummaryStrip';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { BusyButton } from '@/components/BusyButton';
import { clickableProps } from '@/lib/clickable';
import { parseDetailId, SERVICE_PARAM } from '@/lib/serviceMonitoringPaths';
import { useDetailParam, useParamFilter } from '@/lib/useLinkedParam';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { countTone, formatUptimePct, INACTIVE_OPACITY, slaStatusBadge } from './helpers';
import { ServiceDetailFromUrl } from './ServiceDetailModal';
import { ServiceFormModal } from './ServiceFormModal';
import { DAY_WINDOWS, DEFAULT_SERVICE_DAYS, formatMs, parseServiceDays, SERVICE_DAYS_PARAM, sortByStatus } from './serviceMonitoring';
import { PeriodSelect, ReasonLine, RowActions, StatusCell } from './ServiceMonitoringParts';
import { hasSlaTarget, memberCounts, serviceCounts, serviceReasonLine } from './services';

const PERIODS = DAY_WINDOWS.map((w) => ({ value: w.days, label: w.label }));

/** The SLA badges of a service: one per metric with a target. */
function SlaBadges({ service }: { service: Service }) {
  const items = (['uptime', 'latency'] as const).filter((m) => hasSlaTarget(service.sla, m));
  if (items.length === 0) return <span className="text-muted">-</span>;
  return (
    <span style={{ display: 'inline-flex', gap: '0.3rem', flexWrap: 'wrap' }}>
      {items.map((m) => {
        const badge = slaStatusBadge(service.sla_status?.[m]?.status ?? 'no_data');
        return (
          <span key={m} className={badge.cls}>
            {m === 'uptime' ? 'Uptime' : 'Latency'}: {badge.label}
          </span>
        );
      })}
    </span>
  );
}

export function ServiceListTab() {
  const fid = useId();
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth);
  const isAdmin = auth?.role === 'admin';
  const { alert } = useDialogs();
  const confirmDelete = useConfirmDelete();
  // The period (`?days=`) and the open detail (`?service=<id>`) live in the
  // URL, so a detail can be linked to and Back returns to the same list.
  const [daysParam, setDaysParam] = useParamFilter(SERVICE_DAYS_PARAM, parseServiceDays);
  const days = daysParam ?? DEFAULT_SERVICE_DAYS;
  const setDays = (d: number) => setDaysParam(d === DEFAULT_SERVICE_DAYS ? null : String(d));
  const detail = useDetailParam(SERVICE_PARAM, parseDetailId);
  const query = useServices(days);
  const del = useDeleteService();
  const evaluate = useEvaluateServices();
  const deleting = usePendingKeys<number>();
  const [editing, setEditing] = useState<Service | null>(null);
  const [creating, setCreating] = useState(false);

  const services = useMemo(() => sortByStatus(query.data?.services ?? []), [query.data]);
  const counts = serviceCounts(services);

  function handleEvaluate() {
    evaluate.mutate(undefined, {
      onSuccess: (r) => { void alert(`Evaluated ${r.services} service${r.services === 1 ? '' : 's'}.`); },
      onError: (e) => { void alert({ message: e.message, variant: 'error' }); },
    });
  }

  function handleDelete(s: Service) {
    return deleting.run(s.id, () => confirmDelete('service', s.name, () => del.mutateAsync(s.id)));
  }

  return (
    <div className="stack stack-sm">
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <PeriodSelect id={`${fid}-period`} value={days} options={PERIODS} onChange={setDays} />
        </div>
        <div style={{ display: 'flex', gap: '0.5rem' }}>
          {isAdmin && (
            <BusyButton className="btn btn-secondary" busy={evaluate.isPending} busyLabel="Evaluating…" onClick={handleEvaluate}>
              Evaluate now
            </BusyButton>
          )}
          {canWrite && <button className="btn btn-primary" onClick={() => setCreating(true)}>+ Add service</button>}
        </div>
      </div>
      <p className="text-muted" style={{ margin: 0, fontSize: '0.85em' }}>
        A service is a set of hosts, interfaces and probes. It is down when a required member is down or every
        member of a redundancy group is down, and degraded when only part of a redundancy group is down. Uptime
        counts degraded time as available and leaves out time with no known state.
      </p>

      {query.error && !query.data ? (
        <QueryError what="services" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : services.length === 0 ? (
        <EmptyState
          message="No services defined"
          description={canWrite ? 'Add a service to track a set of hosts, interfaces and probes as one.' : undefined}
        />
      ) : (
        <>
          <SummaryStrip
            items={[
              { label: 'Up', value: counts.up, tone: countTone(counts.up, 'success') },
              { label: 'Degraded', value: counts.degraded, tone: countTone(counts.degraded, 'warning') },
              { label: 'Down', value: counts.down, tone: countTone(counts.down, 'danger') },
              { label: 'Unknown', value: counts.unknown },
            ]}
          />
          <DataTable aria-label="Services">
            <thead>
              <tr>
                <th>Name</th>
                <th>Status</th>
                <th>Members</th>
                <th>Uptime ({days}d)</th>
                <th>Latency</th>
                <th>SLA</th>
                {canWrite && <th aria-label="Actions" />}
              </tr>
            </thead>
            <tbody>
              {services.map((s) => {
                const m = memberCounts(s.members);
                return (
                  <tr key={s.id} className="row-clickable" {...clickableProps(() => detail.open(s.id), { role: null })}>
                    <td style={{ opacity: s.enabled ? 1 : INACTIVE_OPACITY }}>
                      <strong>{s.name}</strong>
                      {!s.enabled && <span className="text-muted" style={{ fontSize: '0.8em', marginLeft: '0.4rem' }}>(disabled)</span>}
                      {s.description && <div className="text-muted" style={{ fontSize: '0.8em' }}>{s.description}</div>}
                    </td>
                    <td>
                      <StatusCell status={s.status} since={s.status_since} />
                      <ReasonLine text={serviceReasonLine({ ...s, status_since: null })} />
                    </td>
                    <td>
                      {m.total}
                      {m.down > 0 && <span style={{ color: 'var(--danger)', marginLeft: '0.4rem' }}>({m.down} down)</span>}
                    </td>
                    <td>{formatUptimePct(s.availability?.uptime_pct)}</td>
                    <td>{formatMs(s.availability?.latency_avg_ms)}</td>
                    <td><SlaBadges service={s} /></td>
                    {canWrite && (
                      <RowActions>
                        <button className="btn btn-sm btn-secondary" onClick={() => setEditing(s)}>Edit</button>
                        <DeleteButton
                          busy={deleting.isPending(s.id)}
                          aria-label={`Delete service ${s.name}`}
                          onClick={() => void handleDelete(s)}
                        />
                      </RowActions>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </DataTable>
        </>
      )}

      <ServiceDetailFromUrl id={detail.value} days={days} onClose={detail.close} />
      {/* Mounted only while open so the pickers' queries do not run behind a closed modal. */}
      {(creating || editing) && (
        <ServiceFormModal
          key={editing?.id ?? 'new'}
          service={editing}
          onClose={() => { setEditing(null); setCreating(false); }}
        />
      )}
    </div>
  );
}
