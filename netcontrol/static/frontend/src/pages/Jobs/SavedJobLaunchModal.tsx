import { useId, useState, type ReactNode } from 'react';

import { useAuthStatus } from '@/api/auth';
import { CustomDataError } from '@/api/customData';
import { useDynamicGroups } from '@/api/dynamicGroups';
import { useInventoryGroupsFull } from '@/api/inventory';
import { confirmJobDestinations, useJobCredentials, usePlaybooks, useSecretVariables, useTemplates, type RunFrom } from '@/api/jobs';
import { previewSavedJob, useLaunchSavedJob, useSavedJob, type SavedJobDetail, type SavedJobLaunchBody } from '@/api/savedJobs';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import { priorityLabel } from './helpers';
import { JobInputsForm } from './JobInputsForm';
import { validateInputs, validateInputValue, type InputValue, type InputValues } from './jobInputs';
import { SavedJobTargetsField } from './SavedJobFields';
import { RunFromField } from './RunFromField';
import {
  inputValuesOf,
  openInputsPayload,
  promptOf,
  savedJobTargetLabel,
  storedInputText,
  targetsError,
  targetsPayload,
  targetsStateOf,
  type TargetsState,
} from './savedJobs';

interface Props {
  savedJobId: number;
  /** Why a launch without this dialog was refused. */
  initialError?: string | null;
  onClose: () => void;
  onLaunched: (jobId: number) => void;
}

function isSavedJobMissing(error: unknown) {
  return error instanceof CustomDataError && error.status === 404;
}

/**
 * Launch a saved job: the fields it leaves open are asked for, filled in
 * with the saved values; the rest is shown and cannot be changed. The
 * credential and the mode are always the launcher's choice. Mount it only
 * while open.
 */
export function SavedJobLaunchModal({ savedJobId, initialError, onClose, onLaunched }: Props) {
  const query = useSavedJob(savedJobId);
  // A refusal that sends the launcher back to review the saved job as it is now.
  const [notice, setNotice] = useState<string | null>(initialError ?? null);
  const [reloads, setReloads] = useState(0);
  // A failed refetch can leave the old job in the cache.
  const [missingAtLaunch, setMissingAtLaunch] = useState(false);
  const missing = missingAtLaunch || isSavedJobMissing(query.error);

  if (missing || !query.data) {
    return (
      <Modal isOpen onClose={onClose} title="Launch Saved Job" footer={<button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>}>
        {missing ? (
          <Callout tone="danger">This saved job was deleted or is no longer shared with you.</Callout>
        ) : (
          <>
            {notice && <Callout tone="danger">{notice}</Callout>}
            {query.error ? <QueryError what="saved job" query={query} /> : <LoadingState />}
          </>
        )}
      </Modal>
    );
  }
  return (
    <LaunchForm
      key={reloads}
      job={query.data}
      notice={notice}
      onClose={onClose}
      onLaunched={onLaunched}
      onMissing={() => setMissingAtLaunch(true)}
      onChanged={(message) => {
        setNotice(message);
        // Changed, or something it points to is gone: show it as it is now, with fresh values.
        void query.refetch().then(() => setReloads((n) => n + 1));
      }}
    />
  );
}

function Fixed({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={{ display: 'flex', gap: '0.5rem', padding: '0.15rem 0' }}>
      <dt className="text-muted" style={{ flex: '0 0 9rem' }}>{label}</dt>
      <dd style={{ margin: 0, minWidth: 0, overflowWrap: 'anywhere' }}>{children}</dd>
    </div>
  );
}

