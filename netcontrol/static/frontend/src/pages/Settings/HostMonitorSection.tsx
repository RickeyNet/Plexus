import { Link } from 'react-router';

import { type CveCheck, useHostMonitor } from '@/api/hostMonitor';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

const CHECK_STATUS = {
  error: 'Collection failed',
  unavailable: 'Not available',
  disabled: 'Disabled',
} as const;

function checkStatus(check?: { status: 'ok' | keyof typeof CHECK_STATUS }) {
  return check && check.status !== 'ok' ? CHECK_STATUS[check.status] : 'Unknown';
}

function CveResults({ check }: { check?: CveCheck }) {
  if (check?.status !== 'ok') return <p>{checkStatus(check)}</p>;
  return (
    <>
      <p>
        {check.total ?? 'Unknown'} findings
        {check.counts && Object.keys(check.counts).length > 0 && ` (${Object.entries(check.counts).map(([level, n]) => `${n} ${level}`).join(', ')})`}
        {check.feed_fetched_at && ` · Feed downloaded ${formatBackendDateTime(check.feed_fetched_at)}`}
      </p>
      {!!check.incomplete && (
        <Callout tone="warning">{check.incomplete} advisory checks could not be evaluated.</Callout>
      )}
      {check.findings && check.findings.length > 0 && (
        <details>
          <summary>Show {check.findings.length} findings</summary>
          <ul>
            {check.findings.map((row) => (
              <li key={JSON.stringify([row.id, row.package, row.installed, row.fixed])}>
                {/^(CVE-\d{4}-\d{4,})$/.test(row.id) ? (
                  <a href={`https://www.cve.org/CVERecord?id=${row.id}`} target="_blank" rel="noreferrer">{row.id}</a>
                ) : row.id}
                {' · '}{row.severity}
                {row.package && ` · ${row.package} ${row.installed ?? ''}`}
                {row.fixed && ` → ${row.fixed}`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

export function HostMonitorSection() {
  const query = useHostMonitor();
  const data = query.data;
  const report = data?.report;
  const checks = report?.checks;
  const { ufw, updates, unattended, ubuntu_cves, docker, image_cves } = checks ?? {};
  const rows = docker?.containers ?? [];
  const images = new Map(rows.map((row) => [row.image_id, row.image]));
  return (
    <section className="stack" aria-label="Ubuntu host monitoring">
      <h4>Ubuntu host monitoring</h4>
      {query.isError && <QueryError what="Ubuntu host status" query={query} />}
      {!data && !query.isError && <LoadingState />}
      {data?.status === 'not_configured' && (
        <p>Not configured. <Link to="/help/Ubuntu-Host-Monitoring">Install the host collector</Link> to monitor this server.</p>
      )}
      {data?.status === 'missing' && <Callout tone="warning">No report yet. Check the host collector timer and mount.</Callout>}
      {data?.status === 'invalid' && <Callout tone="warning">The host report could not be read or validated.</Callout>}
      {data?.status === 'stale' && <Callout tone="warning">Stale report. The readings below may no longer be current.</Callout>}
      {report && (
        <p>{report.supported ? `Ubuntu ${report.release} (${report.codename}) · ` : 'Unsupported host release · '}
          Kernel {report.kernel} · Last read {formatBackendDateTime(report.collected_at)}
        </p>
      )}
      {report?.supported && (
        <>
          {ufw?.status === 'ok' && (ufw.active === false || ufw.incoming === 'allow') && (
            <Callout tone="warning">{ufw.active === false ? 'UFW is inactive.' : 'UFW allows incoming traffic by default.'}</Callout>
          )}
          <p>
            <strong>UFW:</strong> {ufw?.status === 'ok' && ufw.active !== undefined ? (ufw.active ? `Active; default incoming: ${ufw.incoming ?? 'unknown'}` : 'Inactive') : checkStatus(ufw)}
            {' · '}<strong>APT automatic upgrades:</strong> {unattended?.status === 'ok' && unattended.configured !== undefined ? (unattended.configured ? 'Configured' : 'Not configured') : checkStatus(unattended)}
          </p>
          <div>
            <h5>Pending APT updates</h5>
            <p>{updates?.status === 'ok' ? `${updates.total ?? 'Unknown'} eligible package updates (local APT indexes)` : checkStatus(updates)}</p>
            {updates?.status === 'ok' && <p>APT refresh: {updates.indexes_refreshed_at ? formatBackendDateTime(updates.indexes_refreshed_at) : 'Unknown'}</p>}
            {updates?.reboot_required && <Callout tone="warning">Host reboot required.</Callout>}
            {updates?.packages && updates.packages.length > 0 && (
              <details>
                <summary>Show {updates.packages.length} package updates</summary>
                <ul>{updates.packages.map((pkg) => <li key={pkg.name}>{pkg.name}: {pkg.installed} → {pkg.candidate}</li>)}</ul>
              </details>
            )}
          </div>
          <div>
            <h5>Ubuntu package CVEs</h5>
            <CveResults check={ubuntu_cves} />
          </div>
          <div>
            <h5>Docker containers</h5>
            {docker?.status !== 'ok' ? <p>{checkStatus(docker)}</p> : (
              <>
                <p>{rows.length} of {docker.total ?? 'unknown'} containers shown</p>
                {rows.length > 0 && (
                  <div className="table-wrapper">
                    <table className="data-table" aria-label="Docker containers">
                      <thead><tr><th>Name</th><th>Image</th><th>State</th><th>Health</th><th>Restarts</th></tr></thead>
                      <tbody>
                        {rows.map((row) => (
                          <tr key={row.id}>
                            <td>{row.name}</td><td>{row.image}</td><td>{row.state}</td>
                            <td>{row.health ?? 'No health check'}</td><td>{row.restarts}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
          <div>
            <h5>Docker image CVEs</h5>
            {image_cves?.status !== 'ok' ? <p>{checkStatus(image_cves)}</p> : (
              <>
                <p>Scans attempted for {Object.keys(image_cves.images ?? {}).length} of {image_cves.total ?? 'unknown'} listed images</p>
                {Object.entries(image_cves.images ?? {}).map(([id, check]) => (
                  <div key={id}>
                    <strong>{images.get(id) ?? 'Local image'} ({id.slice(7, 19)})</strong>
                    <CveResults check={check} />
                  </div>
                ))}
              </>
            )}
          </div>
        </>
      )}
    </section>
  );
}
