import { Link, useNavigate } from 'react-router';

import { useJobSchedule, useJobScheduleRuns, type JobSchedule, type JobScheduleRun } from '@/api/jobSchedules';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DefinitionList } from '@/components/DefinitionList';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import { ScheduleActions } from './ScheduleActions';
import {
  SCHEDULE_PATH,
  jobPath,
  needsAttention,
  pauseReasonText,
  ruleText,
  runResult,
  startText,
  startsWorkflow,
  stateBadge,
} from './schedules';
import { workflowRunPath } from './workflows';

interface Props {
  scheduleId: number;
  onEdit: (schedule: JobSchedule) => void;
  onJob: (jobId: number) => void;
}

/** The page of one schedule: what it runs and when, and every start that came due, those without a job too. */
export function ScheduleDetail({ scheduleId, onEdit, onJob }: Props) {
  const navigate = useNavigate();
  const scheduleQ = useJobSchedule(scheduleId);
  const runsQ = useJobScheduleRuns(scheduleId);
  const schedule = scheduleQ.data;

  return (
    <>
      <div><Link to={SCHEDULE_PATH}>← All schedules</Link></div>

      {scheduleQ.error && !schedule ? (
        <QueryError what="this schedule" query={scheduleQ} />
      ) : (
        scheduleQ.isPending && <LoadingState />
      )}

      {schedule && (
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap', marginBottom: '0.75rem' }}>
            <h2 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', fontSize: '1.1rem' }}>
              {schedule.name}
              <Badge tone={stateBadge(schedule).tone}>{stateBadge(schedule).label}</Badge>
              <Badge tone={schedule.commit ? 'danger' : 'warning'}>{schedule.commit ? 'Commit' : 'Dry run'}</Badge>
              {needsAttention(schedule) && <Badge tone="danger">Needs attention</Badge>}
            </h2>
            <ScheduleActions schedule={schedule} onEdit={() => onEdit(schedule)} onJob={onJob} onDeleted={() => navigate(SCHEDULE_PATH)} />
          </div>
          {schedule.problems.length > 0 && (
            <div style={{ color: 'var(--danger)', marginBottom: '0.75rem' }}>{schedule.problems.map((p) => p.message).join('. ')}.</div>
          )}
          <DefinitionList
            label="Schedule"
            rows={[
              startsWorkflow(schedule)
                ? ['Workflow', schedule.workflow_id == null ? 'Deleted' : schedule.workflow_name || 'Deleted']
                : ['Saved job', schedule.saved_job_name || 'Deleted'],
              ['Owner', schedule.creator_name || 'none'],
              ['Repeats', `${ruleText(schedule.rule)} (${schedule.time_zone})`],
              ...(pauseReasonText(schedule) ? [['Paused', pauseReasonText(schedule)] as [string, string]] : []),
              [
                'Next starts',
                schedule.next_runs.length > 0 ? (
                  <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
                    {schedule.next_runs.map((run) => (
                      <li key={run.utc}>
                        {startText(run)}
                        {run.note && <span className="text-muted"> - {run.note}</span>}
                      </li>
                    ))}
                  </ul>
                ) : schedule.state === 'paused' ? 'None while paused' : 'None',
              ],
              ...(schedule.credential ? [['Credential', schedule.credential.name] as [string, string]] : []),
              [
                'Notices',
                schedule.notify_channel_ids.length === 0
                  ? 'None'
                  : `${schedule.notify_channel_ids.length} notification channel${schedule.notify_channel_ids.length === 1 ? '' : 's'}` +
                    (schedule.notify_on_success ? ', also when a run succeeds' : ''),
              ],
            ]}
          />
        </div>
      )}

      {schedule && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Past runs</h3>
          {runsQ.error && !runsQ.data ? (
            <QueryError what="the past runs" query={runsQ} />
          ) : runsQ.isPending ? (
            <LoadingState />
          ) : (runsQ.data ?? []).length === 0 ? (
            <EmptyState message="No start has come due yet." />
          ) : (
            <DataTable compact aria-label="Past runs">
              <thead>
                <tr>
                  <th>Scheduled for</th>
                  <th>Result</th>
                  <th>What happened</th>
                  <th>Job</th>
                </tr>
              </thead>
              <tbody>
                {(runsQ.data ?? []).map((run) => <RunRow key={run.id} run={run} workflow={schedule != null && startsWorkflow(schedule)} />)}
              </tbody>
            </DataTable>
          )}
        </div>
      )}
    </>
  );
}

function RunRow({ run, workflow }: { run: JobScheduleRun; workflow: boolean }) {
  const result = runResult(run);
  const missedMore = run.missed_from_utc && run.missed_to_utc;
  return (
    <tr>
      <td>{run.local ? startText(run) : formatBackendDateTime(run.due_utc)}</td>
      <td><Badge size="sm" tone={result.tone}>{result.label}</Badge></td>
      <td style={{ overflowWrap: 'anywhere' }}>
        {run.message || (run.outcome === 'started' ? (workflow ? 'A workflow run was started' : 'A job was started') : run.reason || '-')}
        {missedMore && (
          <div className="text-muted">
            Earlier starts from {formatBackendDateTime(run.missed_from_utc)} to {formatBackendDateTime(run.missed_to_utc)} were missed with it.
          </div>
        )}
      </td>
      <td>
        {run.workflow_run_id != null ? (
          <Link to={workflowRunPath(run.workflow_run_id)}>Workflow run #{run.workflow_run_id}</Link>
        ) : run.job_id != null ? (
          <Link to={jobPath(run.job_id)}>Job #{run.job_id}</Link>
        ) : (
          <span className="text-muted">{run.outcome === 'started' ? 'Not shown to you, or removed' : workflow ? 'No run' : 'No job'}</span>
        )}
      </td>
    </tr>
  );
}
