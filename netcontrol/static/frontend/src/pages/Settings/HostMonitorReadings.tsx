import type { CveCheck } from '@/api/hostMonitor';
import type { DockerReading } from '@/api/serverAgents';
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
