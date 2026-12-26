import { useEffect, useId, useState } from 'react';

import { ApiError, errorMessage } from '@/api/client';
import { useSaveRunbook, type Runbook } from '@/api/diagnosis';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { Modal } from '@/components/Modal';
import { ModalForm } from '@/components/ModalForm';
import { DEVICE_TYPES } from '@/lib/deviceTypes';

import { RunbookStepFields } from './RunbookStepFields';
import {
  bodyFromForm,
  emptyForm,
  errorsFromRefusal,
  formFromRunbook,
  MAX_STEPS,
  moveStep,
  newFinding,
  newStep,
  NO_ERRORS,
  type FindingDraft,
  type RunbookErrors,
  type RunbookForm,
  type StepDraft,
} from './runbooks';

const CHECK_LABEL = { display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' } as const;
const ROW = { display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'flex-end' } as const;

// Create (runbook null, started from copyOf when given), edit or view a runbook;
// mounted anew for each.
export function RunbookEditor({ runbook, copyOf, readOnly, onClose }: {
  runbook: Runbook | null;
  copyOf?: Runbook;
  readOnly: boolean;
  onClose: () => void;
}) {
  const formId = useId();
  const { confirm } = useDialogs();
  const save = useSaveRunbook();
  const [form, setForm] = useState<RunbookForm>(() => {
    if (runbook) return formFromRunbook(runbook);
    if (!copyOf) return emptyForm();
    return { ...formFromRunbook(copyOf), name: `${copyOf.name} (copy)`.slice(0, 100) };
  });
  const [errors, setErrors] = useState(NO_ERRORS);
  const [dirty, setDirty] = useState(false);
  // Counts refused saves, so each one is scrolled to once.
  const [refusals, setRefusals] = useState(0);
  const saving = save.isPending;
  const field = (key: string) => `${formId}-${key}`;

  // The form is long: bring the reason into view, at its step when it has one.
  useEffect(() => {
    if (!refusals) return;
    const form = document.getElementById(formId);
    const reason = form?.querySelector('fieldset[aria-label] [role="alert"]') ?? form?.querySelector('[role="alert"]');
    reason?.scrollIntoView?.({ block: 'center' });
  }, [refusals, formId]);

  function refuse(next: RunbookErrors) {
    setErrors(next);
    setRefusals((n) => n + 1);
  }

  function patch(changes: Partial<RunbookForm>) {
    setDirty(true);
    setForm((prev) => ({ ...prev, ...changes }));
  }

  function patchStep(stepKey: string, changes: Partial<StepDraft>) {
    patch({ steps: form.steps.map((s) => (s.key === stepKey ? { ...s, ...changes } : s)) });
    setErrors((prev) => {
      const steps = { ...prev.steps };
      delete steps[stepKey];
      return { ...prev, steps };
    });
  }

  // A refusal names steps by number, which moving or removing changes.
  function restructure(steps: StepDraft[]) {
    patch({ steps });
    setErrors(NO_ERRORS);
  }

  function patchFinding(findingKey: string, changes: Partial<FindingDraft>) {
    patch({ findings: form.findings.map((f) => (f.key === findingKey ? { ...f, ...changes } : f)) });
  }

  async function close() {
    if (saving) return;
    if (dirty && !(await confirm({
      title: 'Discard changes',
      message: 'Discard your unsaved changes to this runbook?',
      confirmLabel: 'Discard',
    }))) return;
    onClose();
  }

  function submit() {
    const built = bodyFromForm(form);
    if ('errors' in built) {
      refuse(built.errors);
      return;
    }
    setErrors(NO_ERRORS);
    save.mutate(
      { id: runbook?.id ?? null, version: runbook?.version, body: built.body },
      {
        onSuccess: onClose,
        // An ApiError's own message begins with the status; the body's does not.
        onError: (err) => {
          const reason = (err instanceof ApiError && errorMessage(err.body)) || err.message;
          refuse(errorsFromRefusal(reason, form.steps));
        },
      },
    );
  }

  const refused = form.steps.flatMap((s, i) => (errors.steps[s.key] ? [i + 1] : []));
  const extraTypes = form.device_types.filter((t) => !DEVICE_TYPES.some((d) => d.value === t));
  const types = [...DEVICE_TYPES, ...extraTypes.map((t) => ({ value: t, label: t }))];

  return (
    <Modal
      isOpen
      onClose={() => void close()}
      size="medium"
      title={readOnly ? 'Diagnosis Runbook' : runbook ? 'Edit Diagnosis Runbook' : 'Create Diagnosis Runbook'}
      footer={readOnly ? (
        <button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>
      ) : (
        <>
          <button type="button" className="btn btn-secondary" onClick={() => void close()} disabled={saving}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : runbook ? 'Save Runbook' : 'Create Runbook'}
          </button>
        </>
      )}
    >
      <ModalForm id={formId} onSubmit={submit} disabled={saving || readOnly}>
        {errors.form && <Callout tone="danger">{errors.form}</Callout>}
        {refused.length > 0 && <Callout tone="danger">Not saved. See step {refused.join(', ')} below.</Callout>}
        <fieldset disabled={readOnly || saving} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
          <div className="form-group">
            <label className="form-label" htmlFor={field('name')}>Name</label>
            <input id={field('name')} className="form-input" value={form.name} maxLength={100} onChange={(e) => patch({ name: e.target.value })} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={field('description')}>Description (optional)</label>
            <input id={field('description')} className="form-input" value={form.description} maxLength={500} onChange={(e) => patch({ description: e.target.value })} />
          </div>
          <fieldset className="form-group" style={{ border: 0, padding: 0, marginInline: 0, minWidth: 0 }}>
            <legend className="form-label">Device types</legend>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.25rem 1rem' }}>
              {types.map((t) => (
                <label key={t.value} style={CHECK_LABEL}>
                  <input
                    type="checkbox"
                    checked={form.device_types.includes(t.value)}
                    onChange={(e) => patch({
                      device_types: e.target.checked
                        ? [...form.device_types, t.value]
                        : form.device_types.filter((v) => v !== t.value),
                    })}
                  />
                  {t.label}
                </label>
              ))}
            </div>
          </fieldset>

          <div className="form-group">
            <label className="form-label" htmlFor={field('on_alerts')}>Start on alerts (optional)</label>
            <input id={field('on_alerts')} className="form-input" value={form.on_alerts} onChange={(e) => patch({ on_alerts: e.target.value })} aria-describedby={field('on_alerts-hint')} />
            <small id={field('on_alerts-hint')} className="text-muted">
              Alert rule names, metrics or alert types, separated by commas, such as host_unreachable. Runs only
              while an admin has diagnosis on new alerts turned on in Settings, under Monitoring.
            </small>
          </div>

          <h4>Findings</h4>
          <p className="text-muted">A run ends with one finding. The default one is used when the steps run out.</p>
          {form.findings.map((f, i) => (
            <div key={f.key} style={ROW}>
              <div className="form-group" style={{ flex: '1 1 10rem' }}>
                <label className="form-label" htmlFor={field(`${f.key}-code`)}>Finding {i + 1} code</label>
                <input
                  id={field(`${f.key}-code`)}
                  className="form-input"
                  value={f.code}
                  maxLength={40}
                  placeholder="interface_down"
                  onChange={(e) => patchFinding(f.key, { code: e.target.value })}
                />
              </div>
              <div className="form-group" style={{ flex: '3 1 16rem' }}>
                <label className="form-label" htmlFor={field(`${f.key}-sentence`)}>Finding {i + 1} sentence</label>
                <input
                  id={field(`${f.key}-sentence`)}
                  className="form-input"
                  value={f.sentence}
                  maxLength={300}
                  onChange={(e) => patchFinding(f.key, { sentence: e.target.value })}
                />
              </div>
              {!readOnly && (
                <div className="form-group">
                  <button
                    type="button"
                    className="btn btn-sm btn-secondary"
                    aria-label={`Remove finding ${i + 1}`}
                    onClick={() => patch({ findings: form.findings.filter((x) => x.key !== f.key) })}
                  >
                    Remove
                  </button>
                </div>
              )}
            </div>
          ))}
          {!readOnly && (
            <button type="button" className="btn btn-sm btn-secondary" onClick={() => patch({ findings: [...form.findings, newFinding()] })}>
              + Add Finding
            </button>
          )}
          <div className="form-group">
            <label className="form-label" htmlFor={field('default')}>Default finding</label>
            <select id={field('default')} className="form-select" value={form.defaultFinding} onChange={(e) => patch({ defaultFinding: e.target.value })}>
              {!form.findings.some((f) => f.key === form.defaultFinding) && <option value={form.defaultFinding}>Choose a finding</option>}
              {form.findings.map((f) => <option key={f.key} value={f.key}>{f.code || '(finding with no code)'}</option>)}
            </select>
          </div>

          <h4>Steps</h4>
          {form.steps.map((step, i) => (
            <RunbookStepFields
              key={step.key}
              form={form}
              index={i}
              idPrefix={field(step.key)}
              error={errors.steps[step.key]}
              readOnly={readOnly}
              onChange={(changes) => patchStep(step.key, changes)}
              onMove={(by) => restructure(moveStep(form.steps, i, by))}
              onRemove={() => restructure(form.steps.filter((s) => s.key !== step.key))}
            />
          ))}
          {!readOnly && (
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              disabled={form.steps.length >= MAX_STEPS}
              onClick={() => patch({ steps: [...form.steps, newStep()] })}
            >
              + Add Step
            </button>
          )}
        </fieldset>
      </ModalForm>
    </Modal>
  );
}
