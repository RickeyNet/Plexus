/** Build one fixed, versioned job proposal from the server's reviewed choices. */
import { useId, useState, type ReactNode } from 'react';
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { useRunbooks } from '@/api/diagnosis';
import { type FixDefinition, type FixRule, type FixTrigger, useChangeFix, usePreviewFix } from '@/api/fixRules';
import { groupLabel, useInventoryGroups } from '@/api/inventory';
import { useAlertRules } from '@/api/monitoring';
import { useSavedJobs } from '@/api/savedJobs';
import { useAccessGroups } from '@/api/settings';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import { deviceTypeName } from '@/lib/deviceTypes';
import { writableGroups } from '@/lib/objectScope';
import { canUseFeature } from '@/lib/tabGating';
import { INTERFACE_METRIC_OPTIONS } from '@/pages/Monitoring/interfaceRules';

import { formatJobInputs } from './jobInputs';
import { savedJobNameError } from './savedJobs';

const noAlert = { kind: 'alert', alert_type: '', metric: '', minimum_severity: null, alert_rule_id: null } as const;
const noFinding = { kind: 'diagnosis', runbook_id: 0, runbook_version: 0, finding_code: '' } as const;

function Choice({ label, value, onChange, children }: {
  label: string; value: string; onChange: (value: string) => void; children: ReactNode;
}) {
  const id = useId();
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>{label}</label>
      <select className="form-select" id={id} value={value} onChange={e => onChange(e.target.value)}>{children}</select>
    </div>
  );
}

function versionKey(row: { id: number; version: number }) {
  return `${row.id}:${row.version}`;
}

