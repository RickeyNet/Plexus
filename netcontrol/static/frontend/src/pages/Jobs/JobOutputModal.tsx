import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { useAuthStatus } from '@/api/auth';
import { useSavedJobs } from '@/api/savedJobs';
import { parseJsonArray } from '@/lib/json';
import { ApprovalSection } from '@/components/ApprovalSection';
import { Badge, StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { CopyButton } from '@/components/CopyButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  describeRemotePlan,
  reviewRemoteJob,
  useCancelJob,
  useJob,
  useJobEvents,
  useJobQueue,
  useLaunchJob,
  useRerunJobLive,
  useRetryJob,
  type Job,
  type JobEvent,
  type JobLaunchBody,
  type RemotePlan,
} from '@/api/jobs';
import { formatBackendTime } from '@/lib/datetime';
import { LOG_BUFFER_CAP, useBufferedLog } from '@/lib/logBuffer';
import { canWriteFeature } from '@/lib/tabGating';
import { useJobSocket } from '@/lib/useJobSocket';

import {
  classifyJobFrame,
  isJobFinished,
  isJobRetryable,
  jobStreamLabel,
  jobWindowStatus,
  jobWaitingMessage,
  parseDeps,
  priorityLabel,
  priorityTone,
  type JobStreamLine,
} from './helpers';
import { formatJobInputs } from './jobInputs';
import { SavedJobFromJobModal } from './SavedJobFromJobModal';

interface Props {
  jobId: number | null;
  onClose: () => void;
  onRetried?: (newJobId: number) => void;
}

type LiveEvent = JobStreamLine;

function RemoteRetry({ job, onRetried, writable }: { job: Job; onRetried?: Props['onRetried']; writable: boolean }) {
  const { confirm, alert } = useDialogs();
  const launch = useLaunchJob();
  const [reviewing, setReviewing] = useState(false);
  const attempts = job.attempts ?? [];
  const plan: RemotePlan = JSON.parse(job.remote_plan!);
  const [selected, setSelected] = useState(() => attempts.filter((a) =>
    a.state === 'not_started' || (a.state === 'cancelled' && a.issued_at == null),
  ).map((a) => a.host_id));

  async function review(commit: boolean) {
    if (!job.playbook_id || !job.credential_id || (!job.template_id && !plan.environment)) return;
    setReviewing(true);
    try {
      const body: JobLaunchBody = {
        playbook_id: job.playbook_id, credential_id: job.credential_id, template_id: job.template_id,
        ansible_environment_id: plan.environment?.id,
        run_from: plan.run_from,
        host_ids: selected, commit, priority: job.priority, inputs: JSON.parse(job.parameters || '{}'),
      };
      const uncertain = attempts.some((a) => selected.includes(a.host_id) && a.state === 'unknown');
      const approval = await reviewRemoteJob(body, confirm, uncertain);
      if (!approval) return;
      const result = await launch.mutateAsync({ ...body, ...approval });
      onRetried?.(result.job_id);
    } catch (error) {
      await alert({ message: (error as Error).message, variant: 'error' });
    } finally {
      setReviewing(false);
    }
  }
  const canRetry = isJobRetryable(job.status);
  const canLaunch = writable && Boolean((canRetry || job.dry_run) && job.playbook_id && (job.template_id || plan.environment) && job.credential_id);
  return (
    <fieldset disabled={reviewing}>
      <legend>Device outcomes</legend>
      {canLaunch && <p>Choose devices for a new job. Only devices that never started are selected by default.</p>}
      <div style={{ maxHeight: '14rem', overflowY: 'auto' }}>
        {plan.targets.map((h) => {
          const state = attempts.find((a) => a.host_id === h.id)?.state;
          return (
            <label key={h.id} style={{ display: 'block', overflowWrap: 'anywhere' }}>
              {canLaunch && <input type="checkbox" checked={selected.includes(h.id)}
                onChange={(e) => setSelected(e.target.checked ? [...selected, h.id] : selected.filter((id) => id !== h.id))} />}
              {' '}{h.site} · {h.hostname} ({h.ip_address}) — {state === 'unknown' ? 'Outcome unknown' : state?.replaceAll('_', ' ')}
            </label>
          );
        })}
      </div>
      {canLaunch && canRetry && <button type="button" className="btn btn-primary" disabled={!selected.length}
        onClick={() => void review(!job.dry_run)}>Retry</button>}
      {canLaunch && Boolean(job.dry_run) && <button type="button" className="btn btn-danger" disabled={!selected.length}
        onClick={() => void review(true)}>Run Live</button>}
    </fieldset>
  );
}

