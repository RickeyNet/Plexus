import { useMemo, useState } from 'react';

import { useDialogs } from '@/components/DialogProvider-context';
import {
  type ConfigBackup,
  type ConfigBackupPolicy,
  configBackupBulkDownloadUrl,
  configBackupDownloadUrl,
  useConfigBackupPolicies,
  useConfigBackupSummary,
  useConfigBackups,
  useDeleteBackup,
  useDeleteBackupPolicy,
  useRunBackupPolicy,
} from '@/api/configuration';
import { BusyButton } from '@/components/BusyButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { KebabMenu, MenuItem, MenuSeparator } from '@/components/Menu';
import { QueryError } from '@/components/QueryError';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { SummaryStrip } from '@/components/SummaryStrip';
import { TabBar } from '@/components/TabBar';
import { formatBackendDateTime, formatInterval, formatRelativeTime } from '@/lib/datetime';
import { useObjectScope } from '@/lib/objectScope';
import { useLinkedParam } from '@/lib/useLinkedParam';
import { usePathTab } from '@/lib/usePathTab';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useShowMore } from '@/lib/useShowMore';

import { BackupModal } from './BackupModal';
import { BackupPolicyModal } from './BackupPolicyModal';
import type { ConfigSearch } from './configMatch';
import { DevicesView } from './DevicesView';
import { RestoreBackupModal } from './RestoreBackupModal';
import { BIGIP_BACKUP_NOTE, type BackupView, isBigIpConfig, policyCredentialNote, runBackupPolicyMessage } from './helpers';
import { RAW_BACKUP_REASON, useCanDownloadBackups, useCanWriteHost, writeControl } from './scopeGating';

type SubTab = 'devices' | 'history' | 'policies';

const SUB_TABS: { key: SubTab; label: string }[] = [
  { key: 'devices', label: 'Devices' },
  { key: 'history', label: 'History' },
  { key: 'policies', label: 'Policies' },
];
const SUB_TAB_KEYS = SUB_TABS.map((t) => t.key);

const FILTER_LABELS: Record<SubTab, string> = {
  devices: 'Filter devices',
  history: 'Filter backups',
  policies: 'Filter policies',
};

// The Backups tab's own tabs, in the URL (/configuration/backups/<sub>):
// Devices (each device's newest config, and config search), History (every
// backup) and Policies.
export function BackupsTab() {
  const [subTab, setSubTab] = usePathTab('/configuration/backups', SUB_TAB_KEYS, 'devices');
  const summary = useConfigBackupSummary();
  const policies = useConfigBackupPolicies();
  const backups = useConfigBackups();
  const [query, setQuery] = useState('');

  const [createPolicy, setCreatePolicy] = useState(false);
  // `?add=policy` (the Dashboard's setup guide) opens New Policy; closing it
  // drops the parameter.
  const [linkedAdd, clearLinkedAdd] = useLinkedParam('add');
  const creatingPolicy = createPolicy || linkedAdd === 'policy';
  const [editPolicy, setEditPolicy] = useState<ConfigBackupPolicy | null>(null);
  const [viewing, setViewing] = useState<{ id: number; view: BackupView; search?: ConfigSearch } | null>(null);
  const [restoreId, setRestoreId] = useState<number | null>(null);
  const canDownload = useCanDownloadBackups();

  return (
    <>
      <BackupSummaryStrip summary={summary.data} />

      <TabBar tabs={SUB_TABS} active={subTab} onChange={setSubTab} size="sm" aria-label="Backups sections" />

      <div className="toolbar">
        <input
          className="form-input form-input-sm"
          type="search"
          placeholder={`${FILTER_LABELS[subTab]}…`}
          aria-label={FILTER_LABELS[subTab]}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ maxWidth: 240 }}
        />
        <div style={{ marginLeft: 'auto', display: 'flex', gap: 'var(--space-2)' }}>
          {subTab === 'policies' ? (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => setCreatePolicy(true)}
            >
              New Policy
            </button>
          ) : canDownload ? (
            <a
              className="btn btn-sm btn-secondary"
              href={configBackupBulkDownloadUrl()}
              download
            >
              Download All
            </a>
          ) : (
            <button type="button" className="btn btn-sm btn-secondary" disabled title={RAW_BACKUP_REASON}>
              Download All
            </button>
          )}
        </div>
      </div>

      {subTab === 'devices' ? (
        <DevicesView filter={query} onView={(id, search) => setViewing({ id, view: 'config', search })} />
      ) : subTab === 'policies' ? (
        policies.isError && !policies.data ? (
          <QueryError what="backup policies" query={policies} />
        ) : (
          <PoliciesList
            policies={policies.data || []}
            loading={policies.isPending}
            query={query}
            onEdit={setEditPolicy}
          />
        )
      ) : backups.isError && !backups.data ? (
        <QueryError what="backups" query={backups} />
      ) : (
        <HistoryList
          backups={backups.data || []}
          loading={backups.isPending}
          query={query}
          onView={(id) => setViewing({ id, view: 'config' })}
          onDiff={(id) => setViewing({ id, view: 'diff' })}
          onRestore={setRestoreId}
        />
      )}

      {(creatingPolicy || editPolicy) && (
        <BackupPolicyModal
          policy={editPolicy}
          onClose={() => {
            setCreatePolicy(false);
            setEditPolicy(null);
            if (linkedAdd !== null) clearLinkedAdd();
          }}
        />
      )}
      <BackupModal
        backupId={viewing?.id ?? null}
        view={viewing?.view ?? 'config'}
        search={viewing?.search}
        onViewChange={(view) => setViewing((v) => (v ? { ...v, view } : v))}
        onClose={() => setViewing(null)}
      />
      <RestoreBackupModal
        backupId={restoreId}
        onClose={() => setRestoreId(null)}
      />
    </>
  );
}

