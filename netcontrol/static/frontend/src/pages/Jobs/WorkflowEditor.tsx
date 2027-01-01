import { useId, useState } from 'react';

import { useIsAdmin } from '@/api/auth';
import { CustomDataError } from '@/api/customData';
import { useSavedJobs, type SavedJobVisibility } from '@/api/savedJobs';
import { useAccessGroups } from '@/api/settings';
import {
  useCreateWorkflow,
  useUpdateWorkflow,
  useValidateWorkflow,
  useWorkflow,
  type Workflow,
  type WorkflowFields,
  type WorkflowLinkOn,
} from '@/api/workflows';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';

import { fieldFromRow, rowFromField, validateSchemaRows, type SchemaRow } from './jobInputs';
import { JobNotificationChannels } from './JobNotificationChannels';
import { InputSchemaEditor } from './PlaybookInputsEditor';
import { SavedJobSharingField } from './SavedJobFields';
import { copyName, SAVED_JOB_DESCRIPTION_MAX, SAVED_JOB_NAME_MAX, savedJobNameError } from './savedJobs';
import { WorkflowCanvas } from './WorkflowCanvas';
import { WorkflowStepPanel } from './WorkflowStepPanel';
import {
  addLink,
  addStep,
  DEFAULT_RUN_MINUTES,
  draftFromGraph,
  findingsByStep,
  graphFromDraft,
  LINK_ON_LABELS,
  localProblems,
  MAX_RUN_MINUTES,
  MAX_STEPS,
  MIN_RUN_MINUTES,
  NO_FINDINGS,
  patchStep,
  removeLink,
  removeStep,
  type GraphDraft,
  type StepDraft,
  type StepFindings,
} from './workflows';

type Mode = 'create' | 'edit' | 'copy' | 'view';

const TITLES: Record<Mode, string> = {
  create: 'New Workflow',
  edit: 'Edit Workflow',
  copy: 'Copy Workflow',
  view: 'Workflow',
};

const SCHEMA_PREFIX = 'inputs_schema.';

/** Create, edit, copy or read a workflow; mounted anew for each. */
export function WorkflowEditor({ mode, workflowId, onClose }: { mode: Mode; workflowId?: number; onClose: () => void }) {
  const sourceQuery = useWorkflow(mode === 'create' ? null : workflowId ?? null);
  // Bumped by "Load the new version" after someone else's edit, to start the form over.
  const [reloads, setReloads] = useState(0);

  if (mode !== 'create' && !sourceQuery.data) {
    return (
      <Modal isOpen onClose={onClose} title={TITLES[mode]}>
        {sourceQuery.error ? <QueryError what="workflow" query={sourceQuery} /> : <LoadingState />}
      </Modal>
    );
  }
  return (
    <WorkflowForm
      key={reloads}
      mode={mode}
      source={mode === 'create' ? null : sourceQuery.data ?? null}
      onClose={onClose}
      onReload={() => void sourceQuery.refetch().then(() => setReloads((n) => n + 1))}
    />
  );
}

