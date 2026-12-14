import { useId, useState, type CSSProperties, type FormEvent } from 'react';

import { groupLabel, useHostOptions, useInventoryGroupsFull } from '@/api/inventory';
import { useNotificationChannels } from '@/api/settings';
import type { RuleRouting, SyslogRule, SyslogSeverity } from '@/api/syslogRules';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';

import { ScopeLabel } from './ScopeLabel';

import {
  SYSLOG_SEVERITY_OPTIONS,
  routingBodyFromForm,
  routingFormFromRule,
  type RuleRoutingForm,
  type RuleSettingsForm,
} from './syslogRules';

// The fields every custom rule editor (syslog and SNMP trap rules) has: the
// name, the severity, and the threshold, auto-resolve and enabled settings.
// `onChange` takes the changed fields.

type Change = (patch: Partial<RuleSettingsForm>) => void;

export function RuleNameField({ formId, value, onChange }: { formId: string; value: string; onChange: Change }) {
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
      <input id={`${formId}-name`} className="form-input" value={value} onChange={(e) => onChange({ name: e.target.value })} required maxLength={100} />
    </div>
  );
}

export function RuleSeverityField({ formId, value, onChange, style }: {
  formId: string;
  value: SyslogSeverity;
  onChange: Change;
  style?: CSSProperties;
}) {
  return (
    <div className="form-group" style={style}>
      <label className="form-label" htmlFor={`${formId}-severity`}>Severity</label>
      <select id={`${formId}-severity`} className="form-select" value={value} onChange={(e) => onChange({ severity: e.target.value as SyslogSeverity })}>
        {SYSLOG_SEVERITY_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </div>
  );
}

export function RuleThresholdFields({ formId, form, onChange }: { formId: string; form: RuleSettingsForm; onChange: Change }) {
  return (
    <>
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
        <div className="form-group" style={{ flex: '1 1 8rem' }}>
          <label className="form-label" htmlFor={`${formId}-count`}>Matches to raise</label>
          <input id={`${formId}-count`} className="form-input" type="number" min="1" max="1000" value={form.threshold_count} onChange={(e) => onChange({ threshold_count: e.target.value })} />
        </div>
        <div className="form-group" style={{ flex: '1 1 8rem' }}>
          <label className="form-label" htmlFor={`${formId}-window`}>Within (seconds)</label>
          <input id={`${formId}-window`} className="form-input" type="number" min="1" max="86400" value={form.threshold_window_seconds} onChange={(e) => onChange({ threshold_window_seconds: e.target.value })} />
        </div>
        <div className="form-group" style={{ flex: '1 1 8rem' }}>
          <label className="form-label" htmlFor={`${formId}-resolve`}>Auto-resolve (min, 0 = off)</label>
          <input id={`${formId}-resolve`} className="form-input" type="number" min="0" max="10080" value={form.auto_resolve_minutes} onChange={(e) => onChange({ auto_resolve_minutes: e.target.value })} />
        </div>
      </div>
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}>
        <input type="checkbox" checked={form.enabled} onChange={(e) => onChange({ enabled: e.target.checked })} />
        Enabled
      </label>
    </>
  );
}

// The scope of a rule: one device, or an inventory group (blank: every
// device). Ids as the select values (strings, '' for none).
export function RuleScopeFields({ formId, form, onChange }: {
  formId: string;
  form: { host_id: string; group_id: string };
  onChange: (patch: { host_id?: string; group_id?: string }) => void;
}) {
  const groups = useInventoryGroupsFull(true);
  const hosts = useHostOptions();
  return (
    <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
      <div className="form-group" style={{ flex: '1 1 12rem' }}>
        <label className="form-label" htmlFor={`${formId}-scope-group`}>Scope: Group</label>
        <select id={`${formId}-scope-group`} className="form-select" value={form.group_id} onChange={(e) => onChange({ group_id: e.target.value })}>
          <option value="">All Groups</option>
          {(groups.data ?? []).map((g) => <option key={g.id} value={g.id}>{groupLabel(g)}</option>)}
        </select>
      </div>
      <div className="form-group" style={{ flex: '1 1 12rem' }}>
        <label className="form-label" htmlFor={`${formId}-scope-host`}>Scope: Device (overrides group)</label>
        <select id={`${formId}-scope-host`} className="form-select" value={form.host_id} onChange={(e) => onChange({ host_id: e.target.value })}>
          <option value="">All Devices</option>
          {(hosts.data ?? []).map((h) => <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>)}
        </select>
      </div>
    </div>
  );
}

