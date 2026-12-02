import { useId, useMemo, useState } from 'react';

import { useAccessPointHistory, type AccessPoint } from '@/api/wireless';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { formatBackendTimestamp } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';

import { formatUptimePct } from './helpers';
import { HOUR_WINDOWS } from './serviceMonitoring';
import { PeriodSelect } from './ServiceMonitoringParts';
import { AP_STATE_LABELS, clientPoints, utilizationSeries } from './wireless';

const PERIODS = HOUR_WINDOWS.map((w) => ({ value: w.hours, label: w.label }));

/** One AP over a period: its clients and the channel utilization of each radio, with its 30-day uptime and outages. */
export function AccessPointHistoryModal({
  ap,
  utilThreshold,
  onClose,
}: {
  ap: AccessPoint;
  utilThreshold: number;
  onClose: () => void;
}) {
  const fid = useId();
  const [hours, setHours] = useState(24);
  const query = useAccessPointHistory(ap.id, hours);
  const samples = query.data?.samples;
  const clients = useMemo(
    () => [{ name: 'Clients', data: clientPoints(samples ?? []), color: 'var(--primary)' }],
    [samples],
  );
  const utilization = useMemo(() => utilizationSeries(samples ?? []), [samples]);
  const threshold = useMemo(() => ({ value: utilThreshold, label: 'Alert' }), [utilThreshold]);
  const outages = query.data?.outages ?? [];

  return (
    <Modal isOpen onClose={onClose} title={`Access point: ${ap.name}`} size="large">
      <div className="stack">
        <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
            {[ap.controller, ap.model, ap.serial, ap.mac].filter(Boolean).join(' · ')}
          </span>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            <PeriodSelect id={`${fid}-period`} value={hours} options={PERIODS} onChange={setHours} />
          </div>
        </div>

        {query.error && !query.data ? (
          <QueryError what="access point history" query={query} />
        ) : query.isPending ? (
          <LoadingState />
        ) : (
          <>
            <StatGrid compact>
              <StatTile center label="State" value={AP_STATE_LABELS[ap.state]} hint={ap.raw_status || undefined} />
              <StatTile center label={`Uptime (${query.data?.days ?? 30} days)`} value={formatUptimePct(query.data?.uptime_pct)} />
              <StatTile center label="Clients" value={ap.clients ?? '-'} />
              <StatTile
                center
                label="Busiest radio"
                value={ap.max_utilization != null ? `${Math.round(ap.max_utilization)}%` : '-'}
              />
            </StatGrid>

            <div className="card">
              <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Clients</div>
              {clients[0].data.length === 0 ? (
                <EmptyState compact message="No client count read in this period." />
              ) : (
                <TimeSeriesChart series={clients} yAxisName="clients" yMin={0} height={200} />
              )}
            </div>

            <div className="card">
              <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Channel utilization (%)</div>
              {utilization.length === 0 ? (
                <EmptyState compact message="No channel utilization read in this period." />
              ) : (
                <TimeSeriesChart series={utilization} unit="%" yAxisName="%" yMin={0} yMax={100} height={220} threshold={threshold} />
              )}
            </div>

            <div className="card card-sm">
              <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Outages ({query.data?.days ?? 30} days)</div>
              {outages.length === 0 ? (
                <EmptyState compact message="No outage in this window." />
              ) : (
                <table className="data-table">
                  <thead>
                    <tr><th>Down from</th><th>Back at</th></tr>
                  </thead>
                  <tbody>
                    {outages.map((o) => (
                      <tr key={o.started_at}>
                        <td>{formatBackendTimestamp(o.started_at)}</td>
                        <td>{o.ended_at ? formatBackendTimestamp(o.ended_at) : 'Still down'}</td>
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
