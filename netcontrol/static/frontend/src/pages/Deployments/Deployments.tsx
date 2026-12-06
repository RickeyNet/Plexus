import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import {
  type Deployment,
  type DeploymentJobStartResult,
  type DeploymentSummary,
  useDeleteDeployment,
  useDeployments,
  useDeploymentSummary,
  useExecuteDeployment,
  useRollbackDeployment,
} from '@/api/deployments';
import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { KebabMenu, MenuItem, MenuSeparator } from '@/components/Menu';
import { QueryError } from '@/components/QueryError';
import { SummaryStrip, type SummaryStripItem } from '@/components/SummaryStrip';
import { changeTypeLabel } from '@/lib/changeTypes';
import { formatBackendDateTime } from '@/lib/datetime';
import { statusLabel } from '@/lib/severity';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { DeploymentCorrelationModal } from './DeploymentCorrelationModal';
import { DeploymentDetailModal } from './DeploymentDetailModal';
import { DeploymentJobStreamModal } from './DeploymentJobStreamModal';
import { NewDeploymentModal } from './NewDeploymentModal';
import {
  canDelete,
  canExecute,
  canRollback,
  deploymentIdFromSearch,
  type DeploymentRowAction,
  executeConfirmOptions,
  filterDeployments,
  isApprovalBlocking,
  pendingRowAction,
  rollbackConfirmOptions,
  rowActionKey,
} from './helpers';

const STATUS_FILTERS = [
  { value: '', label: 'All statuses' },
  { value: 'planning', label: 'Planning' },
  { value: 'executing', label: 'Executing' },
  { value: 'completed', label: 'Completed' },
  { value: 'failed', label: 'Failed' },
  { value: 'rolled-back', label: 'Rolled back' },
];

interface JobStream {
  jobId: string;
  deploymentId: number;
  title: string;
}

export function Deployments() {
  const summary = useDeploymentSummary();
  const deployments = useDeployments(200);

  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('');
  const [showNew, setShowNew] = useState(false);
  const [openId, setDetailId] = useState<number | null>(null);
  // Other pages link to one deployment as `?deployment=<id>`: its detail is
  // open while the parameter is in the URL, and closing it drops the parameter.
  const [searchParams, setSearchParams] = useSearchParams();
  const detailId = openId ?? deploymentIdFromSearch(searchParams.toString());
  const closeDetail = () => {
    setDetailId(null);
    if (!searchParams.has('deployment')) return;
    setSearchParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.delete('deployment');
        return next;
      },
      { replace: true },
    );
  };
  const [correlationId, setCorrelationId] = useState<number | null>(null);
  const [stream, setStream] = useState<JobStream | null>(null);

  const filtered = useMemo(
    () => filterDeployments(deployments.data || [], { query, status }),
    [deployments.data, query, status],
  );

  const startStream = (
    result: DeploymentJobStartResult,
    title: string,
  ) => {
    setStream({ jobId: result.job_id, deploymentId: result.deployment_id, title });
  };

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <h3 style={{ margin: 0 }}>Deployments</h3>
        <span className="toolbar-spacer" />
        <button className="btn btn-sm btn-primary" onClick={() => setShowNew(true)}>
          New Deployment
        </button>
        <button
          className="btn btn-sm btn-secondary"
          onClick={() => {
            summary.refetch();
            deployments.refetch();
          }}
        >
          Refresh
        </button>
      </div>

      <DeploymentSummaryStrip summary={summary.data} />

      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <div
          className="toolbar"
          style={{
            padding: 'var(--space-2) var(--space-3)',
            borderBottom: '1px solid var(--border)',
            marginBottom: 0,
          }}
        >
          <select
            className="form-select form-select-sm"
            aria-label="Filter by status"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            style={{ maxWidth: 200 }}
          >
            {STATUS_FILTERS.map((s) => (
              <option key={s.value} value={s.value}>
                {s.label}
              </option>
            ))}
          </select>
          <input
            className="form-input form-input-sm"
            placeholder="Search name, group, or description…"
            aria-label="Search deployments"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ marginLeft: 'auto', maxWidth: 320 }}
          />
        </div>
        <div style={{ padding: 'var(--space-3)' }}>
          <DeploymentList
            items={filtered}
            loading={deployments.isLoading}
            error={deployments.isError && !deployments.data ? deployments.error : null}
            onRetry={() => void deployments.refetch()}
            isRetrying={deployments.isFetching}
            onView={(id) => setDetailId(id)}
            onNew={() => setShowNew(true)}
            onExecuted={(r) => startStream(r, 'Executing Deployment')}
            onRolledBack={(r) => startStream(r, 'Rolling Back Deployment')}
          />
        </div>
      </div>

      {/* Mounted only while open, so each opening starts from an empty form. */}
      {showNew && (
        <NewDeploymentModal
          isOpen
          onClose={() => setShowNew(false)}
          onCreated={(id) => setDetailId(id)}
        />
      )}
      <DeploymentDetailModal
        isOpen={detailId != null}
        onClose={closeDetail}
        deploymentId={detailId}
        onExecuted={(r) => {
          closeDetail();
          startStream(r, 'Executing Deployment');
        }}
        onRolledBack={(r) => {
          closeDetail();
          startStream(r, 'Rolling Back Deployment');
        }}
        onShowCorrelation={(id) => {
          closeDetail();
          setCorrelationId(id);
        }}
      />
      <DeploymentJobStreamModal
        isOpen={stream != null}
        onClose={() => setStream(null)}
        jobId={stream?.jobId ?? null}
        deploymentId={stream?.deploymentId ?? null}
        title={stream?.title ?? 'Deployment Job'}
      />
      <DeploymentCorrelationModal
        isOpen={correlationId != null}
        onClose={() => setCorrelationId(null)}
        deploymentId={correlationId}
      />
    </div>
  );
}

