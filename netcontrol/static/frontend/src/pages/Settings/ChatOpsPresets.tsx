import { useId, useState } from 'react';

import {
  ChatJobPreset,
  useChatJobPresets,
  useCreateChatJobPreset,
  useDeleteChatJobPreset,
  useUpdateChatJobPreset,
} from '@/api/chatops';
import { useSavedJobs } from '@/api/savedJobs';
import { useWorkflows } from '@/api/workflows';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { PresetFormErrors, validatePreset } from '@/lib/chatops';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { savedJobTargetLabel } from '@/pages/Jobs/savedJobs';

import { CheckboxField, CheckboxRow, FormRow } from './FormFields';
import { SectionCard } from './SectionCard';

function AddPresetForm() {
  const fid = useId();
  const create = useCreateChatJobPreset();
  const [name, setName] = useState('');
  const [jobId, setJobId] = useState('');
  const [source, setSource] = useState<'copy' | 'saved' | 'workflow'>('copy');
  const saved = source !== 'copy';
  const forWorkflow = source === 'workflow';
  const [selection, setSelection] = useState('');
  const savedJobs = useSavedJobs(source === 'saved');
  const workflows = useWorkflows();
  // One list for the picker: saved jobs, or workflows, each with the version that is approved.
  const jobs = forWorkflow ? workflows : savedJobs;
  const selected = jobs.data?.find((item) => `${item.id}:${item.version}` === selection);
  const noun = forWorkflow ? 'workflow' : 'saved job';
  const [description, setDescription] = useState('');
  const [commit, setCommit] = useState(false);
  const [errors, setErrors] = useState<PresetFormErrors>({});
  const [failure, setFailure] = useState<string | null>(null);

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setFailure(null);
        const found = validatePreset({ name, saved, jobId: saved ? String(selected?.id ?? '') : jobId });
        if (forWorkflow && found.jobId) found.jobId = 'Choose a workflow.';
        setErrors(found);
        if (Object.keys(found).length || (saved && !selected)) return;
        create.mutate(
          {
            name: name.trim(), description: description.trim(), commit, enabled: true,
            ...(saved && selected
              ? forWorkflow
                ? { workflow_id: selected.id, workflow_version: selected.version }
                : { saved_job_id: selected.id, saved_job_version: selected.version }
              : { job_id: Number(jobId) }),
          },
          {
            onSuccess: () => {
              setName('');
              setJobId('');
              setSelection('');
              setDescription('');
              setCommit(false);
            },
            onError: (err) => setFailure(`The preset was not added: ${(err as Error).message}`),
          },
        );
      }}
    >
      {failure && <Callout tone="danger">{failure}</Callout>}
      <FormRow>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-name`}>Preset name</label>
          <input
            id={`${fid}-name`}
            className="form-input"
            value={name}
            aria-invalid={!!errors.name}
            aria-describedby={`${fid}-name-err`}
            onChange={(e) => {
              setErrors({ ...errors, name: undefined });
              setName(e.target.value);
            }}
          />
          <FieldError id={`${fid}-name-err`}>{errors.name}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-source`}>Source</label>
          <select
            id={`${fid}-source`}
            className="form-select"
            value={source}
            onChange={(e) => {
              setSource(e.target.value as typeof source);
              setSelection('');
              setErrors({ ...errors, jobId: undefined });
              setFailure(null);
            }}
          >
            <option value="copy">Job number</option>
            <option value="saved">Saved job</option>
            <option value="workflow">Workflow</option>
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-job`}>{saved ? (forWorkflow ? 'Workflow' : 'Saved job') : 'Copy job #'}</label>
          {saved ? (
            <>
              <select
                id={`${fid}-job`}
                className="form-select"
                value={selected ? selection : ''}
                disabled={!jobs.data?.length}
                aria-invalid={!!errors.jobId}
                aria-describedby={`${fid}-job-err`}
                onChange={(e) => {
                  setErrors({ ...errors, jobId: undefined });
                  setSelection(e.target.value);
                }}
              >
                <option value="">{jobs.isPending ? 'Loading…' : jobs.data?.length === 0 ? `No ${noun}s` : `Choose a ${noun}`}</option>
                {jobs.data?.map((job) => (
                  <option key={job.id} value={`${job.id}:${job.version}`}>
                    {job.name} — {job.owner_name || 'No owner'} (#{job.id})
                  </option>
                ))}
              </select>
              {jobs.isError && <QueryError what={`${noun}s`} query={jobs} />}
              {selected && 'playbook_name' in selected && (
                <div className="text-muted">{selected.playbook_name} · {savedJobTargetLabel(selected)}</div>
              )}
              {selected && forWorkflow && (
                <div className="text-muted">Each step runs as the chat user, in the mode of its saved job.</div>
              )}
            </>
          ) : (
            <input
              id={`${fid}-job`}
              className="form-input"
              inputMode="numeric"
              value={jobId}
              aria-invalid={!!errors.jobId}
              aria-describedby={`${fid}-job-err`}
              onChange={(e) => {
                setErrors({ ...errors, jobId: undefined });
                setJobId(e.target.value);
              }}
            />
          )}
          <FieldError id={`${fid}-job-err`}>{errors.jobId}</FieldError>
        </div>
        <div className="form-group form-wide">
          <label className="form-label" htmlFor={`${fid}-desc`}>Description (optional)</label>
          <input
            id={`${fid}-desc`}
            className="form-input"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
      </FormRow>
      <CheckboxRow>
        <CheckboxField label="Run with commit" checked={commit} onChange={setCommit} />
      </CheckboxRow>
      <BusyButton type="submit" className="btn btn-primary" busy={create.isPending} busyLabel="Adding…" disabled={saved && !jobs.data?.length}>
        Add preset
      </BusyButton>
    </form>
  );
}

/** The allowlist of jobs chat may launch with /plexus run. */
export function ChatOpsPresets() {
  const { confirm, alert } = useDialogs();
  const presets = useChatJobPresets();
  const update = useUpdateChatJobPreset();
  const remove = useDeleteChatJobPreset();
  const pending = usePendingKeys<number>();
  const rows = presets.data ?? [];

  async function save(preset: ChatJobPreset, change: Partial<Pick<ChatJobPreset, 'commit' | 'enabled'>>) {
    const next = { description: preset.description, commit: preset.commit, enabled: preset.enabled, ...change };
    if (change.commit) {
      const agreed = await confirm({
        title: 'Allow commit',
        message: `Let chat users run '${preset.name}' with commit? It then changes device configuration (after a confirm in chat).`,
        confirmLabel: 'Allow commit',
      });
      if (!agreed) return;
    }
    await pending.run(preset.id, async () => {
      try {
        await update.mutateAsync({ id: preset.id, body: next });
      } catch (e) {
        void alert({ message: `The preset was not changed: ${(e as Error).message}`, variant: 'error' });
      }
    });
  }

  return (
    <SectionCard
      title="Job presets"
      description={
        <>
          Approve a job for <code>/plexus run &lt;name&gt;</code>. A job number copies the launch, including its
          credential. A saved job requires access to that job and each chat user&apos;s own remembered credential.
          If the saved job changes, review it and recreate the preset. A workflow follows the saved job rules: the
          chat user must be able to start it by hand, each step uses their own credential, and one that commits
          needs Run with commit.
        </>
      }
    >
      <div className="stack stack-sm">
        <AddPresetForm />
        {presets.isError && !presets.data && <QueryError what="job presets" query={presets} />}
        {presets.isPending && <LoadingState text="Loading presets…" />}
        {presets.data && rows.length === 0 && <EmptyState compact message="No job presets yet." />}
        {rows.length > 0 && (
          <DataTable compact aria-label="Job presets">
            <thead>
              <tr>
                <th>Name</th>
                <th>Playbook</th>
                <th>Targets</th>
                <th>Mode</th>
                <th>Enabled</th>
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => (
                <tr key={p.id}>
                  <td>
                    {p.name}
                    {p.description && <div className="text-muted">{p.description}</div>}
                  </td>
                  <td>
                    {p.playbook_name}
                    {p.source_job_id && <div className="text-muted">from job #{p.source_job_id}</div>}
                    {p.saved_job_id && <div className="text-muted">Saved job: {p.saved_job_name} (#{p.saved_job_id})</div>}
                    {p.saved_job_missing && <Badge tone="warning" size="sm">Saved job deleted</Badge>}
                    {p.saved_job_changed && <Badge tone="warning" size="sm">Saved job changed</Badge>}
                    {p.workflow_id != null && <div className="text-muted">Workflow: {p.workflow_name} (#{p.workflow_id})</div>}
                    {p.workflow_missing && <Badge tone="warning" size="sm">Workflow deleted</Badge>}
                    {p.workflow_changed && <Badge tone="warning" size="sm">Workflow changed</Badge>}
                  </td>
                  <td>{p.targets || '-'}</td>
                  <td>
                    <Badge tone={p.commit ? 'warning' : 'info'} size="sm">
                      {p.commit ? 'Commit' : 'Dry run'}
                    </Badge>
                  </td>
                  <td>{p.enabled ? 'Yes' : 'No'}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <BusyButton
                      className="btn btn-sm btn-secondary"
                      busy={pending.isPending(p.id)}
                      onClick={() => void save(p, { enabled: !p.enabled })}
                    >
                      {p.enabled ? 'Disable' : 'Enable'}
                    </BusyButton>{' '}
                    <BusyButton
                      className="btn btn-sm btn-secondary"
                      busy={pending.isPending(p.id)}
                      onClick={() => void save(p, { commit: !p.commit })}
                    >
                      {p.commit ? 'Make dry run' : 'Allow commit'}
                    </BusyButton>{' '}
                    <BusyButton
                      className="btn btn-sm btn-danger"
                      busy={pending.isPending(p.id)}
                      onClick={async () => {
                        const agreed = await confirm({
                          title: 'Delete preset',
                          message: `Delete the preset '${p.name}'? Chat users can no longer run it.`,
                          confirmLabel: 'Delete',
                          confirmVariant: 'danger',
                        });
                        if (!agreed) return;
                        await pending.run(p.id, async () => {
                          try {
                            await remove.mutateAsync(p.id);
                          } catch (e) {
                            void alert({ message: `The preset was not deleted: ${(e as Error).message}`, variant: 'error' });
                          }
                        });
                      }}
                    >
                      Delete
                    </BusyButton>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </div>
    </SectionCard>
  );
}
