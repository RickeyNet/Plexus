import { useId, useMemo, useState } from 'react';
import { Link } from 'react-router';

import { useProbeResults, type Probe } from '@/api/serviceMonitoring';
import { DefinitionList } from '@/components/DefinitionList';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { TracePathLink } from '@/components/TracePathLink';
import { formatBackendTimestamp } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import { probeTrace, tracePath } from '@/lib/tracePath';

import { formatUptimePct } from './helpers';
import { AppFactsPanel } from './ProbeAppFacts';
import { failedChecks, latencyPoints, probeReasonLine, probeTargetText } from './probes';
import { formatLossPct, formatMs, HOUR_WINDOWS, subjectAlertsLink } from './serviceMonitoring';
import { DetailNotFound, PeriodSelect, StatusCell } from './ServiceMonitoringParts';

const PERIODS = HOUR_WINDOWS.map((w) => ({ value: w.hours, label: w.label }));

/**
 * The detail of the probe the URL names (`?probe=<id>`, `lib/serviceMonitoringPaths.ts`)
 * among the listed `probes`, or nothing. `ready`: the list has loaded, so an
 * id it lacks is a probe that is gone or not visible.
 */
export function ProbeDetailFromUrl({
  id,
  probes,
  ready,
  onClose,
}: {
  id: number | null;
  probes: readonly Probe[];
  ready: boolean;
  onClose: () => void;
}) {
  if (id == null || !ready) return null;
  const probe = probes.find((p) => p.id === id);
  if (!probe) return <DetailNotFound what="probe" onClose={onClose} />;
  return <ProbeResultsModal key={probe.id} probe={probe} onClose={onClose} />;
}

/**
 * One probe: its state, why it is flagged, its inventory device and its
 * alerts, then the checks of a period (summary, latency chart, the failed
 * checks).
 */
export function ProbeResultsModal({ probe, onClose }: { probe: Probe; onClose: () => void }) {
  const fid = useId();
  const [hours, setHours] = useState(24);
  const query = useProbeResults(probe.id, hours);
  const results = query.data?.results;
  const series = useMemo(
    () => [{ name: 'Latency', data: latencyPoints(results ?? []), color: 'var(--primary)' }],
    [results],
  );
  const failed = useMemo(() => failedChecks(results ?? []), [results]);
  const summary = query.data?.summary;
  const why = probeReasonLine(probe);
  const trace = probeTrace(probe);

  return (
    <Modal isOpen onClose={onClose} title={`Probe: ${probe.name}`} size="large">
      <div className="stack">
        <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: 'var(--space-4)', alignItems: 'center', flexWrap: 'wrap', fontSize: '0.9em' }}>
            <StatusCell status={probe.status} since={probe.status_since} />
            <code>{probeTargetText(probe)}</code>
          </div>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            {trace && (
              <TracePathLink
                to={tracePath(trace)}
                className="btn btn-sm btn-secondary"
                title="Trace through the routes, policies and NAT Plexus collected, from where the probe runs to what it checks"
              >
                Trace path
              </TracePathLink>
            )}
            <PeriodSelect id={`${fid}-period`} value={hours} options={PERIODS} onChange={setHours} />
          </div>
        </div>

        <DefinitionList
          label="Probe"
          rows={[
            ['Why', why || 'Nothing flagged.'],
            ['Device', probe.host_id != null ? <DeviceLink hostId={probe.host_id} name={probe.hostname} /> : 'None (not on an inventory device)'],
            ['Alerts', <Link key="a" to={subjectAlertsLink('probe', probe.id, probe.name)}>{`Alerts of probe ${probe.name}`}</Link>],
          ]}
        />

        {query.error && !query.data ? (
          <QueryError what="probe results" query={query} />
        ) : query.isPending ? (
          <LoadingState />
        ) : (
          <>
            <StatGrid compact>
              <StatTile center label="Uptime" value={formatUptimePct(summary?.uptime_pct)} hint={`${summary?.up_checks ?? 0} of ${summary?.checks ?? 0} checks up`} />
              <StatTile center label="Avg latency" value={formatMs(summary?.latency_avg_ms)} />
              <StatTile center label="Max latency" value={formatMs(summary?.latency_max_ms)} />
              {probe.probe_type === 'icmp' && <StatTile center label="Avg loss" value={formatLossPct(summary?.packet_loss_avg_pct)} />}
            </StatGrid>

            <div className="card">
              <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Latency (ms)</div>
              {series[0].data.length === 0 ? (
                <EmptyState compact message="No latency measured in this period." />
              ) : (
                <TimeSeriesChart series={series} downloadName={`Latency ${probe.name}`} unit=" ms" yAxisName="ms" yMin={0} height={220} />
              )}
            </div>

            {probe.probe_type === 'app' && (
              <div className="card card-sm">
                <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Application</div>
                {probe.app ? (
                  <AppFactsPanel app={probe.app} />
                ) : (
                  <EmptyState compact message="Nothing read from the application yet." />
                )}
              </div>
            )}

            <div className="card card-sm">
              <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Recent failed checks</div>
              {failed.length === 0 ? (
                <EmptyState compact message="No failed checks in this period." />
              ) : (
                <table className="data-table">
                  <thead>
                    <tr><th>Checked</th><th>Latency</th><th>Detail</th></tr>
                  </thead>
                  <tbody>
                    {failed.map((r, i) => (
                      // Two checks can finish in the same second (a manual
                      // run beside the scheduled one): the index keeps keys unique.
                      <tr key={`${r.checked_at}-${i}`}>
                        <td style={{ whiteSpace: 'nowrap' }}>{formatBackendTimestamp(r.checked_at)}</td>
                        <td>{formatMs(r.latency_ms)}</td>
                        <td>{r.detail || '-'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