function DeploymentSummaryStrip({ summary }: { summary?: DeploymentSummary }) {
  const items: SummaryStripItem[] = [
    { label: 'Total', value: String(summary?.total ?? '-') },
    { label: 'Completed', value: String(summary?.completed ?? '-') },
    { label: 'Active', value: String(summary?.active ?? '-') },
    { label: 'Rolled back', value: String(summary?.rolled_back ?? '-') },
    { label: 'Failed', value: String(summary?.failed ?? '-') },
  ];
  return <SummaryStrip items={items} />;
}

function DeploymentList({
  items,
  loading,
  error,
  onRetry,
  isRetrying,
  onView,
  onNew,
  onExecuted,
  onRolledBack,
}: {
  items: Deployment[];
  loading: boolean;
  /** Set only when the list failed and there is no data to show. */
  error: unknown;
  onRetry: () => void;
  isRetrying: boolean;
  onView: (id: number) => void;
  onNew: () => void;
  onExecuted: (r: DeploymentJobStartResult) => void;
  onRolledBack: (r: DeploymentJobStartResult) => void;
}) {
  const { confirm, alert } = useDialogs();
  const execute = useExecuteDeployment();
  const rollback = useRollbackDeployment();
  const remove = useDeleteDeployment();
  // Keyed by action and row, so each row shows its own busy state.
  const pending = usePendingKeys<string>();

  // A row with any action in flight starts no other one.
  const runRowAction = (
    d: Deployment,
    action: DeploymentRowAction,
    task: () => Promise<unknown>,
  ) => {
    if (pendingRowAction(d.id, pending.isPending)) return;
    void pending.run(rowActionKey(action, d.id), async () => {
      try {
        await task();
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  };

  const handleExecute = async (d: Deployment) => {
    if (!(await confirm(executeConfirmOptions(d.name)))) return;
    runRowAction(d, 'execute', async () => onExecuted(await execute.mutateAsync(d.id)));
  };

  const handleRollback = async (d: Deployment) => {
    if (!(await confirm(rollbackConfirmOptions(d.name)))) return;
    runRowAction(d, 'rollback', async () => onRolledBack(await rollback.mutateAsync(d.id)));
  };

  const handleDelete = async (d: Deployment) => {
    const ok = await confirm({
      title: 'Delete deployment',
      message: `Delete deployment "${d.name}" and all its checkpoints/snapshots?`,
      confirmLabel: 'Delete',
    });
    if (!ok) return;
    runRowAction(d, 'delete', () => remove.mutateAsync(d.id));
  };

  if (error) {
    return <QueryError what="deployments" error={error} onRetry={onRetry} isRetrying={isRetrying} />;
  }
  if (loading) return <LoadingState text="Loading deployments…" />;
  if (!items.length) {
    return (
      <div className="empty-state" style={{ padding: '2rem 1rem', textAlign: 'center' }}>
        <p style={{ color: 'var(--text-muted)', marginBottom: '1rem' }}>No deployments yet.</p>
        <button className="btn btn-primary btn-sm" onClick={onNew}>
          Create Deployment
        </button>
      </div>
    );
  }

  return (
    <div className="stack stack-sm">
      {items.map((d) => (
        <DeploymentRow
          key={d.id}
          deployment={d}
          busyAction={pendingRowAction(d.id, pending.isPending)}
          onView={() => onView(d.id)}
          onExecute={() => void handleExecute(d)}
          onRollback={() => void handleRollback(d)}
          onDelete={() => void handleDelete(d)}
        />
      ))}
    </div>
  );
}

function DeploymentRow({
  deployment,
  busyAction,
  onView,
  onExecute,
  onRollback,
  onDelete,
}: {
  deployment: Deployment;
  /** The action in flight on this row; while set, every action is off. */
  busyAction: DeploymentRowAction | null;
  onView: () => void;
  onExecute: () => void;
  onRollback: () => void;
  onDelete: () => void;
}) {
  const created = formatBackendDateTime(deployment.created_at, '');
  const finished = formatBackendDateTime(deployment.finished_at, '');
  const approvalBlocking = isApprovalBlocking(deployment);
  const showRollback = canRollback(deployment.status);
  const showDelete = canDelete(deployment.status);
  const busy = busyAction != null;

  return (
    <div className="card-inset">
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
          <StatusBadge status={deployment.status} />
          {deployment.rollback_status && (
            <StatusBadge
              status={deployment.rollback_status}
              size="sm"
              style={{ marginLeft: '0.5rem' }}
            >
              Rollback: {statusLabel(deployment.rollback_status)}
            </StatusBadge>
          )}
          <strong style={{ marginLeft: '0.75rem' }}>{deployment.name}</strong>
          <span
            style={{
              marginLeft: '0.5rem',
              fontSize: '0.85em',
              color: 'var(--text-muted)',
            }}
          >
            Group: {deployment.group_name || 'N/A'}
          </span>
        </div>
        <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
          <button className="btn btn-sm btn-secondary" onClick={onView}>
            Details
          </button>
          {canExecute(deployment.status) && (
            <BusyButton
              className="btn btn-sm btn-primary"
              busy={busyAction === 'execute'}
              busyLabel="Starting…"
              disabled={approvalBlocking || busy}
              title={
                approvalBlocking
                  ? 'Awaiting approval - open Details to request or review it'
                  : undefined
              }
              onClick={onExecute}
            >
              Execute
            </BusyButton>
          )}
          {(showRollback || showDelete) && (
            <KebabMenu label={`Actions for ${deployment.name}`}>
              {showRollback && (
                <MenuItem danger disabled={busy} onSelect={onRollback}>
                  {busyAction === 'rollback' ? 'Starting…' : 'Rollback'}
                </MenuItem>
              )}
              {showRollback && showDelete && <MenuSeparator />}
              {showDelete && (
                <MenuItem danger disabled={busy} onSelect={onDelete}>
                  Delete
                </MenuItem>
              )}
            </KebabMenu>
          )}
        </div>
      </div>
      <div style={{ marginTop: '0.5rem', fontSize: '0.85em', color: 'var(--text-muted)' }}>
        {deployment.description ? `${deployment.description} · ` : ''}
        Type: {changeTypeLabel(deployment.change_type)} · {created || '-'}
        {deployment.created_by ? ` by ${deployment.created_by}` : ''}
        {finished ? ` · Finished: ${finished}` : ''}
      </div>
    </div>
  );
}
