import { useEffect, useId, useState } from 'react';
import { Link } from 'react-router';

import { useMetricsQuery } from '@/api/dashboard';
import { formatUptime } from '@/pages/DeviceDetail/format';
import { useDeviceName } from '@/pages/DeviceDetail/useDeviceName';
import { useHostOptions } from '@/api/inventory';
import { type AgentCredential, type AgentSummary, useChangeServerAgent, useServerAgent, useServerAgents } from '@/api/serverAgents';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { CopyButton } from '@/components/CopyButton';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime, parseBackendDate } from '@/lib/datetime';
import { devicePath } from '@/lib/devicePath';
import { TimeSeriesChart } from '@/lib/echart';
import { checkStatus } from '@/lib/hostCheckStatus';
import { metricPoints as points } from '@/lib/metricPoints';

import { FormRow } from './FormFields';
import { CveResults, DockerResults, PackageInventory, PostureHistory, StorageResults, WindowsPosture } from './HostMonitorReadings';
import { HyperVResults } from './HyperVReadings';
import { OsCveFeedStatus } from './OsCveFeedStatus';
import { SectionCard } from './SectionCard';
import { WindowsInstaller } from './WindowsInstaller';

function MetricHistory({ hostId }: { hostId: number }) {
  const deviceName = useDeviceName(hostId);
  const [range, setRange] = useState('6h');
  const opts = { host: String(hostId), range, refetchInterval: 60_000 } as const;
  const cpu = useMetricsQuery({ ...opts, metric: 'server_cpu_percent' });
  const memory = useMetricsQuery({ ...opts, metric: 'server_memory_percent' });
  return (
    <section>
      <h5>CPU and memory history</h5>
      <label>
        Range{' '}
        <select className="form-select" value={range} onChange={(event) => setRange(event.target.value)}>
          <option value="6h">6 hours</option><option value="24h">24 hours</option><option value="7d">7 days</option>
        </select>
      </label>
      {cpu.isError && <QueryError what="CPU history" query={cpu} />}
      {memory.isError && <QueryError what="memory history" query={memory} />}
      {!cpu.isError && !memory.isError && (cpu.isLoading || memory.isLoading) && <LoadingState />}
      {(!!cpu.data?.count || !!memory.data?.count) ? (
        <TimeSeriesChart unit="%" yMin={0} yMax={100} downloadName={`CPU and memory ${deviceName}`} series={[
          { name: 'CPU', data: points(cpu.data?.data ?? []) },
          { name: 'Memory', data: points(memory.data?.data ?? []) },
        ]} />
      ) : cpu.isSuccess && memory.isSuccess && <p>No samples in this range.</p>}
    </section>
  );
}

function percentage(value?: number | null) {
  return value == null ? 'Unknown' : `${value}%`;
}

function platform(distro?: string | null, release?: string | null) {
  if (!distro) return 'Not reported';
  return [distro === 'windows' ? 'Windows Server' : distro, release].filter(Boolean).join(' ');
}

