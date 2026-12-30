import { useMemo, useState } from 'react';
import { Link, useLocation } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { useJobSchedules, type JobSchedule } from '@/api/jobSchedules';
import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { canWriteFeature } from '@/lib/tabGating';

import { JobOutputModal } from './JobOutputModal';
import { ScheduleActions } from './ScheduleActions';
import { ScheduleDetail } from './ScheduleDetail';
import { ScheduleFormModal } from './ScheduleFormModal';
import {
  needsAttention,
  pauseReasonText,
  ruleText,
  runResult,
  scheduleIdFromPath,
  schedulePath,
  scheduleTargetText,
  startText,
  stateBadge,
} from './schedules';

type FormState = { mode: 'create' } | { mode: 'edit'; schedule: JobSchedule };

/**
 * Delegator > Schedules: saved jobs that run once or on a calendar.
 * Everyone with `jobs` sees their own schedules (an admin: everyone's);
 * making and changing one needs Modify. `/job-schedules/<id>` is the page
 * of one schedule, with its past runs.
 */
export function SchedulesTab() {
  const { pathname } = useLocation();
  const { data: auth } = useAuthStatus();
  const canWrite = canWriteFeature('jobs', auth);
  const scheduleId = scheduleIdFromPath(pathname);

  const [form, setForm] = useState<FormState | null>(null);
  const [viewJobId, setViewJobId] = useState<number | null>(null);

  return (
    <div className="stack">
      {scheduleId != null ? (
        <ScheduleDetail
          key={scheduleId}
          scheduleId={scheduleId}
          onEdit={(schedule) => setForm({ mode: 'edit', schedule })}
          onJob={setViewJobId}
        />
      ) : (
        <ScheduleList
          canWrite={canWrite}
          onCreate={() => setForm({ mode: 'create' })}
          onEdit={(schedule) => setForm({ mode: 'edit', schedule })}
          onJob={setViewJobId}
        />
      )}

      {form && (
        <ScheduleFormModal
          key={form.mode === 'create' ? 'create' : `edit-${form.schedule.id}-${form.schedule.revision}`}
          schedule={form.mode === 'edit' ? form.schedule : undefined}
          onClose={() => setForm(null)}
        />
      )}
      <JobOutputModal jobId={viewJobId} onClose={() => setViewJobId(null)} onRetried={(newId) => setViewJobId(newId)} />
    </div>
  );
}

function ScheduleList({
  canWrite,
  onCreate,
  onEdit,
  onJob,
}: {
  canWrite: boolean;
  onCreate: () => void;
  onEdit: (schedule: JobSchedule) => void;
  onJob: (jobId: number) => void;
}) {
  const listQuery = useJobSchedules();
  const [query, setQuery] = useState('');

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (listQuery.data ?? []).filter(
      (s) => !q || [s.name, s.saved_job_name, s.workflow_name, s.creator_name].some((t) => (t ?? '').toLowerCase().includes(q)),
    );
  }, [listQuery.data, query]);

  return (
    <>
      <div className="toolbar">
        <input
          className="form-input"
          placeholder="Search schedules…"
          aria-label="Search schedules"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ width: 220 }}
        />
        <span className="toolbar-spacer" />
        {canWrite && <button type="button" className="btn btn-primary" onClick={onCreate}>+ New Schedule</button>}
      </div>

      {listQuery.error && !listQuery.data ? (
        <QueryError what="schedules" query={listQuery} />
      ) : (
        listQuery.isPending && <LoadingState />
      )}
      {listQuery.data && (shown.length === 0 ? (
        <EmptyState
          message={
            listQuery.data.length > 0
              ? 'No schedules match the search'
              : canWrite
                ? 'No schedules yet. Select + New Schedule to run a saved job once or on a calendar.'
                : 'You have no schedules.'
          }
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {shown.map((schedule) => (
            <ScheduleRow key={schedule.id} schedule={schedule} onEdit={() => onEdit(schedule)} onJob={onJob} />
          ))}
        </div>
      ))}
    </>
  );
}

function ScheduleRow({ schedule, onEdit, onJob }: { schedule: JobSchedule; onEdit: () => void; onJob: (jobId: number) => void }) {
  const state = stateBadge(schedule);
  const next = schedule.next_runs[0];
  const last = schedule.last_run;
  const lastResult = last ? runResult(last) : null;
  const paused = pauseReasonText(schedule);
  const reasons = schedule.problems.map((p) => p.message).join('. ');
  return (
    <div className="card card-sm" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          <Link to={schedulePath(schedule.id)}>{schedule.name}</Link>
          <Badge tone={state.tone}>{state.label}</Badge>
          <Badge tone={schedule.commit ? 'danger' : 'warning'}>{schedule.commit ? 'Commit' : 'Dry run'}</Badge>
          {needsAttention(schedule) && <Badge tone="danger">Needs attention</Badge>}
        </div>
        <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem', overflowWrap: 'anywhere' }}>
          {scheduleTargetText(schedule)} • {ruleText(schedule.rule)} ({schedule.time_zone}) • Owner: {schedule.creator_name || 'none'}
        </div>
        <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', display: 'flex', gap: '0.25rem 1rem', flexWrap: 'wrap', alignItems: 'center' }}>
          <span>Next run: {next ? startText(next) : schedule.state === 'paused' ? 'none while paused' : 'none'}</span>
          <span style={{ display: 'inline-flex', gap: '0.35rem', alignItems: 'center', flexWrap: 'wrap' }}>
            Last result:{' '}
            {last && lastResult ? (
              <>
                <Badge size="sm" tone={lastResult.tone}>{lastResult.label}</Badge>
                <span className="text-muted">{startText(last)}</span>
              </>
            ) : (
              <span className="text-muted">never ran</span>
            )}
          </span>
        </div>
        {paused && <div className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>{paused}.</div>}
        {reasons && <div style={{ fontSize: '0.85rem', marginTop: '0.25rem', color: 'var(--danger)' }}>{reasons}.</div>}
      </div>
      <ScheduleActions schedule={schedule} onEdit={onEdit} onJob={onJob} />
    </div>
  );
}
