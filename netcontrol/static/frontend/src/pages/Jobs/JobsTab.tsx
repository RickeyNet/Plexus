import { useMemo, useState } from 'react';
import { useLocation } from 'react-router';

import { Badge, StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  JOB_LIST_MAX,
  useCancelJob,
  useJobQueue,
  useJobs,
  useRetryJob,
  type Job,
} from '@/api/jobs';
import { useSavedJobs } from '@/api/savedJobs';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useLinkedParam } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';

import {
  compareJobsDesc,
  isJobCancellable,
  isJobRetryable,
  jobDeviceCounts,
  jobTargetLabel,
  parseDeps,
  priorityLabel,
  priorityTone,
  withinDateRange,
} from './helpers';
import { JobOutputModal } from './JobOutputModal';
import { LaunchJobModal } from './LaunchJobModal';
import { jobIdFromSearch } from './schedules';

type StatusFilter =
  | 'all'
  | 'pending_approval'
  | 'queued'
  | 'running'
  | 'success'
  | 'partial'
  | 'failed'
  | 'cancelled'
  | 'denied';
type DryRunFilter = 'all' | 'yes' | 'no';
type DateRange = 'all' | 'today' | '7d' | '30d';

/** Jobs fetched at first, and added by each "Load older jobs" click. */
const JOB_PAGE = 100;

