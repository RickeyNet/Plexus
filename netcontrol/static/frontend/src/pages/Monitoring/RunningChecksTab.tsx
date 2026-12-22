import { useId, useState, type FormEvent, type ReactNode } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useOpenAlertCountsByRule } from '@/api/monitoring';
import {
  useCreateRunningCheck,
  useDeleteRunningCheck,
  useRunRunningCheck,
  useRunningChecks,
  useUpdateRunningCheck,
  type RunningCheck,
} from '@/api/runningChecks';
import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatRelativeTime } from '@/lib/datetime';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { BASELINE_METRICS } from './baselineRules';
import { INACTIVE_OPACITY } from './helpers';
import { RuleAlertCount } from './RuleAlertCount';
import { RuleScopeFields, RuleScopeNote } from './RuleSettingsFields';
import {
  CHECK_OPERATORS,
  CHECK_PROTOCOLS,
  CHECK_READS,
  CHECK_SEVERITIES,
  EMPTY_RUNNING_CHECK_FORM,
  RESULT_STATUS,
  bodyFromRunningCheckForm,
  checkExpects,
  checkReads,
  checkRuns,
  formFromRunningCheck,
  isYesOrNo,
  type RunningCheckForm,
} from './runningChecks';
import { RunningCheckResultsModal } from './RunningCheckResultsModal';
import { useCustomMetricOptions } from './useCustomMetricOptions';

