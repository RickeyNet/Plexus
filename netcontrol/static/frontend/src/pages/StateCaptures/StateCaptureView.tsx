import { type StateArea, type StateCaptureHost, useCompareStateCaptures, useStateCapture } from '@/api/stateCaptures';
import { StatusBadge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { runCounts, runTarget } from '@/pages/Jobs/commandRuns';

import { captureTitle, differenceSummary } from './stateCaptures';
import { StateHostDiffs } from './StateHostDiffs';

const COLUMNS: { area: StateArea; label: string }[] = [
  { area: 'routes', label: 'Routes' },
  { area: 'neighbors', label: 'Neighbors' },
  { area: 'interfaces', label: 'Interfaces' },
  { area: 'mac', label: 'MAC' },
  { area: 'arp', label: 'ARP' },
  { area: 'stp', label: 'Spanning tree' },
  { area: 'trunks', label: 'Trunks' },
  { area: 'port_channels', label: 'Port-channels' },
  { area: 'modules', label: 'Modules' },
  { area: 'stack', label: 'Stack' },
  { area: 'environment', label: 'Power and fans' },
  { area: 'cdp_lldp', label: 'CDP/LLDP' },
  { area: 'fhrp', label: 'HSRP/VRRP' },
  { area: 'vlans', label: 'VLANs' },
  { area: 'poe', label: 'PoE' },
  { area: 'err_disabled', label: 'Err-disabled' },
];

/** Why the device, or some of its areas, could not be read. */
function hostNote(host: StateCaptureHost): string {
  if (host.error) return host.error;
  return COLUMNS.filter(({ area }) => host.areas[area]?.status === 'failed')
    .map(({ area, label }) => `${label}: ${host.areas[area]?.error}`)
    .join('; ');
}

/** One capture: how many entries each device held. */
export function StateCaptureView({ captureId, onBack }: { captureId: number; onBack: () => void }) {
  const query = useStateCapture(captureId);
  const capture = query.data;
  return (
    <div className="stack">
      <div className="toolbar">
        <button type="button" className="btn btn-secondary" onClick={onBack}>Back to captures</button>
      </div>
      {query.isError && !capture ? (
        <QueryError what="this capture" query={query} />
      ) : !capture ? (
        <LoadingState />
      ) : (
        <>
          <div className="card card-sm">
            <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
              {captureTitle(capture)} <StatusBadge status={capture.status} size="sm" />
            </div>
            <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>
              {runTarget(capture)} • {formatBackendDateTime(capture.created_at)} • by {capture.created_by}
              {runCounts(capture) && <> • {runCounts(capture)}</>}
            </div>
          </div>
          {capture.status === 'interrupted' && (
            <Callout tone="warning">
              Plexus stopped before this capture ended. The devices read until then are kept; take a new capture for the rest.
            </Callout>
          )}
          <DataTable>
            <thead>
              <tr>
                <th>Device</th>
                <th>Status</th>
                {COLUMNS.map((c) => <th key={c.area}>{c.label}</th>)}
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {capture.hosts.map((host) => (
                <tr key={host.id}>
                  <td><DeviceLink hostId={host.host_id} name={host.hostname} address={host.ip_address} /></td>
                  <td><StatusBadge status={host.status} size="sm" /></td>
                  {COLUMNS.map(({ area }) => {
                    const read = host.areas[area];
                    return <td key={area}>{read?.status === 'ok' ? formatCount(read.count) : '-'}</td>;
                  })}
                  <td>{hostNote(host)}</td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </>
      )}
    </div>
  );
}

/** What changed between two captures, device by device. */
export function StateCaptureCompare({
  beforeId,
  afterId,
  onBack,
}: {
  beforeId: number;
  afterId: number;
  onBack: () => void;
}) {
  const query = useCompareStateCaptures(beforeId, afterId);
  const data = query.data;
  return (
    <div className="stack">
      <div className="toolbar">
        <button type="button" className="btn btn-secondary" onClick={onBack}>Back to captures</button>
      </div>
      {query.isError && !data ? (
        <QueryError what="the comparison" query={query} />
      ) : !data ? (
        <LoadingState />
      ) : (
        <>
          <div className="card card-sm">
            <div style={{ fontWeight: 600 }}>{differenceSummary(data.hosts)}</div>
            <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>
              {`From ${captureTitle(data.before)} (${formatBackendDateTime(data.before.created_at)}) to ${captureTitle(data.after)} (${formatBackendDateTime(data.after.created_at)})`}
            </div>
          </div>
          {data.hosts.length === 0 ? (
            <EmptyState message="The two captures have no device in common" />
          ) : (
            <StateHostDiffs hosts={data.hosts} />
          )}
        </>
      )}
    </div>
  );
}
