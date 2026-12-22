import { FormEvent, type ReactNode, useState } from 'react';

import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { KebabMenu, MenuItem, MenuSeparator } from '@/components/Menu';
import { usePendingKeys } from '@/lib/usePendingKeys';
import {
  type IpamSource,
  type IpamSyncConfig,
  useDeleteIpamSource,
  useRunReconcile,
  useSyncIpamSource,
  useUpdateIpamSource,
  useUpdateIpamSyncConfig,
} from '@/api/ipam';
import { formatBackendDateTime } from '@/lib/datetime';

import { SnapshotScheduleBar } from './SnapshotScheduleBar';
import { isCollectionFed, providerLabel } from './helpers';

function SyncScheduleBar({ config }: { config: IpamSyncConfig }) {
  const { alert } = useDialogs();
  const update = useUpdateIpamSyncConfig();
  const savedMin = Math.max(5, Math.round(config.interval_seconds / 60));
  const [enabled, setEnabled] = useState(config.enabled);
  const [intervalMin, setIntervalMin] = useState(savedMin);
  const isDirty = enabled !== config.enabled || intervalMin !== savedMin;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    update.mutate(
      { enabled, interval_seconds: Math.max(300, intervalMin * 60) },
      {
        onError: (err) => {
          void alert({ message: (err as Error).message, variant: 'error' });
        },
      },
    );
  };

  return (
    <form
      onSubmit={submit}
      className="toolbar"
      style={{
        padding: 'var(--space-2) var(--space-3)',
        background: 'rgba(from var(--text) r g b / 0.04)',
        borderRadius: 'var(--radius-lg)',
      }}
    >
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => setEnabled(e.target.checked)}
        />
        Scheduled auto-sync
      </label>
      <label
        className="text-muted"
        style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}
      >
        Every
        <input
          className="form-input form-input-sm"
          type="number"
          min={5}
          max={1440}
          value={intervalMin}
          onChange={(e) => setIntervalMin(Number(e.target.value || 30))}
          style={{ width: 80 }}
          aria-label="Sync interval in minutes"
        />
        min
      </label>
      <button
        type="submit"
        className="btn btn-sm btn-primary"
        style={{ marginLeft: 'auto' }}
        disabled={!isDirty || update.isPending}
      >
        {update.isPending ? 'Saving…' : 'Save'}
      </button>
    </form>
  );
}

interface SourcesCardProps {
  sources: IpamSource[];
  syncConfig: IpamSyncConfig;
  sourcesError: ReactNode;
  syncConfigError: ReactNode;
  onAddSource: () => void;
  onEditSource: (s: IpamSource) => void;
}

