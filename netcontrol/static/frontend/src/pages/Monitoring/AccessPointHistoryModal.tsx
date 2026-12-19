import { useId, useMemo, useState } from 'react';
import { Link } from 'react-router';

import { useAccessPointHistory, type AccessPoint } from '@/api/wireless';
import { Badge } from '@/components/Badge';
import { DefinitionList } from '@/components/DefinitionList';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { formatBackendTimestamp } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';

import { formatUptimePct } from './helpers';
import { HOUR_WINDOWS } from './serviceMonitoring';
import { PeriodSelect } from './ServiceMonitoringParts';
import {
  AP_PARAM,
  AP_STATE_LABELS,
  AP_STATE_TONES,
  apAlertsLink,
  apReasons,
  clientPoints,
  parseApId,
  utilizationSeries,
  type ApThresholds,
} from './wireless';

const PERIODS = HOUR_WINDOWS.map((w) => ({ value: w.hours, label: w.label }));

/**
 * The detail of the access point the URL names (`?ap=<id>`), or nothing.
 * `lookup`: the APs the page read, whose row shows while the detail loads.
 * Close drops the parameter.
 */
export function AccessPointDetailFromUrl({ lookup, limits }: { lookup: readonly AccessPoint[]; limits: ApThresholds }) {
  const [apId] = useParamFilter(AP_PARAM, parseApId);
  const setParams = useSetParams();
  if (apId == null) return null;
  return (
    <AccessPointHistoryModal
      key={apId}
      apId={apId}
      initial={lookup.find((a) => a.id === apId) ?? null}
      limits={limits}
      onClose={() => setParams({ [AP_PARAM]: null })}
    />
  );
}

/**
 * The detail of one AP (its URL: `?ap=<id>` on the Wireless tab or its
 * controller's device page): its state and why it is down or busy, its
 * controller's device page, its alerts, and over a period its clients and the
 * channel utilization of each radio, with its 30-day uptime and outages.
 * `initial`: the list row, shown while the detail loads.
 */
export function AccessPointHistoryModal({
  apId,
  initial,
  limits,
  onClose,
}: {
  apId: number;
  initial?: AccessPoint | null;
  limits: ApThresholds;
  onClose: () => void;
}) {
  const fid = useId();
  const [hours, setHours] = useState(24);
  const query = useAccessPointHistory(apId, hours);
  const utilThreshold = limits.utilThreshold;
  const ap = query.data?.access_point ?? initial ?? null;
  const samples = query.data?.samples;
  const clients = useMemo(
    () => [{ name: 'Clients', data: clientPoints(samples ?? []), color: 'var(--primary)' }],
    [samples],
  );
  const utilization = useMemo(() => utilizationSeries(samples ?? []), [samples]);
  const threshold = useMemo(() => ({ value: utilThreshold, label: 'Alert' }), [utilThreshold]);
  const outages = query.data?.outages ?? [];
  const reasons = ap ? apReasons(ap, limits) : [];

  if (!ap) {
    return (
      <Modal isOpen onClose={onClose} title="Access point" size="large">
        {query.error ? <QueryError what="access point" query={query} /> : <LoadingState />}
      </Modal>
    );
  }

  return (
    <Modal isOpen onClose={onClose} title={`Access point: ${ap.name}`} size="large">
      <div className="stack">
        <DefinitionList
          label="Access point"
          rows={[
            ['State', <Badge key="s" tone={AP_STATE_TONES[ap.state]} size="sm">{AP_STATE_LABELS[ap.state]}</Badge>],
            [
              'Why',
              reasons.length === 0 ? (
                'Joined and within its thresholds.'
              ) : (
                <div key="why">{reasons.map((line) => <div key={line}>{line}</div>)}</div>
              ),
            ],
            [
              'Controller',
              ap.host_id != null ? (
                <DeviceLink key="c" hostId={ap.host_id} name={ap.controller} />
              ) : (
                `${ap.controller || '-'} (Meraki organization)`
              ),
            ],
            ['Alerts', <Link key="a" to={apAlertsLink(ap)}>{`Alerts of ${ap.name || ap.mac}`}</Link>],
          ]}
        />
        <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
            {[ap.model, ap.serial, ap.mac, ap.location || ap.network].filter(Boolean).join(' · ')}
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
                <TimeSeriesChart series={clients} downloadName={`Clients ${ap.name}`} yAxisName="clients" yMin={0} height={200} />
              )}
            </div>

            <div className="card">
              <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Channel utilization (%)</div>
              {utilization.length === 0 ? (
                <EmptyState compact message="No channel utilization read in this period." />
              ) : (
                <TimeSeriesChart series={utilization} downloadName={`Channel utilization ${ap.name}`} unit="%" yAxisName="%" yMin={0} yMax={100} height={220} threshold={threshold} />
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