/** The device overview and the Settings dialog share the same live snapshot. */
export function ServerAgentReadings({ hostId, onClose }: { hostId: number; onClose?: () => void }) {
  const query = useServerAgent(hostId);
  const now = useAgentClock();
  const data = query.isError ? undefined : query.data;
  const health = data?.health;
  const posture = data?.posture;
  const windows = (health?.distro ?? posture?.distro ?? posture?.source) === 'windows';
  const lastPosture = parseBackendDate(data?.posture_at);
  const status = data && agentStatus(data, now);
  if (!onClose && !data && !query.isError) return null;
  const content = (
      <div className="stack">
        {query.isError && <QueryError what="server agent readings" query={query} />}
        {query.isPending && <LoadingState />}
        {data === null && <p>This server is no longer enrolled.</p>}
        {data && (
          <>
            <p><strong>Agent:</strong> {status} · Last heartbeat {formatBackendDateTime(data.last_seen_at)}</p>
            {status === 'Offline' && <Callout tone="warning">No heartbeat for at least 5 minutes. Any readings below are from earlier reports.</Callout>}
            {!health && <p>No health report yet.</p>}
            {windows && <p>{platform('windows', health?.release ?? posture?.release)} · Version {health?.kernel ?? 'Unknown'}</p>}
            {health && (
              <>
                {!windows && <p>{health.distro} {health.release} · Kernel {health.kernel}</p>}
                <p><strong>CPU:</strong> {percentage(health.cpu_percent)} · <strong>Memory:</strong> {percentage(health.memory_percent)}</p>
                {windows && <p><strong>Uptime:</strong> {health.uptime_seconds == null ? 'Unknown' : health.uptime_seconds === 0 ? '0m' : formatUptime(health.uptime_seconds)}</p>}
                <div>
                  <h5>{windows ? 'Volumes' : 'Filesystems'}</h5>
                  {Object.entries(health.mounts).length ? <ul>{Object.entries(health.mounts).map(([name, use]) => (
                    <li key={name}>{name}{name.endsWith(':') ? ' ' : ': '}{percentage(use)}</li>
                  ))}</ul> : <p>No monitored {windows ? 'volumes' : 'filesystems'}.</p>}
                </div>
                <div>
                  <h5>{windows ? 'Required services' : 'Required systemd services'}</h5>
                  {Object.entries(health.services).length ? <ul>{Object.entries(health.services).map(([name, status]) => (
                    <li key={name}>{name}: {status}</li>
                  ))}</ul> : <p>No required services configured.</p>}
                </div>
                {!windows && <DockerResults docker={health.docker} />}
                <StorageResults storage={health.storage} smart={posture?.smart} windows={windows} />
                {windows && health.events && (
                  <div>
                    <h5>Windows log events</h5>
                    <ul>{health.events.logs.map((log) => (
                      <li key={log.log}>{log.log}: {log.status === 'ok' ? `${log.sent} sent, ${log.dropped ?? 0} omitted` : 'Not read'}</li>
                    ))}</ul>
                  </div>
                )}
              </>
            )}
            <HyperVResults reading={data.virtualization} now={now} />
            <MetricHistory hostId={hostId} />
            <PostureHistory hostId={hostId} />
            <section>
              <h5>Security posture</h5>
              <p>Last read {formatBackendDateTime(data.posture_at)}</p>
              {lastPosture && now - lastPosture.getTime() >= 7_200_000 && <Callout tone="warning">Security posture report is stale.</Callout>}
              {!posture && <p>No security posture report yet.</p>}
              {posture && windows && (
                <>
                  {posture.kernel && <p>Windows build: {posture.kernel}</p>}
                  <WindowsPosture updates={posture.updates} firewall={posture.firewall} defender={posture.defender} cves={posture.cves} packages={posture.packages} />
                </>
              )}
              {posture && !windows && (
                <>
                  <p><strong>Firewall:</strong> {posture.firewall.status !== 'ok' ? checkStatus(posture.firewall) : [
                    posture.firewall.backend,
                    posture.firewall.active == null ? null : posture.firewall.active ? 'Active' : 'Inactive',
                    posture.firewall.incoming && `Default incoming: ${posture.firewall.incoming}`,
                    posture.firewall.default_zone && `Default zone: ${posture.firewall.default_zone}`,
                    posture.firewall.active_zones?.length && `Active zones: ${posture.firewall.active_zones.join(', ')}`,
                    posture.firewall.input_policies && `Input chain policies: ${posture.firewall.input_policies.join(', ') || 'none'}`,
                  ].filter(Boolean).join(' · ')}</p>
                  {posture.unattended && <p><strong>APT automatic upgrades:</strong> {posture.unattended.status === 'ok'
                    ? posture.unattended.configured ? 'Configured' : 'Not configured'
                    : checkStatus(posture.unattended)}</p>}
                  <p><strong>Pending package updates:</strong> {posture.updates.status === 'ok' ? (posture.updates.total ?? 'Unknown') : checkStatus(posture.updates)}
                    {posture.updates.reboot_required && ' · Host reboot required'}</p>
                  {!!posture.updates.packages?.length && (
                    <details><summary>Show {posture.updates.packages.length} package updates</summary><ul>
                      {posture.updates.packages.map((pkg) => <li key={pkg.name}>{pkg.name}: {pkg.installed && `${pkg.installed} → `}{pkg.candidate}</li>)}
                    </ul></details>
                  )}
                  <h5>Package CVEs</h5>
                  {posture.source === 'dnf' && <p>Security updates from enabled repositories; does not include CVEs with no available advisory.</p>}
                  {posture.source === 'debian' && posture.cves?.status === 'ok' && <p>Debian Security Tracker data for Debian&apos;s own source packages; packages a derivative ships itself are not assessed.</p>}
                  <PackageInventory packages={posture.packages} />
                  {posture.cves?.advisory_total != null && <p>{posture.cves.advisory_total} applicable security advisories</p>}
                  {!!posture.cves?.advisories?.length && (
                    <details><summary>Show {posture.cves.advisories.length} advisory IDs</summary><ul>
                      {posture.cves.advisories.map((id) => <li key={id}>{id}</li>)}
                    </ul></details>
                  )}
                  <CveResults check={posture.cves} assessed={!!posture.packages} />
                  <h5>Docker image CVEs</h5>
                  {!posture.image_cves && <p>Disabled</p>}
                  {posture.image_cves && posture.image_cves.status !== 'ok' && <p>{checkStatus(posture.image_cves)}</p>}
                  {posture.image_cves?.status === 'ok' && (
                    <>
                      <p>Scans attempted for {Object.keys(posture.image_cves.images ?? {}).length} of {posture.image_cves.total ?? 'unknown'} listed images</p>
                      {Object.entries(posture.image_cves.images ?? {}).map(([id, check]) => (
                        <div key={id}><strong>{check.image ?? 'Local image'} ({id.slice(7, 19)})</strong><CveResults check={check} /></div>
                      ))}
                    </>
                  )}
                </>
              )}
            </section>
          </>
        )}
      </div>
  );
  return onClose ? (
    <Modal isOpen onClose={onClose} title={data?.hostname || `Server ${hostId}`} size="large">
      {content}
    </Modal>
  ) : (
    <section className="card-inset stack">
      <h3>Server agent readings{data?.hostname && ` · ${data.hostname}`}</h3>
      {content}
    </section>
  );
}