// Monitoring -> Configure -> Rules, Kind Running state checks: checks that
// compare what a device reports now with an expected value, on a schedule
// and when a named alert is raised (docs/monitoring.md#running-state-checks).
export function RunningChecksTab() {
  const checks = useRunningChecks();
  const openCounts = useOpenAlertCountsByRule();
  const update = useUpdateRunningCheck();
  const del = useDeleteRunningCheck();
  const run = useRunRunningCheck();
  const { confirm, alert } = useDialogs();
  const toggling = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();
  const starting = usePendingKeys<number>();
  // Write controls only for a user who may use them (the server refuses the
  // rest): a check that signs in to devices needs Jobs too.
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth);
  const canSignIn = canWriteFeature('jobs', auth);
  const [editing, setEditing] = useState<RunningCheck | 'new' | null>(null);
  const [showing, setShowing] = useState<RunningCheck | null>(null);

  async function attempt(action: () => Promise<unknown>) {
    try {
      await action();
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  async function remove(check: RunningCheck) {
    const ok = await confirm({
      title: 'Delete running state check',
      message: `Delete check '${check.name}'? Its results go and its open alerts are resolved.`,
      confirmLabel: 'Delete',
    });
    if (ok) await deleting.run(check.id, () => attempt(() => del.mutateAsync(check.id)));
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
        <span className="text-muted" style={{ fontSize: '0.85em' }}>
          Each check compares what a device reports now with an expected value and alerts when it differs.
        </span>
        {canWrite && <button className="btn btn-primary" onClick={() => setEditing('new')}>+ New Check</button>}
      </div>

      {checks.error && !checks.data ? <QueryError what="running state checks" query={checks} /> : checks.isPending && <LoadingState />}
      {checks.data && (checks.data.length === 0 ? (
        <EmptyState
          message="No running state checks"
          description="Add one to alert when a neighbor, gateway, route or show command is not as it should be."
        />
      ) : (
        <DataTable aria-label="Running state checks">
          <thead>
            <tr>
              <th>Check</th>
              <th>Reads</th>
              <th>Expects</th>
              <th>Runs</th>
              <th>Devices</th>
              <th style={{ whiteSpace: 'nowrap' }}>Open alerts</th>
              <th>Severity</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {checks.data.map((c) => {
              const mayChange = canWrite && (c.read === 'metric' || canSignIn);
              return (
                <tr key={c.id}>
                  <td style={{ opacity: c.enabled ? 1 : INACTIVE_OPACITY }}>
                    <strong>{c.name}</strong>
                    {!c.enabled && <span className="text-muted" style={{ fontSize: '0.75em', marginLeft: '0.3rem' }}>(disabled)</span>}
                    {c.description && <div className="text-muted" style={{ fontSize: '0.8em' }}>{c.description}</div>}
                    <RuleScopeNote rule={c} />
                  </td>
                  <td>{checkReads(c)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{checkExpects(c)}</td>
                  <td>
                    {checkRuns(c).map((text) => <div key={text}>{text}</div>)}
                    <div className="text-muted" style={{ fontSize: '0.8em' }}>
                      {c.last_checked_at ? `Last ${formatRelativeTime(c.last_checked_at)}` : 'No result yet'}
                    </div>
                  </td>
                  <td>
                    <button className="btn btn-sm btn-secondary" onClick={() => setShowing(c)} aria-label={`Results of ${c.name}`}>
                      <DeviceCounts check={c} />
                    </button>
                  </td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <RuleAlertCount counts={openCounts} rule={{ metric: c.alert_metric }} name={c.name} />
                  </td>
                  <td><SeverityBadge severity={c.severity}>{c.severity}</SeverityBadge></td>
                  <td>
                    <div style={{ display: 'flex', gap: '0.4rem', justifyContent: 'flex-end' }}>
                      {mayChange && (
                        <>
                          <BusyButton
                            className="btn btn-sm btn-secondary"
                            busy={c.running || starting.isPending(c.id)}
                            busyLabel="Running…"
                            disabled={!c.enabled}
                            style={{ whiteSpace: 'nowrap' }}
                            onClick={() => void starting.run(c.id, () => attempt(() => run.mutateAsync(c.id)))}
                          >
                            Run now
                          </BusyButton>
                          <button className="btn btn-sm btn-secondary" onClick={() => setEditing(c)} aria-label={`Edit ${c.name}`}>Edit</button>
                          <BusyButton
                            className="btn btn-sm btn-secondary"
                            busy={toggling.isPending(c.id)}
                            onClick={() => void toggling.run(c.id, () => attempt(() => update.mutateAsync({ id: c.id, data: { enabled: !c.enabled } })))}
                          >
                            {c.enabled ? 'Disable' : 'Enable'}
                          </BusyButton>
                        </>
                      )}
                      {canWrite && <DeleteButton busy={deleting.isPending(c.id)} onClick={() => void remove(c)} />}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      ))}

      {editing && (
        <RunningCheckModal
          key={editing === 'new' ? 'new' : editing.id}
          check={editing === 'new' ? null : editing}
          canSignIn={canSignIn}
          onClose={() => setEditing(null)}
        />
      )}
      {showing && <RunningCheckResultsModal check={showing} onClose={() => setShowing(null)} />}
    </div>
  );
}

function DeviceCounts({ check }: { check: RunningCheck }) {
  const counts = ([['fail', check.failing], ['unread', check.unread], ['pass', check.passing]] as const).filter(([, n]) => n);
  if (counts.length === 0) return <>Results</>;
  return (
    <span style={{ display: 'inline-flex', gap: '0.3rem', flexWrap: 'wrap' }}>
      {counts.map(([status, n]) => (
        <Badge key={status} tone={RESULT_STATUS[status].tone}>{n} {RESULT_STATUS[status].label.toLowerCase()}</Badge>
      ))}
    </span>
  );
}

const ROW = { display: 'flex', gap: '0.5rem', flexWrap: 'wrap' } as const;

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="form-group" style={{ flex: '1 1 10rem' }}>
      <label className="form-label" htmlFor={id}>{label}</label>
      {children}
      {hint && <div id={`${id}-hint`} className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.2rem' }}>{hint}</div>}
    </div>
  );
}

// Create (check null) or edit a check; mounted anew for each.
function RunningCheckModal({ check, canSignIn, onClose }: {
  check: RunningCheck | null;
  canSignIn: boolean;
  onClose: () => void;
}) {
  const formId = useId();
  const customMetrics = useCustomMetricOptions();
  const create = useCreateRunningCheck();
  const update = useUpdateRunningCheck();
  const [form, setForm] = useState<RunningCheckForm>(() =>
    check ? formFromRunningCheck(check) : { ...EMPTY_RUNNING_CHECK_FORM, read: canSignIn ? 'neighbors' : 'metric' },
  );
  const [saveError, setSaveError] = useState('');
  const saving = create.isPending || update.isPending;
  const field = (key: keyof RunningCheckForm) => `${formId}-${key}`;

  function patch(changes: Partial<RunningCheckForm>) {
    setForm((prev) => ({ ...prev, ...changes }));
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const body = bodyFromRunningCheckForm(form);
    const done = { onSuccess: onClose, onError: (err: Error) => setSaveError(err.message) };
    if (check) update.mutate({ id: check.id, data: body }, done);
    else create.mutate(body, done);
  }

  function text(
    key: 'command' | 'pattern' | 'virtual_ip' | 'prefix' | 'vrf' | 'next_hop',
    label: string,
    opts: { required?: boolean; maxLength?: number; hint?: string } = {},
  ) {
    return (
      <Field id={field(key)} label={label} hint={opts.hint}>
        <input
          id={field(key)}
          className="form-input"
          value={form[key]}
          onChange={(e) => patch({ [key]: e.target.value })}
          required={opts.required}
          maxLength={opts.maxLength ?? 64}
          aria-describedby={opts.hint ? `${field(key)}-hint` : undefined}
        />
      </Field>
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={check ? 'Edit Running State Check' : 'Create Running State Check'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : check ? 'Save Check' : 'Create Check'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <Field id={field('name')} label="Name">
          <input id={field('name')} className="form-input" value={form.name} onChange={(e) => patch({ name: e.target.value })} required maxLength={100} />
        </Field>
        <Field id={field('description')} label="Description (optional)">
          <input id={field('description')} className="form-input" value={form.description} onChange={(e) => patch({ description: e.target.value })} maxLength={500} />
        </Field>

        <Field
          id={field('read')}
          label="What to read"
          hint={form.read === 'metric'
            ? 'The newest value the polls stored; nothing is sent to the device'
            : 'Plexus signs in with the service credential and runs read-only show commands'}
        >
          <select id={field('read')} className="form-select" value={form.read} onChange={(e) => patch({ read: e.target.value as RunningCheckForm['read'] })} aria-describedby={`${field('read')}-hint`}>
            {CHECK_READS.filter((r) => canSignIn || r.value === 'metric').map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </Field>

        {form.read === 'neighbors' && (
          <Field id={field('protocol')} label="Protocol">
            <select id={field('protocol')} className="form-select" value={form.protocol} onChange={(e) => patch({ protocol: e.target.value })}>
              {CHECK_PROTOCOLS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
            </select>
          </Field>
        )}
        {form.read === 'gateway' &&
          text('virtual_ip', 'Virtual address (optional)', { hint: 'Leave empty to count the groups this device is the active gateway of' })}
        {form.read === 'route' && (
          <div style={ROW}>
            {text('prefix', 'Prefix', { required: true, hint: 'Such as 198.51.100.0/24, or default' })}
            {text('next_hop', 'Next hop (optional)')}
            {text('vrf', 'VRF (optional)')}
          </div>
        )}
        {form.read === 'command' && (
          <>
            {text('command', 'Show command', { required: true, maxLength: 200, hint: 'Must be on the allow list of the device type' })}
            {text('pattern', 'Count the lines with', { required: true, maxLength: 200 })}
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.75rem' }}>
              <input type="checkbox" checked={form.regex} onChange={(e) => patch({ regex: e.target.checked })} />
              Regular expression
            </label>
          </>
        )}
        {form.read === 'metric' && (
          <Field id={field('metric')} label="Metric">
            <input id={field('metric')} className="form-input" list={`${formId}-metrics`} value={form.metric} onChange={(e) => patch({ metric: e.target.value })} required maxLength={100} />
            <datalist id={`${formId}-metrics`}>
              {[...BASELINE_METRICS, ...customMetrics].map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </datalist>
          </Field>
        )}

        <div style={ROW}>
          {isYesOrNo(form.read, form.virtual_ip) ? (
            <Field id={field('expected')} label="Expected">
              <select id={field('expected')} className="form-select" value={Number(form.expected) === 0 ? '0' : '1'} onChange={(e) => patch({ expected: e.target.value })}>
                <option value="1">{form.read === 'route' ? 'In the route table' : 'Active here'}</option>
                <option value="0">{form.read === 'route' ? 'Not in the route table' : 'Not active here'}</option>
              </select>
            </Field>
          ) : (
            <>
              <Field id={field('operator')} label="Expected">
                <select id={field('operator')} className="form-select" value={form.operator} onChange={(e) => patch({ operator: e.target.value })}>
                  {CHECK_OPERATORS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              </Field>
              <Field id={field('expected')} label="Value">
                <input id={field('expected')} className="form-input" type="number" min="0" step="any" value={form.expected} onChange={(e) => patch({ expected: e.target.value })} required />
              </Field>
            </>
          )}
          <Field id={field('severity')} label="Severity">
            <select id={field('severity')} className="form-select" value={form.severity} onChange={(e) => patch({ severity: e.target.value as RunningCheckForm['severity'] })}>
              {CHECK_SEVERITIES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
          </Field>
        </div>

        <div style={ROW}>
          <Field id={field('interval_minutes')} label="Run every (min)" hint="0: only on the alerts named">
            <input id={field('interval_minutes')} className="form-input" type="number" min="0" max="10080" step="any" value={form.interval_minutes} onChange={(e) => patch({ interval_minutes: e.target.value })} required aria-describedby={`${field('interval_minutes')}-hint`} />
          </Field>
          <Field id={field('on_alerts')} label="Run on alerts (optional)" hint="Alert rule names, metrics or alert types, separated by commas, such as host_unreachable">
            <input id={field('on_alerts')} className="form-input" value={form.on_alerts} onChange={(e) => patch({ on_alerts: e.target.value })} aria-describedby={`${field('on_alerts')}-hint`} />
          </Field>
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