function BackupSummaryStrip({
  summary,
}: {
  summary?: {
    total_policies?: number;
    total_backups?: number;
    hosts_backed_up?: number;
    last_backup_at?: string | null;
  };
}) {
  const items = [
    { label: 'Policies', value: String(summary?.total_policies ?? '-') },
    { label: 'Backups', value: String(summary?.total_backups ?? '-') },
    { label: 'Hosts', value: String(summary?.hosts_backed_up ?? '-') },
    { label: 'Last backup', value: formatRelativeTime(summary?.last_backup_at, undefined, 'Never') },
  ];
  return <SummaryStrip items={items} />;
}

function PoliciesList({
  policies,
  loading,
  query,
  onEdit,
}: {
  policies: ConfigBackupPolicy[];
  loading: boolean;
  query: string;
  onEdit: (p: ConfigBackupPolicy) => void;
}) {
  const { confirm, alert } = useDialogs();
  const run = useRunBackupPolicy();
  const remove = useDeleteBackupPolicy();
  const pending = usePendingKeys<string>();
  const objectScope = useObjectScope();
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return policies;
    return policies.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.group_name || '').toLowerCase().includes(q),
    );
  }, [policies, query]);

  if (loading) return <LoadingState text="Loading policies…" />;
  if (!filtered.length) {
    return (
      <p className="text-muted">
        No backup policies. Click "New Policy" to create one.
      </p>
    );
  }

  return (
    <div className="stack stack-sm">
      {filtered.map((p) => {
        // A policy of a read-only inventory group cannot be run or changed.
        const canWrite = objectScope.canWriteGroup(p.group_id);
        return (
          <div key={p.id} className="card">
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: '0.5rem',
              }}
            >
              <div>
                <strong>{p.name}</strong>
                <span
                  style={{
                    marginLeft: '0.5rem',
                    fontSize: '0.85em',
                    color: 'var(--text-muted)',
                  }}
                >
                  Group: {p.group_name || '?'} ({p.host_count || 0} hosts)
                  {policyCredentialNote(p) && <> · {policyCredentialNote(p)}</>}
                </span>
              </div>
              <div
                style={{
                  display: 'flex',
                  gap: '0.5rem',
                  alignItems: 'center',
                }}
              >
                <span
                  style={{
                    color: p.enabled ? 'var(--success)' : 'var(--text-muted)',
                  }}
                >
                  {p.enabled ? 'Enabled' : 'Disabled'}
                </span>
                <BusyButton
                  className="btn btn-sm btn-secondary"
                  busy={pending.isPending(`run:${p.id}`)}
                  busyLabel="Running…"
                  {...writeControl(canWrite)}
                  onClick={() =>
                    void pending.run(`run:${p.id}`, async () => {
                      try {
                        const res = await run.mutateAsync(p.id);
                        void alert({
                          message: runBackupPolicyMessage(res),
                          variant: res.errors ? 'error' : 'default',
                        });
                      } catch (e) {
                        void alert({ message: (e as Error).message, variant: 'error' });
                      }
                    })
                  }
                >
                  Run Now
                </BusyButton>
                <KebabMenu label={`Actions for ${p.name}`}>
                  <MenuItem {...writeControl(canWrite)} onSelect={() => onEdit(p)}>
                    Edit
                  </MenuItem>
                  <MenuSeparator />
                  <MenuItem
                    danger
                    {...writeControl(canWrite, pending.isPending(`delete:${p.id}`))}
                    onSelect={async () => {
                      if (
                        !(await confirm({
                          title: 'Delete backup policy',
                          message: `Delete the backup policy "${p.name}"? This cannot be undone.`,
                          confirmLabel: 'Delete',
                        }))
                      )
                        return;
                      await pending.run(`delete:${p.id}`, async () => {
                        try {
                          await remove.mutateAsync(p.id);
                        } catch (e) {
                          void alert({ message: (e as Error).message, variant: 'error' });
                        }
                      });
                    }}
                  >
                    Delete
                  </MenuItem>
                </KebabMenu>
              </div>
            </div>
            <div
              style={{
                marginTop: '0.5rem',
                fontSize: '0.85em',
                color: 'var(--text-muted)',
              }}
            >
              Interval: {formatInterval(p.interval_seconds)} • Retention:{' '}
              {p.retention_days}d • Last Run: {formatBackendDateTime(p.last_run_at, '') || 'Never'}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function HistoryList({
  backups,
  loading,
  query,
  onView,
  onDiff,
  onRestore,
}: {
  backups: ConfigBackup[];
  loading: boolean;
  query: string;
  onView: (id: number) => void;
  onDiff: (id: number) => void;
  onRestore: (id: number) => void;
}) {
  const { confirm, alert } = useDialogs();
  const remove = useDeleteBackup();
  const deleting = usePendingKeys<number>();
  const canWriteHost = useCanWriteHost();
  const canDownload = useCanDownloadBackups();
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return backups;
    return backups.filter(
      (b) =>
        (b.hostname || '').toLowerCase().includes(q) ||
        (b.ip_address || '').toLowerCase().includes(q),
    );
  }, [backups, query]);
  const { visible, hiddenCount, showMore } = useShowMore(filtered, 50);

  if (loading) return <LoadingState text="Loading backups…" />;
  if (!filtered.length) {
    return <EmptyState compact message="No backups yet." />;
  }

  return (
    <div className="stack stack-sm">
      {visible.map((b) => {
        const sizeKb =
          b.config_length != null
            ? `${(b.config_length / 1024).toFixed(1)} KB`
            : '-';
        const canWrite = canWriteHost(b.host_id);
        const bigIp = isBigIpConfig(b);
        return (
          <div key={b.id} className="card">
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: '0.5rem',
              }}
            >
              <div>
                <strong>{b.hostname || b.ip_address || '?'}</strong>
                <span
                  style={{
                    marginLeft: '0.5rem',
                    fontSize: '0.85em',
                    color: 'var(--text-muted)',
                  }}
                >
                  {b.ip_address || ''}
                </span>
              </div>
              <div
                style={{
                  display: 'flex',
                  gap: '0.5rem',
                  alignItems: 'center',
                }}
              >
                <span
                  style={{
                    color:
                      b.status === 'success'
                        ? 'var(--success)'
                        : 'var(--danger)',
                    fontSize: '0.85em',
                  }}
                >
                  {b.status}
                </span>
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={() => onView(b.id)}
                >
                  View
                </button>
                <KebabMenu label={`Actions for ${b.hostname || b.ip_address || 'backup'}`}>
                  {b.status === 'success' && (
                    <>
                      <MenuItem onSelect={() => onDiff(b.id)}>Diff</MenuItem>
                      <MenuItem
                        href={configBackupDownloadUrl(b.id)}
                        download
                        disabled={!canDownload || !canWrite}
                        title={
                          !canDownload
                            ? RAW_BACKUP_REASON
                            : canWrite
                              ? 'Download running-config as .txt'
                              : writeControl(false).title
                        }
                      >
                        Download
                      </MenuItem>
                      <MenuSeparator />
                    </>
                  )}
                  {!bigIp && (
                    <MenuItem danger {...writeControl(canWrite)} onSelect={() => onRestore(b.id)}>
                      Restore
                    </MenuItem>
                  )}
                  <MenuItem
                    danger
                    {...writeControl(canWrite, deleting.isPending(b.id))}
                    onSelect={async () => {
                      if (
                        !(await confirm({
                          title: 'Delete config backup',
                          message: `Delete the backup of ${b.hostname || b.ip_address || '?'} captured ${formatBackendDateTime(b.captured_at, '')}? This cannot be undone.`,
                          confirmLabel: 'Delete',
                        }))
                      )
                        return;
                      await deleting.run(b.id, async () => {
                        try {
                          await remove.mutateAsync(b.id);
                        } catch (e) {
                          void alert({ message: (e as Error).message, variant: 'error' });
                        }
                      });
                    }}
                  >
                    Delete
                  </MenuItem>
                </KebabMenu>
              </div>
            </div>
            <div
              style={{
                marginTop: '0.5rem',
                fontSize: '0.85em',
                color: 'var(--text-muted)',
              }}
            >
              {formatBackendDateTime(b.captured_at, '')} • {b.capture_method || '-'} • {sizeKb}
              {bigIp && ` • ${BIGIP_BACKUP_NOTE}`}
              {b.error_message && (
                <span style={{ color: 'var(--danger)' }}>
                  {' '}
                  • {b.error_message}
                </span>
              )}
            </div>
          </div>
        );
      })}
      <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ alignSelf: 'flex-start' }} />
    </div>
  );
}