// The scope (one device, or an inventory group) and the notification
// channels of a syslog or trap rule, built-in or custom.
export function RuleRoutingFields({ formId, form, onChange }: {
  formId: string;
  form: RuleRoutingForm;
  onChange: (patch: Partial<RuleRoutingForm>) => void;
}) {
  // Not live: only the channel names are shown.
  const channels = useNotificationChannels(true, false).data?.channels ?? [];
  return (
    <>
      <RuleScopeFields formId={formId} form={form} onChange={onChange} />
      <div className="form-group">
        <span className="form-label" id={`${formId}-channels`}>Notification Channels</span>
        {channels.length === 0 ? (
          <div className="text-muted" style={{ fontSize: '0.82em' }}>
            No channels configured. Add them under Settings → Notifications.
          </div>
        ) : (
          <>
            <div role="group" aria-labelledby={`${formId}-channels`} style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
              {channels.map((c) => (
                <label key={c.id} style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.88em' }}>
                  <input
                    type="checkbox"
                    checked={form.channel_ids.includes(c.id)}
                    onChange={(e) =>
                      onChange({
                        channel_ids: e.target.checked ? [...form.channel_ids, c.id] : form.channel_ids.filter((x) => x !== c.id),
                      })
                    }
                  />
                  <span>
                    {c.name || c.id} <span className="text-muted">({c.type}{c.enabled ? '' : ', disabled'})</span>
                  </span>
                </label>
              ))}
            </div>
            <div className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.25rem' }}>
              Leave all unchecked to use the default channels and the routing rules of Settings → Notifications.
            </div>
          </>
        )}
      </div>
    </>
  );
}

// The scope and channels of a built-in rule (its other settings are fixed,
// beside enabled and severity in the table).
export function BuiltinRoutingModal({ rule, onClose, onSave }: {
  rule: SyslogRule | null;
  onClose: () => void;
  onSave: (rule: SyslogRule, data: RuleRouting) => Promise<unknown>;
}) {
  const formId = useId();
  const [form, setForm] = useState<RuleRoutingForm>(() => (rule ? routingFormFromRule(rule) : routingFormFromRule({})));
  const [prevRule, setPrevRule] = useState(rule);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  if (rule !== prevRule) {
    setPrevRule(rule);
    setError('');
    setForm(routingFormFromRule(rule ?? {}));
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!rule) return;
    setSaving(true);
    setError('');
    try {
      await onSave(rule, routingBodyFromForm(form));
      onClose();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      isOpen={rule != null}
      onClose={onClose}
      title={`Scope and channels: ${rule?.name ?? ''}`}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : 'Save Scope'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={(e) => void handleSubmit(e)}>
        {error && <Callout tone="danger">{error}</Callout>}
        <RuleRoutingFields formId={formId} form={form} onChange={(patch) => setForm((prev) => ({ ...prev, ...patch }))} />
      </form>
    </Modal>
  );
}

// Under a rule's name in the tables: its scope and channel count, when it has them.
export function RuleScopeNote({ rule }: { rule: Pick<SyslogRule, 'host_id' | 'group_id' | 'channel_ids'> }) {
  const groups = useInventoryGroupsFull(true);
  const hosts = useHostOptions();
  const channels = rule.channel_ids?.length ?? 0;
  if (rule.host_id == null && rule.group_id == null && channels === 0) return null;
  const group = (groups.data ?? []).find((g) => g.id === rule.group_id);
  const host = (hosts.data ?? []).find((h) => h.id === rule.host_id);
  return (
    <div className="text-muted" style={{ fontSize: '0.8em' }}>
      <ScopeLabel
        hostId={rule.host_id}
        hostName={host?.hostname ?? (rule.host_id != null ? `#${rule.host_id}` : null)}
        groupName={group ? groupLabel(group) : rule.group_id != null ? `#${rule.group_id}` : null}
        everything="All devices"
      />
      {channels > 0 && ` · ${channels} channel${channels === 1 ? '' : 's'}`}
    </div>
  );
}
