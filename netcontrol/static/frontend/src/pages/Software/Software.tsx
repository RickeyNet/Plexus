import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { LoadingState } from '@/components/LoadingState';
import { Menu, MenuItem, MenuSeparator } from '@/components/Menu';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { ProgressBar } from '@/components/ProgressBar';
import { QueryError } from '@/components/QueryError';
import { useDialogs } from '@/components/DialogProvider-context';
import { SegmentedControl } from '@/components/SegmentedControl';
import { TabBar } from '@/components/TabBar';
import { useAuthStatus } from '@/api/auth';
import {
  type AdvisoryKind,
  type SoftwareAdvisory,
  type SoftwareAlert,
  type SoftwareDevice,
  type SoftwarePlatformSpread,
  type SoftwareVersionChange,
  useAcknowledgeSoftwareAlert,
  useCveEnrichmentJob,
  useDeleteSoftwareAdvisory,
  usePsirtSyncJob,
  useRefreshSoftware,
  useSoftwareOverview,
  useStartCveEnrichment,
  useStartPsirtSync,
  useSyncGhsa,
} from '@/api/software';
import { canWriteFeature, visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { UpgradesContent } from '@/pages/Upgrades/Upgrades';
import { formatBackendDateTime } from '@/lib/datetime';

import { AdvisoryModal } from './AdvisoryModal';
import { ConnectivityModal } from './ConnectivityModal';
import { DeviceHistoryModal } from './DeviceHistoryModal';
import { BugIdLinks, CveLinks } from './EntryIds';
import { ImportAdvisoriesModal } from './ImportAdvisoriesModal';
import { LifecycleTab } from './LifecycleTab';
import { SettingsModal } from './SettingsModal';
import { SoftwareEolCard, SoftwareEolChip } from './SoftwareEol';
import {
  ADVISORY_KIND_FILTERS,
  type AdvisoryKindFilter,
  SOFTWARE_EOL_FILTERS,
  type SoftwareTab,
  advisoriesEmptyText,
  advisoryKindLabel,
  affectedVersionsText,
  isFirmwareFinding,
  isUnconfirmedMatch,
  unconfirmedTitle,
  barWidth,
  isFieldNotice,
  knownExploitedTitle,
  matchesAdvisoryKind,
  matchesSoftwareEolFilter,
  searchMatchText,
  severityLabel,
  severitySourceLabel,
  sourceLabel,
} from './helpers';

type ModalState =
  | { kind: 'none' }
  | { kind: 'advisory'; advisory: SoftwareAdvisory | null; entryKind: AdvisoryKind }
  | { kind: 'import' }
  | { kind: 'settings' }
  | { kind: 'connectivity' }
  | { kind: 'history'; device: SoftwareDevice };

const PLATFORM_FALLBACK = 'Other';

// Each tab is gated on its own feature: Versions on `software`, Upgrades (the
// firmware upgrade tool) on `upgrades`. The tool's old path /upgrades is
// redirected to /software/upgrades by the router, so bookmarks still land on
// the Upgrades tab. A tab this user may not open falls back to the other one.
const TABS: { key: SoftwareTab; label: string; feature: string }[] = [
  { key: 'versions', label: 'Versions', feature: 'software' },
  { key: 'upgrades', label: 'Upgrades', feature: 'upgrades' },
  { key: 'lifecycle', label: 'Lifecycle', feature: 'lifecycle' },
];
const TAB_KEYS = TABS.map((t) => t.key);

export function Software() {
  const { data: auth } = useAuthStatus();
  const shownTabs = visibleTabs(TABS, auth);
  const [shownTab, selectTab] = usePathTab(
    '/software',
    TAB_KEYS,
    'versions',
    auth ? shownTabs.map((t) => t.key) : undefined,
  );

  return (
    <div className="page">
      <PageHeader title="Software" />

      {shownTabs.length > 1 && (
        <TabBar tabs={shownTabs} active={shownTab} onChange={selectTab} aria-label="Software sections" />
      )}

      {shownTab === 'versions' && <VersionsTab />}
      {shownTab === 'upgrades' && (
        <>
          <PageHelp
            guide="IOS-XE-Upgrade-Tool"
            pageKey="software.upgrades"
            title="Firmware Upgrade Campaigns"
            text="Plan and execute IOS-XE upgrades across the fleet. Stage images, schedule maintenance windows, and run multi-phase campaigns with backups and rollback support."
          />
          <UpgradesContent />
        </>
      )}
      {shownTab === 'lifecycle' && <LifecycleTab />}
    </div>
  );
}

// ── Sync status ────────────────────────────────────────────────────────────

interface SyncJobView {
  status: string;
  progress: { phase?: string; done?: number; total?: number; current?: string };
  result: { message?: string; errors?: string[] } | null;
  error: string | null;
}

/** The state of one advisory source's sync: progress while it runs, then its outcome. */
function SyncStatusCard({
  title,
  job,
  unit,
  onDismiss,
}: {
  title: string;
  job: SyncJobView;
  unit?: string;
  onDismiss: () => void;
}) {
  const running = job.status === 'running';
  return (
    <div className="card card-sm" style={{ display: 'flex', gap: 'var(--space-4)', alignItems: 'center' }}>
      <strong>{title}</strong>
      {running ? (
        <span className="text-muted">
          {job.progress.phase ?? 'running'}
          {job.progress.total ? ` · ${job.progress.done ?? 0} / ${job.progress.total} ${unit ?? ''}`.trimEnd() : ''}
          {job.progress.current ? ` · ${job.progress.current}` : ''}
        </span>
      ) : (
        <span className={job.status === 'failed' ? 'text-danger' : 'text-muted'}>
          {job.status === 'failed' ? job.error ?? 'failed' : job.result?.message ?? job.status}
          {job.status === 'partial' && job.result?.errors?.length ? ` - ${job.result.errors[0]}` : ''}
        </span>
      )}
      {!running && (
        <button type="button" className="btn btn-secondary btn-sm" onClick={onDismiss}>
          Dismiss
        </button>
      )}
    </div>
  );
}

// ── Versions tab ───────────────────────────────────────────────────────────

function VersionsTab() {
  const qc = useQueryClient();
  const { alert, confirm } = useDialogs();
  const { data: auth } = useAuthStatus();
  const isAdmin = auth?.role === 'admin';
  const canWrite = canWriteFeature('software', auth);

  const [platform, setPlatform] = useState('');
  const [source, setSource] = useState('');
  const [search, setSearch] = useState('');
  const [eolFilter, setEolFilter] = useState('');
  const [modal, setModal] = useState<ModalState>({ kind: 'none' });
  const [syncJobId, setSyncJobId] = useState<string | null>(null);

  const overview = useSoftwareOverview(platform, source, search);
  const refresh = useRefreshSoftware();
  const acknowledge = useAcknowledgeSoftwareAlert();
  const deleteAdvisory = useDeleteSoftwareAdvisory();
  const startSync = useStartPsirtSync();
  const syncJob = usePsirtSyncJob(syncJobId);
  const syncGhsa = useSyncGhsa();
  const startCve = useStartCveEnrichment();
  const [cveJobId, setCveJobId] = useState<string | null>(null);
  const cveJob = useCveEnrichmentJob(cveJobId);
  const [ghsaResult, setGhsaResult] = useState<{ ok: boolean; message: string } | null>(null);
  // "Sync all": enrichment waits for the PSIRT sync, so it scores the advisories that sync adds.
  const cveAfterPsirt = useRef(false);
  const acknowledging = usePendingKeys<number>();

  const data = overview.data;
  const summary = data?.summary;
  const devices = (data?.devices ?? []).filter((d) => matchesSoftwareEolFilter(d.lifecycle, eolFilter));
  const spread = data?.platforms ?? [];
  const alerts = data?.alerts ?? [];
  const advisories = data?.advisories ?? [];
  const changes = data?.changes ?? [];
  const catalog = data?.platform_catalog ?? [];
  const severities = data?.severities ?? ['critical', 'high', 'medium', 'low', 'info'];
  const settings = data?.settings;
  const platformLabel = (key: string) => catalog.find((p) => p.key === key)?.label ?? key ?? PLATFORM_FALLBACK;
  const sources = Object.keys(summary?.sources ?? {});

  // The sync finished since the last render: refresh what it changed.
  const [seenJobStatus, setSeenJobStatus] = useState<string>('');
  const jobStatus = syncJob.data?.status ?? '';
  if (syncJobId && jobStatus && jobStatus !== 'running' && seenJobStatus !== `${syncJobId}:${jobStatus}`) {
    setSeenJobStatus(`${syncJobId}:${jobStatus}`);
    qc.invalidateQueries({ queryKey: ['software-overview'] });
  }

  const handleRefresh = async () => {
    try {
      const res = await refresh.mutateAsync();
      if (res.changed > 0 || res.alerts.new > 0) {
        void alert(
          `${res.devices} devices tracked; ${res.changed} version change${res.changed === 1 ? '' : 's'}, ` +
            `${res.alerts.new} new alert${res.alerts.new === 1 ? '' : 's'}.`,
        );
      }
    } catch (err) {
      void alert({ message: (err as Error).message, variant: 'error' });
    }
  };

  // An enrichment run finished: its scores and KEV flags change the advisories.
  const cveStatus = cveJob.data?.status ?? '';
  const [seenCveStatus, setSeenCveStatus] = useState<string>('');
  if (cveJobId && cveStatus && cveStatus !== 'running' && seenCveStatus !== `${cveJobId}:${cveStatus}`) {
    setSeenCveStatus(`${cveJobId}:${cveStatus}`);
    qc.invalidateQueries({ queryKey: ['software-overview'] });
  }

  const psirtReady = !!settings?.has_psirt_secret;
  const ghsaReady = !!settings?.ghsa_enabled;
  const cveReady = !!settings?.cve_enrichment_enabled;
  const psirtBusy = startSync.isPending || jobStatus === 'running';
  const ghsaBusy = syncGhsa.isPending || !!settings?.ghsa_running;
  const cveBusy = startCve.isPending || cveStatus === 'running' || (!cveJobId && !!settings?.cve_running);
  const anyBusy = psirtBusy || ghsaBusy || cveBusy;

  const showError = (err: unknown) => void alert({ message: (err as Error).message, variant: 'error' });

  const runPsirt = async () => {
    const res = await startSync.mutateAsync();
    setSyncJobId(res.job_id);
  };

  const runGhsa = async () => {
    try {
      const res = await syncGhsa.mutateAsync();
      setGhsaResult({ ok: res.status !== 'failed', message: res.message });
    } catch (err) {
      setGhsaResult({ ok: false, message: (err as Error).message });
    }
  };

  const runCve = async () => {
    const res = await startCve.mutateAsync();
    setCveJobId(res.job_id);
  };

  const handleSync = (run: () => Promise<void>) => async () => {
    try {
      await run();
    } catch (err) {
      showError(err);
    }
  };

  // Every source that is set up: GitHub, then Cisco PSIRT, then the NVD /
  // CISA KEV enrichment of what they stored (after the PSIRT sync settles).
  const handleSyncAll = async () => {
    if (ghsaReady) await runGhsa();
    try {
      if (psirtReady) {
        cveAfterPsirt.current = cveReady;
        await runPsirt();
      } else if (cveReady) {
        await runCve();
      }
    } catch (err) {
      cveAfterPsirt.current = false;
      showError(err);
    }
  };

  useEffect(() => {
    if (!cveAfterPsirt.current || !jobStatus || jobStatus === 'running') return;
    cveAfterPsirt.current = false;
    runCve().catch(showError);
    // Fires once per settled PSIRT sync; the handlers are recreated each render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobStatus]);

  const handleAcknowledge = (a: SoftwareAlert) =>
    acknowledging.run(a.id, async () => {
      try {
        await acknowledge.mutateAsync(a.id);
      } catch (err) {
        void alert({ message: (err as Error).message, variant: 'error' });
      }
    });

  const handleDelete = async (adv: SoftwareAdvisory) => {
    const noun = advisoryKindLabel(adv.kind).toLowerCase();
    const ok = await confirm({
      title: `Delete ${noun}`,
      message: `Delete ${noun} ${adv.advisory_id}? Its alerts are removed as well.`,
      confirmLabel: 'Delete',
      confirmVariant: 'danger',
    });
    if (!ok) return;
    try {
      await deleteAdvisory.mutateAsync(adv.advisory_id);
    } catch (err) {
      void alert({ message: (err as Error).message, variant: 'error' });
    }
  };

  const summaryCards = [
    { label: 'Tracked Devices', value: summary?.devices ?? 0 },
    { label: 'Platforms', value: summary?.platforms ?? 0 },
    { label: 'Distinct Versions', value: summary?.versions ?? 0 },
    {
      label: 'Behind Newest Seen',
      value: summary?.behind_newest ?? 0,
      color: (summary?.behind_newest ?? 0) > 0 ? 'var(--warning)' : undefined,
    },
    {
      label: 'Open Alerts',
      value: summary?.open_alerts ?? 0,
      color:
        (summary?.critical_alerts ?? 0) > 0
          ? 'var(--danger)'
          : (summary?.open_alerts ?? 0) > 0
            ? 'var(--warning)'
            : undefined,
    },
    // `advisories` counts every catalogue entry: split it so the two cards add up to it.
    { label: 'Security Advisories', value: Math.max(0, (summary?.advisories ?? 0) - (summary?.field_notices ?? 0)) },
    { label: 'Field Notices', value: summary?.field_notices ?? 0 },
  ];

  return (
    <div>
      <div className="toolbar">
        <input
          type="search"
          aria-label="Search devices, advisories, field notices and bug IDs"
          className="form-input form-input-sm"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search name, model, serial, site, version, CVE or bug ID"
          style={{ flex: '1 1 260px', maxWidth: 400 }}
        />
        <select
          aria-label="Platform"
          className="form-select form-select-sm"
          value={platform}
          onChange={(e) => setPlatform(e.target.value)}
        >
          <option value="">All platforms</option>
          {spread.map((p) => (
            <option key={p.platform} value={p.platform}>
              {p.label} ({p.device_count})
            </option>
          ))}
        </select>
        <select
          aria-label="Source"
          className="form-select form-select-sm"
          value={source}
          onChange={(e) => setSource(e.target.value)}
        >
          <option value="">All sources</option>
          {sources.map((s) => (
            <option key={s} value={s}>
              {sourceLabel(s)} ({summary?.sources[s] ?? 0})
            </option>
          ))}
        </select>
        <select
          aria-label="Series end of life"
          className="form-select form-select-sm"
          value={eolFilter}
          onChange={(e) => setEolFilter(e.target.value)}
        >
          <option value="">Any series status</option>
          {SOFTWARE_EOL_FILTERS.map((f) => (
            <option key={f.value} value={f.value}>
              {f.label} ({summary?.lifecycle?.[f.value] ?? 0})
            </option>
          ))}
        </select>
        <span className="toolbar-spacer" />
        {canWrite && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={handleRefresh} disabled={refresh.isPending}>
            {refresh.isPending ? 'Refreshing…' : 'Refresh'}
          </button>
        )}
        {isAdmin && (
          <Menu
            label="Sync advisory sources"
            width={300}
            trigger={
              <button type="button" className="btn btn-secondary btn-sm">
                {anyBusy ? 'Syncing…' : 'Sync ▾'}
              </button>
            }
          >
            <MenuItem
              onSelect={() => void handleSyncAll()}
              disabled={anyBusy || !(psirtReady || ghsaReady || cveReady)}
              description="Every source set up in Settings; NVD / CISA KEV last"
            >
              Sync all sources
            </MenuItem>
            <MenuSeparator />
            <MenuItem
              onSelect={handleSync(runPsirt)}
              disabled={psirtBusy || !psirtReady}
              description={
                psirtReady ? 'Every tracked Cisco version' : 'Store a client ID and secret in Settings first'
              }
            >
              Cisco PSIRT
            </MenuItem>
            <MenuItem
              onSelect={() => void runGhsa()}
              disabled={ghsaBusy || !ghsaReady}
              description={ghsaReady ? 'Advisories of the monitored applications' :'Turn it on in Settings first'}
            >
              GitHub advisories
            </MenuItem>
            <MenuItem
              onSelect={handleSync(runCve)}
              disabled={cveBusy || !cveReady}
              description={cveReady ? 'CVSS scores and known-exploited flags' : 'Turn it on in Settings first'}
            >
              NVD / CISA KEV enrichment
            </MenuItem>
            <MenuSeparator />
            <MenuItem
              onSelect={() => setModal({ kind: 'connectivity' })}
              description="Whether each feed can be reached from the server, and why not"
            >
              Check connectivity
            </MenuItem>
          </Menu>
        )}
        {isAdmin && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: 'settings' })}>
            Settings
          </button>
        )}
        {/* Own row under the controls, so it never competes with them for width. */}
        <div className="text-muted" style={{ flexBasis: '100%', fontSize: '0.85em' }}>
          Last refresh: {formatBackendDateTime(summary?.last_refresh_at, 'Never')}
          {settings?.psirt_last_sync_at ? ` · Cisco PSIRT sync: ${formatBackendDateTime(settings.psirt_last_sync_at, 'Never')}` : ''}
          {settings?.ghsa_last_sync_at ? ` · GitHub advisories: ${formatBackendDateTime(settings.ghsa_last_sync_at, 'Never')}` : ''}
          {settings?.cve_last_run_at ? ` · NVD / CISA KEV: ${formatBackendDateTime(settings.cve_last_run_at, 'Never')}` : ''}
        </div>
      </div>

      <PageHelp
        guide="Software-Versions-and-Vulnerabilities"
        pageKey="software"
        title="Software Versions & Vulnerability Alerts"
        text="Every software version Plexus knows - inventory hosts polled by SNMP/SSH, and the Meraki, Cato and Cisco FMC devices of the latest topology collections - in one list, with the version spread per platform, a history of upgrades and downgrades, and alerts when a device runs a version an advisory or Cisco field notice names. Add advisories by hand, import them, or let Plexus ask Cisco PSIRT about every Cisco version it tracks; add field notices by hand or import them. The search also finds CVEs and Cisco bug IDs."
      />

      <div className="stack">
        {syncJobId && syncJob.isError && !syncJob.data && (
          <QueryError what="Cisco PSIRT sync status" query={syncJob} />
        )}
        {syncJobId && syncJob.data && (
          <SyncStatusCard
            title="Cisco PSIRT sync"
            job={syncJob.data}
            unit="versions"
            onDismiss={() => setSyncJobId(null)}
          />
        )}
        {ghsaResult && (
          <SyncStatusCard
            title="GitHub advisories"
            job={{
              status: ghsaResult.ok ? 'completed' : 'failed',
              progress: {},
              result: { message: ghsaResult.message },
              error: ghsaResult.message,
            }}
            onDismiss={() => setGhsaResult(null)}
          />
        )}
        {cveJobId && cveJob.isError && !cveJob.data && (
          <QueryError what="NVD / CISA KEV enrichment status" query={cveJob} />
        )}
        {cveJobId && cveJob.data && (
          <SyncStatusCard
            title="NVD / CISA KEV enrichment"
            job={cveJob.data}
            unit="CVEs"
            onDismiss={() => setCveJobId(null)}
          />
        )}

        {overview.isError && !overview.data ? (
          <QueryError what="software overview" query={overview} />
        ) : (
          <>
            <div
              className="stats-grid"
              style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 'var(--space-4)' }}
            >
              {summaryCards.map((card) => (
                <div key={card.label} className="stat-card">
                  <div className="stat-value" style={card.color ? { color: card.color } : undefined}>
                    {String(card.value)}
                  </div>
                  <div className="stat-label">{card.label}</div>
                </div>
              ))}
            </div>

            <div className="software-layout">
              <div className="software-layout-col">
                <DevicesCard
                  devices={devices}
                  loading={overview.isPending}
                  filtered={Boolean(platform || source || search || eolFilter)}
                  onHistory={(device) => setModal({ kind: 'history', device })}
                />
                <AlertsCard
                  alerts={alerts}
                  search={search}
                  canWrite={canWrite}
                  onAcknowledge={(a) => void handleAcknowledge(a)}
                  isAcknowledging={acknowledging.isPending}
                />
              </div>
              <div className="software-layout-col">
                <SpreadCard spread={spread} />
                <AdvisoriesCard
                  advisories={advisories}
                  total={data?.advisories_total}
                  search={search}
                  canWrite={canWrite}
                  platformLabel={platformLabel}
                  onAdd={(entryKind) => setModal({ kind: 'advisory', advisory: null, entryKind })}
                  onImport={() => setModal({ kind: 'import' })}
                  onEdit={(advisory) => setModal({ kind: 'advisory', advisory, entryKind: advisory.kind })}
                  onDelete={handleDelete}
                />
                <SoftwareEolCard
                  canWrite={canWrite}
                  isAdmin={isAdmin}
                  platformLabel={platformLabel}
                  platforms={catalog.filter((p) => p.key !== 'other')}
                />
                <ChangesCard changes={changes} platformLabel={platformLabel} />
              </div>
            </div>
          </>
        )}
      </div>

      {modal.kind === 'advisory' && (
        <AdvisoryModal
          advisory={modal.advisory}
          defaultKind={modal.entryKind}
          platforms={catalog.filter((p) => p.key !== 'other')}
          severities={severities}
          onClose={() => setModal({ kind: 'none' })}
        />
      )}
      {modal.kind === 'import' && <ImportAdvisoriesModal onClose={() => setModal({ kind: 'none' })} />}
      {modal.kind === 'settings' && settings && (
        <SettingsModal settings={settings} severities={severities} onClose={() => setModal({ kind: 'none' })} />
      )}
      {modal.kind === 'connectivity' && <ConnectivityModal onClose={() => setModal({ kind: 'none' })} />}
      {modal.kind === 'history' && (
        <DeviceHistoryModal device={modal.device} onClose={() => setModal({ kind: 'none' })} />
      )}
    </div>
  );
}

