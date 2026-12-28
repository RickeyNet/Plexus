import { useId, useState } from 'react';

import { useSaveTopologyRule, useTopologyAvailabilitySummary, useTopologyRulePreview } from '@/api/monitoring';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { formatCount } from '@/lib/formatCount';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { entityTypeLabel, TOPOLOGY_ENTITY_TYPES } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import {
  RULE_REASON_MAX,
  RULE_TEXT_MAX,
  type RuleFormValues,
  downDaysError,
  matchedNames,
  ruleConditions,
} from './topologyRules';

/**
 * Adds a "not monitored" rule, or changes the rule `ruleId`. It counts what
 * the conditions match as they are typed, and saves only once the count of
 * the current ones is shown.
 */
export function TopologyRuleModal({
  initial,
  ruleId = null,
  note,
  onClose,
}: {
  initial: RuleFormValues;
  ruleId?: number | null;
  /** How the values were filled in. */
  note?: string;
  onClose: () => void;
}) {
  const fid = useId();
  const formId = `${fid}-form`;
  const [values, setValues] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const save = useSaveTopologyRule();
  // The choices offered: what is tracked now. A value not among them is kept.
  const tracked = useTopologyAvailabilitySummary({ days: 1 }).data;

  const conditions = ruleConditions(values);
  const key = JSON.stringify(conditions);
  const settledKey = useDebouncedValue(key, 300);
  const preview = useTopologyRulePreview(JSON.parse(settledKey) as typeof conditions);
  // The count shown is that of the conditions now in the form.
  const counted = conditions != null && settledKey === key && !preview.isFetching && !preview.error;
  const count = counted ? preview.data?.count : undefined;
  const canSave = count !== undefined && !save.isPending;
  const daysError = downDaysError(values.down_days);

  function set(change: Partial<RuleFormValues>) {
    setError(null);
    setValues((v) => ({ ...v, ...change }));
  }

  async function handleSave() {
    if (!conditions) return;
    setError(null);
    try {
      await save.mutateAsync({ id: ruleId, body: { ...conditions, reason: values.reason.trim() } });
      onClose();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const orgs = (tracked?.orgs ?? []).filter((o) => !values.provider || o.provider === values.provider);
  const orgNames = new Map<string, string[]>();
  for (const o of orgs) {
    const ref = String(o.org_ref);
    orgNames.set(ref, [...(orgNames.get(ref) ?? []), o.org_name || `${sourceTypeLabel(o.provider)} ${o.org_ref}`]);
  }
  if (values.org_ref && !orgNames.has(values.org_ref)) orgNames.set(values.org_ref, [`Organization ${values.org_ref}`]);
  const providers = [
    ...new Set([...(tracked?.orgs ?? []).map((o) => o.provider), ...(values.provider ? [values.provider] : [])]),
  ];
  const typeKeys = TOPOLOGY_ENTITY_TYPES.map((entry) => entry.key);
  if (values.entity_type && !typeKeys.includes(values.entity_type)) typeKeys.push(values.entity_type);
  const suggestions = (field: 'raw_status' | 'site') => [
    ...new Set((tracked?.entities ?? []).map((e) => e[field]).filter(Boolean)),
  ];

  function textField(field: 'raw_status' | 'site' | 'name_contains', label: string, options?: string[]) {
    return (
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-${field}`}>{label}</label>
        <input
          id={`${fid}-${field}`}
          className="form-input"
          maxLength={RULE_TEXT_MAX}
          list={options ? `${fid}-${field}-list` : undefined}
          value={values[field]}
          onChange={(e) => set({ [field]: e.target.value })}
        />
        {options && (
          <datalist id={`${fid}-${field}-list`}>
            {options.map((o) => (
              <option key={o} value={o} />
            ))}
          </datalist>
        )}
      </div>
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={ruleId == null ? 'Stop monitoring' : 'Edit not monitored rule'}
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={ruleId == null ? 'Add rule' : 'Save rule'}
          primaryDisabled={!canSave}
          primaryBusy={save.isPending}
          primaryBusyLabel="Saving…"
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={() => void handleSave()} disabled={!canSave} className="stack">
        {error && <Callout tone="danger">{error}</Callout>}
        {note && <Callout tone="info">{note}</Callout>}
        <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
          What meets every condition set here, now or later, raises no alert, has its open alerts closed with no
          recovery notice and is left out of the counts.
        </p>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-provider`}>Source</label>
          <select
            id={`${fid}-provider`}
            className="form-select"
            value={values.provider}
            // An organization belongs to its source.
            onChange={(e) => set({ provider: e.target.value, org_ref: '' })}
          >
            <option value="">Any source</option>
            {providers.map((p) => (
              <option key={p} value={p}>{sourceTypeLabel(p)}</option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-org`}>Organization</label>
          <select
            id={`${fid}-org`}
            className="form-select"
            value={values.org_ref}
            onChange={(e) => set({ org_ref: e.target.value })}
          >
            <option value="">Any organization</option>
            {[...orgNames].map(([ref, names]) => (
              <option key={ref} value={ref}>{names.join(', ')}</option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-type`}>Type</label>
          <select
            id={`${fid}-type`}
            className="form-select"
            value={values.entity_type}
            onChange={(e) => set({ entity_type: e.target.value })}
          >
            <option value="">Any type</option>
            {typeKeys.map((type) => (
              <option key={type} value={type}>{entityTypeLabel(type)}</option>
            ))}
          </select>
        </div>
        {textField('raw_status', 'Status reported', suggestions('raw_status'))}
        {textField('site', 'Site', suggestions('site'))}
        {textField('name_contains', 'Name contains')}
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-days`}>Down for more than (days)</label>
          <input
            id={`${fid}-days`}
            className="form-input"
            inputMode="numeric"
            value={values.down_days}
            aria-invalid={!!daysError}
            onChange={(e) => set({ down_days: e.target.value })}
          />
          <FieldError>{daysError}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-reason`}>Reason (optional)</label>
          <input
            id={`${fid}-reason`}
            className="form-input"
            maxLength={RULE_REASON_MAX}
            value={values.reason}
            onChange={(e) => set({ reason: e.target.value })}
          />
        </div>
        <div role="status" aria-live="polite">
          {!conditions ? (
            <span className="text-muted">Set at least one condition to see what it matches.</span>
          ) : settledKey === key && preview.error ? (
            <Callout tone="danger">Could not count what this matches: {preview.error.message}</Callout>
          ) : count === undefined ? (
            <span className="text-muted">Counting what this matches…</span>
          ) : (
            <>
              <strong>Matches {formatCount(count)} now.</strong>
              {preview.data && preview.data.entities.length > 0 && (
                <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                  {matchedNames(preview.data.entities.map((e) => e.name), count)}
                </div>
              )}
            </>
          )}
        </div>
      </ModalForm>
    </Modal>
  );
}