function LaunchForm({
  job,
  notice,
  onClose,
  onLaunched,
  onMissing,
  onChanged,
}: {
  job: SavedJobDetail;
  notice: string | null;
  onClose: () => void;
  onLaunched: (jobId: number) => void;
  onMissing: () => void;
  onChanged: (message: string) => void;
}) {
  const formId = useId();
  const { confirm } = useDialogs();
  const auth = useAuthStatus();
  const isAdmin = auth.data?.role === 'admin';
  const prompt = promptOf(job);
  const openSchema = job.input_schema.filter((f) => prompt.inputs.includes(f.name));
  const fixedSchema = job.input_schema.filter((f) => !prompt.inputs.includes(f.name));

  const playbooksQuery = usePlaybooks();
  const credsQuery = useJobCredentials();
  const groupsQuery = useInventoryGroupsFull(true);
  const dynamicGroupsQ = useDynamicGroups(prompt.targets);
  const tplQuery = useTemplates();
  const launchMut = useLaunchSavedJob();
  const wantsSecrets = isAdmin && openSchema.some((f) => f.type === 'secret');
  const secretsQuery = useSecretVariables(wantsSecrets);
  const secretNames = wantsSecrets && secretsQuery.data ? secretsQuery.data.map((v) => v.name) : undefined;

  // Unknown when the task list cannot be read: both buttons are offered and the server decides.
  const playbook = playbooksQuery.data?.find((p) => p.id === job.playbook_id);
  const supportsDryRun = playbook?.supports_dry_run !== false;
  const canRun = playbook?.can_run !== false;
  const canCommit = playbook?.can_commit !== false;

  // Keep missing IDs until the user clears the selection, even when ad-hoc IPs could run alone.
  const [targets, setTargets] = useState<TargetsState>(() => targetsStateOf(job));
  const [templateId, setTemplateId] = useState(job.template_id != null ? String(job.template_id) : '');
  const [priority, setPriority] = useState(String(job.priority ?? 2));
  const [inputValues, setInputValues] = useState<InputValues>(() => inputValuesOf(openSchema, job.parameters));
  const [credentialId, setCredentialId] = useState('');
  const [inputErrors, setInputErrors] = useState<Record<string, string>>({});
  const [targetsErr, setTargetsErr] = useState<string | null>(() =>
    targets.hostIds.size && job.problems.some((p) => p.field === 'targets')
      ? 'Some saved hosts no longer exist. Clear the selection and choose the hosts again.'
      : null,
  );
  const [credentialErr, setCredentialErr] = useState<string | null>(null);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const [pendingCommit, setPendingCommit] = useState<boolean | null>(null);
  const [runFrom, setRunFrom] = useState<RunFrom>(job.run_from ?? 'central');
  const [reviewing, setReviewing] = useState(false);

  // What is gone and cannot be replaced here stops the launch; an editor repairs it.
  const replaceable = new Set([...(prompt.targets ? ['targets'] : []), ...(prompt.template ? ['template_id'] : []), ...prompt.inputs]);
  const blocking = job.problems.filter((p) => !replaceable.has(p.field));
  const template = (tplQuery.data ?? []).find((t) => t.id === job.template_id);

  function changeInput(name: string, value: InputValue) {
    setInputValues((prev) => ({ ...prev, [name]: value }));
    setInputErrors((prev) => {
      if (!(name in prev)) return prev;
      const next = { ...prev };
      delete next[name];
      return next;
    });
  }

  function blurInput(name: string) {
    const field = openSchema.find((f) => f.name === name);
    if (!field) return;
    const msg = validateInputValue(field, inputValues[name]);
    setInputErrors((prev) => {
      const next = { ...prev };
      if (msg) next[name] = msg;
      else delete next[name];
      return next;
    });
  }

  async function run(commit: boolean) {
    setLaunchError(null);
    setCredentialErr(null);
    const tgtErr = prompt.targets ? targetsError(targets) : null;
    const inErrs = validateInputs(openSchema, inputValues);
    setTargetsErr(tgtErr);
    setInputErrors(inErrs);
    if (tgtErr || Object.keys(inErrs).length > 0) return;

    if (commit && !job.supports_sites) {
      const ok = await confirm({
        title: 'Run and commit job',
        message:
          `Run saved job '${job.name}' ('${job.playbook_name}') and commit changes? ` +
          (supportsDryRun
            ? 'This is not a dry run: it makes changes on the devices.'
            : 'This task has no dry-run mode, so it always makes changes on the devices.'),
        confirmLabel: 'Run and commit',
      });
      if (!ok) return;
    }

    // Only the open fields are sent: a value for a fixed field is refused.
    const body: SavedJobLaunchBody = { version: job.version, commit };
    if (credentialId) body.credential_id = Number(credentialId);
    if (prompt.targets) body.targets = targetsPayload(targets);
    if (prompt.template) body.template_id = templateId ? Number(templateId) : null;
    if (prompt.priority) body.priority = Number(priority);
    if (openSchema.length > 0) body.inputs = openInputsPayload(openSchema, inputValues);
    if (job.supports_sites) {
      body.run_from = runFrom;
      setReviewing(true);
      try {
        const review = await confirmJobDestinations(await previewSavedJob(job.id, body), commit, confirm);
        if (!review) return;
        Object.assign(body, review);
      } catch (error) {
        if (isSavedJobMissing(error)) onMissing();
        else setLaunchError((error as Error).message);
        return;
      } finally {
        setReviewing(false);
      }
    }

    setPendingCommit(commit);
    launchMut.mutate(
      { id: job.id, body },
      {
        onSuccess: (r) => {
          onClose();
          onLaunched(r.job_id);
        },
        onError: (err) => {
          if (isSavedJobMissing(err)) {
            onMissing();
          } else if (err instanceof CustomDataError && err.status === 409) {
            onChanged(err.message);
          } else if (err instanceof CustomDataError && Object.keys(err.fields).length > 0) {
            const known = new Set(openSchema.map((f) => f.name));
            const entries = Object.entries(err.fields);
            setInputErrors(Object.fromEntries(entries.filter(([k]) => known.has(k))));
            setCredentialErr(err.fields.credential_id ?? null);
            setTargetsErr(prompt.targets ? err.fields.targets ?? null : null);
            const other = entries
              .filter(([k]) => !known.has(k) && k !== 'credential_id' && !(k === 'targets' && prompt.targets))
              .map(([k, m]) => (job.input_schema.some((f) => f.name === k) ? `${k}: ${m}` : m));
            setLaunchError(other.length > 0 ? other.join(' ') : null);
          } else {
            setLaunchError((err as Error).message);
          }
        },
        onSettled: () => setPendingCommit(null),
      },
    );
  }

  const blocked = reviewing || launchMut.isPending || blocking.length > 0 || !canRun;
  const anyOpen = prompt.targets || prompt.template || prompt.priority || openSchema.length > 0;

  return (
    <Modal
      isOpen
      onClose={() => { if (!reviewing) onClose(); }}
      title={`Launch ${job.name}`}
      footer={
        <>
          <button type="button" className="btn btn-secondary" disabled={reviewing} onClick={onClose}>Cancel</button>
          {supportsDryRun && (
            <BusyButton
              type="submit"
              form={formId}
              className="btn btn-primary"
              busy={launchMut.isPending && pendingCommit === false}
              busyLabel="Starting…"
              disabled={blocked}
            >
              Run dry-run
            </BusyButton>
          )}
          <BusyButton
            type="button"
            className="btn btn-danger"
            busy={launchMut.isPending && pendingCommit === true}
            busyLabel="Starting…"
            disabled={blocked || !canCommit}
            onClick={() => void run(true)}
          >
            Run and commit
          </BusyButton>
        </>
      }
    >
      {/* Enter is the safe action: a dry run when the task has one. */}
      <ModalForm id={formId} onSubmit={() => { if (supportsDryRun) void run(false); }} disabled={blocked}>
        {notice && <Callout tone="warning">{notice}</Callout>}
        {launchError && <Callout tone="danger">{launchError}</Callout>}
        {blocking.length > 0 && (
          <Callout tone="danger" title="This saved job cannot be launched as it is">
            {blocking.map((p) => p.message).join('. ')}.{' '}
            {job.can_edit ? 'Edit it to repair it.' : 'Ask its owner or an admin to repair it.'}
          </Callout>
        )}
        {!canRun && <Callout tone="warning">You are not allowed to run this task. Ask an admin to add you to its run permissions.</Callout>}
        {canRun && !canCommit && <Callout tone="info">You can run this task as a dry run only. Committing changes needs commit permission.</Callout>}
        {!supportsDryRun && <Callout tone="warning">This task has no dry-run mode. Every run makes changes on the devices.</Callout>}
        {job.description && <p className="text-muted" style={{ marginTop: 0 }}>{job.description}</p>}

        <dl aria-label="Saved with this job" style={{ margin: '0 0 1rem' }}>
          <Fixed label="Task">{job.playbook_name || 'Deleted'}</Fixed>
          {!prompt.targets && <Fixed label="Targets">{savedJobTargetLabel(job)}</Fixed>}
          {!prompt.template && (
            <Fixed label="Instructions">
              {job.template_name || 'None'}
              {template?.updated_at && <span className="text-muted"> (last changed {formatBackendDateTime(template.updated_at)})</span>}
            </Fixed>
          )}
          {!prompt.priority && <Fixed label="Priority">{priorityLabel(job.priority)}</Fixed>}
          {fixedSchema.map((f) => (
            <Fixed key={f.name} label={f.label || f.name}>{storedInputText(f, job.parameters?.[f.name], groupsQuery.data)}</Fixed>
          ))}
          <Fixed label="Saved mode">{job.commit ? 'Commit' : 'Dry run'}</Fixed>
        </dl>

        {job.supports_sites && <RunFromField value={runFrom} onChange={setRunFrom} />}
        {anyOpen && <h3 style={{ marginBottom: '0.5rem' }}>Asked at launch</h3>}

        {prompt.targets && (
          <SavedJobTargetsField
            id={`${formId}-targets`}
            value={targets}
            onChange={(next) => { setTargets(next); setTargetsErr(null); }}
            groups={groupsQuery.data}
            groupsError={groupsQuery.isError}
            dynamicGroups={dynamicGroupsQ.data ?? []}
            error={targetsErr}
          />
        )}

        {prompt.template && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-template`}>Instructions</label>
            <select
              id={`${formId}-template`}
              className="form-select"
              value={templateId}
              onChange={(e) => setTemplateId(e.target.value)}
              disabled={tplQuery.isError}
            >
              <option value="">None</option>
              {job.template_id != null && !(tplQuery.data ?? []).some((t) => t.id === job.template_id) && (
                <option value={job.template_id}>{job.template_name}</option>
              )}
              {(tplQuery.data ?? []).map((t) => (
                <option key={t.id} value={t.id}>{t.name}</option>
              ))}
            </select>
            {tplQuery.isError && (
              <small className="text-muted">Instructions could not be loaded. You may not have access to Instructions.</small>
            )}
          </div>
        )}

        {openSchema.length > 0 && (
          <JobInputsForm
            schema={openSchema}
            values={inputValues}
            errors={inputErrors}
            onChange={changeInput}
            onBlur={blurInput}
            groups={groupsQuery.data}
            secretNames={secretNames}
          />
        )}

        {prompt.priority && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-priority`}>Priority</label>
            <select id={`${formId}-priority`} className="form-select" value={priority} onChange={(e) => setPriority(e.target.value)}>
              <option value="0">Low</option>
              <option value="1">Below Normal</option>
              <option value="2">Normal</option>
              <option value="3">High</option>
              <option value="4">Critical</option>
            </select>
          </div>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-credential`}>Your credential</label>
          <select
            id={`${formId}-credential`}
            className="form-select"
            value={credentialId}
            onChange={(e) => { setCredentialId(e.target.value); setCredentialErr(null); }}
            aria-invalid={!!credentialErr}
            disabled={credsQuery.isError}
          >
            <option value="">
              {job.my_credential ? `${job.my_credential.name} (remembered for this saved job)` : 'Default credential'}
            </option>
            {(credsQuery.data ?? []).filter((c) => c.id !== job.my_credential?.id).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
          <small className="text-muted">
            {credsQuery.isError
              ? 'Credentials could not be loaded. You may not have access to Credentials.'
              : 'The job signs in to the devices with a credential of your own. One you choose here is remembered for your next launch of this saved job.'}
          </small>
          <FieldError>{credentialErr}</FieldError>
        </div>
      </ModalForm>
    </Modal>
  );
}
