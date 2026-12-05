import { useId } from 'react';

import { useHostMonitor, useHostMonitorSettings, useSaveHostMonitorSettings } from '@/api/hostMonitor';
import { useHostOptions } from '@/api/inventory';
import { Callout } from '@/components/Callout';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { checkStatus } from '@/lib/hostCheckStatus';

import { CveResults, DockerResults, PackageInventory, PostureHistory } from './HostMonitorReadings';
import { OsCveFeedStatus } from './OsCveFeedStatus';
import { SectionCard } from './SectionCard';

/** The inventory host this Plexus server is: Plexus keeps the report's alerts and history on it. */
function AlertHost() {
  const settings = useHostMonitorSettings();
  const save = useSaveHostMonitorSettings();
  const hosts = useHostOptions();
  const fid = useId();
  const current = settings.data?.host_id ?? null;
  return (
    <div className="stack stack-sm">
      <h4>Alerts and history</h4>
      {settings.isError && <QueryError what="host monitoring settings" query={settings} />}
      {hosts.isError && <QueryError what="inventory hosts" query={hosts} />}
      {save.isError && <Callout tone="danger">{save.error.message}</Callout>}
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-host`}>Inventory host of this Plexus server</label>
        <select id={`${fid}-host`} className="form-select" value={current ?? ''} disabled={!settings.data || !hosts.data || save.isPending}
          onChange={(event) => save.mutate({ host_id: event.target.value ? Number(event.target.value) : null })}>
          <option value="">None (no alerts or history)</option>
          {hosts.data?.map((option) => <option key={option.id} value={option.id}>{option.label} ({option.group_name})</option>)}
        </select>
        <p className="form-help">Package CVEs, an inactive or allow-by-default firewall, unhealthy containers and a missing or stale report raise alerts on this host, and the report&apos;s posture history is kept there.</p>
      </div>
      {current != null && <PostureHistory hostId={current} />}
    </div>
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
    <SectionCard title="Host monitoring" description="This Ubuntu server, as read by the host collector.">
      <div className="stack stack-sm" aria-label="Ubuntu host monitoring" role="group">
        {query.isError && <QueryError what="Ubuntu host status" query={query} />}
        {!data && !query.isError && <LoadingState />}
        {data?.status === 'not_configured' && (
          <p>Not configured. <GuideLink guide="Ubuntu-Host-Monitoring">Install the host collector</GuideLink> to monitor this server.</p>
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
              <h4>Pending APT updates</h4>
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
              <h4>Ubuntu package CVEs</h4>
              <PackageInventory packages={report.packages} />
              <CveResults check={ubuntu_cves} assessed={!!report.packages} />
            </div>
            <DockerResults docker={docker} />
            <div>
              <h4>Docker image CVEs</h4>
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
        <OsCveFeedStatus />
        {data && data.status !== 'not_configured' && <AlertHost />}
      </div>
    </SectionCard>
  );
}
