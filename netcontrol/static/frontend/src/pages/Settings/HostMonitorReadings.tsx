import { useState } from 'react';

import { useMetricsQuery } from '@/api/dashboard';
import { useDeviceName } from '@/pages/DeviceDetail/useDeviceName';
import type { CveCheck, PackagesCheck } from '@/api/hostMonitor';
import type { DockerReading, MdArray, SmartReading, StorageReading } from '@/api/serverAgents';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { cveUrl } from '@/lib/cve';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import { checkStatus, cveCheckStatus } from '@/lib/hostCheckStatus';
import { statusTone } from '@/lib/severity';
import { metricPoints as points } from '@/lib/metricPoints';

/**
 * `assessed`: the check is Plexus's assessment of a reported package list
 * (its states read differently from a check the host ran itself).
 */
export function CveResults({ check, assessed = false }: { check?: CveCheck; assessed?: boolean }) {
  if (check?.status !== 'ok') return <p>{assessed ? cveCheckStatus(check) : checkStatus(check)}</p>;
  return (
    <>
      <p>
        {check.total ?? 'Unknown'} findings
        {check.counts && Object.keys(check.counts).length > 0 && ` (${Object.entries(check.counts).map(([level, n]) => `${n} ${level}`).join(', ')})`}
        {check.feed_fetched_at && ` · ${assessed ? 'Assessed by Plexus against the feed downloaded' : 'Feed downloaded'} ${formatBackendDateTime(check.feed_fetched_at)}`}
      </p>
      {!!check.incomplete && <Callout tone="warning">{check.incomplete} advisory checks could not be evaluated.</Callout>}
      {!!check.findings?.length && (
        <details>
          <summary>Show {check.findings.length} findings</summary>
          <ul>{check.findings.map((row) => (
            <li key={JSON.stringify([row.id, row.package, row.installed, row.fixed])}>
              {cveUrl(row.id) ? (
                <a href={cveUrl(row.id)} target="_blank" rel="noreferrer">{row.id}</a>
              ) : row.id}
              {' · '}{row.severity}
              {row.package && ` · ${row.package} ${row.installed ?? ''}`}
              {row.fixed && ` → ${row.fixed}`}
            </li>
          ))}</ul>
        </details>
      )}
    </>
  );
}

function mdProblem(array: MdArray) {
  return array.state !== 'active' || array.failed > 0 || (array.working ?? 0) < (array.devices ?? 0);
}

function mdSummary(array: MdArray) {
  return [
    `${array.name}${array.level ? ` (${array.level})` : ''}: ${array.state}${array.read_only ? ', read-only' : ''}`,
    array.devices != null && `${array.working ?? 'unknown'} of ${array.devices} devices working`,
    array.failed > 0 && `${array.failed} failed`,
    array.spares > 0 && `${array.spares} spare`,
    array.sync && `${array.sync}${array.progress != null ? ` ${array.progress}%` : ''}`,
  ].filter(Boolean).join(' · ');
}

const SMART_LABEL = { passed: 'Passed', failing: 'Failing', unknown: 'Unknown (standby, unsupported or unreadable)' } as const;

const WINDOWS_STORAGE = [
  ['physical_disks', 'Physical disks'], ['pools', 'Storage pools'], ['virtual_disks', 'Virtual disks'],
] as const;

