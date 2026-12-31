import { useId, useState } from 'react';

import { CustomDataError } from '@/api/customData';
import {
  useCreateJobSchedule,
  usePreviewJobSchedule,
  useScheduleChannels,
  useUpdateJobSchedule,
  type JobSchedule,
  type SchedulePreview,
  type ScheduleFieldsBody,
  type ScheduleRuleKind,
} from '@/api/jobSchedules';
import { useJobCredentials } from '@/api/jobs';
import { useSavedJobs } from '@/api/savedJobs';
import { useWorkflows } from '@/api/workflows';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { timeZoneOptions } from '@/lib/organization';

import { SAVED_JOB_NAME_MAX, savedJobNameError } from './savedJobs';
import {
  RULE_KIND_LABELS,
  RULE_KINDS,
  WEEKDAYS,
  ruleErrors,
  rulePayload,
  ruleStateOf,
  scheduleRefusal,
  startText,
  startsWorkflow,
  type RuleState,
} from './schedules';

interface Props {
  /** The schedule to edit; left out to make a new one. */
  schedule?: JobSchedule;
  onClose: () => void;
}

// The fields this dialog shows a message under. `kind` and the rule keys are the rule's.
const SHOWN = new Set([
  'name',
  'saved_job_id',
  'credential_id',
  'time_zone',
  'kind',
  'date',
  'time',
  'minute',
  'weekdays',
  'day',
  'expression',
  'confirm_commit',
  'notify_channel_ids',
]);

function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

/**
 * Create or edit a schedule: the saved job or the workflow it runs, one of the user's own
 * credentials, the time zone and when it repeats, and who hears how a run
 * ended. The server makes every launch check again on save, so what it
 * refuses is shown under the field it names. Mount it only while open.
 */
