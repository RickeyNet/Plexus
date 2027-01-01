import { useId, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { CustomDataError } from '@/api/customData';
import { usePlaybooks, type Job, type RemotePlan } from '@/api/jobs';
import { useCreateSavedJob, type SavedJobPrompt, type SavedJobVisibility } from '@/api/savedJobs';
import { useAccessGroups } from '@/api/settings';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';

import { AnsibleEnvironmentField } from './AnsibleEnvironmentField';
import { jobTargetLabel } from './helpers';
import { formatJobInputs } from './jobInputs';
import { SavedJobPromptField, SavedJobSharingField } from './SavedJobFields';
import { NO_PROMPT, SAVED_JOB_DESCRIPTION_MAX, SAVED_JOB_NAME_MAX, savedJobNameError } from './savedJobs';

interface Props {
  job: Job;
  onClose: () => void;
  /** Called with the name it was saved under. */
  onSaved: (name: string) => void;
}

/**
 * Save a job as a saved job. The task, targets, instruction set, inputs,
 * priority and mode are the job's, copied on the server; this dialog asks
 * for what a job does not have: a name, who it is shared with and the
 * fields to ask for at launch. Mount it only while open.
 */
export function SavedJobFromJobModal({ job, onClose, onSaved }: Props) {
  const formId = useId();
  const auth = useAuthStatus();
  const isAdmin = auth.data?.role === 'admin';
  const playbooksQuery = usePlaybooks();
  const accessGroupsQ = useAccessGroups(isAdmin);
  const createMut = useCreateSavedJob();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [environmentId, setEnvironmentId] = useState(job.ansible_environment_id ?? null);
  const [prompt, setPrompt] = useState<SavedJobPrompt>(NO_PROMPT);
  const [visibility, setVisibility] = useState<SavedJobVisibility>('private');
  const [accessGroupIds, setAccessGroupIds] = useState<Set<number>>(new Set());
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);

  const playbook = playbooksQuery.data?.find((p) => p.id === job.playbook_id);
  const schema = playbook?.input_schema ?? playbook?.parameters_schema ?? [];
  const inputs = formatJobInputs(job.parameters);
  const plan: RemotePlan | null = job.remote_plan ? JSON.parse(job.remote_plan) : null;

  function save() {
    setSaveError(null);
    const found: Record<string, string> = {};
    const nameErr = savedJobNameError(name);
    if (nameErr) found.name = nameErr;
    if (visibility === 'groups' && accessGroupIds.size === 0) found.access_group_ids = 'Tick at least one access group';
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    const saved = name.trim();
    createMut.mutate(
      {
        from_job_id: job.id,
        ansible_environment_id: isAdmin && playbook?.type === 'ansible' ? environmentId : undefined,
        name: saved,
        description: description.trim(),
        // The job's own mode; the launcher can always pick the other one.
        commit: !job.dry_run,
        prompt,
        visibility,
        access_group_ids: visibility === 'groups' ? Array.from(accessGroupIds) : [],
      },
      {
        onSuccess: () => { onClose(); onSaved(saved); },
        onError: (err) => {
          if (err instanceof CustomDataError && Object.keys(err.fields).length > 0) {
            const shown = new Set(['name', 'prompt', 'access_group_ids']);
            const entries = Object.entries(err.fields);
            setErrors(Object.fromEntries(entries.filter(([k]) => shown.has(k))));
            // Anything else is a field of the job itself, which this dialog cannot change.
            const other = entries.filter(([k]) => !shown.has(k)).map(([k, m]) => `${k}: ${m}`);
            setSaveError(other.length > 0 ? `This job cannot be saved as it is. ${other.join(' ')}` : null);
          } else {
            setSaveError((err as Error).message);
          }
        },
      },
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`Save job #${job.id} as a saved job`}
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Save Job"
          primaryBusyLabel="Saving…"
          primaryBusy={createMut.isPending}
          primaryDisabled={createMut.isPending}
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={save} disabled={createMut.isPending}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <p className="text-muted" style={{ marginTop: 0 }}>
          Keeps this job under a name so it can be launched again from Saved Jobs: task &apos;{job.playbook_name || 'Unknown'}&apos; on{' '}
          {plan ? `${plan.targets.length} devices (${plan.run_from === 'auto' ? 'automatic' : 'assigned pollers'})` : jobTargetLabel(job)}, as a {job.dry_run ? 'dry run' : 'commit'}
          {inputs ? `, with ${inputs}` : ''}. The credential is not saved: each person who launches it uses one of their own.
        </p>
        {plan && <p className="form-help">Each launch reviews current destinations for the same device list.</p>}

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={name}
            maxLength={SAVED_JOB_NAME_MAX}
            onChange={(e) => { setName(e.target.value); setErrors((p) => ({ ...p, name: '' })); }}
            aria-invalid={!!errors.name}
          />
          <FieldError>{errors.name}</FieldError>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-description`}>Description (optional)</label>
          <input
            id={`${formId}-description`}
            className="form-input"
            value={description}
            maxLength={SAVED_JOB_DESCRIPTION_MAX}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>

        {isAdmin && playbook?.type === 'ansible' && (
          <AnsibleEnvironmentField
            value={environmentId}
            taskDefault={playbook.ansible_environment_id ?? 0}
            onChange={setEnvironmentId}
          />
        )}
        <SavedJobPromptField
          id={formId}
          value={prompt}
          onChange={setPrompt}
          schema={schema}
          showTemplate={playbook?.type !== 'ansible'}
          error={errors.prompt}
        />

        <SavedJobSharingField
          id={formId}
          visibility={visibility}
          onVisibility={setVisibility}
          accessGroupIds={accessGroupIds}
          onAccessGroupIds={(next) => { setAccessGroupIds(next); setErrors((p) => ({ ...p, access_group_ids: '' })); }}
          accessGroups={isAdmin ? accessGroupsQ.data ?? [] : undefined}
          error={errors.access_group_ids}
        />
      </ModalForm>
    </Modal>
  );
}