export function JobsTab() {
  const { confirm, alert } = useDialogs();
  const [limit, setLimit] = useState(JOB_PAGE);
  const jobsQuery = useJobs(limit);
  const queueQuery = useJobQueue();
  const cancelMut = useCancelJob();
  const retryMut = useRetryJob();
  const pendingJobs = usePendingKeys<number>();
  // Names for the "from a saved job" badge: only the saved jobs this user may see.
  const savedJobsQuery = useSavedJobs();
  const savedJobNames = useMemo(
    () => new Map((savedJobsQuery.data ?? []).map((s) => [s.id, s.name])),
    [savedJobsQuery.data],
  );

  const [query, setQuery] = useState('');
  const [status, setStatus] = useState<StatusFilter>('all');
  const [dryRun, setDryRun] = useState<DryRunFilter>('all');
  const [dateRange, setDateRange] = useState<DateRange>('all');

  const [showLaunch, setShowLaunch] = useState(false);
  // Another /jobs?job=12 link can reuse this tab. Apply it once per navigation
  // so closing the window sticks through polling and list filters survive.
  const { key, search } = useLocation();
  const [linkedJob, clearLinkedJob] = useLinkedParam('job');
  const [prevKey, setPrevKey] = useState(key);
  const [viewJobId, setViewJobId] = useState<number | null>(() => jobIdFromSearch(search));
  if (key !== prevKey) {
    setPrevKey(key);
    setViewJobId(jobIdFromSearch(search));
  }

  const filtered = useMemo(() => {
    const items = jobsQuery.data ?? [];
    const q = query.trim().toLowerCase();
    return items
      .filter((j) => {
        const text = !q ||
          (j.playbook_name ?? '').toLowerCase().includes(q) ||
          (j.group_name ?? '').toLowerCase().includes(q) ||
          (j.dynamic_group_name ?? '').toLowerCase().includes(q) ||
          (j.status ?? '').toLowerCase().includes(q);
        const matchesStatus = status === 'all' || (j.status ?? '').toLowerCase() === status;
        const isDry = Boolean(j.dry_run);
        const matchesDry = dryRun === 'all' || (dryRun === 'yes' && isDry) || (dryRun === 'no' && !isDry);
        const ds = j.started_at || j.queued_at;
        const matchesDate = !ds || withinDateRange(ds, dateRange);
        return text && matchesStatus && matchesDry && matchesDate;
      })
      .sort(compareJobsDesc);
  }, [jobsQuery.data, query, status, dryRun, dateRange]);

  async function handleCancel(id: number) {
    const ok = await confirm({
      title: 'Cancel job',
      message: `Cancel job #${id}?`,
      confirmLabel: 'Cancel job',
      cancelLabel: 'Keep running',
    });
    if (!ok) return;
    await pendingJobs.run(id, async () => {
      try {
        await cancelMut.mutateAsync(id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  function handleRetry(id: number) {
    return pendingJobs.run(id, async () => {
      try {
        const r = await retryMut.mutateAsync(id);
        setViewJobId(r.job_id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div className="stack">
      <div className="toolbar">
        <input className="form-input" placeholder="Search jobs…" aria-label="Search jobs" value={query} onChange={(e) => setQuery(e.target.value)} style={{ width: 220 }} />
        <select className="form-select" aria-label="Filter by status" value={status} onChange={(e) => setStatus(e.target.value as StatusFilter)}>
          <option value="all">All Statuses</option>
          <option value="pending_approval">Awaiting approval</option>
          <option value="queued">Queued</option>
          <option value="running">Running</option>
          <option value="success">Success</option>
          <option value="partial">Partial</option>
          <option value="failed">Failed</option>
          <option value="cancelled">Cancelled</option>
          <option value="denied">Denied</option>
        </select>
        <select className="form-select" aria-label="Filter by run mode" value={dryRun} onChange={(e) => setDryRun(e.target.value as DryRunFilter)}>
          <option value="all">Dry+Live</option>
          <option value="yes">Dry Run only</option>
          <option value="no">Live only</option>
        </select>
        <select className="form-select" aria-label="Filter by date" value={dateRange} onChange={(e) => setDateRange(e.target.value as DateRange)}>
          <option value="all">All time</option>
          <option value="today">Today</option>
          <option value="7d">Last 7 days</option>
          <option value="30d">Last 30 days</option>
        </select>
        <span className="toolbar-spacer" />
        <button className="btn btn-primary" onClick={() => setShowLaunch(true)}>+ Launch Job</button>
      </div>

      <QueuePanel data={queueQuery.data} />

      {jobsQuery.error && !jobsQuery.data ? (
        <QueryError what="jobs" query={jobsQuery} />
      ) : (
        jobsQuery.isPending && <LoadingState />
      )}
      {jobsQuery.data && (filtered.length === 0 ? (
        <EmptyState message="No matching jobs" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {filtered.map((j) => (
            <JobRow
              key={j.id}
              job={j}
              savedJobName={j.saved_job_id != null ? savedJobNames.get(j.saved_job_id) : undefined}
              isBusy={pendingJobs.isPending(j.id)}
              onView={() => setViewJobId(j.id)}
              onCancel={() => void handleCancel(j.id)}
              onRetry={() => void handleRetry(j.id)}
            />
          ))}
        </div>
      ))}

      {/* A full page means older jobs may exist beyond what was fetched. */}
      {jobsQuery.data && jobsQuery.data.length >= limit && (
        <div className="text-muted" style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap', fontSize: '0.85rem' }}>
          <span>
            Showing the {jobsQuery.data.length} most recent jobs. Search and filters only cover these.
            {limit >= JOB_LIST_MAX && ' Older jobs are not listed.'}
          </span>
          {limit < JOB_LIST_MAX && (
            <BusyButton
              className="btn btn-sm btn-secondary"
              busy={jobsQuery.isPlaceholderData}
              onClick={() => setLimit((l) => Math.min(l + JOB_PAGE, JOB_LIST_MAX))}
            >
              Load older jobs
            </BusyButton>
          )}
        </div>
      )}

      {/* Mounted only while open, so each opening starts from an empty form. */}
      {showLaunch && (
        <LaunchJobModal
          isOpen
          onClose={() => setShowLaunch(false)}
          onLaunched={(jobId) => setViewJobId(jobId)}
        />
      )}
      <JobOutputModal
        jobId={viewJobId}
        onClose={() => {
          setViewJobId(null);
          if (linkedJob !== null) clearLinkedJob();
        }}
        onRetried={(newId) => setViewJobId(newId)}
      />
    </div>
  );
}

function QueuePanel({ data }: { data: ReturnType<typeof useJobQueue>['data'] }) {
  if (!data) return null;
  if (data.running === 0 && data.queued === 0) return null;
  return (
    <div className="card card-sm" style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
      <div style={{ fontWeight: 600 }}>
        Queue: <span style={{ color: 'var(--success)' }}>{data.running}</span>/{data.max_concurrent} running
        {data.queued > 0 && <> • <span>{data.queued} queued</span></>}
      </div>
      <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
        {(data.jobs || []).map((j) => {
          const isRunning = j.status === 'running';
          return (
            <Badge
              key={j.id}
              tone={isRunning ? 'info' : 'neutral'}
              live={isRunning}
              title={`${j.playbook_name ?? ''} - ${priorityLabel(j.priority)}`}
            >
              {(j.playbook_name ?? 'Job').substring(0, 20)}
              {!isRunning && ` - ${priorityLabel(j.priority)}`}
            </Badge>
          );
        })}
      </div>
    </div>
  );
}

function JobRow({
  job,
  savedJobName,
  isBusy,
  onView,
  onCancel,
  onRetry,
}: {
  job: Job;
  /** The saved job it was launched from, when this user may see it. */
  savedJobName?: string;
  isBusy: boolean;
  onView: () => void;
  onCancel: () => void;
  onRetry: () => void;
}) {
  const showPri = job.priority != null && job.priority !== 2;
  const deps = parseDeps(job.depends_on);
  const deviceCounts = jobDeviceCounts(job);
  const timeLabel = job.started_at ? `Started: ${formatBackendDateTime(job.started_at)}` :
    job.queued_at ? `Queued: ${formatBackendDateTime(job.queued_at)}` : '';
  return (
    <div className="card card-sm" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)' }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          {job.playbook_name || 'Unknown'}
          {job.ansible_environment_version != null && (
            <Badge>{job.ansible_environment_name} · version {job.ansible_environment_version}</Badge>
          )}
          {showPri && (
            <Badge tone={priorityTone(job.priority)}>{priorityLabel(job.priority)}</Badge>
          )}
          {savedJobName && <Badge tone="info" title={`Launched from saved job '${savedJobName}'`}>Saved job: {savedJobName}</Badge>}
          {deps.length > 0 && <Badge title={`Depends on jobs: ${deps.join(', ')}`}>deps: {deps.join(', ')}</Badge>}
        </div>
        <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>
          {jobTargetLabel(job)} • {timeLabel} •{' '}
          <StatusBadge status={job.status} size="sm" />
          {deviceCounts && <> ({deviceCounts})</>}
          {job.dry_run
            ? <> • <span style={{ color: 'var(--warning)' }}>DRY RUN</span></>
            : <> • <span style={{ color: 'var(--danger)' }}>COMMIT</span></>}
          {job.launched_by && <> • by {job.launched_by}</>}
        </div>
      </div>
      <div style={{ display: 'flex', gap: '0.4rem' }}>
        {isJobCancellable(job.status) && (
          <BusyButton className="btn btn-sm btn-danger" busy={isBusy} onClick={(e) => { e.stopPropagation(); onCancel(); }}>
            Cancel
          </BusyButton>
        )}
        {isJobRetryable(job.status) && (
          <BusyButton className="btn btn-sm btn-primary" busy={isBusy} onClick={(e) => {
            e.stopPropagation();
            if (job.assigned_pollers) onView();
            else onRetry();
          }}>
            {job.assigned_pollers ? 'Review retry' : 'Retry'}
          </BusyButton>
        )}
        <button className="btn btn-sm btn-secondary" onClick={onView}>View Output</button>
      </div>
    </div>
  );
}