export function SourcesCard({
  sources,
  syncConfig,
  sourcesError,
  syncConfigError,
  onAddSource,
  onEditSource,
}: SourcesCardProps) {
  const { confirm, alert } = useDialogs();
  const sync = useSyncIpamSource();
  const reconcile = useRunReconcile();
  const remove = useDeleteIpamSource();
  const update = useUpdateIpamSource();
  const syncing = usePendingKeys<number>();
  const reconciling = usePendingKeys<number>();

  // A collection-fed source has no connection to edit: only its switch.
  const handleToggle = (src: IpamSource) =>
    update.mutate(
      { id: src.id, payload: { enabled: !src.enabled } },
      {
        onError: (e) => {
          void alert({ message: (e as Error).message, variant: 'error' });
        },
      },
    );

  const handleSync = (id: number) =>
    syncing.run(id, async () => {
      try {
        await sync.mutateAsync(id);
      } catch (e) {
        void alert({ message: `Sync failed: ${(e as Error).message}`, variant: 'error' });
      }
    });

  const handleReconcile = (id: number) =>
    reconciling.run(id, async () => {
      try {
        const result = await reconcile.mutateAsync(id);
        const count = Number(result?.summary?.diff_count ?? 0);
        void alert(
          count
            ? `Reconciliation complete - ${count} drift${count === 1 ? '' : 's'} detected.`
            : 'Reconciliation complete - no drift detected.',
        );
      } catch (e) {
        void alert({
          message: `Reconciliation failed: ${(e as Error).message}`,
          variant: 'error',
        });
      }
    });

  const handleDelete = async (id: number, name: string) => {
    if (
      !(await confirm({
        title: 'Delete IPAM source',
        message: `Delete IPAM source "${name}"? This also removes all synced prefixes and allocations.`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    remove.mutate(id, {
      onError: (e) => {
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  return (
    <div className="card">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.75rem',
          marginBottom: '0.75rem',
          flexWrap: 'wrap',
        }}
      >
        <h3 style={{ margin: 0 }}>External IPAM Sources</h3>
        <button type="button" className="btn btn-secondary btn-sm" onClick={onAddSource}>
          + Add Source
        </button>
      </div>
      {syncConfigError || (
        <SyncScheduleBar
          key={`${syncConfig.enabled}-${syncConfig.interval_seconds}`}
          config={syncConfig}
        />
      )}
      <SnapshotScheduleBar />
      {sourcesError ? (
        sourcesError
      ) : sources.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          No external IPAM sources configured. Add one to start syncing
          subnets and allocations.
        </p>
      ) : (
        sources.map((src) => (
          <div
            key={src.id}
            style={{
              padding: '0.75rem 0',
              borderBottom: '1px solid var(--border)',
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                gap: '0.75rem',
                alignItems: 'flex-start',
                flexWrap: 'wrap',
              }}
            >
              <div>
                <div style={{ fontWeight: 600 }}>{src.name}</div>
                <div className="text-muted" style={{ fontSize: '0.85em', overflowWrap: 'anywhere' }}>
                  {isCollectionFed(src.provider)
                    ? `${providerLabel(src.provider)} names and DHCP reservations · ${src.base_url}`
                    : `${src.provider} · ${src.base_url}`}
                </div>
              </div>
              <div
                style={{
                  display: 'flex',
                  gap: '0.4rem',
                  flexWrap: 'wrap',
                  alignItems: 'center',
                }}
              >
                <StatusBadge status={src.last_sync_status || 'never'} />
                {!src.enabled && (
                  <span className="badge badge-secondary">Disabled</span>
                )}
                {src.push_enabled && (
                  <span className="badge badge-success">Push on</span>
                )}
              </div>
            </div>
            <div
              className="text-muted"
              style={{ fontSize: '0.82em', margin: '0.3rem 0', overflowWrap: 'anywhere' }}
            >
              {formatBackendDateTime(src.last_sync_at, 'Never')}
              {src.last_sync_message ? ` · ${src.last_sync_message}` : ''}
            </div>
            <div
              style={{ fontSize: '0.82em', color: 'var(--text-muted)' }}
            >
              {src.prefix_count ?? 0} subnets · {src.allocation_count ?? 0}{' '}
              allocations
            </div>
            <div
              style={{
                display: 'flex',
                gap: '0.5rem',
                marginTop: '0.5rem',
                flexWrap: 'wrap',
              }}
            >
              {isCollectionFed(src.provider) ? (
                <span className="text-muted" style={{ fontSize: '0.85em', alignSelf: 'center' }}>
                  Updated by its Map source
                </span>
              ) : (
                <BusyButton
                  className="btn btn-secondary btn-sm"
                  onClick={() => void handleSync(src.id)}
                  busy={syncing.isPending(src.id)}
                  busyLabel="Syncing…"
                >
                  Sync Now
                </BusyButton>
              )}
              <KebabMenu label={`Actions for ${src.name}`}>
                {isCollectionFed(src.provider) ? (
                  <MenuItem onSelect={() => handleToggle(src)} disabled={update.isPending}>
                    {src.enabled ? 'Disable' : 'Enable'}
                  </MenuItem>
                ) : (
                  <>
                    <MenuItem
                      onSelect={() => void handleReconcile(src.id)}
                      disabled={reconciling.isPending(src.id)}
                    >
                      Reconcile
                    </MenuItem>
                    <MenuItem onSelect={() => onEditSource(src)}>Edit</MenuItem>
                  </>
                )}
                <MenuSeparator />
                <MenuItem danger onSelect={() => handleDelete(src.id, src.name)}>
                  Delete
                </MenuItem>
              </KebabMenu>
            </div>
          </div>
        ))
      )}
    </div>
  );
}
