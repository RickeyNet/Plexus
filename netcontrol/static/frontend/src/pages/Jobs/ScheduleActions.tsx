import { useAuthStatus } from '@/api/auth';
import {
  useDeleteJobSchedule,
  usePauseJobSchedule,
  useResumeJobSchedule,
  type JobSchedule,
} from '@/api/jobSchedules';
import { useLaunchSavedJob, useSavedJobs } from '@/api/savedJobs';
import { useWorkflows } from '@/api/workflows';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { startsWorkflow } from './schedules';

interface Props {
  schedule: JobSchedule;
  onEdit: () => void;
  /** Called with the job Run Now made. */
  onJob: (jobId: number) => void;
  onDeleted?: () => void;
}

/**
 * What may be done with one schedule. Only with Modify on jobs; its owner
 * may also edit, resume and run it now, and an admin may pause or delete
 * anyone's. The server checks each of these again.
 */
export function ScheduleActions({ schedule, onEdit, onJob, onDeleted }: Props) {
  const { data: auth } = useAuthStatus();
  const { confirm, alert } = useDialogs();
  const confirmDelete = useConfirmDelete();
  const savedJobsQ = useSavedJobs();
  const workflowsQ = useWorkflows();
  const workflow = startsWorkflow(schedule);
  const pauseMut = usePauseJobSchedule();
  const resumeMut = useResumeJobSchedule();
  const deleteMut = useDeleteJobSchedule();
  const launchMut = useLaunchSavedJob();
  const pending = usePendingKeys<string>();

  if (!canWriteFeature('jobs', auth) || schedule.state === 'archived') return null;
  const mine = schedule.can_edit;
  const refused = (title: string) => (err: unknown) => void alert({ title, message: (err as Error).message, variant: 'error' });

  function pause() {
    void pending.run('pause', () => pauseMut.mutateAsync(schedule.id).catch(refused('Schedule not paused')));
  }

  function resume() {
    void pending.run('resume', async () => {
      const ok = await confirm({
        title: 'Resume schedule',
        message:
          `Resume schedule "${schedule.name}"? Plexus checks again that you may ${workflow ? 'start its workflow' : 'launch its saved job'} as it is now` +
          (schedule.needs_review ? ', which was changed after you last reviewed this schedule' : '') +
          '. Its next start is the first one after now: starts that passed while it was paused do not run.' +
          (schedule.commit ? ' Every start commits changes to devices.' : ''),
        confirmLabel: schedule.commit ? 'Resume and commit' : 'Resume schedule',
      });
      if (!ok) return;
      // The saved job or workflow as it is now: resuming reviews it.
      const reviewed = workflow
        ? { workflow_version: workflowsQ.data?.find((w) => w.id === schedule.workflow_id)?.version ?? schedule.workflow_version }
        : { saved_job_version: savedJobsQ.data?.find((j) => j.id === schedule.saved_job_id)?.version ?? schedule.saved_job_version };
      await resumeMut
        .mutateAsync({
          id: schedule.id,
          body: { revision: schedule.revision, ...reviewed, confirm_commit: schedule.commit },
        })
        .catch(refused('Schedule not resumed'));
    });
  }

  function runNow() {
    if (schedule.saved_job_id == null || !schedule.credential) return;
    const savedJobId = schedule.saved_job_id;
    const credentialId = schedule.credential.id;
    void pending.run('run', async () => {
      const ok = await confirm({
        title: schedule.commit ? 'Run now and commit' : 'Run now',
        message:
          `Launch saved job "${schedule.saved_job_name}" now, as you, with credential "${schedule.credential?.name}"? ` +
          (schedule.commit ? 'This is not a dry run: it makes changes on the devices. ' : '') +
          'It is an ordinary job: the schedule and its next start stay as they are.',
        confirmLabel: schedule.commit ? 'Run and commit' : 'Run now',
      });
      if (!ok) return;
      try {
        const r = await launchMut.mutateAsync({
          id: savedJobId,
          // The version the schedule was reviewed with: a saved job changed since is refused.
          body: { version: schedule.saved_job_version, commit: schedule.commit, credential_id: credentialId, remember_credential: false },
        });
        onJob(r.job_id);
      } catch (err) {
        refused('Job not started')(err);
      }
    });
  }

  function remove() {
    void confirmDelete(
      'schedule',
      schedule.name,
      () => deleteMut.mutateAsync(schedule.id),
      workflow
        ? 'It never runs again. A workflow run it already started goes on.'
        : 'It never runs again. Jobs it already started keep running.',
    ).then((deleted) => { if (deleted) onDeleted?.(); });
  }

  return (
    <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
      {mine && schedule.saved_job_id != null && schedule.credential && (
        <BusyButton className="btn btn-sm btn-primary" busy={pending.isPending('run')} busyLabel="Starting…" onClick={runNow}>Run Now</BusyButton>
      )}
      {schedule.state === 'enabled' && (
        <BusyButton className="btn btn-sm btn-secondary" busy={pending.isPending('pause')} busyLabel="Pausing…" onClick={pause}>Pause</BusyButton>
      )}
      {schedule.state === 'paused' && mine && (
        <BusyButton className="btn btn-sm btn-secondary" busy={pending.isPending('resume')} busyLabel="Resuming…" onClick={resume}>Resume</BusyButton>
      )}
      {mine && <button type="button" className="btn btn-sm btn-secondary" onClick={onEdit}>Edit</button>}
      <button type="button" className="btn btn-sm btn-danger" onClick={remove}>Delete</button>
    </div>
  );
}