export function JobOutputModal({ jobId, onClose, onRetried }: Props) {
  const { alert } = useDialogs();
  const isOpen = jobId != null;
  const jobQuery = useJob(jobId);
  const eventsQuery = useJobEvents(jobId);
  const cancelMut = useCancelJob();
  const retryMut = useRetryJob();
  const rerunMut = useRerunJobLive();
  const queueQuery = useJobQueue();
  const qc = useQueryClient();
  const { data: auth } = useAuthStatus();
  const savedJobsQuery = useSavedJobs(isOpen);

  const { lines: liveEvents, dropped: liveDropped, buffer: liveLog } = useBufferedLog<LiveEvent>();
  const [liveStatus, setLiveStatus] = useState<string | null>(null);
  // The status the socket last reported (queued, running, awaiting approval).
  const [streamStatus, setStreamStatus] = useState<string | null>(null);
  const [wsState, setWsState] = useState<'idle' | 'connecting' | 'open' | 'closed' | 'error'>('idle');
  const [confirmRunLive, setConfirmRunLive] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [showSave, setShowSave] = useState(false);
  // The name this job was just saved under.
  const [savedAs, setSavedAs] = useState<string | null>(null);
  const outputRef = useRef<HTMLDivElement | null>(null);

  // reset on jobId change. (isOpen is derived from jobId, so depending
  // on both would run this twice per open and clear freshly-arrived
  // live events.)
  const [prevJobId, setPrevJobId] = useState(jobId);
  if (jobId !== prevJobId) {
    setPrevJobId(jobId);
    liveLog.reset();
    setLiveStatus(null);
    setStreamStatus(null);
    setWsState('idle');
    setConfirmRunLive(false);
    setConfirmCancel(false);
    setShowSave(false);
    setSavedAs(null);
  }

  const job = jobQuery.data;
  const isLive = job && (job.status === 'running' || job.status === 'queued');

  // Seed the "connecting" state in render whenever a (re)connect is about
  // to happen, so the synchronous transition stays out of the effect body.
  // Mirrors the effect's gate + dep list: any change to isOpen/jobId/isLive
  // that lands on a connectable state starts a fresh connection.
  const shouldConnect = Boolean(isOpen && jobId && isLive);
  const connectKey = shouldConnect ? `${jobId}` : null;
  const [prevConnectKey, setPrevConnectKey] = useState(connectKey);
  if (connectKey !== prevConnectKey) {
    setPrevConnectKey(connectKey);
    if (connectKey) setWsState('connecting');
  }

  useJobSocket(shouldConnect ? `jobs/${jobId}` : null, {
    onOpen: () => setWsState('open'),
    onMessage: (data, close) => {
      const frame = classifyJobFrame(data);
      if (frame.kind === 'line') {
        // Batched per frame and capped, so long-running jobs don't blow memory.
        liveLog.push(frame.line);
        return;
      }
      if (frame.kind === 'ignore') return;
      if (frame.kind === 'complete') {
        liveLog.flush();
        setLiveStatus(frame.status);
        close();
      } else {
        setStreamStatus(frame.status);
      }
      // The list, the queue panel and this job's buttons follow now, not at their next poll.
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      void qc.invalidateQueries({ queryKey: ['job-queue'] });
      void qc.invalidateQueries({ queryKey: ['job', jobId] });
    },
    onError: () => setWsState('error'),
    onClose: () => {
      liveLog.flush();
      setWsState((s) => (s === 'open' ? 'closed' : s));
    },
    // Keep the tail that arrived in the last frame before the socket went.
    onTeardown: () => liveLog.flush(),
  });

  // auto-scroll; on the array, since its length stops changing once capped
  useEffect(() => {
    const el = outputRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [liveEvents, eventsQuery.data]);

  // Single source of truth for the output area.  The WebSocket handler
  // replays the entire persisted backlog on connect and then streams
  // new events, so once any live event has arrived `liveEvents` is the
  // complete log (including for a job that finished while the modal was
  // open).  Fall back to the REST history only when no WS delivered
  // anything - i.e. the modal opened on an already-finished job, where
  // the WS effect (gated on isLive) never connects.  Rendering both
  // concatenated is what produced the duplicated/tripled output.
  const historicalEvents: JobEvent[] = eventsQuery.data ?? [];
  const showLive = liveEvents.length > 0 || wsState === 'open' || wsState === 'connecting';
  const effectiveStatus = jobWindowStatus(liveStatus, streamStatus, job?.status);
  const streamLabel = jobStreamLabel(effectiveStatus);
  // Not finished while awaiting approval, queued or running (cancellable).
  const isFinished = isJobFinished(effectiveStatus);
  const approvalStatus = job?.approval_status && job.approval_status !== 'not_required' ? job.approval_status : null;
  const isDry = Boolean(job?.dry_run);
  // Saving copies the job, which is for its launcher or an admin, like Retry.
  const canSave =
    canWriteFeature('jobs', auth) && (auth?.role === 'admin' || (!!job?.launched_by && job.launched_by === auth?.username));
  // Named only when this user may see that saved job.
  const fromSavedJob =
    job?.saved_job_id != null ? (savedJobsQuery.data ?? []).find((s) => s.id === job.saved_job_id)?.name : undefined;

  function handleCancel() {
    if (!jobId) return;
    setConfirmCancel(true);
  }

  function confirmCancelJob() {
    if (!jobId) return;
    cancelMut.mutate(jobId, {
      onSuccess: () => setConfirmCancel(false),
      onError: (e) => { setConfirmCancel(false); void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  function handleRetry() {
    if (!jobId) return;
    retryMut.mutate(jobId, {
      onSuccess: (r) => { onRetried?.(r.job_id); },
      onError: (e) => { void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  function handleRunLive() {
    if (!jobId) return;
    setConfirmRunLive(true);
  }

  function confirmRunLiveJob() {
    if (!jobId) return;
    rerunMut.mutate(jobId, {
      onSuccess: (r) => { setConfirmRunLive(false); onRetried?.(r.job_id); },
      onError: (e) => { setConfirmRunLive(false); void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  // The one list both the output area and the clipboard read, so neither
  // gets the duplicated history+live concatenation.
  const shownEvents: readonly (LiveEvent | JobEvent)[] = showLive ? liveEvents : historicalEvents;
  const eventLine = (e: LiveEvent | JobEvent) =>
    `[${formatBackendTime(e.timestamp, '')}] ${e.host ? `${e.host}: ` : ''}${e.message}`;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={`Job #${jobId ?? ''}`}
      size="large"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>
          {job && (
            <>
              <CopyButton
                className="btn btn-secondary"
                label="Copy Output"
                text={() => shownEvents.map(eventLine).join('\n')}
                disabled={shownEvents.length === 0}
              />
              {canSave && (
                <button type="button" className="btn btn-secondary" onClick={() => setShowSave(true)}>Save Job</button>
              )}
              {!isFinished && (
                <button type="button" className="btn btn-danger" onClick={handleCancel}>Cancel Job</button>
              )}
              {!job.remote_plan && isJobRetryable(effectiveStatus) && (
                <BusyButton className="btn btn-primary" busy={retryMut.isPending} busyLabel="Retrying…" onClick={handleRetry}>
                  Retry
                </BusyButton>
              )}
              {!job.remote_plan && isFinished && isDry && (
                <button type="button" className="btn btn-danger" onClick={handleRunLive}>Run Live</button>
              )}
            </>
          )}
        </>
      }
    >
      {jobQuery.error && !job ? (
        <QueryError what="job" query={jobQuery} />
      ) : (
        jobQuery.isPending && <LoadingState />
      )}
      {job && (
        <>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
            <Badge tone={isDry ? 'warning' : 'danger'} solid>
              {isDry ? 'Dry run' : 'Commit'}
            </Badge>
            <StatusBadge status={effectiveStatus} />
            {job.ansible_environment_version != null && (
              <Badge>Environment: {job.ansible_environment_name} · version {job.ansible_environment_version}</Badge>
            )}
            {job.priority != null && job.priority !== 2 && (
              <Badge tone={priorityTone(job.priority)}>{priorityLabel(job.priority)}</Badge>
            )}
            {wsState === 'connecting' && <span className="text-muted">Connecting…</span>}
            {wsState === 'open' && (
              streamLabel.muted
                ? <span className="text-muted">{streamLabel.text}</span>
                : <span style={{ color: 'var(--success)' }}>{streamLabel.text}</span>
            )}
            {wsState === 'error' && <span style={{ color: 'var(--danger)' }}>WebSocket error</span>}
          </div>
          {savedAs && (
            <Callout tone="success">Saved as &apos;{savedAs}&apos;. Launch it again under Delegator &gt; Saved Jobs.</Callout>
          )}
          {!job.remote_plan && <div className="text-muted" style={{ overflowWrap: 'anywhere' }}>
            Run from Central · All devices
            {job.host_ids && ` · ${parseJsonArray<number>(job.host_ids).map((id) => `#${id}`).join(', ')}`}
            {job.ad_hoc_ips && ` · ${parseJsonArray<string>(job.ad_hoc_ips).join(', ')}`}
          </div>}
          {job.remote_plan && <>
            <details>
              <summary>Assigned devices and sites</summary>
              <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{describeRemotePlan(JSON.parse(job.remote_plan))}</div>
            </details>
            {job.cancelled_at && !isFinished && <Callout tone="warning">Cancelling. Waiting for workers to stop.</Callout>}
            {job.attempts?.some((a) => a.state === 'unknown') && (
              <Callout tone="danger">Outcome unknown — check the device before retrying.</Callout>
            )}
            {isJobFinished(job.status) && <RemoteRetry key={job.id} job={job} onRetried={onRetried}
              writable={canSave && auth?.username === job.launched_by} />}
          </>}
          {fromSavedJob && (
            <div className="text-muted" style={{ fontSize: '0.85rem', marginBottom: '0.5rem', overflowWrap: 'anywhere' }}>
              From saved job: {fromSavedJob}
            </div>
          )}
          {formatJobInputs(job.parameters) && (
            <div className="text-muted" style={{ fontSize: '0.85rem', marginBottom: '0.5rem', overflowWrap: 'anywhere' }}>
              Inputs: {formatJobInputs(job.parameters)}
            </div>
          )}
          {approvalStatus && (
            <div style={{ marginBottom: '0.5rem' }}>
              <ApprovalSection
                heading="Approval:"
                status={approvalStatus}
                approvedBy={job.approved_by || ''}
                approvedAt={job.approved_at || ''}
                comment={job.approval_comment || ''}
                requestedAt={job.queued_at || ''}
                canApprove={false}
                approverInput=""
                onApproverInput={() => {}}
                isPending={false}
                busyAction={null}
                onApprove={() => {}}
                onReject={() => {}}
                pendingNote="This job waits for approval from a user other than the requester (Delegator → Approvals). It does not run until approved."
              />
            </div>
          )}

          <div ref={outputRef} className="job-output">
            {showLive && liveDropped > 0 && (
              <div className="job-output-line info text-muted">
                Showing the last {LOG_BUFFER_CAP.toLocaleString()} lines; {liveDropped.toLocaleString()} earlier lines are not shown.
              </div>
            )}
            {shownEvents.map((e, i) => (
              // Keyed by position in the whole stream, so dropping lines from the front keeps the rest in place.
              <div key={showLive ? `l-${liveDropped + i}` : `h-${i}`} className={`job-output-line ${e.level || 'info'}`}>
                {eventLine(e)}
              </div>
            ))}
            {liveStatus && (
              <div className="job-output-line success" style={{ marginTop: '0.5rem', fontWeight: 600 }}>
                [Job Complete] Status: {liveStatus}
              </div>
            )}
            {!showLive && eventsQuery.error && !eventsQuery.data ? (
              <QueryError what="job output" query={eventsQuery} />
            ) : (
              shownEvents.length === 0 && (
                <EmptyState
                  compact
                  message={jobWaitingMessage(effectiveStatus, queueQuery.data, parseDeps(job.depends_on))}
                />
              )
            )}
          </div>
        </>
      )}
      {showSave && job && (
        <SavedJobFromJobModal job={job} onClose={() => setShowSave(false)} onSaved={(name) => setSavedAs(name)} />
      )}
      <Modal
        isOpen={confirmRunLive}
        onClose={() => { if (!rerunMut.isPending) setConfirmRunLive(false); }}
        title="Run job live"
        size="small"
        footer={
          <>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirmRunLive(false)}
              disabled={rerunMut.isPending}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={confirmRunLiveJob}
              disabled={rerunMut.isPending}
              autoFocus
            >
              {rerunMut.isPending ? 'Starting…' : 'Run Live'}
            </button>
          </>
        }
      >
        <p style={{ margin: '0 0 0.5rem' }}>
          This will re-run job #{jobId} with dry run disabled.
        </p>
        <p style={{ margin: 0, color: 'var(--danger)', fontWeight: 600 }}>
          Changes will be applied to devices.
        </p>
      </Modal>
      <Modal
        isOpen={confirmCancel}
        onClose={() => { if (!cancelMut.isPending) setConfirmCancel(false); }}
        title="Cancel job"
        size="small"
        footer={
          <>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirmCancel(false)}
              disabled={cancelMut.isPending}
            >
              Keep Running
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={confirmCancelJob}
              disabled={cancelMut.isPending}
              autoFocus
            >
              {cancelMut.isPending ? 'Cancelling…' : 'Cancel Job'}
            </button>
          </>
        }
      >
        <p style={{ margin: 0 }}>Cancel job #{jobId}?</p>
      </Modal>
    </Modal>
  );
}
