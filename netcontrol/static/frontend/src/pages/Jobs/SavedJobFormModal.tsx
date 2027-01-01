import { useId, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { CustomDataError } from '@/api/customData';
import { useDynamicGroups } from '@/api/dynamicGroups';
import { useInventoryGroupsFull } from '@/api/inventory';
import { usePlaybooks, useSecretVariables, useTemplates, type JobInputField, type RunFrom } from '@/api/jobs';
import {
  useCreateSavedJob,
  useSavedJob,
  useUpdateSavedJob,
  type SavedJobDetail,
  type SavedJobFields,
  type SavedJobPrompt,
  type SavedJobVisibility,
} from '@/api/savedJobs';
import { useAccessGroups } from '@/api/settings';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';

import { AnsibleEnvironmentField } from './AnsibleEnvironmentField';
import { JobInputsForm } from './JobInputsForm';
import { seedInputValues, validateInputs, validateInputValue, buildInputsPayload, type InputValue, type InputValues } from './jobInputs';
import { RunCredentialField } from './RunCredentialField';
import { RunFromField } from './RunFromField';
import { SavedJobPromptField, SavedJobSharingField, SavedJobTargetsField } from './SavedJobFields';
import {
  copyName,
  inputValuesOf,
  promptOf,
  NO_PROMPT,
  SAVED_JOB_DESCRIPTION_MAX,
  SAVED_JOB_NAME_MAX,
  savedJobNameError,
  targetsError,
  targetsPayload,
  targetsStateOf,
  type TargetsState,
} from './savedJobs';

type Mode = 'create' | 'edit' | 'copy';

interface Props {
  mode: Mode;
  /** The saved job to edit or copy. */
  savedJobId?: number;
  onClose: () => void;
}

const TITLES: Record<Mode, string> = { create: 'New Saved Job', edit: 'Edit Saved Job', copy: 'Copy Saved Job' };

/**
 * The saved job form: the launch form's fields plus a name, who it is shared
 * with and the fields that are asked for at launch. Mount it only while open.
 */
export function SavedJobFormModal({ mode, savedJobId, onClose }: Props) {
  const sourceQuery = useSavedJob(mode === 'create' ? null : savedJobId ?? null);
  // Bumped by "Load the new version" after someone else's edit, to start the form over.
  const [reloads, setReloads] = useState(0);

  if (mode !== 'create' && !sourceQuery.data) {
    return (
      <Modal isOpen onClose={onClose} title={TITLES[mode]}>
        {sourceQuery.error ? <QueryError what="saved job" query={sourceQuery} /> : <LoadingState />}
      </Modal>
    );
  }
  return (
    <SavedJobForm
      key={reloads}
      mode={mode}
      source={mode === 'create' ? null : sourceQuery.data ?? null}
      onClose={onClose}
      onReload={() => void sourceQuery.refetch().then(() => setReloads((n) => n + 1))}
    />
  );
}

function SavedJobForm({
  mode,
  source,
  onClose,
  onReload,
}: {
  mode: Mode;
  source: SavedJobDetail | null;
  onClose: () => void;
  onReload: () => void;
}) {
  const formId = useId();
  const auth = useAuthStatus();
  const isAdmin = auth.data?.role === 'admin';
  const playbooksQuery = usePlaybooks();
  const groupsQuery = useInventoryGroupsFull(true);
  const dynamicGroupsQ = useDynamicGroups(true);
  const tplQuery = useTemplates();
  // The access group list is admin only.
  const accessGroupsQ = useAccessGroups(isAdmin);
  const createMut = useCreateSavedJob();
  const updateMut = useUpdateSavedJob();
  const saving = createMut.isPending || updateMut.isPending;

  const [name, setName] = useState(source ? (mode === 'copy' ? copyName(source.name) : source.name) : '');
  const [description, setDescription] = useState(source?.description ?? '');
  const [playbookId, setPlaybookId] = useState(source?.playbook_id != null ? String(source.playbook_id) : '');
  const [environmentId, setEnvironmentId] = useState(source?.ansible_environment_id ?? null);
  const [runFrom, setRunFrom] = useState<RunFrom>(source?.run_from ?? 'auto');
  const [targets, setTargets] = useState<TargetsState>(() => targetsStateOf(source));
  const [templateId, setTemplateId] = useState(source?.template_id != null ? String(source.template_id) : '');
  const [priority, setPriority] = useState(String(source?.priority ?? 2));
  const [commit, setCommit] = useState(Boolean(source?.commit));
  const [inputValues, setInputValues] = useState<InputValues>(() =>
    source ? inputValuesOf(source.input_schema, source.parameters) : {},
  );
  const [prompt, setPrompt] = useState<SavedJobPrompt>(() => (source ? promptOf(source) : NO_PROMPT));
  // A copy is the copier's own and starts private.
  const [visibility, setVisibility] = useState<SavedJobVisibility>(mode === 'edit' && source ? source.visibility : 'private');
  const [accessGroupIds, setAccessGroupIds] = useState<Set<number>>(
    () => new Set(mode === 'edit' ? source?.access_group_ids ?? [] : []),
  );
  const [credentialId, setCredentialId] = useState('');
  const [inputErrors, setInputErrors] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  // Someone else saved it since this form was opened.
  const [stale, setStale] = useState(false);

  const selectedPb = playbooksQuery.data?.find((p) => String(p.id) === playbookId);
  // The task list needs the `playbooks` feature; without it the saved job's own schema still serves its own task.
  const inputSchema: JobInputField[] =
    selectedPb?.input_schema ??
    selectedPb?.parameters_schema ??
    (source && String(source.playbook_id) === playbookId ? source.input_schema : []);
  const isAnsible = selectedPb?.type === 'ansible';
  const supportsSites = isAnsible || selectedPb?.filename === 'template_configurator.py'
    || (source?.supports_sites && String(source.playbook_id) === playbookId);
  const supportsDryRun = selectedPb?.supports_dry_run !== false;
  const wantsSecrets = isAdmin && inputSchema.some((f) => f.type === 'secret');
  const secretsQuery = useSecretVariables(wantsSecrets);
  const secretNames = wantsSecrets && secretsQuery.data ? secretsQuery.data.map((v) => v.name) : undefined;

  function clearError(key: string) {
    setErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }

  function changePlaybook(next: string) {
    setPlaybookId(next);
    setEnvironmentId(null);
    setRunFrom('auto');
    clearError('playbook_id');
    // Another task has other inputs: start from its defaults, and ask for none of them.
    const pb = playbooksQuery.data?.find((p) => String(p.id) === next);
    setInputValues(pb ? seedInputValues(pb.input_schema ?? pb.parameters_schema ?? []) : {});
    setInputErrors({});
    setPrompt((p) => ({ ...p, inputs: [] }));
  }

  function changeInput(field: string, value: InputValue) {
    setInputValues((prev) => ({ ...prev, [field]: value }));
    setInputErrors((prev) => {
      if (!(field in prev)) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  }

  function blurInput(field: string) {
    const def = inputSchema.find((f) => f.name === field);
    if (!def) return;
    const msg = validateInputValue(def, inputValues[field]);
    setInputErrors((prev) => {
      const next = { ...prev };
      if (msg) next[field] = msg;
      else delete next[field];
      return next;
    });
  }

  function save() {
    setSaveError(null);
    const found: Record<string, string> = {};
    const nameErr = savedJobNameError(name);
    if (nameErr) found.name = nameErr;
    if (!playbookId) found.playbook_id = 'Select a task';
    const tgtErr = targetsError(targets);
    if (tgtErr) found.targets = tgtErr;
    if (visibility === 'groups' && isAdmin && accessGroupIds.size === 0) found.access_group_ids = 'Tick at least one access group';
    const inErrs = validateInputs(inputSchema, inputValues);
    setErrors(found);
    setInputErrors(inErrs);
    if (Object.keys(found).length > 0 || Object.keys(inErrs).length > 0) return;

    const known = new Set(inputSchema.map((f) => f.name));
    const body: SavedJobFields = {
      name: name.trim(),
      description: description.trim(),
      playbook_id: Number(playbookId),
      ansible_environment_id: isAdmin && isAnsible ? environmentId : undefined,
      run_from: supportsSites ? runFrom : undefined,
      ...targetsPayload(targets),
      template_id: !isAnsible && templateId ? Number(templateId) : null,
      inputs: buildInputsPayload(inputSchema, inputValues),
      priority: Number(priority),
      commit: commit || !supportsDryRun,
      prompt: {
        ...prompt,
        template: prompt.template && !isAnsible,
        inputs: prompt.inputs.filter((n) => known.has(n)),
      },
      visibility,
      access_group_ids: visibility === 'groups' ? Array.from(accessGroupIds) : [],
    };
    const handlers = {
      onSuccess: () => onClose(),
      onError: (err: unknown) => {
        if (err instanceof CustomDataError && err.status === 409) {
          setStale(true);
          setSaveError(err.message);
        } else if (err instanceof CustomDataError && Object.keys(err.fields).length > 0) {
          // A 422 names the bad fields; show each under its own control.
          const shown = new Set(['name', 'playbook_id', 'targets', 'prompt', 'access_group_ids']);
          const entries = Object.entries(err.fields);
          setInputErrors(Object.fromEntries(entries.filter(([k]) => known.has(k))));
          setErrors(Object.fromEntries(entries.filter(([k]) => shown.has(k) && !known.has(k))));
          const other = entries.filter(([k]) => !known.has(k) && !shown.has(k)).map(([, m]) => m);
          setSaveError(other.length > 0 ? other.join(' ') : null);
        } else {
          setSaveError((err as Error).message);
        }
      },
    };
    if (mode === 'edit' && source) {
      updateMut.mutate({ id: source.id, body: { ...body, version: source.version } }, handlers);
    } else {
      createMut.mutate({ ...body, credential_id: credentialId ? Number(credentialId) : undefined }, handlers);
    }
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={TITLES[mode]}
      size="large"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={mode === 'edit' ? 'Save Changes' : 'Save Job'}
          primaryBusyLabel="Saving…"
          primaryBusy={saving}
          primaryDisabled={saving || stale}
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={save} disabled={saving || stale}>
        {saveError && (
          <Callout
            tone="danger"
            action={stale ? <button type="button" className="btn btn-sm btn-secondary" onClick={onReload}>Load the new version</button> : undefined}
          >
            {saveError}
            {stale && ' Loading the new version discards what you changed here.'}
          </Callout>
        )}
        {selectedPb && selectedPb.can_run === false && (
          <Callout tone="warning">You are not allowed to run this task, so you cannot save a job that runs it.</Callout>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={name}
            maxLength={SAVED_JOB_NAME_MAX}
            onChange={(e) => { setName(e.target.value); clearError('name'); }}
            onBlur={() => { const msg = name ? savedJobNameError(name) : null; if (msg) setErrors((p) => ({ ...p, name: msg })); }}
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

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-playbook`}>Task</label>
          <select
            id={`${formId}-playbook`}
            className="form-select"
            value={playbookId}
            onChange={(e) => changePlaybook(e.target.value)}
            aria-invalid={!!errors.playbook_id}
            disabled={playbooksQuery.isError}
          >
            <option value="">Select a task…</option>
            {/* The saved task stays named when the task list could not be loaded. */}
            {source?.playbook_id != null && !(playbooksQuery.data ?? []).some((p) => p.id === source.playbook_id) && (
              <option value={source.playbook_id}>{source.playbook_name}</option>
            )}
            {(playbooksQuery.data ?? []).map((pb) => (
              <option key={pb.id} value={pb.id}>
                {pb.name}{pb.type === 'ansible' ? ' [Ansible]' : ''}
              </option>
            ))}
          </select>
          {playbooksQuery.isError && (
            <small className="text-muted">Tasks could not be loaded. You may not have access to Tasks.</small>
          )}
          {source && source.playbook_id == null && source.playbook_name && (
            <small className="text-muted">Its task &apos;{source.playbook_name}&apos; was deleted. Select another one.</small>
          )}
          <FieldError>{errors.playbook_id}</FieldError>
        </div>

        {supportsSites && <>
          <RunFromField value={runFrom} onChange={setRunFrom} />
          {runFrom !== 'central' && <small className="text-muted">For schedules or chat, choose Central.</small>}
        </>}
        {isAdmin && isAnsible && (
          <AnsibleEnvironmentField
            value={environmentId}
            taskDefault={selectedPb.ansible_environment_id ?? 0}
            onChange={setEnvironmentId}
          />
        )}
        <SavedJobTargetsField
          id={`${formId}-targets`}
          value={targets}
          onChange={(next) => { setTargets(next); clearError('targets'); }}
          groups={groupsQuery.data}
          groupsError={groupsQuery.isError}
          dynamicGroups={dynamicGroupsQ.data ?? []}
          error={errors.targets ?? null}
        />

        {!isAnsible && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-template`}>Instructions (optional)</label>
            <select
              id={`${formId}-template`}
              className="form-select"
              value={templateId}
              onChange={(e) => setTemplateId(e.target.value)}
              disabled={tplQuery.isError}
            >
              <option value="">None</option>
              {source?.template_id != null && !(tplQuery.data ?? []).some((t) => t.id === source.template_id) && (
                <option value={source.template_id}>{source.template_name}</option>
              )}
              {(tplQuery.data ?? []).map((t) => (
                <option key={t.id} value={t.id}>{t.name}</option>
              ))}
            </select>
            <small className="text-muted">
              {tplQuery.isError
                ? 'Instructions could not be loaded. You may not have access to Instructions.'
                : source && source.template_id == null && source.template_name
                  ? `Its instruction set '${source.template_name}' was deleted. Select another one, or save it with none.`
                  : 'Each launch uses the instruction set as it is at that moment.'}
            </small>
          </div>
        )}

        {inputSchema.length > 0 && (
          <div className="card card-inset" role="group" aria-labelledby={`${formId}-inputs`} style={{ marginBottom: '1rem' }}>
            <div id={`${formId}-inputs`} style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Task Inputs</div>
            <JobInputsForm
              schema={inputSchema}
              values={inputValues}
              errors={inputErrors}
              onChange={changeInput}
              onBlur={blurInput}
              groups={groupsQuery.data}
              secretNames={secretNames}
            />
          </div>
        )}

        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          <div className="form-group" style={{ flex: 1, minWidth: 140 }}>
            <label className="form-label" htmlFor={`${formId}-priority`}>Priority</label>
            <select id={`${formId}-priority`} className="form-select" value={priority} onChange={(e) => setPriority(e.target.value)}>
              <option value="0">Low</option>
              <option value="1">Below Normal</option>
              <option value="2">Normal</option>
              <option value="3">High</option>
              <option value="4">Critical</option>
            </select>
          </div>
          <div className="form-group" style={{ flex: 1, minWidth: 140 }}>
            <label className="form-label" htmlFor={`${formId}-mode`}>Mode</label>
            <select
              id={`${formId}-mode`}
              className="form-select"
              value={commit || !supportsDryRun ? 'commit' : 'dry'}
              onChange={(e) => setCommit(e.target.value === 'commit')}
              disabled={!supportsDryRun}
            >
              <option value="dry">Dry run</option>
              <option value="commit">Commit</option>
            </select>
            <small className="text-muted">
              {supportsDryRun
                ? 'The mode it is saved with. Whoever launches it can pick the other one; a commit always asks first.'
                : 'This task has no dry-run mode. Every run makes changes on the devices.'}
            </small>
          </div>
        </div>

        <SavedJobPromptField
          id={formId}
          value={prompt}
          onChange={(next) => { setPrompt(next); clearError('prompt'); }}
          schema={inputSchema}
          showTemplate={!isAnsible}
          error={errors.prompt}
        />

        <SavedJobSharingField
          id={formId}
          visibility={visibility}
          onVisibility={(next) => { setVisibility(next); clearError('access_group_ids'); }}
          accessGroupIds={accessGroupIds}
          onAccessGroupIds={(next) => { setAccessGroupIds(next); clearError('access_group_ids'); }}
          accessGroups={isAdmin ? accessGroupsQ.data ?? [] : undefined}
          error={errors.access_group_ids}
        />

        {mode !== 'edit' && (
          <>
            <RunCredentialField id={`${formId}-credential`} value={credentialId} onChange={setCredentialId} />
            <small className="text-muted" style={{ display: 'block', marginTop: '-0.5rem' }}>
              Remembered for your own launches only. The saved job holds no credential: everyone else chooses one of theirs.
            </small>
          </>
        )}
      </ModalForm>
    </Modal>
  );
}
