import { useId, useState, type FormEvent } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  useBaselineRules,
  useCreateBaselineRule,
  useDeleteBaselineRule,
  useUpdateBaselineRule,
  type BaselineRule,
  type BaselineSeverity,
} from '@/api/baselines';
import { useOpenAlertCountsByRule } from '@/api/monitoring';
import { SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import {
  BASELINE_METRICS,
  BASELINE_SEVERITIES,
  EMPTY_BASELINE_RULE_FORM,
  baselineAlertMetric,
  baselineMetricLabel,
  bodyFromBaselineForm,
  formFromBaselineRule,
  sensitivityLabel,
  type BaselineRuleForm,
} from './baselineRules';
import { INACTIVE_OPACITY } from './helpers';
import { RuleAlertCount } from './RuleAlertCount';
import { RuleScopeFields, RuleScopeNote } from './RuleSettingsFields';
import { useCustomMetricOptions } from './useCustomMetricOptions';

// Monitoring -> Configure -> Rules, Kind Baseline rules: the rules that
// alert when a polled metric leaves the range learned as normal for its
// hour of the week (docs/monitoring.md#baseline-rules).
export function BaselineRulesTab() {
  const rules = useBaselineRules();
  const openCounts = useOpenAlertCountsByRule();
  const update = useUpdateBaselineRule();
  const del = useDeleteBaselineRule();
  const { confirm, alert } = useDialogs();
  const pending = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();
  // Write controls only for a user who may change monitoring (the server refuses the rest).
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<BaselineRule | null>(null);

  function toggle(rule: BaselineRule) {
    return pending.run(rule.id, async () => {
      try {
        await update.mutateAsync({ id: rule.id, data: { enabled: !rule.enabled } });
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  async function remove(rule: BaselineRule) {
    const ok = await confirm({
      title: 'Delete baseline rule',
      message: `Delete baseline rule '${rule.name}'? Its learned baselines stay; its open alerts stay open until resolved.`,
      confirmLabel: 'Delete',
    });
    if (!ok) return;
    await deleting.run(rule.id, async () => {
      try {
        await del.mutateAsync(rule.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
        <span className="text-muted" style={{ fontSize: '0.85em' }}>
          Each rule learns what is normal for a metric at each hour of the week and alerts when a poll reads outside that range.
          The range is drawn on the device&apos;s Overview chart.
        </span>
        {canWrite && <button className="btn btn-primary" onClick={() => setCreating(true)}>+ New Baseline Rule</button>}
      </div>

      {rules.error && !rules.data ? <QueryError what="baseline rules" query={rules} /> : rules.isPending && <LoadingState />}
      {rules.data && (rules.data.length === 0 ? (
        <EmptyState
          message="No baseline rules"
          description="Add one to alert when a metric is unusual for its time of day, not only above a fixed threshold."
        />
      ) : (
        <DataTable aria-label="Baseline rules">
          <thead>
            <tr>
              <th>Rule</th>
              <th>Metric</th>
              <th>Normal range</th>
              <th>Learning</th>
              <th style={{ whiteSpace: 'nowrap' }}>Open alerts</th>
              <th>Severity</th>
              <th>Cooldown</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {rules.data.map((r) => (
              <tr key={r.id}>
                <td style={{ opacity: r.enabled ? 1 : INACTIVE_OPACITY }}>
                  <strong>{r.name}</strong>
                  {!r.enabled && <span className="text-muted" style={{ fontSize: '0.75em', marginLeft: '0.3rem' }}>(disabled)</span>}
                  {r.description && <div className="text-muted" style={{ fontSize: '0.8em' }}>{r.description}</div>}
                  <RuleScopeNote rule={r} />
                </td>
                <td>
                  {baselineMetricLabel(r.metric_name)}
                  {baselineMetricLabel(r.metric_name) !== r.metric_name && (
                    <div className="text-muted" style={{ fontSize: '0.8em' }}><code>{r.metric_name}</code></div>
                  )}
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>{sensitivityLabel(r.sensitivity)}</td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  {r.learning_days} days
                  <div className="text-muted" style={{ fontSize: '0.8em' }}>at least {r.min_samples} samples an hour</div>
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <RuleAlertCount counts={openCounts} rule={{ metric: baselineAlertMetric(r.metric_name) }} name={r.name} />
                </td>
                <td><SeverityBadge severity={r.severity}>{r.severity}</SeverityBadge></td>
                <td style={{ whiteSpace: 'nowrap' }}>{r.cooldown_minutes ? `${r.cooldown_minutes} min` : 'Off'}</td>
                <td>
                  <div style={{ display: 'flex', gap: '0.4rem', justifyContent: 'flex-end' }}>
                    {canWrite && (
                      <>
                        <button className="btn btn-sm btn-secondary" onClick={() => setEditing(r)} aria-label={`Edit ${r.name}`}>Edit</button>
                        <BusyButton className="btn btn-sm btn-secondary" busy={pending.isPending(r.id)} onClick={() => void toggle(r)}>
                          {r.enabled ? 'Disable' : 'Enable'}
                        </BusyButton>
                        <DeleteButton busy={deleting.isPending(r.id)} onClick={() => void remove(r)} />
                      </>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      ))}

      <BaselineRuleModal
        rule={editing}
        isCreate={creating}
        onClose={() => { setEditing(null); setCreating(false); }}
      />
    </div>
  );
}

// Create (rule == null, isCreate) or edit (rule set) a baseline rule.
function BaselineRuleModal({ rule, isCreate, onClose }: {
  rule: BaselineRule | null;
  isCreate: boolean;
  onClose: () => void;
}) {
  const formId = useId();
  const customMetrics = useCustomMetricOptions();
  const isOpen = isCreate || rule != null;
  const createMut = useCreateBaselineRule();
  const updateMut = useUpdateBaselineRule();
  const [form, setForm] = useState<BaselineRuleForm>(EMPTY_BASELINE_RULE_FORM);
  const [saveError, setSaveError] = useState('');

  // Load the form when the modal opens for another rule (or for a new one).
  const [prevRule, setPrevRule] = useState(rule);
  const [prevIsCreate, setPrevIsCreate] = useState(isCreate);
  if (rule !== prevRule || isCreate !== prevIsCreate) {
    setPrevRule(rule);
    setPrevIsCreate(isCreate);
    setSaveError('');
    setForm(rule ? formFromBaselineRule(rule) : EMPTY_BASELINE_RULE_FORM);
  }

  function patch(changes: Partial<BaselineRuleForm>) {
    setForm((prev) => ({ ...prev, ...changes }));
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const body = bodyFromBaselineForm(form);
    const onError = (err: Error) => setSaveError(err.message);
    if (rule) updateMut.mutate({ id: rule.id, data: body }, { onSuccess: onClose, onError });
    else createMut.mutate(body, { onSuccess: onClose, onError });
  }

  const saving = createMut.isPending || updateMut.isPending;
  const field = (key: keyof BaselineRuleForm) => `${formId}-${key}`;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={rule ? 'Edit Baseline Rule' : 'Create Baseline Rule'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : rule ? 'Save Rule' : 'Create Rule'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={field('name')}>Name</label>
          <input id={field('name')} className="form-input" value={form.name} onChange={(e) => patch({ name: e.target.value })} required maxLength={100} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={field('description')}>Description (optional)</label>
          <input id={field('description')} className="form-input" value={form.description} onChange={(e) => patch({ description: e.target.value })} maxLength={500} />
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <div className="form-group" style={{ flex: '1 1 12rem' }}>
            <label className="form-label" htmlFor={field('metric_name')}>Metric</label>
            <input
              id={field('metric_name')}
              className="form-input"
              list={`${formId}-metrics`}
              value={form.metric_name}
              onChange={(e) => patch({ metric_name: e.target.value })}
              required
              maxLength={100}
              aria-describedby={`${formId}-metric-hint`}
            />
            <datalist id={`${formId}-metrics`}>
              {BASELINE_METRICS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
              {customMetrics.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </datalist>
            <div id={`${formId}-metric-hint`} className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.2rem' }}>
              {baselineMetricLabel(form.metric_name.trim()) !== form.metric_name.trim()
                ? baselineMetricLabel(form.metric_name.trim())
                : 'A metric each poll stores, such as cpu_percent'}
            </div>
          </div>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={field('severity')}>Severity</label>
            <select id={field('severity')} className="form-select" value={form.severity} onChange={(e) => patch({ severity: e.target.value as BaselineSeverity })}>
              {BASELINE_SEVERITIES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
          </div>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={field('sensitivity')}>Standard deviations</label>
            <input id={field('sensitivity')} className="form-input" type="number" min="0.5" max="10" step="0.1" value={form.sensitivity} onChange={(e) => patch({ sensitivity: e.target.value })} aria-describedby={`${formId}-sens-hint`} />
            <div id={`${formId}-sens-hint`} className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.2rem' }}>Wider range, fewer alerts</div>
          </div>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={field('learning_days')}>Learn from (days)</label>
            <input id={field('learning_days')} className="form-input" type="number" min="1" max="90" value={form.learning_days} onChange={(e) => patch({ learning_days: e.target.value })} />
          </div>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={field('min_samples')}>Samples an hour needs</label>
            <input id={field('min_samples')} className="form-input" type="number" min="1" value={form.min_samples} onChange={(e) => patch({ min_samples: e.target.value })} />
          </div>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={field('cooldown_minutes')}>Cooldown (min)</label>
            <input id={field('cooldown_minutes')} className="form-input" type="number" min="0" max="10080" value={form.cooldown_minutes} onChange={(e) => patch({ cooldown_minutes: e.target.value })} />
          </div>
        </div>
        <RuleScopeFields formId={formId} form={form} onChange={patch} />
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}>
          <input type="checkbox" checked={form.enabled} onChange={(e) => patch({ enabled: e.target.checked })} />
          Enabled
        </label>
      </form>
    </Modal>
  );
}