function agentStatus(row: AgentSummary, now: number) {
  const seen = parseBackendDate(row.last_seen_at ?? row.enrolled_at);
  if (!seen) return 'Unknown';
  if (now - seen.getTime() >= 300_000) return 'Offline';
  return row.last_seen_at ? 'Reporting' : 'Awaiting first report';
}

function useAgentClock() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

export function ServerAgentsSection() {
  const [after, setAfter] = useState(0);
  const query = useServerAgents(after);
  const [host, setHost] = useState('');
  const [enrolling, setEnrolling] = useState(false);
  const hosts = useHostOptions(enrolling);
  const [detail, setDetail] = useState<number>();
  const [windows, setWindows] = useState(false);
  const [credential, setCredential] = useState<AgentCredential & { rotate: boolean; windows: boolean }>();
  const [error, setError] = useState<Error>();
  const change = useChangeServerAgent();
  const fid = useId();
  const { confirm } = useDialogs();
  const now = useAgentClock();

  async function mutate(hostId: number, action: 'enroll' | 'rotate' | 'revoke', isWindows = false) {
    if (action !== 'enroll' && !await confirm({
      title: action === 'rotate' ? 'Rotate agent token?' : 'Revoke agent?',
      message: action === 'rotate'
        ? 'The current credential stops working immediately. Update the server with the new token.'
        : 'The current credential stops working immediately. This removes the enrollment and its latest readings.',
      confirmLabel: action === 'rotate' ? 'Rotate' : 'Revoke', confirmVariant: 'danger',
    })) return;
    setError(undefined);
    try {
      const result = await change.mutateAsync({ hostId, action });
      change.reset();
      if (result) setCredential({ ...result, rotate: action === 'rotate', windows: isWindows });
      setEnrolling(false);
      setHost('');
      setWindows(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause : new Error('Agent change failed'));
    }
  }

  return (
    <SectionCard
      title="Server agents"
      description={<>Monitor health, updates and security on inventory servers. <GuideLink guide="Linux-Server-Monitoring">Linux setup</GuideLink> · <GuideLink guide="Windows-Server-Monitoring">Windows Server setup</GuideLink></>}
      actions={!enrolling && <button className="btn btn-sm btn-secondary" type="button" disabled={change.isPending} onClick={() => setEnrolling(true)}>Enroll a server</button>}
    >
      <div className="stack stack-sm">
        {query.isError && <QueryError what="server agents" query={query} />}
        {!query.data && !query.isError && <LoadingState />}
        {error && <Callout tone="danger">{error.message}</Callout>}
        {enrolling && (
          <div className="stack stack-sm">
            {hosts.isError && <QueryError what="inventory hosts" query={hosts} />}
            <FormRow>
              <div className="form-group">
                <label className="form-label" htmlFor={`${fid}-host`}>Inventory host</label>
                <select id={`${fid}-host`} className="form-select" value={host} onChange={(event) => setHost(event.target.value)} disabled={!hosts.data || change.isPending}>
                  <option value="">Choose a host</option>
                  {hosts.data?.map((option) => <option key={option.id} value={option.id}>{option.label} ({option.group_name})</option>)}
                </select>
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor={`${fid}-os`}>Operating system</label>
                <select id={`${fid}-os`} className="form-select" value={windows ? 'windows' : 'linux'} disabled={change.isPending} onChange={(event) => setWindows(event.target.value === 'windows')}>
                  <option value="linux">Linux</option>
                  <option value="windows">Windows Server</option>
                </select>
              </div>
            </FormRow>
            {windows && <WindowsInstaller />}
            <div className="toolbar">
              <BusyButton busy={change.isPending} disabled={!host || change.isPending} className="btn btn-primary" onClick={() => void mutate(Number(host), 'enroll', windows)}>Enroll</BusyButton>
              <button type="button" className="btn btn-secondary" disabled={change.isPending} onClick={() => { setEnrolling(false); setHost(''); setWindows(false); setError(undefined); }}>Cancel</button>
            </div>
          </div>
        )}
        {query.data && !query.data.agents.length && <EmptyState compact message="No server agents on this page." />}
        {!!query.data?.agents.length && (
          <DataTable compact aria-label="Server agents">
            <thead><tr><th>Host</th><th>Operating system</th><th>Agent</th><th>Last heartbeat</th><th style={{ textAlign: 'right' }}>Actions</th></tr></thead>
            <tbody>{query.data.agents.map((row) => {
              const status = agentStatus(row, now);
              return (
                <tr key={row.host_id}>
                  <td><Link to={devicePath(row.host_id)}>{row.hostname || `Host ${row.host_id}`}</Link></td>
                  <td>{platform(row.distro, row.release)}</td>
                  <td><Badge tone={status === 'Offline' ? 'danger' : status === 'Reporting' ? 'success' : 'neutral'}>{status}</Badge></td>
                  <td>{formatBackendDateTime(row.last_seen_at)}</td>
                  <td>
                    <div className="table-actions">
                      <button type="button" className="btn btn-sm btn-secondary" onClick={() => setDetail(row.host_id)}>Readings</button>
                      <button type="button" className="btn btn-sm btn-secondary" disabled={enrolling || change.isPending} onClick={() => void mutate(row.host_id, 'rotate', row.distro === 'windows')}>Rotate token</button>
                      <button type="button" className="btn btn-sm btn-danger" disabled={enrolling || change.isPending} onClick={() => void mutate(row.host_id, 'revoke')}>Revoke</button>
                    </div>
                  </td>
                </tr>
              );
            })}</tbody>
          </DataTable>
        )}
        <OsCveFeedStatus />
        {(after > 0 || query.data?.next != null) && (
          <div className="toolbar">
            {after > 0 && <button type="button" className="btn btn-sm btn-secondary" onClick={() => setAfter(0)}>First page</button>}
            {query.data?.next != null && <button type="button" className="btn btn-sm btn-secondary" onClick={() => setAfter(query.data?.next ?? 0)}>Next page</button>}
          </div>
        )}
      </div>
      {detail !== undefined && <ServerAgentReadings hostId={detail} onClose={() => setDetail(undefined)} />}
      {credential && (
        <Modal isOpen onClose={() => setCredential(undefined)} title="Copy the server agent token" dismissible={false}
          footer={<button type="button" className="btn btn-primary" onClick={() => setCredential(undefined)}>Close</button>}>
          <div className="stack">
            <Callout tone="warning">This token is shown once for host {credential.host_id}. If lost, rotate it.</Callout>
            <input aria-label="Server agent token" className="form-input" readOnly value={credential.token} />
            <CopyButton text={credential.token} label="Copy token" />
            {credential.windows ? <WindowsInstaller rotate={credential.rotate} /> : (
              <>
                <p>On Linux, store it in the root-only agent configuration.</p>
                {credential.rotate && <details><summary>Using Windows Server?</summary><WindowsInstaller rotate /></details>}
              </>
            )}
          </div>
        </Modal>
      )}
    </SectionCard>
  );
}
