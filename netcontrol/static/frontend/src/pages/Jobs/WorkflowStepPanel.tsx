import { useId, useState } from 'react';

import { useSavedJob, type SavedJob } from '@/api/savedJobs';
import type { AccessGroup } from '@/api/settings';
import type { WorkflowLinkOn } from '@/api/workflows';
import { Callout } from '@/components/Callout';
import { RunFromField } from './RunFromField';

import {
  BUILT_IN_OUTPUTS,
  LINK_ON_LABELS,
  LINK_ONS,
  MAX_NOTE,
  MAX_STEP_NAME,
  MAX_TIMEOUT_MINUTES,
  stepsBefore,
  type DraftBinding,
  type GraphDraft,
  type StepDraft,
} from './workflows';

const ROW = { display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'flex-end' } as const;
const CHECK_LABEL = { display: 'flex', alignItems: 'center', gap: '0.4rem' } as const;

const stepLabel = (s: StepDraft) => s.name.trim() || s.key || 'Unnamed step';

/** The `<option>` value of a binding: `input:<name>` or `step:<id>:<output>`. */
function bindingValue(b: DraftBinding | undefined): string {
  if (!b) return '';
  return b.from === 'input' ? `input:${b.name}` : `step:${b.step}:${b.output}`;
}

function bindingOf(value: string): DraftBinding | null {
  const [from, first, ...rest] = value.split(':');
  if (from === 'input' && first) return { from: 'input', name: first };
  if (from === 'step' && first && rest.length > 0) return { from: 'step', step: first, output: rest.join(':') };
  return null;
}

/**
 * Everything about the chosen step: its name, what it runs or who approves,
 * where its inputs come from, and the links to the steps that follow it.
 * Every control is an ordinary form control, so all of it works by keyboard.
 */
