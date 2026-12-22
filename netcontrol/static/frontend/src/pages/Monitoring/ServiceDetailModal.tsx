import { useMemo } from 'react';
import { Link } from 'react-router';

import { useService, type ServiceDetail, type ServiceMember, type ServiceSlaStatusValue } from '@/api/serviceMonitoring';
import { Badge, StatusBadge } from '@/components/Badge';
import { DefinitionList } from '@/components/DefinitionList';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { formatBackendDateTime, parseBackendDate } from '@/lib/datetime';
import { devicePath } from '@/lib/devicePath';
import { probePath } from '@/lib/serviceMonitoringPaths';
import { TimeSeriesChart } from '@/lib/echart';

import { formatUptime, formatUptimePct, slaStatusBadge } from './helpers';
import { formatLossPct, formatMs, subjectAlertsLink } from './serviceMonitoring';
import { StatusCell } from './ServiceMonitoringParts';
import { groupMembers, hasSlaTarget, MEMBER_TYPE_LABELS, serviceCauses } from './services';

/** The detail of the service the URL names (`?service=<id>`, `lib/serviceMonitoringPaths.ts`), or nothing. */
export function ServiceDetailFromUrl({ id, days, onClose }: { id: number | null; days: number; onClose: () => void }) {
  if (id == null) return null;
  return <ServiceDetailModal key={id} serviceId={id} days={days} onClose={onClose} />;
}

/** A member's name, linked to what it is: the device, the device's interface, or the probe's detail. */
function MemberLink({ member }: { member: ServiceMember }) {
  if (member.member_type === 'probe') {
    const name = member.probe_name || (member.probe_id != null ? `Probe #${member.probe_id}` : '-');
    return member.probe_id != null ? <Link to={probePath(member.probe_id)}>{name}</Link> : <>{name}</>;
  }
  if (member.member_type === 'interface' && member.host_id != null) {
    return (
      <>
        <DeviceLink hostId={member.host_id} name={member.hostname} />{' '}
        <Link to={devicePath(member.host_id, 'interfaces', { if: member.if_name || undefined })}>{member.if_name}</Link>
      </>
    );
  }
  return <DeviceLink hostId={member.host_id} name={member.hostname} />;
}

/**
 * One service: its state, what brought it down (the required members or
 * redundancy groups, `serviceCauses`), its alerts, its members by
 * redundancy group (each linked), availability, daily uptime and status
 * history.
 */
