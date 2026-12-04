import type { CveCheck } from '@/api/hostMonitor';
import type { DockerReading, MdArray, SmartReading, StorageReading } from '@/api/serverAgents';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { formatBackendDateTime } from '@/lib/datetime';
import { checkStatus } from '@/lib/hostCheckStatus';

export function CveResults({ check }: { check?: CveCheck }) {
  if (check?.status !== 'ok') return <p>{checkStatus(check)}</p>;
  return (
    <>
      <p>
        {check.total ?? 'Unknown'} findings
        {check.counts && Object.keys(check.counts).length > 0 && ` (${Object.entries(check.counts).map(([level, n]) => `${n} ${level}`).join(', ')})`}
        {check.feed_fetched_at && ` · Feed downloaded ${formatBackendDateTime(check.feed_fetched_at)}`}
      </p>
      {!!check.incomplete && <Callout tone="warning">{check.incomplete} advisory checks could not be evaluated.</Callout>}
      {!!check.findings?.length && (
        <details>
          <summary>Show {check.findings.length} findings</summary>
          <ul>{check.findings.map((row) => (
            <li key={JSON.stringify([row.id, row.package, row.installed, row.fixed])}>
              {/^(CVE-\d{4}-\d{4,})$/.test(row.id) ? (
                <a href={`https://www.cve.org/CVERecord?id=${row.id}`} target="_blank" rel="noreferrer">{row.id}</a>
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

export function StorageResults({ storage, smart }: { storage?: StorageReading; smart?: SmartReading }) {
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