export function FixEditor({ rule, onClose }: { rule: FixRule | null; onClose: () => void }) {
  const id = useId();
  const { data: auth } = useAuthStatus();
  const monitoring = canUseFeature('monitoring', auth);
  const inventory = canUseFeature('inventory', auth);
  const jobs = useSavedJobs();
  const groups = useInventoryGroups(false, inventory);
  const reviewers = useAccessGroups(auth?.role === 'admin');
  const books = useRunbooks();
  const alerts = useAlertRules(monitoring);
  const preview = usePreviewFix();
  const change = useChangeFix();
  const [name, setName] = useState(rule?.name ?? '');
  const [jobKey, setJobKey] = useState(rule ? `${rule.saved_job_id}:${rule.saved_job_version}` : '');
  const [group, setGroup] = useState(String(rule?.inventory_group_id ?? ''));
  const [types, setTypes] = useState(rule?.device_types ?? []);
  const [trigger, setTrigger] = useState<FixTrigger>(rule?.trigger ?? (monitoring ? noAlert : noFinding));
  const [reviewerIds, setReviewerIds] = useState(rule?.approver_group_ids.join(', ') ?? '');
  const [needsWindow, setNeedsWindow] = useState(rule?.require_change_window ?? false);
  const choices = jobs.data?.filter(j => j.fix_operation) ?? [];
  const job = choices.find(j => versionKey(j) === jobKey);
  const op = job?.fix_operation;
  const book = trigger.kind === 'diagnosis' ? books.data?.find(b =>
    b.id === trigger.runbook_id && b.version === trigger.runbook_version) : undefined;
  const supported = op?.device_types.filter(t => !book || book.device_types.includes(t)) ?? [];
  const targets = writableGroups(auth?.object_scope, groups.data ?? []);
  const matchingRules = trigger.kind === 'alert' ? alerts.data?.filter(r => r.enabled && r.metric === trigger.metric
    && (r.rule_type ?? 'threshold') === trigger.alert_type) ?? [] : [];
  const nameError = name && savedJobNameError(name);
  const groupIds = reviewerIds.trim() ? reviewerIds.split(',').map(s => Number(s.trim())) : [];
  const badReviewers = groupIds.length > 100 || new Set(groupIds).size !== groupIds.length ||
    groupIds.some(n => !Number.isInteger(n) || n <= 0 || n >= 2 ** 31) ||
    (!!groupIds.length && !/^[\d,\s]+$/.test(reviewerIds));
  const triggerValid = trigger.kind === 'alert'
    ? monitoring && op?.alerts.some(([type, metric]) => type === trigger.alert_type && metric === trigger.metric)
      && (!trigger.alert_rule_id || matchingRules.some(r => r.id === trigger.alert_rule_id))
    : book && trigger.finding_code && Object.hasOwn(book.findings, trigger.finding_code);
  const busy = preview.isPending || change.isPending;
  const invalid = !name.trim() || !!nameError || !job?.my_credential || !Number(group) ||
    (inventory && !targets.some(g => g.id === Number(group))) ||
    !types.length || !types.every(t => supported.includes(t)) || !triggerValid || badReviewers;

  function submit() {
    if (!job || !op || invalid || busy) return;
    if (preview.data) {
      // Save exactly the version and bindings checked by the preview. Any
      // edit clears it, and the server rechecks both versions on save.
      change.mutate({ action: 'save', rule, definition: preview.variables }, { onSuccess: onClose });
      return;
    }
    const definition: FixDefinition = {
      name: name.trim(), trigger, inventory_group_id: Number(group), device_types: types,
      saved_job_id: job.id, saved_job_version: job.version, input_bindings: op.input_bindings,
      verification: op.verification, approver_group_ids: groupIds, require_change_window: needsWindow,
    };
    preview.mutate(definition);
  }

  function resetPreview() {
    preview.reset();
    change.reset();
  }
  const close = () => { if (!busy) onClose(); };
  const error = change.error ?? preview.error;
  return (
    <Modal isOpen title={rule ? `Edit ${rule.name}` : 'New fix'} onClose={close} size="medium"
      footer={<ModalActions onClose={close} formId={id} primaryBusy={busy} primaryDisabled={invalid}
        primaryLabel={preview.data ? 'Save disabled' : 'Preview fix'} primaryBusyLabel={change.isPending ? 'Saving…' : 'Checking…'} />}>
      <ModalForm id={id} disabled={busy || invalid} onSubmit={submit} onChange={resetPreview}>
        <fieldset className="stack stack-sm" disabled={busy} style={{ minWidth: 0, border: 0, padding: 0 }}>
          {error && <Callout tone="danger" role="alert">{error.message}</Callout>}
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-name`}>Fix name</label>
            <input className="form-input" id={`${id}-name`} value={name} maxLength={80}
              aria-invalid={!!nameError} onChange={e => setName(e.target.value)} />
            <FieldError>{nameError}</FieldError>
          </div>
          {jobs.isError && <QueryError what="saved jobs" query={jobs} />}
          <Choice label="Live saved job" value={jobKey} onChange={key => {
            setJobKey(key);
            if (!key || jobKey.split(':')[0] !== key.split(':')[0]) {
              setTypes([]);
              setTrigger(monitoring ? noAlert : noFinding);
            }
          }}>
            <option value="">Choose a reviewed task</option>
            {jobKey && !job && <option disabled value={jobKey}>Unavailable version · select again</option>}
            {choices.map(j => <option key={j.id} value={versionKey(j)}>{j.name} · v{j.version} · {j.playbook_name}</option>)}
          </Choice>
          {(!job || !job.my_credential) && (
            <div className="text-muted">In <Link to="/saved-jobs">Saved Jobs</Link>, save a live reviewed task and remember your personal credential.</div>
          )}
          {job && op && (
            <>
              <div style={{ overflowWrap: 'anywhere' }}>
                {Object.entries(op.input_bindings).map(([name, source]) => (
                  <div key={name}>{name} comes from the {source === 'host_id' ? 'device ID' : 'interface index'}.</div>
                ))}
                Recovery check: {op.verification.check} must report {op.verification.success}.
              </div>
              {inventory ? (
                <Choice label="Inventory group" value={group} onChange={setGroup}>
                  <option value="">Choose a writable group</option>
                  {targets.map(g => (
                    <option key={g.id} value={g.id}>{groupLabel(g)}</option>
                  ))}
                </Choice>
              ) : (
                <div className="form-group">
                  <label className="form-label" htmlFor={`${id}-group`}>Inventory group ID</label>
                  <input className="form-input" id={`${id}-group`} type="number" min={1} value={group}
                    onChange={e => setGroup(e.target.value)} />
                </div>
              )}
              {inventory && groups.isError && <QueryError what="inventory groups" query={groups} />}
              <Choice label="Propose when" value={trigger.kind} onChange={kind => {
                setTrigger(kind === 'alert' ? noAlert : noFinding);
                setTypes([]);
              }}>
                {monitoring && <option value="alert">An alert opens</option>}
                {!Object.values(op.input_bindings).includes('interface_index') && <option value="diagnosis">A diagnosis finds a cause</option>}
              </Choice>
              {trigger.kind === 'alert' ? (
                <>
                  <Choice label="Alert type and metric" value={trigger.metric ? `${trigger.alert_type}:${trigger.metric}` : ''}
                    onChange={value => {
                      const [alert_type, metric] = value.split(':');
                      setTrigger({ ...trigger, alert_type, metric: metric ?? '', alert_rule_id: null });
                    }}>
                    <option value="">Choose an alert</option>
                    {op.alerts.map(([type, metric]) => (
                      <option key={`${type}:${metric}`} value={`${type}:${metric}`}>
                        {type} · {INTERFACE_METRIC_OPTIONS.find(m => m.value === metric)?.label ?? metric}
                      </option>
                    ))}
                  </Choice>
                  {alerts.isError && <QueryError what="alert rules" query={alerts} />}
                  <Choice label="Alert rule" value={String(trigger.alert_rule_id ?? '')}
                    onChange={value => setTrigger({ ...trigger, alert_rule_id: Number(value) || null })}>
                    <option value="">Any matching rule</option>
                    {trigger.alert_rule_id && !matchingRules.some(r => r.id === trigger.alert_rule_id) &&
                      <option disabled value={trigger.alert_rule_id}>Rule #{trigger.alert_rule_id} unavailable · select again</option>}
                    {matchingRules.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
                  </Choice>
                  <Choice label="Minimum severity" value={trigger.minimum_severity ?? ''}
                    onChange={value => setTrigger({ ...trigger, minimum_severity: value || null })}>
                    <option value="">Any severity</option><option value="info">Info</option>
                    <option value="warning">Warning</option><option value="critical">Critical</option>
                  </Choice>
                </>
              ) : (
                <>
                  {books.isError && <QueryError what="runbooks" query={books} />}
                  <Choice label="Diagnosis runbook" value={book ? versionKey(book) : ''} onChange={key => {
                    const next = books.data?.find(b => versionKey(b) === key);
                    setTrigger(next ? { ...noFinding, runbook_id: next.id, runbook_version: next.version } : noFinding);
                    setTypes([]);
                  }}>
                    <option value="">Choose a runbook version</option>
                    {books.data?.filter(b => b.device_types.some(t => op.device_types.includes(t)))
                      .map(b => <option key={b.id} value={versionKey(b)}>{b.name} · v{b.version}</option>)}
                  </Choice>
                  <Choice label="Finding" value={trigger.finding_code} onChange={finding_code => setTrigger({ ...trigger, finding_code })}>
                    <option value="">Choose a conclusive finding</option>
                    {Object.entries(book?.findings ?? {}).filter(([code]) => !['inconclusive', 'not_read'].includes(code))
                      .map(([code, text]) => <option key={code} value={code}>{text} ({code})</option>)}
                  </Choice>
                </>
              )}
              <div className="stack stack-sm" role="group" aria-label="Device types">
                <strong>Device types</strong>
                {supported.map(t => (
                  <label key={t}><input type="checkbox" checked={types.includes(t)}
                    onChange={e => setTypes(e.target.checked ? [...types, t] : types.filter(v => v !== t))} /> {deviceTypeName(t)}</label>
                ))}
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor={`${id}-reviewers`}>Reviewer access group IDs</label>
                <input className="form-input" id={`${id}-reviewers`} value={reviewerIds}
                  aria-invalid={badReviewers} onChange={e => setReviewerIds(e.target.value)} />
                <FieldError>{badReviewers && 'Enter up to 100 different positive IDs, separated by commas.'}</FieldError>
                <div className="text-muted">Separate IDs with commas. Leave blank for any eligible reviewer.</div>
                {auth?.role === 'admin' && reviewers.data && (
                  <details><summary>Access group IDs</summary>{reviewers.data.map(g => <div key={g.id}>{g.id}: {g.name}</div>)}</details>
                )}
              </div>
              <label><input type="checkbox" checked={needsWindow} onChange={e => setNeedsWindow(e.target.checked)} /> Require an active change window</label>
            </>
          )}
          {preview.data && (
            <Callout tone="info" title={`Example device #${preview.data.example_host_id}`}>
              <div style={{ overflowWrap: 'anywhere' }}>{formatJobInputs(JSON.stringify(preview.data.inputs))}</div>
              Fixed values are masked. No job ran. Saving disables this rule until you enable it separately.
              {rule?.stored_enabled && ' Existing proposals will be withdrawn.'}
            </Callout>
          )}
        </fieldset>
      </ModalForm>
    </Modal>
  );
}