export function ServiceDetailModal({ serviceId, days, onClose }: { serviceId: number; days: number; onClose: () => void }) {
  const query = useService(serviceId, days);
  return (
    <Modal isOpen onClose={onClose} title={`Service: ${query.data?.name ?? `#${serviceId}`}`} size="large">
      {query.error && !query.data ? (
        <QueryError what="service" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : (
        <ServiceDetailBody service={query.data} days={days} />
      )}
    </Modal>
  );
}

function ServiceDetailBody({ service, days }: { service: ServiceDetail; days: number }) {
  const a = service.availability;
  const groups = groupMembers(service.members);
  const causes = serviceCauses(service);
  const causeGroups = new Set(causes.map((c) => c.group).filter(Boolean));
  return (
    <div className="stack">
      <div style={{ display: 'flex', gap: 'var(--space-5)', flexWrap: 'wrap', alignItems: 'center', fontSize: '0.9em' }}>
        <StatusCell status={service.status} since={service.status_since} />
        {!service.enabled && <span className="text-muted">(disabled)</span>}
        {service.description && <span className="text-muted">{service.description}</span>}
      </div>

      <DefinitionList
        label="Service"
        rows={[
          [
            'Why',
            causes.length === 0 ? (
              service.status === 'up' ? 'Nothing flagged.' : 'No member is down.'
            ) : (
              <div key="why">{causes.map((c) => <div key={c.text}>{c.text}</div>)}</div>
            ),
          ],
          ['Alerts', <Link key="a" to={subjectAlertsLink('service', service.id, service.name)}>{`Alerts of service ${service.name}`}</Link>],
        ]}
      />

      <StatGrid compact>
        <StatTile center label={`Uptime (${days}d)`} value={formatUptimePct(a?.uptime_pct)} />
        <StatTile center label="Avg latency" value={formatMs(a?.latency_avg_ms)} />
        <StatTile center label="Avg loss" value={formatLossPct(a?.packet_loss_avg_pct)} />
        <StatTile center label="Down" value={formatUptime(a?.down_seconds ?? 0)} />
        <StatTile center label="Degraded" value={formatUptime(a?.degraded_seconds ?? 0)} />
        <StatTile center label="Unknown" value={formatUptime(a?.unknown_seconds ?? 0)} />
      </StatGrid>

      <ServiceSlaSummary service={service} />

      <div className="card card-sm">
        <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Members</div>
        {groups.length === 0 ? (
          <EmptyState compact message="This service has no members." />
        ) : (
          groups.map((g) => (
            <div key={g.name || '(required)'} style={{ marginBottom: '0.75rem' }}>
              <div className="text-muted" style={{ fontSize: '0.85em', marginBottom: '0.25rem' }}>
                {g.name ? `Redundancy group: ${g.label}` : g.label}
                {causeGroups.has(g.name) && (g.members.every((m) => m.state === 'down') ? (
                  <Badge tone="danger" size="sm" style={{ marginLeft: '0.4rem' }}>all down</Badge>
                ) : (
                  <Badge tone="warning" size="sm" style={{ marginLeft: '0.4rem' }}>partly down</Badge>
                ))}
              </div>
              <table className="data-table">
                <thead>
                  <tr><th>Member</th><th>Type</th><th>State</th><th>Detail</th></tr>
                </thead>
                <tbody>
                  {g.members.map((m) => (
                    <tr key={m.id}>
                      <td><MemberLink member={m} /></td>
                      <td>{MEMBER_TYPE_LABELS[m.member_type] ?? m.member_type}</td>
                      <td><StatusBadge status={m.state} size="sm" /></td>
                      <td className="text-muted">{m.detail || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))
        )}
      </div>

      <DailyUptimeChart service={service} />
      <StatusHistory service={service} />
    </div>
  );
}

function ServiceSlaSummary({ service }: { service: ServiceDetail }) {
  const sla = service.sla;
  const rows: { key: string; label: string; value: string; target: string; status?: ServiceSlaStatusValue }[] = [];
  if (hasSlaTarget(sla, 'uptime')) {
    rows.push({
      key: 'uptime',
      label: 'Uptime',
      value: formatUptimePct(service.sla_status?.uptime?.value),
      target: `${sla.uptime_target_pct}% / ${sla.uptime_warning_pct}%`,
      status: service.sla_status?.uptime?.status,
    });
  }
  if (hasSlaTarget(sla, 'latency')) {
    rows.push({
      key: 'latency',
      label: 'Latency',
      value: formatMs(service.sla_status?.latency?.value),
      target: `${sla.latency_target_ms} ms / ${sla.latency_warning_ms} ms`,
      status: service.sla_status?.latency?.status,
    });
  }
  if (rows.length === 0) return null;
  return (
    <div className="card card-sm">
      <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>SLA ({sla.window_days} day window)</div>
      <table className="data-table">
        <thead>
          <tr><th>Metric</th><th>Value</th><th>Target / Warning</th><th>Status</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const badge = slaStatusBadge(r.status ?? 'no_data');
            return (
              <tr key={r.key}>
                <td>{r.label}</td>
                <td>{r.value}</td>
                <td>{r.target}</td>
                <td><span className={badge.cls}>{badge.label}</span></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function DailyUptimeChart({ service }: { service: ServiceDetail }) {
  const series = useMemo(() => {
    const data = (service.daily ?? []).flatMap((d) => (d.uptime_pct != null ? [{ time: d.day, value: d.uptime_pct }] : []));
    return [{ name: 'Uptime', data, color: 'var(--success)' }];
  }, [service.daily]);
  const values = series[0].data.map((p) => p.value);
  return (
    <div className="card">
      <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Daily uptime (%)</div>
      {values.length === 0 ? (
        <EmptyState compact message="No data" />
      ) : (
        <TimeSeriesChart series={series} downloadName={`Daily uptime ${service.name}`} area unit="%" yAxisName="%" yMin={Math.floor(Math.min(95, ...values))} yMax={100} height={200} />
      )}
    </div>
  );
}

function periodSeconds(startedAt: string, endedAt: string | null): number | null {
  const start = parseBackendDate(startedAt);
  const end = endedAt ? parseBackendDate(endedAt) : new Date();
  if (!start || !end) return null;
  return Math.max(0, Math.round((end.getTime() - start.getTime()) / 1000));
}

function StatusHistory({ service }: { service: ServiceDetail }) {
  const history = service.history ?? [];
  return (
    <div className="card card-sm">
      <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Status history</div>
      {history.length === 0 ? (
        <EmptyState compact message="No status changes recorded." />
      ) : (
        <table className="data-table">
          <thead>
            <tr><th>Status</th><th>From</th><th>To</th><th>Duration</th></tr>
          </thead>
          <tbody>
            {history.map((h) => (
              <tr key={`${h.started_at}-${h.status}`}>
                <td><StatusBadge status={h.status} size="sm" /></td>
                <td>{formatBackendDateTime(h.started_at)}</td>
                <td>{h.ended_at ? formatBackendDateTime(h.ended_at) : 'now'}</td>
                <td>{formatUptime(periodSeconds(h.started_at, h.ended_at))}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