// ── Cards ──────────────────────────────────────────────────────────────────

interface DevicesCardProps {
  devices: SoftwareDevice[];
  loading: boolean;
  filtered: boolean;
  onHistory: (device: SoftwareDevice) => void;
}

function DevicesCard({ devices, loading, filtered, onHistory }: DevicesCardProps) {
  return (
    <div className="card">
      <div style={{ marginBottom: '0.75rem' }}>
        <h3 style={{ margin: 0 }}>Devices</h3>
        <div className="text-muted" style={{ fontSize: '0.88em', marginTop: '0.2rem' }}>
          {devices.length} device{devices.length === 1 ? '' : 's'}
          {filtered ? ' matching the filter' : ''}
        </div>
      </div>
      {loading ? (
        <LoadingState text="Loading devices…" />
      ) : devices.length === 0 ? (
        <div className="empty-state">
          <p>
            {filtered
              ? 'No device matches the filter.'
              : 'No software versions yet. Poll your inventory (SNMP enrichment stores the version) or collect a Meraki, Cato or Cisco FMC topology, then Refresh.'}
          </p>
        </div>
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th>Device</th>
              <th>Source</th>
              <th>Platform</th>
              <th>Model</th>
              <th>Version</th>
              <th>Alerts</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {devices.map((d) => (
              <tr key={d.device_key}>
                <td>
                  <div style={{ fontWeight: 600 }}>{d.name}</div>
                  <div className="text-muted" style={{ fontSize: '0.82em' }}>
                    {[d.site, d.org_name, d.serial].filter(Boolean).join(' · ')}
                  </div>
                </td>
                <td>{sourceLabel(d.source)}</td>
                <td>{d.platform_label ?? d.platform}</td>
                <td>{d.model || <span className="text-muted">-</span>}</td>
                <td>
                  <span style={{ fontWeight: 600 }}>{d.version}</span>
                  {d.behind_newest && (
                    <span
                      className="badge badge-warning"
                      style={{ fontSize: '0.7em', marginLeft: '0.4rem' }}
                      title="A newer version of this platform is running elsewhere in the fleet"
                    >
                      behind
                    </span>
                  )}
                  {d.update_available && (
                    <span
                      className="badge badge-warning"
                      style={{ fontSize: '0.7em', marginLeft: '0.4rem' }}
                      title="The application reports this release as available"
                    >
                      update {d.update_available}
                    </span>
                  )}
                  {d.changed_at && (
                    <div className="text-muted" style={{ fontSize: '0.8em' }} title={formatBackendDateTime(d.changed_at, 'Never')}>
                      was {d.previous_version || '?'}
                    </div>
                  )}
                  {d.lifecycle && d.lifecycle.status !== 'unknown' && (
                    <div style={{ marginTop: '0.2rem' }}>
                      <SoftwareEolChip status={d.lifecycle} />
                    </div>
                  )}
                </td>
                <td>
                  {(d.alert_count ?? 0) > 0 ? (
                    <SeverityBadge
                      severity={d.worst_severity}
                      title={`${d.unacknowledged_alerts ?? 0} unacknowledged`}
                    >
                      {d.alert_count} {severityLabel(d.worst_severity).toLowerCase()}
                    </SeverityBadge>
                  ) : (
                    <span className="text-muted">-</span>
                  )}
                </td>
                <td style={{ textAlign: 'right' }}>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => onHistory(d)}>
                    History
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}

function SpreadCard({ spread }: { spread: SoftwarePlatformSpread[] }) {
  return (
    <div className="card">
      <h3 style={{ margin: '0 0 0.75rem' }}>Version Spread</h3>
      {spread.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          Nothing tracked yet.
        </p>
      ) : (
        spread.map((p) => {
          const max = Math.max(...p.versions.map((v) => v.count));
          return (
            <div key={p.platform} style={{ padding: '0.6rem 0', borderBottom: '1px solid var(--border)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', alignItems: 'baseline' }}>
                <strong>{p.label}</strong>
                <span className="text-muted" style={{ fontSize: '0.85em' }}>
                  {p.device_count} device{p.device_count === 1 ? '' : 's'}, {p.version_count} version
                  {p.version_count === 1 ? '' : 's'}
                  {p.behind_newest > 0 ? `, ${p.behind_newest} behind ${p.newest_version}` : ''}
                </span>
              </div>
              <div style={{ display: 'grid', gap: '0.25rem', marginTop: '0.4rem' }}>
                {p.versions.map((v) => (
                  <div key={v.version} style={{ display: 'grid', gridTemplateColumns: '120px 1fr 40px', gap: '0.5rem' }}>
                    <span style={{ fontWeight: v.behind_newest ? 400 : 600, fontSize: '0.9em' }}>{v.version}</span>
                    <ProgressBar
                      value={barWidth(v.count, max)}
                      tone={v.behind_newest ? 'warning' : 'success'}
                      style={{ alignSelf: 'center' }}
                    />
                    <span className="text-muted" style={{ fontSize: '0.85em', textAlign: 'right' }}>
                      {v.count}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          );
        })
      )}
    </div>
  );
}

interface AlertsCardProps {
  alerts: SoftwareAlert[];
  /** The page's search, '' for none. */
  search: string;
  canWrite: boolean;
  onAcknowledge: (alert: SoftwareAlert) => void;
  isAcknowledging: (alertId: number) => boolean;
}

function AlertsCard({ alerts, search, canWrite, onAcknowledge, isAcknowledging }: AlertsCardProps) {
  const open = alerts.filter((a) => !a.acknowledged).length;
  return (
    <div className="card">
      <h3 style={{ margin: '0 0 0.75rem' }}>Software Alerts</h3>
      {alerts.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          No tracked device runs a version an enabled advisory or field notice names.
        </p>
      ) : (
        <>
          <div className="text-muted" style={{ fontSize: '0.9em', marginBottom: '0.5rem' }}>
            {alerts.length} open alert{alerts.length === 1 ? '' : 's'}, {open} unacknowledged
          </div>
          {alerts.map((a) => (
            <div key={a.id} style={{ padding: '0.7rem 0', borderBottom: '1px solid var(--border)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.75rem', alignItems: 'flex-start' }}>
                <div>
                  <SeverityBadge
                    severity={a.severity}
                    title={severitySourceLabel(a.severity_source)}
                    style={{ marginRight: '0.4rem' }}
                  >
                    {severityLabel(a.severity)}
                    {a.cvss != null ? ` ${a.cvss}` : ''}
                  </SeverityBadge>
                  <FieldNoticeBadge item={a} />
                  <MerakiBadges item={a} />
                  <KnownExploitedBadge item={a} />
                  {a.url ? (
                    <a href={a.url} target="_blank" rel="noreferrer">
                      {a.advisory_id}
                    </a>
                  ) : (
                    <strong>{a.advisory_id}</strong>
                  )}
                  <div style={{ fontSize: '0.9em', marginTop: '0.2rem' }}>{a.title}</div>
                  <div className="text-muted" style={{ fontSize: '0.85em', marginTop: '0.2rem' }}>
                    <strong>{a.device_name ?? a.device_key}</strong>
                    {a.model ? ` (${a.model})` : ''} runs {a.version ?? '?'}
                    {a.site ? ` · ${a.site}` : ''}
                    {a.advisory_source ? ` · ${sourceLabel(a.advisory_source)}` : ''}
                    {a.fixed_versions.length > 0 ? ` · fixed in ${a.fixed_versions.slice(0, 3).join(', ')}` : ''}
                  </div>
                  <CveLinks item={a} max={3} search={search} />
                  <BugIdLinks ids={a.bug_ids} max={3} search={search} />
                  {a.acknowledged && (
                    <div className="text-muted" style={{ fontSize: '0.8em' }}>
                      Acknowledged by {a.acknowledged_by || 'someone'} {formatBackendDateTime(a.acknowledged_at, 'Never')}
                    </div>
                  )}
                </div>
                {canWrite && !a.acknowledged && (
                  <BusyButton
                    className="btn btn-secondary btn-sm"
                    busy={isAcknowledging(a.id)}
                    onClick={() => onAcknowledge(a)}
                  >
                    Acknowledge
                  </BusyButton>
                )}
              </div>
            </div>
          ))}
        </>
      )}
    </div>
  );
}

/** "Known exploited" when a CVE of the advisory is in the CISA KEV catalogue, its dates in the tooltip. */
function KnownExploitedBadge({ item }: { item: SoftwareAdvisory | SoftwareAlert }) {
  const title = knownExploitedTitle(item);
  if (!title) return null;
  return (
    <Badge tone="danger" size="sm" title={title} style={{ marginRight: '0.4rem' }}>
      Known exploited
    </Badge>
  );
}

/** "Unconfirmed" on a Meraki advisory that states no version; "Firmware" on a firmware-status finding. */
function MerakiBadges({ item }: { item: SoftwareAdvisory | SoftwareAlert }) {
  return (
    <>
      {isUnconfirmedMatch(item) && (
        <Badge tone="warning" size="sm" title={unconfirmedTitle(item)} style={{ marginRight: '0.4rem' }}>
          Unconfirmed
        </Badge>
      )}
      {isFirmwareFinding(item) && (
        <Badge tone="info" size="sm" title="Firmware status read from the Meraki Dashboard" style={{ marginRight: '0.4rem' }}>
          Firmware
        </Badge>
      )}
    </>
  );
}

/** Marks a field notice's row; security advisories carry no marker. */
function FieldNoticeBadge({ item }: { item: SoftwareAdvisory | SoftwareAlert }) {
  if (!isFieldNotice(item)) return null;
  return (
    <Badge tone="info" size="sm" title="Cisco field notice" style={{ marginRight: '0.4rem' }}>
      Field notice
    </Badge>
  );
}

interface AdvisoriesCardProps {
  advisories: SoftwareAdvisory[];
  /** The catalogue size before the search filter. */
  total: number | undefined;
  /** The page's search, '' for none. */
  search: string;
  canWrite: boolean;
  platformLabel: (key: string) => string;
  onAdd: (kind: AdvisoryKind) => void;
  onImport: () => void;
  onEdit: (advisory: SoftwareAdvisory) => void;
  onDelete: (advisory: SoftwareAdvisory) => void;
}

function AdvisoriesCard({
  advisories,
  total,
  search,
  canWrite,
  platformLabel,
  onAdd,
  onImport,
  onEdit,
  onDelete,
}: AdvisoriesCardProps) {
  const [kindFilter, setKindFilter] = useState<AdvisoryKindFilter>('all');
  const searching = search.trim() !== '';
  const shown = advisories.filter((adv) => matchesAdvisoryKind(adv, kindFilter));
  const fieldNotices = advisories.filter(isFieldNotice).length;
  const counts: Record<AdvisoryKindFilter, number> = {
    all: advisories.length,
    advisory: advisories.length - fieldNotices,
    'field-notice': fieldNotices,
  };
  return (
    <div className="card">
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.5rem',
          marginBottom: '0.75rem',
        }}
      >
        <div>
          <h3 style={{ margin: 0 }}>Advisories &amp; Field Notices</h3>
          {searching && (
            <div className="text-muted" style={{ fontSize: '0.88em', marginTop: '0.2rem' }}>
              {searchMatchText(advisories.length, total)}
            </div>
          )}
        </div>
        {canWrite && (
          <div style={{ display: 'flex', gap: '0.4rem' }}>
            <button type="button" className="btn btn-secondary btn-sm" onClick={onImport}>
              Import
            </button>
            <Menu
              label="Add to the catalogue"
              width={280}
              trigger={
                <button type="button" className="btn btn-primary btn-sm">
                  + Add ▾
                </button>
              }
            >
              <MenuItem onSelect={() => onAdd('advisory')} description="A vendor security advisory and its CVEs">
                Security advisory
              </MenuItem>
              <MenuItem onSelect={() => onAdd('field-notice')} description="A Cisco field notice, such as FN74035">
                Field notice
              </MenuItem>
            </Menu>
          </div>
        )}
      </div>
      {advisories.length > 0 && (
        <div style={{ marginBottom: '0.5rem' }}>
          <SegmentedControl
            aria-label="Kind of entry"
            size="xs"
            options={ADVISORY_KIND_FILTERS.map((f) => ({ key: f.key, label: `${f.label} (${counts[f.key]})` }))}
            value={kindFilter}
            onChange={setKindFilter}
          />
        </div>
      )}
      {shown.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          {advisoriesEmptyText({ searching, filter: kindFilter, anyListed: advisories.length > 0 })}
        </p>
      ) : (
        shown.map((adv) => (
          <div key={adv.advisory_id} style={{ padding: '0.6rem 0', borderBottom: '1px solid var(--border)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', alignItems: 'flex-start' }}>
              <div style={{ minWidth: 0 }}>
                <SeverityBadge
                  severity={adv.severity}
                  title={severitySourceLabel(adv.severity_source, adv.cvss_source)}
                  style={{ marginRight: '0.4rem' }}
                >
                  {severityLabel(adv.severity)}
                  {adv.cvss != null ? ` ${adv.cvss}` : ''}
                </SeverityBadge>
                <FieldNoticeBadge item={adv} />
                <MerakiBadges item={adv} />
                <KnownExploitedBadge item={adv} />
                {adv.url ? (
                  <a href={adv.url} target="_blank" rel="noreferrer">
                    {adv.advisory_id}
                  </a>
                ) : (
                  <strong>{adv.advisory_id}</strong>
                )}
                {!adv.enabled && (
                  <span className="badge badge-secondary" style={{ fontSize: '0.7em', marginLeft: '0.4rem' }}>
                    disabled
                  </span>
                )}
                <div style={{ fontSize: '0.9em', marginTop: '0.2rem' }}>{adv.title}</div>
                <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.2rem', wordBreak: 'break-word' }}>
                  {adv.platform ? platformLabel(adv.platform) : 'Any platform'}
                  {adv.product_match ? ` · model contains "${adv.product_match}"` : ''}
                  {' · '}
                  {sourceLabel(adv.source)}
                  {' · affects '}
                  {affectedVersionsText(adv.affected_versions, 4)}
                </div>
                <CveLinks item={adv} max={4} search={search} />
                <BugIdLinks ids={adv.bug_ids} max={4} search={search} />
              </div>
              {canWrite && (
                <div style={{ display: 'flex', gap: '0.3rem', flexShrink: 0 }}>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => onEdit(adv)}>
                    Edit
                  </button>
                  <DeleteButton onClick={() => onDelete(adv)} />
                </div>
              )}
            </div>
          </div>
        ))
      )}
    </div>
  );
}

function ChangesCard({ changes, platformLabel }: { changes: SoftwareVersionChange[]; platformLabel: (key: string) => string }) {
  return (
    <div className="card">
      <h3 style={{ margin: '0 0 0.75rem' }}>Recent Version Changes</h3>
      {changes.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          No upgrade or downgrade has been seen yet.
        </p>
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th>Device</th>
              <th>Change</th>
              <th>When</th>
            </tr>
          </thead>
          <tbody>
            {changes.map((c) => (
              <tr key={`${c.device_key}-${c.changed_at}`}>
                <td>
                  <div style={{ fontWeight: 600 }}>{c.name}</div>
                  <div className="text-muted" style={{ fontSize: '0.8em' }}>
                    {platformLabel(c.platform)}
                    {c.site ? ` · ${c.site}` : ''}
                  </div>
                </td>
                <td>
                  <span className="text-muted">{c.previous_version || '?'}</span> → <strong>{c.version}</strong>
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(c.changed_at, 'Never')}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}