export function WorkflowStepPanel({
  draft,
  step,
  readOnly,
  savedJobs,
  savedJobName,
  inputNames,
  declaredOutputs,
  accessGroups,
  problems,
  warnings,
  linkNotice,
  onChange,
  onRemove,
  onLink,
  onUnlink,
  onPickInDrawing,
}: {
  draft: GraphDraft;
  step: StepDraft;
  readOnly: boolean;
  /** The saved jobs the user may use; undefined while they load. */
  savedJobs: SavedJob[] | undefined;
  /** The step's saved job by name, for when the list does not hold it. */
  savedJobName?: string;
  /** The names of the workflow's own inputs. */
  inputNames: string[];
  /** The outputs a saved job's task declares, by saved job id. */
  declaredOutputs: Record<string, string[]>;
  /** Undefined for someone who cannot list access groups. */
  accessGroups: AccessGroup[] | undefined;
  problems: string[];
  warnings: string[];
  /** Why the last link was refused. */
  linkNotice: string | null;
  onChange: (changes: Partial<StepDraft>) => void;
  onRemove: () => void;
  onLink: (to: string, on: WorkflowLinkOn) => void;
  onUnlink: (to: string) => void;
  onPickInDrawing: (on: WorkflowLinkOn) => void;
}) {
  const fid = useId();
  const id = (part: string) => `${fid}-${part}`;
  const [nextOn, setNextOn] = useState<WorkflowLinkOn>('success');
  const [nextTo, setNextTo] = useState('');

  const others = draft.steps.filter((s) => s.id !== step.id);
  const outgoing = draft.links.filter((l) => l.from === step.id);
  const incoming = draft.links.filter((l) => l.to === step.id);
  const before = stepsBefore(draft, step.id);
  const byId = new Map(draft.steps.map((s) => [s.id, s]));
  const name = stepLabel(step);

  return (
    <section aria-label={`Step ${name}`} className="card card-sm" style={{ minWidth: 0 }}>
      <h4 style={{ marginTop: 0, overflowWrap: 'anywhere' }}>{step.kind === 'approval' ? 'Approval step' : 'Job step'}: {name}</h4>
      {problems.length > 0 && (
        <Callout tone="danger" title="This step cannot be saved yet">
          <ul style={{ margin: 0, paddingLeft: '1.1rem' }}>{problems.map((m, i) => <li key={i}>{m}</li>)}</ul>
        </Callout>
      )}
      {warnings.length > 0 && (
        <Callout tone="warning">
          <ul style={{ margin: 0, paddingLeft: '1.1rem' }}>{warnings.map((m, i) => <li key={i}>{m}</li>)}</ul>
        </Callout>
      )}

      <fieldset disabled={readOnly} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
        <div style={ROW}>
          <div className="form-group" style={{ flex: '2 1 12rem' }}>
            <label className="form-label" htmlFor={id('name')}>Step name</label>
            <input id={id('name')} className="form-input" value={step.name} maxLength={MAX_STEP_NAME} onChange={(e) => onChange({ name: e.target.value })} />
          </div>
          <div className="form-group" style={{ flex: '1 1 9rem' }}>
            <label className="form-label" htmlFor={id('key')}>Key</label>
            <input
              id={id('key')}
              className="form-input"
              value={step.key}
              maxLength={64}
              aria-describedby={id('key-help')}
              onChange={(e) => onChange({ key: e.target.value })}
            />
          </div>
        </div>
        <div className="form-help" id={id('key-help')}>
          The key names the step in the API and in runs: letters, digits and underscores.
        </div>

        {step.kind === 'job' ? (
          <JobFields
            idPrefix={fid}
            step={step}
            readOnly={readOnly}
            savedJobs={savedJobs}
            savedJobName={savedJobName}
            inputNames={inputNames}
            before={before}
            declaredOutputs={declaredOutputs}
            onChange={onChange}
          />
        ) : (
          <>
            <div className="form-group">
              <label className="form-label" htmlFor={id('timeout')}>Time limit (minutes)</label>
              <input
                id={id('timeout')}
                className="form-input"
                type="number"
                min={1}
                max={MAX_TIMEOUT_MINUTES}
                value={step.timeoutMinutes}
                aria-describedby={id('timeout-help')}
                onChange={(e) => onChange({ timeoutMinutes: e.target.value })}
              />
              <div className="form-help" id={id('timeout-help')}>
                With no answer in this time the step ends as failed, and its &quot;on failure&quot; links are followed.
              </div>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={id('note')}>Note for the approver (optional)</label>
              <textarea id={id('note')} className="form-input" rows={2} maxLength={MAX_NOTE} value={step.note} onChange={(e) => onChange({ note: e.target.value })} />
            </div>
            <fieldset className="form-group" style={{ border: 0, padding: 0, marginInline: 0, minWidth: 0 }}>
              <legend className="form-label">Who may approve</legend>
              {accessGroups === undefined ? (
                <div className="text-muted">
                  {step.accessGroupIds.length === 0
                    ? 'Anyone who may approve jobs, except the person who started the run. Only an admin can limit it to access groups.'
                    : `Members of ${step.accessGroupIds.length} access group${step.accessGroupIds.length === 1 ? '' : 's'}. Only an admin can change the groups.`}
                </div>
              ) : (
                <>
                  <div className="form-help">Tick none to let anyone who may approve jobs decide. The person who started the run never can.</div>
                  {accessGroups.map((g) => (
                    <label key={g.id} style={CHECK_LABEL}>
                      <input
                        type="checkbox"
                        checked={step.accessGroupIds.includes(g.id)}
                        onChange={(e) => onChange({
                          accessGroupIds: e.target.checked
                            ? [...step.accessGroupIds, g.id]
                            : step.accessGroupIds.filter((x) => x !== g.id),
                        })}
                      />
                      {g.name}
                    </label>
                  ))}
                  {step.accessGroupIds.filter((g) => !accessGroups.some((a) => a.id === g)).map((g) => (
                    <label key={g} style={CHECK_LABEL}>
                      <input type="checkbox" checked onChange={() => onChange({ accessGroupIds: step.accessGroupIds.filter((x) => x !== g) })} />
                      Deleted access group {g}
                    </label>
                  ))}
                </>
              )}
            </fieldset>
          </>
        )}

        <h4 style={{ marginBottom: '0.25rem' }}>What follows this step</h4>
        {outgoing.length === 0 && <div className="text-muted">Nothing follows it yet.</div>}
        {outgoing.map((l) => {
          const target = byId.get(l.to);
          const targetName = target ? stepLabel(target) : l.to;
          return (
            <div key={l.to} style={{ ...ROW, alignItems: 'center', marginBottom: '0.35rem' }}>
              <select
                className="form-select"
                style={{ width: 'auto' }}
                aria-label={`When ${targetName} follows`}
                value={l.on}
                onChange={(e) => onLink(l.to, e.target.value as WorkflowLinkOn)}
              >
                {LINK_ONS.map((on) => <option key={on} value={on}>{LINK_ON_LABELS[on]}</option>)}
              </select>
              <span style={{ flex: '1 1 6rem', minWidth: 0, overflowWrap: 'anywhere' }}>then {targetName}</span>
              {!readOnly && (
                <button type="button" className="btn btn-sm btn-secondary" aria-label={`Remove the link to ${targetName}`} onClick={() => onUnlink(l.to)}>
                  Remove
                </button>
              )}
            </div>
          );
        })}
        {!readOnly && (
          <>
            <div style={ROW}>
              <div className="form-group" style={{ flex: '1 1 7rem' }}>
                <label className="form-label" htmlFor={id('next-on')}>When</label>
                <select id={id('next-on')} className="form-select" value={nextOn} onChange={(e) => setNextOn(e.target.value as WorkflowLinkOn)}>
                  {LINK_ONS.map((on) => <option key={on} value={on}>{LINK_ON_LABELS[on]}</option>)}
                </select>
              </div>
              <div className="form-group" style={{ flex: '2 1 9rem' }}>
                <label className="form-label" htmlFor={id('next-to')}>Next step</label>
                <select id={id('next-to')} className="form-select" value={nextTo} onChange={(e) => setNextTo(e.target.value)}>
                  <option value="">Choose a step</option>
                  {others.map((s) => <option key={s.id} value={s.id}>{stepLabel(s)}</option>)}
                </select>
              </div>
              <div className="form-group" style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={() => {
                    onLink(nextTo, nextOn);
                    setNextTo('');
                  }}
                >
                  Add Link
                </button>
                <button type="button" className="btn btn-sm btn-secondary" disabled={others.length === 0} onClick={() => onPickInDrawing(nextOn)}>
                  Pick in Drawing
                </button>
              </div>
            </div>
            {linkNotice && <Callout tone="danger" title="Link not added">{linkNotice}</Callout>}
          </>
        )}

        <h4 style={{ marginBottom: '0.25rem' }}>When this step runs</h4>
        {incoming.length === 0 ? (
          <div className="text-muted">When the run starts: no step comes before it.</div>
        ) : (
          <>
            <ul style={{ margin: '0 0 0.5rem', paddingLeft: '1.1rem', overflowWrap: 'anywhere' }}>
              {incoming.map((l) => (
                <li key={l.from}>After {byId.get(l.from) ? stepLabel(byId.get(l.from)!) : l.from}, {LINK_ON_LABELS[l.on]}</li>
              ))}
            </ul>
            {incoming.length > 1 && (
              <div className="form-group">
                <label className="form-label" htmlFor={id('needs')}>It runs when</label>
                <select id={id('needs')} className="form-select" value={step.needs} onChange={(e) => onChange({ needs: e.target.value === 'all' ? 'all' : 'any' })}>
                  <option value="any">at least one of these links is followed</option>
                  <option value="all">every one of these links is followed</option>
                </select>
                <div className="form-help">Either way it waits until every step before it has ended.</div>
              </div>
            )}
          </>
        )}

        {!readOnly && (
          <button type="button" className="btn btn-sm btn-danger" style={{ marginTop: '0.75rem' }} onClick={onRemove}>
            Remove Step
          </button>
        )}
      </fieldset>
    </section>
  );
}