export function ScheduleFormModal({ schedule, onClose }: Props) {
  const formId = useId();
  const editing = schedule != null;
  const savedJobsQ = useSavedJobs();
  const workflowsQ = useWorkflows();
  const credentialsQ = useJobCredentials();
  const channelsQ = useScheduleChannels();
  const createMut = useCreateJobSchedule();
  const updateMut = useUpdateJobSchedule();
  const previewMut = usePreviewJobSchedule();
  const saving = createMut.isPending || updateMut.isPending;

  const [name, setName] = useState(schedule?.name ?? '');
  // What it starts: a saved job's id, or `w:` and a workflow's id.
  const [savedJobId, setSavedJobId] = useState(schedule?.saved_job_id != null ? String(schedule.saved_job_id) : '');
  // null: not chosen here yet, so the schedule's own or the saved job's remembered one is offered.
  const [credentialChoice, setCredentialChoice] = useState<string | null>(null);
  const [timeZone, setTimeZone] = useState(schedule?.time_zone ?? browserTimeZone());
  const [rule, setRule] = useState<RuleState>(() => ruleStateOf(schedule?.rule));
  const [confirmCommit, setConfirmCommit] = useState(false);
  // Set when the server says it commits and this dialog could not tell (a step the user cannot see).
  const [mustConfirm, setMustConfirm] = useState(false);
  const [channelIds, setChannelIds] = useState<Set<string>>(() => new Set(schedule?.notify_channel_ids ?? []));
  const [notifyOnSuccess, setNotifyOnSuccess] = useState(schedule?.notify_on_success ?? false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [preview, setPreview] = useState<SchedulePreview | null>(null);

  const savedJobs = savedJobsQ.data ?? [];
  const savedJob = savedJobs.find((j) => String(j.id) === savedJobId);
  const workflows = workflowsQ.data ?? [];
  const forWorkflow = schedule ? startsWorkflow(schedule) : savedJobId.startsWith('w:');
  const workflow = workflows.find((w) => (schedule ? w.id === schedule.workflow_id : `w:${w.id}` === savedJobId));
  // A workflow commits when a step's saved job does; a step the user cannot see is left to the server.
  const workflowCommits = workflow ? Object.values(workflow.saved_jobs ?? {}).some((j) => j?.commit) : undefined;
  const commits = mustConfirm || ((forWorkflow ? workflowCommits : savedJob?.commit) ?? schedule?.commit ?? false);
  const remembered = schedule?.credential?.id ?? savedJob?.my_credential?.id;
  const credentialId = credentialChoice ?? (remembered != null ? String(remembered) : '');
  const channels = channelsQ.data ?? [];
  // A channel the schedule names that was removed since: shown so it can be unticked.
  const goneChannels = Array.from(channelIds).filter((id) => !channels.some((c) => c.id === id));

  function clear(...keys: string[]) {
    setErrors((prev) => {
      const next = { ...prev };
      for (const key of keys) delete next[key];
      return next;
    });
  }

  function changeRule(patch: Partial<RuleState>) {
    setRule((prev) => ({ ...prev, ...patch }));
    setPreview(null);
    clear('kind', ...Object.keys(patch));
  }

  function refused(err: unknown) {
    if (err instanceof CustomDataError && Object.keys(err.fields).length > 0) {
      const entries = Object.entries(err.fields);
      if ('confirm_commit' in err.fields) setMustConfirm(true);
      setErrors(Object.fromEntries(entries.filter(([k]) => SHOWN.has(k))));
      // Anything else is a field of the saved job, which this dialog cannot change.
      const other = entries.filter(([k]) => !SHOWN.has(k)).map(([, m]) => m);
      setSaveError(other.length > 0 ? `${err.message} ${other.join(' ')}` : null);
    } else {
      setSaveError((err as Error).message);
    }
  }

  function showNextStarts() {
    setSaveError(null);
    const found = ruleErrors(rule);
    if (!timeZone.trim()) found.time_zone = 'Choose a time zone, such as America/New_York or UTC';
    setErrors((prev) => ({ ...prev, ...found }));
    if (Object.keys(found).length > 0) return;
    previewMut.mutate(
      { time_zone: timeZone.trim(), rule: rulePayload(rule) },
      { onSuccess: (r) => setPreview(r), onError: refused },
    );
  }

  function save() {
    setSaveError(null);
    const found: Record<string, string> = ruleErrors(rule);
    const nameErr = savedJobNameError(name);
    if (nameErr) found.name = nameErr;
    if (!editing && !savedJob && !workflow) found.saved_job_id = 'Choose a saved job or a workflow';
    if (!credentialId) found.credential_id = 'Choose one of your credentials';
    if (!timeZone.trim()) found.time_zone = 'Choose a time zone, such as America/New_York or UTC';
    if (commits && !confirmCommit) found.confirm_commit = 'Tick this to let the schedule commit changes to devices';
    setErrors(found);
    if (Object.keys(found).length > 0) return;

    const body: ScheduleFieldsBody = {
      name: name.trim(),
      // The saved job or workflow as it is now: saving reviews it.
      ...(forWorkflow
        ? { workflow_version: workflow?.version ?? schedule?.workflow_version ?? 0 }
        : { saved_job_version: savedJob?.version ?? schedule?.saved_job_version ?? 0 }),
      credential_id: Number(credentialId),
      time_zone: timeZone.trim(),
      rule: rulePayload(rule),
      confirm_commit: commits && confirmCommit,
      notify_channel_ids: Array.from(channelIds),
      notify_on_success: notifyOnSuccess,
    };
    const done = { onSuccess: onClose, onError: refused };
    if (schedule) updateMut.mutate({ id: schedule.id, body: { ...body, revision: schedule.revision } }, done);
    else if (workflow) createMut.mutate({ ...body, workflow_id: workflow.id }, done);
    else createMut.mutate({ ...body, saved_job_id: Number(savedJobId) }, done);
  }

  const timed = rule.kind !== 'hourly' && rule.kind !== 'cron';

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={editing ? `Edit schedule ${schedule.name}` : 'New schedule'}
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={editing ? 'Save Schedule' : 'Create Schedule'}
          primaryBusyLabel="Saving…"
          primaryBusy={saving}
          primaryDisabled={saving}
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={save} disabled={saving}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        {editing && schedule.needs_review && (
          <Callout tone="warning">
            {forWorkflow
              ? 'Its workflow was changed after this schedule was reviewed. Saving reviews the workflow as it is now.'
              : 'Its saved job was changed after this schedule was reviewed. Saving reviews the saved job as it is now.'}
          </Callout>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={name}
            maxLength={SAVED_JOB_NAME_MAX}
            onChange={(e) => { setName(e.target.value); clear('name'); }}
            aria-invalid={!!errors.name}
          />
          <FieldError>{errors.name}</FieldError>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-saved-job`}>
            {editing ? (forWorkflow ? 'Workflow' : 'Saved job') : 'Saved job or workflow'}
          </label>
          {editing ? (
            <input
              id={`${formId}-saved-job`}
              className="form-input"
              value={forWorkflow ? schedule.workflow_name ?? '' : schedule.saved_job_name}
              readOnly
            />
          ) : (
            <select
              id={`${formId}-saved-job`}
              className="form-select"
              value={savedJobId}
              onChange={(e) => {
                setSavedJobId(e.target.value);
                setCredentialChoice(null);
                setConfirmCommit(false);
                setMustConfirm(false);
                clear('saved_job_id', 'confirm_commit');
              }}
              aria-invalid={!!errors.saved_job_id}
            >
              <option value="">Choose a saved job or a workflow</option>
              {savedJobs
                .slice()
                .sort((a, b) => a.name.localeCompare(b.name))
                .map((j) => {
                  const why = scheduleRefusal(j);
                  return (
                    <option key={j.id} value={j.id} disabled={why != null} title={why ?? undefined}>
                      {j.name} ({j.commit ? 'commit' : 'dry run'}){why ? ' - cannot be scheduled' : ''}
                    </option>
                  );
                })}
              {workflows.length > 0 && (
                <optgroup label="Workflows">
                  {workflows
                    .slice()
                    .sort((a, b) => a.name.localeCompare(b.name))
                    .map((w) => (
                      <option
                        key={w.id}
                        value={`w:${w.id}`}
                        disabled={!w.can_start}
                        title={w.can_start ? undefined : 'You cannot start this workflow as it is'}
                      >
                        {w.name}{w.can_start ? '' : ' - cannot be scheduled'}
                      </option>
                    ))}
                </optgroup>
              )}
            </select>
          )}
          <FieldError>{errors.saved_job_id}</FieldError>
          <small className="text-muted">
            The schedule runs it as you, also when you are not signed in. A saved job that asks for a field at launch or
            runs on ad-hoc addresses cannot be scheduled: copy it to one that fixes them. A workflow runs every step
            with the credential chosen here and cannot ask for an input at its start.
          </small>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-credential`}>Credential</label>
          <select
            id={`${formId}-credential`}
            className="form-select"
            value={credentialId}
            onChange={(e) => { setCredentialChoice(e.target.value); clear('credential_id'); }}
            aria-invalid={!!errors.credential_id}
          >
            <option value="">Choose one of your credentials</option>
            {(credentialsQ.data ?? []).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
          <FieldError>{errors.credential_id}</FieldError>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-zone`}>Time zone</label>
          <input
            id={`${formId}-zone`}
            className="form-input"
            list={`${formId}-zones`}
            value={timeZone}
            placeholder="America/New_York"
            onChange={(e) => { setTimeZone(e.target.value); setPreview(null); clear('time_zone'); }}
            aria-invalid={!!errors.time_zone}
          />
          <datalist id={`${formId}-zones`}>
            <option value="UTC" />
            {timeZoneOptions().map((zone) => <option key={zone} value={zone} />)}
          </datalist>
          <FieldError>{errors.time_zone}</FieldError>
          <small className="text-muted">The times below are clock times in this zone.</small>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-kind`}>Repeats</label>
          <select
            id={`${formId}-kind`}
            className="form-select"
            value={rule.kind}
            onChange={(e) => changeRule({ kind: e.target.value as ScheduleRuleKind })}
            aria-invalid={!!errors.kind}
          >
            {RULE_KINDS.map((kind) => <option key={kind} value={kind}>{RULE_KIND_LABELS[kind]}</option>)}
          </select>
          <FieldError>{errors.kind}</FieldError>
        </div>

        {rule.kind === 'once' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-date`}>Date</label>
            <input
              id={`${formId}-date`}
              type="date"
              className="form-input"
              value={rule.date}
              onChange={(e) => changeRule({ date: e.target.value })}
              aria-invalid={!!errors.date}
            />
            <FieldError>{errors.date}</FieldError>
          </div>
        )}

        {rule.kind === 'weekly' && (
          <fieldset className="form-group" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="form-label">Weekdays</legend>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.25rem 1rem' }}>
              {WEEKDAYS.map((day, index) => (
                <label key={day} style={{ display: 'inline-flex', alignItems: 'center', gap: '0.35rem' }}>
                  <input
                    type="checkbox"
                    checked={rule.weekdays.has(index)}
                    onChange={(e) => {
                      const next = new Set(rule.weekdays);
                      if (e.target.checked) next.add(index);
                      else next.delete(index);
                      changeRule({ weekdays: next });
                    }}
                  />
                  {day}
                </label>
              ))}
            </div>
            <FieldError>{errors.weekdays}</FieldError>
          </fieldset>
        )}

        {rule.kind === 'monthly' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-day`}>Day of the month</label>
            <input
              id={`${formId}-day`}
              type="number"
              min={1}
              max={31}
              className="form-input"
              value={rule.day}
              onChange={(e) => changeRule({ day: e.target.value })}
              aria-invalid={!!errors.day}
            />
            <FieldError>{errors.day}</FieldError>
            <small className="text-muted">A month without that day is skipped.</small>
          </div>
        )}

        {rule.kind === 'hourly' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-minute`}>Minute of the hour</label>
            <input
              id={`${formId}-minute`}
              type="number"
              min={0}
              max={59}
              className="form-input"
              value={rule.minute}
              onChange={(e) => changeRule({ minute: e.target.value })}
              aria-invalid={!!errors.minute}
            />
            <FieldError>{errors.minute}</FieldError>
          </div>
        )}

        {rule.kind === 'cron' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-expression`}>Cron expression</label>
            <input
              id={`${formId}-expression`}
              className="form-input"
              value={rule.expression}
              placeholder="30 6 * * 1-5"
              onChange={(e) => changeRule({ expression: e.target.value })}
              aria-invalid={!!errors.expression}
            />
            <FieldError>{errors.expression}</FieldError>
            <small className="text-muted">Five fields: minute, hour, day of month, month, weekday.</small>
          </div>
        )}

        {timed && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-time`}>Time</label>
            <input
              id={`${formId}-time`}
              type="time"
              className="form-input"
              value={rule.time}
              onChange={(e) => changeRule({ time: e.target.value })}
              aria-invalid={!!errors.time}
            />
            <FieldError>{errors.time}</FieldError>
          </div>
        )}

        <div className="form-group">
          <button type="button" className="btn btn-sm btn-secondary" disabled={previewMut.isPending} onClick={showNextStarts}>
            Show Next Starts
          </button>
          {preview && (
            <div style={{ marginTop: '0.5rem', fontSize: '0.85rem' }} aria-live="polite">
              {preview.next_runs.length === 0 ? (
                <span className="text-muted">This schedule would not run.</span>
              ) : (
                <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
                  {preview.next_runs.map((run) => (
                    <li key={run.utc}>
                      {startText(run)}
                      {run.note && <span className="text-muted"> - {run.note}</span>}
                    </li>
                  ))}
                </ul>
              )}
              {preview.skipped.map((s) => (
                <div key={s.local} className="text-muted">{s.local.replace('T', ' ')}: {s.reason}</div>
              ))}
            </div>
          )}
        </div>

        {commits && (
          <div className="form-group">
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <input
                type="checkbox"
                checked={confirmCommit}
                onChange={(e) => { setConfirmCommit(e.target.checked); clear('confirm_commit'); }}
              />
              This schedule may commit changes to devices
            </label>
            <FieldError>{errors.confirm_commit}</FieldError>
            <small className="text-muted">
              Its saved job is not a dry run: every start makes changes on the devices, with nobody watching.
            </small>
          </div>
        )}

        <fieldset className="form-group" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="form-label">Tell these notification channels (optional)</legend>
          {channels.length === 0 && goneChannels.length === 0 ? (
            <small className="text-muted">
              {channelsQ.isPending ? 'Loading notification channels…' : 'No notification channel is set up. An admin adds them under Settings.'}
            </small>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
              {[...channels, ...goneChannels.map((id) => ({ id, name: `Removed channel ${id}`, type: '', enabled: false }))].map((c) => (
                <label key={c.id} style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <input
                    type="checkbox"
                    checked={channelIds.has(c.id)}
                    onChange={(e) => {
                      const next = new Set(channelIds);
                      if (e.target.checked) next.add(c.id);
                      else next.delete(c.id);
                      setChannelIds(next);
                      clear('notify_channel_ids');
                    }}
                  />
                  {c.name}
                  {c.type && <span className="text-muted">({c.type})</span>}
                  {!c.enabled && <span className="text-muted">gets no notice</span>}
                </label>
              ))}
            </div>
          )}
          <FieldError>{errors.notify_channel_ids}</FieldError>
          <small className="text-muted">
            They hear when a run fails, ends partly done, is cancelled or could not start.
          </small>
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginTop: '0.35rem' }}>
            <input
              type="checkbox"
              checked={notifyOnSuccess}
              disabled={channelIds.size === 0}
              onChange={(e) => setNotifyOnSuccess(e.target.checked)}
            />
            Also tell them when a run succeeds
          </label>
        </fieldset>
      </ModalForm>
    </Modal>
  );
}
