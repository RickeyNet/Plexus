import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useDeleteSavedJob, useLaunchSavedJob, useSavedJobs, type SavedJob } from '@/api/savedJobs';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { formatBackendDateTime } from '@/lib/datetime';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { JobOutputModal } from './JobOutputModal';
import { SavedJobFormModal } from './SavedJobFormModal';
import { SavedJobLaunchModal } from './SavedJobLaunchModal';
import { launchesInOneStep, openFieldCount, savedJobTargetLabel, VISIBILITY_LABELS } from './savedJobs';

type FormState = { mode: 'create' } | { mode: 'edit' | 'copy'; id: number };

/**
 * Delegator > Saved Jobs: jobs kept under a name. Everyone with `jobs` sees
 * the ones shared with them; launching, creating and copying need Modify,
 * editing and deleting also being the owner or an admin.
 */
export function SavedJobsTab() {
  const { data: auth } = useAuthStatus();
  const canWrite = canWriteFeature('jobs', auth);
  const listQuery = useSavedJobs();
  const launchMut = useLaunchSavedJob();
  const deleteMut = useDeleteSavedJob();
  const confirmDelete = useConfirmDelete();
  const pending = usePendingKeys<number>();

  const [query, setQuery] = useState('');
  const [form, setForm] = useState<FormState | null>(null);
  const [launch, setLaunch] = useState<{ id: number; error: string | null } | null>(null);
  const [viewJobId, setViewJobId] = useState<number | null>(null);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (listQuery.data ?? [])
      .filter((j) => !q || [j.name, j.description, j.playbook_name, j.owner_name, j.target_name].some((t) => (t ?? '').toLowerCase().includes(q)))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [listQuery.data, query]);

  function handleLaunch(job: SavedJob) {
    if (!launchesInOneStep(job)) {
      setLaunch({ id: job.id, error: null });
      return;
    }
    // Nothing to ask: queue it and open its output.
    void pending.run(job.id, async () => {
      try {
        const r = await launchMut.mutateAsync({ id: job.id, body: { version: job.version } });
        setViewJobId(r.job_id);
      } catch (e) {
        // The dialog says why and shows the saved job as it is now.
        setLaunch({ id: job.id, error: (e as Error).message });
      }
    });
  }

  return (
    <div className="stack">
      <div className="toolbar">
        <input
          className="form-input"
          placeholder="Search saved jobs…"
          aria-label="Search saved jobs"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ width: 220 }}
        />
        <span className="toolbar-spacer" />
        {canWrite && <button className="btn btn-primary" onClick={() => setForm({ mode: 'create' })}>+ New Saved Job</button>}
      </div>

      {listQuery.error && !listQuery.data ? (
        <QueryError what="saved jobs" query={listQuery} />
      ) : (
        listQuery.isPending && <LoadingState />
      )}
      {listQuery.data && (shown.length === 0 ? (
        <EmptyState
          message={
            listQuery.data.length > 0
              ? 'No saved jobs match the search'
              : canWrite
                ? 'No saved jobs yet. Select + New Saved Job, or open a job and select Save Job.'
                : 'No saved jobs are shared with you.'
          }
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {shown.map((job) => (
            <SavedJobRow
              key={job.id}
              job={job}
              canWrite={canWrite}
              isBusy={pending.isPending(job.id)}
              onLaunch={() => handleLaunch(job)}
              onEdit={() => setForm({ mode: 'edit', id: job.id })}
              onCopy={() => setForm({ mode: 'copy', id: job.id })}
              onDelete={() =>
                void confirmDelete(
                  'saved job',
                  job.name,
                  () => deleteMut.mutateAsync(job.id),
                  'Jobs already launched from it keep running.',
                )
              }
            />
          ))}
        </div>
      ))}

      {form && (
        <SavedJobFormModal
          key={form.mode === 'create' ? 'create' : `${form.mode}-${form.id}`}
          mode={form.mode}
          savedJobId={form.mode === 'create' ? undefined : form.id}
          onClose={() => setForm(null)}
        />
      )}
      {launch && (
        <SavedJobLaunchModal
          key={launch.id}
          savedJobId={launch.id}
          initialError={launch.error}
          onClose={() => setLaunch(null)}
          onLaunched={(jobId) => setViewJobId(jobId)}
        />
      )}
      <JobOutputModal jobId={viewJobId} onClose={() => setViewJobId(null)} onRetried={(newId) => setViewJobId(newId)} />
    </div>
  );
}

function SavedJobRow({
  job,
  canWrite,
  isBusy,
  onLaunch,
  onEdit,
  onCopy,
  onDelete,
}: {
  job: SavedJob;
  canWrite: boolean;
  isBusy: boolean;
  onLaunch: () => void;
  onEdit: () => void;
  onCopy: () => void;
  onDelete: () => void;
}) {
  const asked = openFieldCount(job);
  const reasons = job.problems.map((p) => p.message).join('. ');
  return (
    <div className="card card-sm" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          {job.name}
          <Badge tone={job.commit ? 'danger' : 'warning'}>{job.commit ? 'Commit' : 'Dry run'}</Badge>
          <Badge>{VISIBILITY_LABELS[job.visibility] ?? job.visibility}</Badge>
          {asked > 0 && <Badge tone="info">Asks {asked} field{asked === 1 ? '' : 's'} at launch</Badge>}
          {job.problems.length > 0 && <Badge tone="danger">Needs attention</Badge>}
        </div>
        {job.description && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>{job.description}</div>}
        <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>
          {job.playbook_name || 'Task deleted'} • {savedJobTargetLabel(job)}
          {job.template_name && <> • Instructions: {job.template_name}</>}
          {' '}• Owner: {job.owner_name || 'none'} •{' '}
          {job.last_launched_at ? `Last launched: ${formatBackendDateTime(job.last_launched_at)}` : 'Never launched'}
        </div>
        {reasons && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', color: 'var(--danger)' }}>{reasons}.</div>}
      </div>
      {canWrite && (
        <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
          <BusyButton className="btn btn-sm btn-primary" busy={isBusy} busyLabel="Starting…" onClick={onLaunch}>Launch</BusyButton>
          {job.can_edit && <button className="btn btn-sm btn-secondary" onClick={onEdit}>Edit</button>}
          <button className="btn btn-sm btn-secondary" onClick={onCopy}>Copy</button>
          {job.can_edit && <button className="btn btn-sm btn-danger" onClick={onDelete}>Delete</button>}
        </div>
      )}
    </div>
  );
}