function WorkflowForm({
  mode,
  source: initialSource,
  onClose,
  onReload,
}: {
  mode: Mode;
  source: Workflow | null;
  onClose: () => void;
  onReload: () => void;
}) {
  const formId = useId();
  const field = (part: string) => `${formId}-${part}`;
  const readOnly = mode === 'view';
  const isAdmin = useIsAdmin();
  const { confirm } = useDialogs();
  const savedJobsQuery = useSavedJobs(!readOnly);
  // The access group list is admin only.
  const accessGroupsQ = useAccessGroups(isAdmin && !readOnly);
  const accessGroups = isAdmin && !readOnly ? accessGroupsQ.data ?? [] : undefined;
  const validateMut = useValidateWorkflow();
  const createMut = useCreateWorkflow();
  const updateMut = useUpdateWorkflow();
  const busy = validateMut.isPending || createMut.isPending || updateMut.isPending;

  // A background refetch must not advance the version under an unsaved draft.
  const [source] = useState(initialSource);
  const [name, setName] = useState(source ? (mode === 'copy' ? copyName(source.name) : source.name) : '');
  const [description, setDescription] = useState(source?.description ?? '');
  const [exclusive, setExclusive] = useState(source?.exclusive ?? true);
  const [maxRunMinutes, setMaxRunMinutes] = useState(String(source?.max_run_minutes ?? DEFAULT_RUN_MINUTES));
  const [channelsOpen, setChannelsOpen] = useState(!!source?.notify_channel_ids?.length);
  const [channelIds, setChannelIds] = useState<Set<string> | null>(null);
  // A copy is private until its new owner shares it.
  const [visibility, setVisibility] = useState<SavedJobVisibility>(mode === 'edit' || mode === 'view' ? source?.visibility ?? 'private' : 'private');
  const [accessGroupIds, setAccessGroupIds] = useState<Set<number>>(() => new Set(mode === 'edit' ? source?.access_group_ids ?? [] : []));
  const [inputRows, setInputRows] = useState<SchemaRow[]>(() => (source?.inputs_schema ?? []).map(rowFromField));
  const [draft, setDraft] = useState<GraphDraft>(() => draftFromGraph(source?.graph));
  const [selectedId, setSelectedId] = useState<string | null>(() => draftFromGraph(source?.graph).steps[0]?.id ?? null);
  // A link being drawn: the next step picked in the drawing ends it.
  const [picking, setPicking] = useState<{ from: string; on: WorkflowLinkOn } | null>(null);
  const [linkNotice, setLinkNotice] = useState<string | null>(null);
  // What the server's check said about the steps as they were then.
  const [errors, setErrors] = useState<StepFindings>(NO_FINDINGS);
  const [warnings, setWarnings] = useState<StepFindings>(NO_FINDINGS);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [inputErrors, setInputErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [checkedOk, setCheckedOk] = useState(false);
  const [stale, setStale] = useState(false);
  const [dirty, setDirty] = useState(false);

  const local = localProblems(draft);
  const problemsOf = (id: string) => [...(local[id] ?? []), ...(errors.steps[id] ?? [])];
  const problemCounts = Object.fromEntries(draft.steps.map((s) => [s.id, problemsOf(s.id).length]).filter(([, n]) => n));
  const warningCounts = Object.fromEntries(Object.entries(warnings.steps).map(([id, list]) => [id, list.length]));
  const selected = draft.steps.find((s) => s.id === selectedId) ?? null;
  const inputNames = inputRows.map((r) => r.name.trim()).filter((n) => n && inputRows.filter((r) => r.name.trim() === n).length === 1);

  const savedJobs = savedJobsQuery.data;
  const subtitles: Record<string, string> = {};
  const declaredOutputs: Record<string, string[]> = {};
  for (const [key, job] of Object.entries(source?.saved_jobs ?? {})) {
    if (job) declaredOutputs[String(job.id)] = Object.keys(job.outputs ?? {});
    const step = job && draft.steps.find((s) => s.key === key && s.savedJobId === String(job.id));
    if (step && job) subtitles[step.id] = job.name;
  }
  for (const s of draft.steps) {
    const job = savedJobs?.find((j) => String(j.id) === s.savedJobId);
    if (job) subtitles[s.id] = `${job.name} (${job.commit ? 'commit' : 'dry run'})`;
  }

  /** A change to the steps or links: what the server said about the old ones no longer holds. */
  function change(next: GraphDraft) {
    setDraft(next);
    setDirty(true);
    setErrors(NO_FINDINGS);
    setWarnings(NO_FINDINGS);
    setCheckedOk(false);
    setSaveError(null);
  }

  function touch() {
    setDirty(true);
    setCheckedOk(false);
  }

  function handleAddStep(kind: StepDraft['kind']) {
    const added = addStep(draft, kind);
    change(added.draft);
    setSelectedId(added.id);
    setPicking(null);
    setLinkNotice(null);
  }

  function link(from: string, to: string, on: WorkflowLinkOn) {
    const result = addLink(draft, from, to, on);
    if ('refused' in result) {
      setLinkNotice(result.refused);
      return;
    }
    setLinkNotice(null);
    change(result.draft);
  }

  function pickStep(id: string) {
    if (picking && !readOnly) {
      link(picking.from, id, picking.on);
      setPicking(null);
      return;
    }
    setSelectedId(id);
    setLinkNotice(null);
  }

  async function close() {
    if (busy) return;
    if (dirty && !readOnly && !(await confirm({
      title: 'Discard changes',
      message: 'Discard your unsaved changes to this workflow?',
      confirmLabel: 'Discard',
    }))) return;
    onClose();
  }

  /** The checks made here, then the server's. Null when something is wrong; it is shown at its step. */
  async function check(): Promise<{ body: WorkflowFields; warned: boolean } | null> {
    setSaveError(null);
    setCheckedOk(false);
    const fields: Record<string, string> = {};
    const nameError = savedJobNameError(name);
    if (nameError) fields.name = nameError;
    const minutes = Number(maxRunMinutes);
    if (!/^\d+$/.test(maxRunMinutes.trim()) || minutes < MIN_RUN_MINUTES || minutes > MAX_RUN_MINUTES) {
      fields.max_run_minutes = `Enter ${MIN_RUN_MINUTES} to ${MAX_RUN_MINUTES} minutes.`;
    }
    const rowErrors = validateSchemaRows(inputRows);
    inputRows.forEach((row, i) => {
      if (row.type === 'secret') rowErrors[`${i}.type`] = 'A workflow input cannot be a secret. Keep the secret on the saved job.';
    });
    setFieldErrors(fields);
    setInputErrors(rowErrors);
    const bad = draft.steps.filter((s) => (local[s.id] ?? []).length > 0);
    if (draft.steps.length === 0) {
      setSaveError('Add at least one step.');
      return null;
    }
    if (bad.length > 0) {
      setSelectedId(bad[0].id);
      setSaveError(`Not saved. ${bad.length === 1 ? 'A step has' : `${bad.length} steps have`} a problem: see the steps marked in the drawing.`);
      return null;
    }
    if (Object.keys(fields).length > 0 || Object.keys(rowErrors).length > 0) {
      setSaveError('Not saved. See the fields marked below.');
      return null;
    }

    const graph = graphFromDraft(draft);
    const inputs_schema = inputRows.map(fieldFromRow);
    let result;
    try {
      result = await validateMut.mutateAsync({ graph, inputs_schema });
    } catch (err) {
      setSaveError(`The workflow could not be checked: ${(err as Error).message}`);
      return null;
    }
    const found = findingsByStep(draft, result.errors);
    setErrors(found);
    setWarnings(findingsByStep(draft, result.warnings));
    const schemaErrors = Object.entries(result.fields);
    setInputErrors(Object.fromEntries(
      schemaErrors.filter(([k]) => k.startsWith(SCHEMA_PREFIX)).map(([k, m]) => [k.slice(SCHEMA_PREFIX.length), m]),
    ));
    if (!result.valid) {
      const first = draft.steps.find((s) => found.steps[s.id]);
      if (first) setSelectedId(first.id);
      const other = schemaErrors.filter(([k]) => !k.startsWith(SCHEMA_PREFIX)).map(([, m]) => m);
      setSaveError(['Not saved. See the steps and fields marked below.', ...other].join(' '));
      return null;
    }
    return {
      warned: result.warnings.length > 0,
      body: {
        name: name.trim(),
        description: description.trim(),
        graph,
        inputs_schema,
        exclusive,
        max_run_minutes: minutes,
        ...(channelIds !== null && { notify_channel_ids: [...channelIds] }),
        visibility,
        access_group_ids: visibility === 'groups' ? Array.from(accessGroupIds) : [],
      },
    };
  }

  async function save() {
    const checked = await check();
    if (!checked) return;
    if (checked.warned && !(await confirm({
      title: 'Save with warnings',
      message: 'Some steps can run at the same time and change the same devices. The steps are marked in the drawing. Save the workflow anyway?',
      confirmLabel: 'Save Workflow',
    }))) return;
    try {
      if (mode === 'edit' && source) {
        await updateMut.mutateAsync({ id: source.id, body: { ...checked.body, version: source.version } });
      } else {
        await createMut.mutateAsync(mode === 'copy' && source ? { ...checked.body, from_workflow_id: source.id } : checked.body);
      }
      onClose();
    } catch (err) {
      if (err instanceof CustomDataError && err.status === 409) {
        setStale(true);
        setSaveError(err.message);
      } else if (err instanceof CustomDataError && Object.keys(err.fields).length > 0) {
        const shown = new Set(['name', 'max_run_minutes', 'notify_channel_ids', 'access_group_ids']);
        const entries = Object.entries(err.fields);
        setFieldErrors(Object.fromEntries(entries.filter(([k]) => shown.has(k))));
        const other = entries.filter(([k]) => !shown.has(k)).map(([, m]) => m);
        setSaveError(other.length > 0 ? other.join(' ') : 'Not saved. See the fields marked below.');
      } else {
        setSaveError((err as Error).message);
      }
    }
  }

  async function checkOnly() {
    const checked = await check();
    if (checked) setCheckedOk(true);
  }

  const pickingFrom = picking ? draft.steps.find((s) => s.id === picking.from) : null;

  return (
    <Modal
      isOpen
      onClose={() => void close()}
      onEscape={picking ? () => setPicking(null) : undefined}
      title={TITLES[mode]}
      size="large"
      footer={readOnly ? (
        <button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>
      ) : (
        <ModalActions
          onClose={() => void close()}
          primaryLabel={mode === 'edit' ? 'Save Changes' : 'Save Workflow'}
          primaryBusyLabel="Saving…"
          primaryBusy={busy}
          primaryDisabled={busy || stale}
          formId={formId}
        />
      )}
    >
      <ModalForm id={formId} onSubmit={() => void save()} disabled={busy || stale || readOnly}>
        {saveError && (
          <Callout
            tone="danger"
            action={stale ? <button type="button" className="btn btn-sm btn-secondary" onClick={onReload}>Load the new version</button> : undefined}
          >
            {saveError}
            {stale && ' Loading the new version discards what you changed here.'}
          </Callout>
        )}
        {checkedOk && (
          <Callout tone="success">
            No problems found{Object.keys(warnings.steps).length + warnings.general.length > 0 ? ', but see the warnings.' : '.'} The workflow is not saved yet.
          </Callout>
        )}
        {errors.general.length > 0 && (
          <Callout tone="danger"><ul style={{ margin: 0, paddingLeft: '1.1rem' }}>{errors.general.map((m, i) => <li key={i}>{m}</li>)}</ul></Callout>
        )}
        {warnings.general.length > 0 && (
          <Callout tone="warning"><ul style={{ margin: 0, paddingLeft: '1.1rem' }}>{warnings.general.map((m, i) => <li key={i}>{m}</li>)}</ul></Callout>
        )}

        <fieldset disabled={readOnly || busy} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
          <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
            <div className="form-group" style={{ flex: '1 1 14rem' }}>
              <label className="form-label" htmlFor={field('name')}>Workflow name</label>
              <input
                id={field('name')}
                className="form-input"
                value={name}
                maxLength={SAVED_JOB_NAME_MAX}
                aria-invalid={!!fieldErrors.name}
                onChange={(e) => {
                  setName(e.target.value);
                  touch();
                }}
              />
              <FieldError>{fieldErrors.name}</FieldError>
            </div>
            <div className="form-group" style={{ flex: '2 1 18rem' }}>
              <label className="form-label" htmlFor={field('description')}>Description (optional)</label>
              <input
                id={field('description')}
                className="form-input"
                value={description}
                maxLength={SAVED_JOB_DESCRIPTION_MAX}
                onChange={(e) => {
                  setDescription(e.target.value);
                  touch();
                }}
              />
            </div>
          </div>
        </fieldset>

        <h4 style={{ marginBottom: '0.5rem' }}>Steps</h4>
        {!readOnly && (
          <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
            <button type="button" className="btn btn-sm btn-secondary" disabled={busy || draft.steps.length >= MAX_STEPS} onClick={() => handleAddStep('job')}>
              + Add Job Step
            </button>
            <button type="button" className="btn btn-sm btn-secondary" disabled={busy || draft.steps.length >= MAX_STEPS} onClick={() => handleAddStep('approval')}>
              + Add Approval Step
            </button>
            <button type="button" className="btn btn-sm btn-secondary" disabled={busy} onClick={() => void checkOnly()}>
              Check Workflow
            </button>
          </div>
        )}
        {picking && (
          <Callout
            tone="info"
            action={<button type="button" className="btn btn-sm btn-secondary" onClick={() => setPicking(null)}>Cancel Link</button>}
          >
            In the drawing, choose the step that follows {pickingFrom?.name.trim() || 'this step'} {LINK_ON_LABELS[picking.on]}. Escape cancels.
          </Callout>
        )}
        <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap', alignItems: 'flex-start' }}>
          <div style={{ flex: '3 1 20rem', minWidth: 0 }}>
            <WorkflowCanvas
              draft={draft}
              selectedId={selectedId}
              pickingFor={picking?.from ?? null}
              subtitles={subtitles}
              problems={problemCounts}
              warnings={warningCounts}
              onPick={pickStep}
            />
          </div>
          <div style={{ flex: '2 1 18rem', minWidth: 0 }}>
            {selected ? (
              <WorkflowStepPanel
                key={selected.id}
                draft={draft}
                step={selected}
                readOnly={readOnly || busy}
                savedJobs={savedJobs}
                savedJobName={subtitles[selected.id]}
                inputNames={inputNames}
                declaredOutputs={declaredOutputs}
                accessGroups={accessGroups}
                problems={problemsOf(selected.id)}
                warnings={warnings.steps[selected.id] ?? []}
                linkNotice={linkNotice}
                onChange={(changes) => change(patchStep(draft, selected.id, changes))}
                onRemove={() => {
                  change(removeStep(draft, selected.id));
                  setSelectedId(draft.steps.find((s) => s.id !== selected.id)?.id ?? null);
                  setPicking(null);
                }}
                onLink={(to, on) => link(selected.id, to, on)}
                onUnlink={(to) => change(removeLink(draft, selected.id, to))}
                onPickInDrawing={(on) => {
                  setLinkNotice(null);
                  setPicking({ from: selected.id, on });
                }}
              />
            ) : (
              <div className="text-muted">
                {draft.steps.length === 0 ? 'Add a step to start.' : 'Choose a step in the drawing to see or change it.'}
              </div>
            )}
          </div>
        </div>

        <fieldset disabled={readOnly || busy} style={{ border: 0, padding: 0, margin: '1rem 0 0', minWidth: 0 }}>
          <InputSchemaEditor
            rows={inputRows}
            errors={inputErrors}
            title="Inputs asked at the start"
            help="Whoever starts the workflow fills these in. A step takes one as the value of an input its saved job leaves open. A secret cannot be asked for here."
            onChange={(rows) => {
              setInputRows(rows);
              touch();
            }}
          />

          <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
            <div className="form-group" style={{ flex: '1 1 12rem' }}>
              <label className="form-label" htmlFor={field('max-run')}>Time limit of a run (minutes)</label>
              <input
                id={field('max-run')}
                className="form-input"
                type="number"
                min={MIN_RUN_MINUTES}
                max={MAX_RUN_MINUTES}
                value={maxRunMinutes}
                aria-invalid={!!fieldErrors.max_run_minutes}
                onChange={(e) => {
                  setMaxRunMinutes(e.target.value);
                  touch();
                }}
              />
              <FieldError>{fieldErrors.max_run_minutes}</FieldError>
            </div>
            <div className="form-group" style={{ flex: '2 1 16rem', alignSelf: 'center' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
                <input
                  type="checkbox"
                  checked={exclusive}
                  onChange={(e) => {
                    setExclusive(e.target.checked);
                    touch();
                  }}
                />
                Only one run at a time
              </label>
            </div>
          </div>
          <div className="form-group">
            <details open={channelsOpen} onToggle={(e) => setChannelsOpen(e.currentTarget.open)}>
              <summary>Notification channels (optional)</summary>
              <small className="text-muted">
                Notify these channels when a run fails, is cancelled or waits for approval.
              </small>
              {channelsOpen && (
                <JobNotificationChannels
                  selected={channelIds ?? new Set(source?.notify_channel_ids ?? [])}
                  copying={mode === 'copy'}
                  onChange={(next) => {
                    setChannelIds(next);
                    setFieldErrors((prev) => ({ ...prev, notify_channel_ids: '' }));
                    touch();
                  }}
                />
              )}
            </details>
            <FieldError>{fieldErrors.notify_channel_ids}</FieldError>
          </div>
          <SavedJobSharingField
            id={field('sharing')}
            visibility={visibility}
            onVisibility={(next) => {
              setVisibility(next);
              touch();
            }}
            accessGroupIds={accessGroupIds}
            onAccessGroupIds={(next) => {
              setAccessGroupIds(next);
              touch();
            }}
            accessGroups={accessGroups}
            error={fieldErrors.access_group_ids}
          />
        </fieldset>
      </ModalForm>
    </Modal>
  );
}
