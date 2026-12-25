import { useMemo, useState } from 'react';

import { useDeleteUpgradeCampaign, useUpgradeCampaigns } from '@/api/upgrades';
import { AlertDialog } from '@/components/AlertDialog';
import { Callout } from '@/components/Callout';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DeleteButton } from '@/components/DeleteButton';
import { LoadingState } from '@/components/LoadingState';
import { ProgressBar } from '@/components/ProgressBar';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { useLinkedId } from '@/lib/useLinkedId';

import { CampaignFormModal } from './CampaignFormModal';
import { CampaignViewerModal } from './CampaignViewerModal';
import {
  campaignStatusBadgeClass,
  campaignStatusLabel,
  formatScheduledTime,
} from './helpers';

const MANAGE_HINT = 'Only the campaign creator or an admin can change this campaign';

export function CampaignsTab() {
  const query = useUpgradeCampaigns();
  const remove = useDeleteUpgradeCampaign();
  const [search, setSearch] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [openedId, setViewingId] = useState<number | null>(null);
  // Other pages link to one campaign as `?campaign=<id>`.
  const [linkedId, clearLinked] = useLinkedId('campaign');
  const viewingId = openedId ?? linkedId;
  const [deleteTarget, setDeleteTarget] = useState<{ id: number; name: string } | null>(
    null,
  );
  const [alert, setAlert] = useState<{ title: string; message: string } | null>(
    null,
  );

  const campaigns = useMemo(() => query.data || [], [query.data]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return campaigns;
    return campaigns.filter(
      (c) =>
        c.name?.toLowerCase().includes(q) ||
        c.description?.toLowerCase().includes(q) ||
        c.status?.toLowerCase().includes(q),
    );
  }, [campaigns, search]);

  // Every campaign with a pending reload, soonest first, regardless of the
  // search filter — a system-wide "what's coming" overview. A plain cancel
  // leaves scheduled_at set, so gate on the scheduled status too.
  const upcoming = useMemo(
    () =>
      campaigns
        .filter((c) => c.scheduled_at && c.status?.startsWith('scheduled'))
        .map((c) => ({ c, sched: formatScheduledTime(c.scheduled_at) }))
        .filter(
          (x): x is { c: (typeof campaigns)[number]; sched: { absolute: string; relative: string } } =>
            x.sched !== null,
        )
        .sort(
          (a, b) =>
            new Date(a.c.scheduled_at as string).getTime() -
            new Date(b.c.scheduled_at as string).getTime(),
        ),
    [campaigns],
  );

  const handleDeleteConfirm = () => {
    if (!deleteTarget) return;
    remove.mutate(deleteTarget.id, {
      onSuccess: () => setDeleteTarget(null),
      onError: (e) => {
        setDeleteTarget(null);
        setAlert({
          title: 'Delete failed',
          message: (e as Error).message,
        });
      },
    });
  };

  if (query.isPending) return <LoadingState />;
  if (query.error) {
    return (
      <Callout tone="danger">
        Failed to load campaigns: {(query.error as Error).message}
      </Callout>
    );
  }

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <input
          type="search"
          className="form-input form-input-sm"
          placeholder="Search campaigns…"
          aria-label="Search campaigns"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ flex: 1, maxWidth: 320 }}
        />
        <button
          type="button"
          className="btn btn-sm btn-primary"
          onClick={() => setCreateOpen(true)}
          style={{ marginLeft: 'auto' }}
        >
          New Campaign
        </button>
      </div>

      {upcoming.length > 0 && (
        <div
          className="card-inset"
          style={{ borderLeft: '3px solid var(--warning)' }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '0.4rem',
              marginBottom: '0.5rem',
            }}
          >
            <span aria-hidden>⏰</span>
            <strong>Upcoming reloads</strong>
            <span className="text-muted" style={{ fontSize: '0.82em' }}>
              ({upcoming.length})
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.15rem' }}>
            {upcoming.map(({ c, sched }) => (
              <button
                key={c.id}
                type="button"
                onClick={() => setViewingId(c.id)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '0.6rem',
                  width: '100%',
                  textAlign: 'left',
                  background: 'transparent',
                  border: 'none',
                  cursor: 'pointer',
                  color: 'inherit',
                  padding: '0.35rem 0.4rem',
                  borderRadius: 6,
                }}
              >
                <span
                  style={{
                    minWidth: 0,
                    flex: 1,
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                  }}
                >
                  <strong>{c.name}</strong>
                  <span
                    className="text-muted"
                    style={{ marginLeft: '0.5rem', fontSize: '0.85em' }}
                  >
                    {c.device_count} device{c.device_count === 1 ? '' : 's'}
                  </span>
                </span>
                <span style={{ whiteSpace: 'nowrap', fontSize: '0.85em' }}>
                  <span style={{ color: 'var(--warning)' }}>{sched.absolute}</span>
                  <span className="text-muted" style={{ marginLeft: '0.4rem' }}>
                    ({sched.relative})
                  </span>
                </span>
              </button>
            ))}
          </div>
        </div>
      )}

      {filtered.length === 0 ? (
        <div className="empty-state" style={{ padding: '2rem' }}>
          {campaigns.length === 0
            ? 'No upgrade campaigns yet.'
            : 'No campaigns match the search.'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {filtered.map((c) => {
            const pct =
              c.device_count > 0
                ? Math.round((c.devices_completed / c.device_count) * 100)
                : 0;
            const sched = c.scheduled_at
              ? formatScheduledTime(c.scheduled_at)
              : null;
            return (
              <div
                key={c.id}
                className="card-inset card-clickable"
                {...clickableProps(() => setViewingId(c.id))}
              >
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: '1rem',
                  }}
                >
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <h3 style={{ margin: '0 0 0.25rem' }}>{c.name}</h3>
                    {c.description && (
                      <p
                        style={{
                          margin: 0,
                          opacity: 0.7,
                          fontSize: '0.85em',
                        }}
                      >
                        {c.description}
                      </p>
                    )}
                  </div>
                  <div style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <span
                      className={`badge ${campaignStatusBadgeClass(
                        c.status,
                        c.is_actively_running,
                      )}`}
                    >
                      {campaignStatusLabel(c.status)}
                    </span>
                    <div
                      style={{
                        fontSize: '0.85em',
                        marginTop: '0.25rem',
                        opacity: 0.7,
                      }}
                    >
                      {c.devices_completed}/{c.device_count} devices · {pct}%
                    </div>
                  </div>
                </div>
                {/* Unlabelled: the "n/m devices · x%" line above says the same thing. */}
                <ProgressBar value={pct} tone="success" size="sm" style={{ marginTop: '0.5rem' }} />
                {sched && (
                  <div
                    style={{
                      marginTop: '0.5rem',
                      padding: '0.4rem 0.6rem',
                      borderRadius: 6,
                      background: 'rgba(from var(--warning) r g b / 0.12)',
                      color: 'var(--warning)',
                      fontSize: '0.85em',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '0.4rem',
                    }}
                  >
                    <span aria-hidden>⏰</span>
                    <span>
                      Reload scheduled for <strong>{sched.absolute}</strong>{' '}
                      <span style={{ opacity: 0.8 }}>({sched.relative})</span>
                    </span>
                  </div>
                )}
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    marginTop: '0.5rem',
                  }}
                  onClick={(e) => e.stopPropagation()}
                >
                  <span style={{ fontSize: '0.8em', opacity: 0.55 }}>
                    Created {formatBackendDateTime(c.created_at, '')}
                    {c.created_by ? ` by ${c.created_by}` : ''}
                  </span>
                  <span style={{ display: 'flex', gap: '0.25rem' }}>
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      onClick={(e) => {
                        e.stopPropagation();
                        setEditingId(c.id);
                      }}
                      disabled={c.is_actively_running || c.can_manage === false}
                      title={c.can_manage === false ? MANAGE_HINT : undefined}
                    >
                      Edit
                    </button>
                    <DeleteButton
                      onClick={(e) => {
                        e.stopPropagation();
                        setDeleteTarget({ id: c.id, name: c.name });
                      }}
                      disabled={
                        c.is_actively_running || remove.isPending || c.can_manage === false
                      }
                      title={c.can_manage === false ? MANAGE_HINT : undefined}
                    />
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {createOpen && (
        <CampaignFormModal
          mode="create"
          onClose={() => setCreateOpen(false)}
        />
      )}
      {editingId !== null && (
        <CampaignFormModal
          mode="edit"
          campaignId={editingId}
          onClose={() => setEditingId(null)}
        />
      )}
      {viewingId !== null && (
        <CampaignViewerModal
          campaignId={viewingId}
          onClose={() => {
            setViewingId(null);
            clearLinked();
          }}
        />
      )}
      <ConfirmDialog
        isOpen={deleteTarget !== null}
        title="Delete campaign"
        message={
          <>
            Delete campaign <strong>{deleteTarget?.name}</strong>? This
            permanently removes it and its events.
          </>
        }
        confirmLabel="Delete"
        loading={remove.isPending}
        onCancel={() => {
          if (!remove.isPending) setDeleteTarget(null);
        }}
        onConfirm={handleDeleteConfirm}
      />
      <AlertDialog
        isOpen={alert !== null}
        title={alert?.title ?? ''}
        message={alert?.message ?? ''}
        variant="error"
        onClose={() => setAlert(null)}
      />
    </div>
  );
}
