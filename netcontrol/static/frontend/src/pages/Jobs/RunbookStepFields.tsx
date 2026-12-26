import type { ReactNode } from 'react';

import { Callout } from '@/components/Callout';
import { CHECK_OPERATORS, CHECK_PROTOCOLS, CHECK_READS, isYesOrNo } from '@/pages/Monitoring/runningChecks';

import { OUTCOMES, POLL_METRICS, SHOW_TOPICS, STEP_KINDS, targetOptions, type RunbookForm, type StepDraft } from './runbooks';

const ROW = { display: 'flex', gap: '0.5rem', flexWrap: 'wrap' } as const;

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="form-group" style={{ flex: '1 1 12rem' }}>
      <label className="form-label" htmlFor={id}>{label}</label>
      {children}
      {hint && <div className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.2rem' }}>{hint}</div>}
    </div>
  );
}

/** One step of a runbook draft: what it reads, and where each result leads. */
export function RunbookStepFields({ form, index, idPrefix, error, readOnly, onChange, onMove, onRemove }: {
  form: RunbookForm;
  index: number;
  idPrefix: string;
  error?: string;
  readOnly: boolean;
  onChange: (changes: Partial<StepDraft>) => void;
  onMove: (by: -1 | 1) => void;
  onRemove: () => void;
}) {
  const step = form.steps[index];
  const n = index + 1;
  const id = (name: string) => `${idPrefix}-${name}`;

  function select(
    name: keyof StepDraft,
    label: string,
    options: readonly { value: string; label: string }[],
    value = String(step[name]),
  ) {
    return (
      <Field id={id(name)} label={label}>
        <select id={id(name)} className="form-select" value={value} onChange={(e) => onChange({ [name]: e.target.value })}>
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      </Field>
    );
  }

  function input(
    name: 'label' | 'command' | 'pattern' | 'virtual_ip' | 'prefix' | 'vrf' | 'next_hop' | 'expected',
    label: string,
    maxLength: number,
    hint?: string,
  ) {
    return (
      <Field id={id(name)} label={label} hint={hint}>
        <input id={id(name)} className="form-input" value={step[name]} maxLength={maxLength} onChange={(e) => onChange({ [name]: e.target.value })} />
      </Field>
    );
  }

  const comparison = (
    <div style={ROW}>
      {select('operator', 'Passes when', CHECK_OPERATORS)}
      {input('expected', 'Value', 20)}
    </div>
  );

  return (
    <fieldset
      aria-label={`Step ${n}`}
      style={{
        border: `1px solid var(${error ? '--danger' : '--border'})`,
        borderRadius: '0.5rem',
        padding: '0.75rem',
        marginBottom: '0.75rem',
        minWidth: 0,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
        <strong style={{ marginRight: 'auto' }}>Step {n}</strong>
        {!readOnly && (
          <>
            <button type="button" className="btn btn-sm btn-secondary" disabled={index === 0} onClick={() => onMove(-1)} aria-label={`Move step ${n} up`}>Up</button>
            <button type="button" className="btn btn-sm btn-secondary" disabled={index === form.steps.length - 1} onClick={() => onMove(1)} aria-label={`Move step ${n} down`}>Down</button>
            <button type="button" className="btn btn-sm btn-secondary" onClick={onRemove} aria-label={`Remove step ${n}`}>Remove</button>
          </>
        )}
      </div>
      {error && <Callout tone="danger">{error}</Callout>}
      <div style={ROW}>
        {input('label', 'Label', 100)}
        {select('kind', 'What it does', STEP_KINDS)}
      </div>

      {step.kind === 'show' && (
        <>
          <fieldset style={{ border: 0, padding: 0, margin: '0 0 0.5rem' }}>
            <legend className="form-label">Read by topic, with each device type&apos;s own commands</legend>
            <div style={{ ...ROW, gap: '0.25rem 1rem' }}>
              {SHOW_TOPICS.map((t) => (
                <label key={t.value} style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
                  <input
                    type="checkbox"
                    checked={step.topics.includes(t.value)}
                    onChange={(e) => onChange({
                      topics: e.target.checked ? [...step.topics, t.value] : step.topics.filter((v) => v !== t.value),
                    })}
                  />
                  {t.label}
                </label>
              ))}
            </div>
          </fieldset>
          <Field id={id('commands')} label="Show commands" hint="One per line, each on the allow list of a chosen device type. At most 5 per step, counting those of the topics">
            <textarea id={id('commands')} className="form-input" rows={3} value={step.commands} onChange={(e) => onChange({ commands: e.target.value })} />
          </Field>
        </>
      )}
      {step.kind === 'check' && (
        <>
          {select('read', 'What to read', CHECK_READS.filter((r) => r.value !== 'metric'))}
          {step.read === 'neighbors' && select('protocol', 'Protocol', CHECK_PROTOCOLS)}
          {step.read === 'gateway' && input('virtual_ip', 'Virtual address (optional)', 64)}
          {step.read === 'route' && (
            <div style={ROW}>
              {input('prefix', 'Prefix', 64, 'Such as 198.51.100.0/24, or default')}
              {input('next_hop', 'Next hop (optional)', 64)}
              {input('vrf', 'VRF (optional)', 64)}
            </div>
          )}
          {step.read === 'command' && (
            <>
              <div style={ROW}>
                {input('command', 'Show command', 200)}
                {input('pattern', 'Count the lines with', 200)}
              </div>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.75rem' }}>
                <input type="checkbox" checked={step.regex} onChange={(e) => onChange({ regex: e.target.checked })} />
                Regular expression
              </label>
            </>
          )}
          {isYesOrNo(step.read, step.virtual_ip)
            ? select('expected', 'Passes when', [
              { value: '1', label: step.read === 'route' ? 'In the route table' : 'Active here' },
              { value: '0', label: step.read === 'route' ? 'Not in the route table' : 'Not active here' },
            ], Number(step.expected) === 0 ? '0' : '1')
            : comparison}
        </>
      )}
      {step.kind === 'poll' && (
        <>
          {select('metric', 'Polled value', POLL_METRICS)}
          {comparison}
        </>
      )}
      {step.kind === 'ping' && select('target', 'Address', [
        { value: 'device', label: 'The device' },
        { value: 'silent_hop', label: 'The first silent hop of the path test' },
      ])}
      {step.kind === 'path' && <p className="text-muted">Passes when the newest run of the chosen path test reached its target.</p>}

      <div style={ROW}>
        {OUTCOMES.map((o) => (
          <span key={o.key} style={{ display: 'contents' }}>
            {select(o.key, o.label, targetOptions(form, index, step[o.key]))}
          </span>
        ))}
      </div>
    </fieldset>
  );
}
