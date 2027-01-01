import { useState } from 'react';

import { useMetricsQuery } from '@/api/dashboard';
import { useDeviceName } from '@/pages/DeviceDetail/useDeviceName';
import type { CveCheck, PackagesCheck } from '@/api/hostMonitor';
import type { AgentDetail, DockerReading, MdArray, SmartReading, StorageReading } from '@/api/serverAgents';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { cveUrl } from '@/lib/cve';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import { checkStatus, cveCheckStatus, windowsCveStatus } from '@/lib/hostCheckStatus';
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

const PROFILE_LABEL = { domain: 'Domain', private: 'Private', public: 'Public' } as const;

/** A yes or no reading; one the agent could not read is Unknown, never the good answer. */
function Reading({ value, good, yes, no }: { value?: boolean; good: boolean; yes: string; no: string }) {
  if (value == null) return <Badge tone="neutral" size="sm">Unknown</Badge>;
  return <Badge tone={value === good ? 'success' : 'danger'} size="sm">{value ? yes : no}</Badge>;
}

/** The Windows agent's posture readings: known vulnerabilities, firewall profiles, Microsoft Defender, updates and restart. */
export function WindowsPosture({ updates, unattended, firewall, defender, cves, packages }: NonNullable<AgentDetail['posture']>) {
  const profiles = firewall.profiles ?? [];
  const named = profiles.filter((profile) => profile.connected != null);
  // Plexus judges the profiles a connected network uses; all three when none is known to be in use.
  const judgedAll = named.length < profiles.length || !profiles.some((profile) => profile.connected);
  const age = defender?.signature_age_days;
  return (
    <>
      <div>
        <p><strong>Windows Firewall:</strong> {firewall.status === 'ok' ? '' : firewall.status === 'error' ? 'Unknown (collection failed)' : checkStatus(firewall)}</p>
        {firewall.status === 'ok' && (
          <ul>{profiles.map((profile) => (
            <li key={profile.name}>
              {PROFILE_LABEL[profile.name]}:{' '}
              <Reading value={profile.enabled} good yes="On" no="Off" />{' · Default inbound: '}
              {profile.inbound == null
                ? <Badge tone="neutral" size="sm">Unknown</Badge>
                : <Badge tone={profile.inbound === 'block' ? 'success' : 'danger'} size="sm">{profile.inbound === 'block' ? 'Block' : 'Allow'}</Badge>}
              {' · '}{profile.connected == null ? 'In use: unknown' : profile.connected ? 'In use' : judgedAll ? 'No connected network' : 'Not in use'}
            </li>
          ))}</ul>
        )}
      </div>
      <p><strong>Microsoft Defender:</strong>{' '}
        {!defender && 'Not reported by this agent'}
        {defender && defender.status === 'error' && 'Unknown (collection failed)'}
        {defender && defender.status !== 'ok' && defender.status !== 'error' && 'Not installed'}
        {defender?.status === 'ok' && defender.mode === 'off' && <Badge tone="danger" size="sm">Not running</Badge>}
        {defender?.status === 'ok' && defender.mode === 'passive' && 'Passive: another antivirus product protects this server'}
        {defender?.status === 'ok' && defender.mode !== 'off' && defender.mode !== 'passive' && (
          <>
            {defender.mode == null && <><Badge tone="neutral" size="sm">Running mode unknown</Badge>{' · '}</>}
            Antivirus: <Reading value={defender.antivirus_enabled} good yes="On" no="Off" />
            {' · Real-time protection: '}<Reading value={defender.realtime_enabled} good yes="On" no="Off" />
            {' · Definitions: '}{age == null
              ? <Badge tone="neutral" size="sm">Unknown</Badge>
              : <Badge tone={age > 7 ? 'danger' : 'success'} size="sm">{age === 1 ? '1 day old' : `${age} days old`}</Badge>}
          </>
        )}
      </p>
      <p><strong>Automatic updates:</strong>{' '}
        <Reading value={unattended?.status === 'ok' ? unattended.configured : undefined} good yes="Configured" no="Not configured" />
      </p>
      <p><strong>Pending updates:</strong>{' '}
        {updates.status === 'error' && 'Unknown (the update search failed)'}
        {updates.status !== 'ok' && updates.status !== 'error' && 'Not available: the Windows Update service is disabled'}
        {updates.status === 'ok' && (updates.total ?? 'Unknown: Windows has not completed a search for updates in the last 7 days')}
        {updates.status === 'ok' && <>{' · Last search for updates: '}{updates.indexes_refreshed_at ? formatBackendDateTime(updates.indexes_refreshed_at) : 'unknown'}</>}
      </p>
      <p><strong>Restart needed to finish updates:</strong>{' '}
        {updates.status === 'ok' ? <Reading value={updates.reboot_required} good={false} yes="Yes" no="No" /> : <Badge tone="neutral" size="sm">Unknown</Badge>}
      </p>
      {!!updates.packages?.length && (
        <details><summary>Show {updates.packages.length} of {updates.total ?? updates.packages.length} pending updates</summary><ul>
          {updates.packages.map((update, index) => (
            <li key={`${update.name}-${index}`}>{update.name === update.candidate ? update.name : `${update.name}: ${update.candidate}`}</li>
          ))}
        </ul></details>
      )}
      <div>
        <p><strong>Known vulnerabilities of this Windows build:</strong>{' '}
          {/* An agent that sends no installed updates is an earlier one: nothing was judged. */}
          {!packages && 'Not assessed: this server\'s reporting service does not send its exact build and installed updates yet. Update it.'}
          {packages && packages.status !== 'ok' && 'Not assessed: the installed updates could not be read on the server'}
          {packages?.status === 'ok' && cves?.status !== 'ok' && windowsCveStatus(cves)}
        </p>
        {packages?.status === 'ok' && cves?.status === 'ok' && (
          <>
            <CveResults check={cves} assessed />
            <p>Each finding names the update that fixes it and the build that has the fix. Judged from the build and the {packages.total ?? 'reported'} installed updates against Microsoft&apos;s security update data.</p>
          </>
        )}
      </div>
      <p>Other installed software and containers are not assessed on Windows Server.</p>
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
