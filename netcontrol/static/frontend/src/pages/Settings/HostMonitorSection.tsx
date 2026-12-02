import { Link } from 'react-router';

import { useHostMonitor } from '@/api/hostMonitor';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { checkStatus } from '@/lib/hostCheckStatus';

import { CveResults, DockerResults } from './HostMonitorReadings';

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
          <DockerResults docker={docker} />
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
