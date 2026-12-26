import { useId, useRef, useState, type FormEvent } from 'react';

import {
  useCreateGroupingRule,
  useTestGroupingRule,
  useUpdateGroupingRule,
  type GroupingRule,
} from '@/api/groupingRules';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';

import {
  EMPTY_GROUPING_RULE_FORM,
  GROUPING_RELATIONS,
  bodyFromGroupingRuleForm,
  formFromGroupingRule,
  sameGroupingRule,
  type GroupingRuleForm,
} from './groupingRules';
import { GroupingTestResults } from './GroupingTestResults';

/** Create (rule null) or edit a grouping rule, and test it before it is saved; mounted anew for each. */
export function GroupingRuleModal({ rule, onClose }: { rule: GroupingRule | null; onClose: () => void }) {
  const formId = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const create = useCreateGroupingRule();
  const update = useUpdateGroupingRule();
  const test = useTestGroupingRule();
  const [form, setForm] = useState<GroupingRuleForm>(() => (rule ? formFromGroupingRule(rule) : EMPTY_GROUPING_RULE_FORM));
  const [saveError, setSaveError] = useState('');
  const saving = create.isPending || update.isPending;
  const body = bodyFromGroupingRuleForm(form);
  // An answer for what the form said before an edit is not shown.
  const answers = sameGroupingRule(test.variables, body);
  const field = (key: keyof GroupingRuleForm) => `${formId}-${key}`;

  function patch(changes: Partial<GroupingRuleForm>) {
    setForm((prev) => ({ ...prev, ...changes }));
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const done = { onSuccess: onClose, onError: (err: Error) => setSaveError(err.message) };
    if (rule) update.mutate({ id: rule.id, data: body }, done);
    else create.mutate(body, done);
  }

  function alertName(key: 'alert_a' | 'alert_b', label: string) {
    return (
      <div className="form-group" style={{ flex: '1 1 12rem' }}>
        <label className="form-label" htmlFor={field(key)}>{label}</label>
        <input
          id={field(key)}
          className="form-input"
          value={form[key]}
          onChange={(e) => patch({ [key]: e.target.value })}
          required
          maxLength={100}
          aria-describedby={`${formId}-names-hint`}
        />
      </div>
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={rule ? 'Edit Grouping Rule' : 'Create Grouping Rule'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <BusyButton
            type="button"
            className="btn btn-secondary"
            busy={test.isPending}
            busyLabel="Testing…"
            onClick={() => {
              if (formRef.current?.reportValidity()) test.mutate(body);
            }}
          >
            Test
          </BusyButton>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : rule ? 'Save Rule' : 'Create Rule'}
          </button>
        </>
      }
    >
      <form id={formId} ref={formRef} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={field('title')}>Incident title</label>
          <input id={field('title')} className="form-input" value={form.title} onChange={(e) => patch({ title: e.target.value })} required maxLength={200} />
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          {alertName('alert_a', 'First alert')}
          {alertName('alert_b', 'Second alert')}
        </div>
        <div id={`${formId}-names-hint`} className="text-muted" style={{ fontSize: '0.78em', marginBottom: '0.75rem' }}>
          Name each by its alert rule, metric or alert type, such as host_down or interface_down. Their order does not matter.
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <div className="form-group" style={{ flex: '1 1 12rem' }}>
            <label className="form-label" htmlFor={field('relation')}>Raised</label>
            <select id={field('relation')} className="form-select" value={form.relation} onChange={(e) => patch({ relation: e.target.value as GroupingRuleForm['relation'] })}>
              {GROUPING_RELATIONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
          </div>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={field('window_minutes')}>Within (min)</label>
            <input id={field('window_minutes')} className="form-input" type="number" min="1" max="1440" step="1" value={form.window_minutes} onChange={(e) => patch({ window_minutes: e.target.value })} required />
          </div>
        </div>
      </form>
      {answers && test.error && <Callout tone="danger">{test.error.message}</Callout>}
      {answers && test.data && <GroupingTestResults rule={body} result={test.data} />}
    </Modal>
  );
}