function JobFields({
  idPrefix,
  step,
  readOnly,
  savedJobs,
  savedJobName,
  inputNames,
  before,
  declaredOutputs,
  onChange,
}: {
  idPrefix: string;
  step: StepDraft;
  readOnly: boolean;
  savedJobs: SavedJob[] | undefined;
  savedJobName: string | undefined;
  inputNames: string[];
  before: StepDraft[];
  declaredOutputs: Record<string, string[]>;
  onChange: (changes: Partial<StepDraft>) => void;
}) {
  const id = (part: string) => `${idPrefix}-${part}`;
  const savedJobId = step.savedJobId ? Number(step.savedJobId) : null;
  // Someone who only reads the workflow may not be able to read its saved jobs.
  const detail = useSavedJob(readOnly ? null : savedJobId);
  const listed = savedJobs?.some((j) => String(j.id) === step.savedJobId) ?? false;

  // The inputs its saved job lets a launcher change; a secret is never passed between steps.
  const schema = detail.data?.input_schema ?? [];
  const open = (detail.data?.prompt?.inputs ?? []).filter((n) => schema.some((f) => f.name === n && f.type !== 'secret'));
  const rows = [...open, ...Object.keys(step.inputs).filter((n) => !open.includes(n))];
  const jobBefore = before.filter((s) => s.kind === 'job');

  function bind(name: string, value: string) {
    const inputs = { ...step.inputs };
    const binding = bindingOf(value);
    if (binding) inputs[name] = binding;
    else delete inputs[name];
    onChange({ inputs });
  }

  return (
    <>
      <div className="form-group">
        <label className="form-label" htmlFor={id('job')}>Saved job</label>
        <select
          id={id('job')}
          className="form-select"
          value={step.savedJobId}
          // Another saved job has other inputs: its values start over.
          onChange={(e) => onChange({ savedJobId: e.target.value, inputs: {}, runFrom: undefined })}
        >
          <option value="">Choose a saved job</option>
          {step.savedJobId && !listed && (
            <option value={step.savedJobId}>{savedJobName || 'A saved job that is gone or not shared with you'}</option>
          )}
          {(savedJobs ?? []).map((j) => (
            <option key={j.id} value={j.id}>{j.name} ({j.commit ? 'commit' : 'dry run'})</option>
          ))}
        </select>
        <div className="form-help">
          The step runs this saved job as it is stored: its task, its devices and its mode. It runs as the person who starts the workflow.
        </div>
      </div>

      {(detail.data?.supports_sites || step.runFrom) && <>
        <label>
          <input type="checkbox" checked={step.runFrom != null}
            onChange={(e) => onChange({ runFrom: e.target.checked ? detail.data?.run_from ?? 'auto' : undefined })} />
          {' '}Override saved destination for this step
        </label>
        {step.runFrom ? <RunFromField value={step.runFrom} onChange={(runFrom) => onChange({ runFrom })} /> :
          <div className="form-help">Run from: {detail.data?.run_from ?? 'central'} (saved job)</div>}
      </>}
      {savedJobId != null && rows.length > 0 && (
        <fieldset className="form-group" style={{ border: 0, padding: 0, marginInline: 0, minWidth: 0 }}>
          <legend className="form-label">Inputs</legend>
          <div className="form-help">Each input the saved job leaves open can take a value from the workflow or from a step that ran before.</div>
          {rows.map((name) => {
            const field = schema.find((f) => f.name === name);
            const value = bindingValue(step.inputs[name]);
            const offered = new Set<string>(['']);
            inputNames.forEach((n) => offered.add(`input:${n}`));
            before.forEach((s) => [...BUILT_IN_OUTPUTS[s.kind], ...(declaredOutputs[s.savedJobId] ?? [])].forEach((o) => offered.add(`step:${s.id}:${o}`)));
            return (
              <div className="form-group" key={name}>
                <label className="form-label" htmlFor={id(`in-${name}`)}>{field?.label || name}</label>
                <select id={id(`in-${name}`)} className="form-select" value={value} onChange={(e) => bind(name, e.target.value)}>
                  <option value="">The value stored on the saved job</option>
                  {!offered.has(value) && <option value={value}>A source that is no longer there</option>}
                  {inputNames.length > 0 && (
                    <optgroup label="Workflow inputs">
                      {inputNames.map((n) => <option key={n} value={`input:${n}`}>Workflow input {n}</option>)}
                    </optgroup>
                  )}
                  {before.map((s) => (
                    <optgroup key={s.id} label={`Step ${stepLabel(s)}`}>
                      {[...BUILT_IN_OUTPUTS[s.kind], ...(declaredOutputs[s.savedJobId] ?? [])].map((o) => (
                        <option key={o} value={`step:${s.id}:${o}`}>{stepLabel(s)}: {o}</option>
                      ))}
                    </optgroup>
                  ))}
                </select>
                {!open.includes(name) && detail.data && (
                  <div className="form-help">The saved job does not let this input be changed at launch. Choose the stored value.</div>
                )}
              </div>
            );
          })}
        </fieldset>
      )}

      <div className="form-group">
        <label className="form-label" htmlFor={id('devices')}>Devices</label>
        <select
          id={id('devices')}
          className="form-select"
          value={step.devices ? `${step.devices.list}:${step.devices.step}` : ''}
          onChange={(e) => {
            const [list, from] = e.target.value.split(':');
            onChange({ devices: from ? { step: from, list: list === 'failed' ? 'failed' : 'ok' } : null });
          }}
        >
          <option value="">All devices of the saved job</option>
          {step.devices && !jobBefore.some((s) => s.id === step.devices!.step) && (
            <option value={`${step.devices.list}:${step.devices.step}`}>A step that no longer comes before</option>
          )}
          {jobBefore.map((s) => (
            <optgroup key={s.id} label={`Step ${stepLabel(s)}`}>
              <option value={`ok:${s.id}`}>Only those {stepLabel(s)} finished on</option>
              <option value={`failed:${s.id}`}>Only those {stepLabel(s)} failed on</option>
            </optgroup>
          ))}
        </select>
      </div>

      <label style={{ ...CHECK_LABEL, marginBottom: '0.5rem' }}>
        <input type="checkbox" checked={step.partialOk} disabled={readOnly} onChange={(e) => onChange({ partialOk: e.target.checked })} />
        Count a job that reached only some devices as a success
      </label>
    </>
  );
}