export function StorageResults({ storage, smart, windows = false }: { storage?: StorageReading; smart?: SmartReading; windows?: boolean }) {
  if (windows || storage?.windows) {
    return (
      <div>
        <h5>Storage health</h5>
        {WINDOWS_STORAGE.map(([key, label]) => {
          const check = storage?.windows?.[key];
          if (check?.status !== 'ok') return <p key={key}><strong>{label}:</strong> Unknown{check && ' (collection failed)'}</p>;
          return (
            <div key={key}>
              <p><strong>{label}:</strong> {check.total ? `${check.items.length} of ${check.total} shown` : 'None'}</p>
              {!!check.items.length && <ul>{check.items.map((item, index) => (
                <li key={`${item.name}-${index}`}>
                  {item.name}{item.read_only && ' (read-only)'}:{' '}
                  <Badge tone={item.health === 'healthy' ? 'success' : statusTone(item.health)} size="sm">
                    {item.health[0].toUpperCase() + item.health.slice(1)}
                  </Badge>
                </li>
              ))}</ul>}
            </div>
          );
        })}
      </div>
    );
  }
  const arrays = storage?.md.arrays ?? [];
  const pools = storage?.zfs.pools ?? [];
  const disks = smart?.disks ?? [];
  return (
    <div>
      <h5>Storage health</h5>
      <p><strong>Linux md arrays:</strong> {storage?.md.status === 'ok' ? (arrays.length ? '' : 'None') : checkStatus(storage?.md)}</p>
      {!!arrays.length && <ul>{arrays.map((array) => (
        <li key={array.name}>{mdProblem(array) && <><Badge tone="danger" size="sm">Problem</Badge>{' '}</>}{mdSummary(array)}</li>
      ))}</ul>}
      <p><strong>ZFS pools:</strong> {storage?.zfs.status === 'ok' ? (pools.length ? '' : 'None') : checkStatus(storage?.zfs)}</p>
      {!!pools.length && <ul>{pools.map((pool) => (
        <li key={pool.name}>{pool.name}: <Badge tone={pool.health === 'ONLINE' ? 'success' : 'danger'} size="sm">{pool.health}</Badge></li>
      ))}</ul>}
      <p><strong>SMART health:</strong> {smart?.status === 'ok'
        ? (disks.length ? `${disks.length} of ${smart.total ?? 'unknown'} disks read` : 'No disks found')
        : checkStatus(smart)}</p>
      {!!disks.length && <ul>{disks.map((disk) => (
        <li key={disk.name}>{disk.name}: <Badge tone={disk.health === 'failing' ? 'danger' : disk.health === 'passed' ? 'success' : 'neutral'} size="sm">{SMART_LABEL[disk.health]}</Badge></li>
      ))}</ul>}
    </div>
  );
}

export function DockerResults({ docker }: { docker?: DockerReading }) {
  const rows = docker?.containers ?? [];
  return (
    <div>
      <h4>Docker containers</h4>
      {docker?.status !== 'ok' ? <p>{checkStatus(docker)}</p> : (
        <>
          <p>{rows.length} of {docker.total ?? 'unknown'} containers shown</p>
          {rows.length > 0 && (
            <div className="table-wrapper">
              <table className="data-table" aria-label="Docker containers">
                <thead><tr><th>Name</th><th>Image</th><th>State</th><th>Health</th><th>Restarts</th></tr></thead>
                <tbody>{rows.map((row) => (
                  <tr key={row.id}>
                    <td>{row.name}</td><td>{row.image}</td><td>{row.state}</td>
                    <td>{row.health ?? 'No health check'}</td><td>{row.restarts}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** The package list a collector reported, which Plexus assesses for CVEs. */
export function PackageInventory({ packages }: { packages?: PackagesCheck }) {
  if (!packages) return null;
  return (
    <p>
      <strong>Installed packages reported:</strong>{' '}
      {packages.status === 'ok'
        ? `${packages.total ?? 'Unknown'}${packages.manager ? ` (${packages.manager})` : ''}`
        : checkStatus(packages)}
    </p>
  );
}

/** Package CVEs and pending updates over time, one sample per posture report. */
export function PostureHistory({ hostId }: { hostId: number }) {
  const deviceName = useDeviceName(hostId);
  const [range, setRange] = useState('7d');
  const opts = { host: String(hostId), range, refetchInterval: 300_000 } as const;
  const critical = useMetricsQuery({ ...opts, metric: 'server_cves_critical' });
  const high = useMetricsQuery({ ...opts, metric: 'server_cves_high' });
  const updates = useMetricsQuery({ ...opts, metric: 'server_updates_pending' });
  const queries = [critical, high, updates];
  const failed = queries.find((query) => query.isError);
  return (
    <section>
      <h5>Posture history</h5>
      <label>
        Range{' '}
        <select className="form-select" value={range} onChange={(event) => setRange(event.target.value)}>
          <option value="7d">7 days</option><option value="30d">30 days</option>
        </select>
      </label>
      {failed && <QueryError what="posture history" query={failed} />}
      {!failed && queries.some((query) => query.isLoading) && <LoadingState />}
      {queries.some((query) => !!query.data?.count) ? (
        <TimeSeriesChart yMin={0} downloadName={`Posture ${deviceName}`} series={[
          { name: 'Critical CVEs', data: points(critical.data?.data ?? []) },
          { name: 'High CVEs', data: points(high.data?.data ?? []) },
          { name: 'Pending updates', data: points(updates.data?.data ?? []) },
        ]} />
      ) : queries.every((query) => query.isSuccess) && <p>No posture samples in this range.</p>}
    </section>
  );
}
