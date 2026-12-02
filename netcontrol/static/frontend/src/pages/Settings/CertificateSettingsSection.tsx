import { useId, useState, type FormEvent } from 'react';

import {
  useCertificateOverrides,
  useCertificateSettings,
  useSetCertificateOverride,
  useUpdateCertificateSettings,
  type CertificateOverride,
} from '@/api/certificates';
import { useInventoryGroups } from '@/api/inventory';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { parsePorts, portsText, validateCertificateSettings } from '@/pages/Monitoring/certificates';
import { HostSelect } from '@/pages/Routing/RoutingParts';

import { CheckboxField, CheckboxRow, FormRow, NumberField } from './FormFields';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

// Settings -> Monitoring -> Certificates: the schedule of the certificate
// checks of inventory hosts, the ports, the alert thresholds, and the
// per group / per host opt-out and extra ports.
export function CertificateSettingsSection() {
  return (
    <SectionCard title="Certificates">
      <div className="stack">
        <CertificateSettingsForm />
        <CertificateOverrides />
      </div>
    </SectionCard>
  );
}

function CertificateSettingsForm() {
  const fid = useId();
  const query = useCertificateSettings();
  const update = useUpdateCertificateSettings();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [ports, setPorts] = useState<string | null>(null);
  const [portsError, setPortsError] = useState('');
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft) {
    if (query.isError) return <QueryError what="certificate settings" query={query} />;
    return <LoadingState />;
  }
  const portsValue = ports ?? portsText(draft.ports);

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    setStatus(null);
    const parsed = parsePorts(portsValue);
    if (parsed.error) {
      setPortsError(parsed.error);
      return;
    }
    const next = { ...draft, ports: parsed.ports };
    const problem = validateCertificateSettings(next);
    if (problem) {
      setStatus({ kind: 'error', message: problem });
      return;
    }
    update.mutate(next, {
      onSuccess: (saved) => {
        markSaved(saved);
        setPorts(null);
        setStatus({ kind: 'success', message: 'Certificate settings saved' });
      },
      onError: (err) => setStatus({ kind: 'error', message: `Failed to save: ${(err as Error).message}` }),
    });
  }

  return (
    <form onSubmit={handleSubmit}>
      <p className="text-muted" style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        Each inventory host whose address is confirmed is sent a TLS handshake on these ports (nothing else: no request,
        no credential) and its certificate is read without verifying it. A closed port has no certificate and raises nothing.
      </p>
      <CheckboxRow>
        <CheckboxField label="Check certificates on a schedule" checked={draft.enabled} onChange={(v) => setDraft({ ...draft, enabled: v })} />
        <CheckboxField label="Alert on weak keys and signatures" checked={draft.weak_alerts} onChange={(v) => setDraft({ ...draft, weak_alerts: v })} />
        <CheckboxField label="Alert when a certificate is replaced" checked={draft.change_alerts} onChange={(v) => setDraft({ ...draft, change_alerts: v })} />
      </CheckboxRow>
      <FormRow>
        <div className="form-group" style={{ flex: '1 1 220px' }}>
          <label className="form-label" htmlFor={`${fid}-ports`}>Ports</label>
          <input
            id={`${fid}-ports`}
            className="form-input"
            value={portsValue}
            aria-invalid={!!portsError}
            aria-describedby={`${fid}-ports-error`}
            onChange={(e) => {
              setPorts(e.target.value);
              setPortsError('');
              const parsed = parsePorts(e.target.value);
              if (!parsed.error) setDraft({ ...draft, ports: parsed.ports });
            }}
          />
          <div className="form-help">Every host, comma separated (443, 8443). Groups and hosts can add more below.</div>
          <FieldError id={`${fid}-ports-error`}>{portsError}</FieldError>
        </div>
        <NumberField label="Every (hours)" value={draft.interval_hours} min={1} max={168} flex="0 1 150px"
          help="1 to 168; each host at its own time." onChange={(v) => setDraft({ ...draft, interval_hours: v })} />
        <NumberField label="Hosts at once" value={draft.concurrency} min={1} max={32} flex="0 1 150px"
          onChange={(v) => setDraft({ ...draft, concurrency: v })} />
        <NumberField label="Timeout (s)" value={draft.timeout_seconds} min={1} max={30} flex="0 1 150px"
          onChange={(v) => setDraft({ ...draft, timeout_seconds: v })} />
      </FormRow>
      <FormRow>
        <NumberField label="Warning (days left)" value={draft.warning_days} min={1} max={365} flex="0 1 180px"
          help="A warning alert from this many days before the end." onChange={(v) => setDraft({ ...draft, warning_days: v })} />
        <NumberField label="Critical (days left)" value={draft.critical_days} min={0} max={364} flex="0 1 180px"
          help="A critical alert from this many days, and once expired." onChange={(v) => setDraft({ ...draft, critical_days: v })} />
      </FormRow>
      <SaveBar name="Certificates" dirty={dirty || ports !== null} busy={update.isPending} label="Save Certificate Settings"
        status={status} onDiscard={() => { discard(); setPorts(null); setPortsError(''); }} />
    </form>
  );
}

const ENABLED_LABEL = (value: boolean | null) => (value === false ? 'Opted out' : value ? 'Checked' : 'As set above');

function CertificateOverrides() {
  const fid = useId();
  const query = useCertificateOverrides();
  const groups = useInventoryGroups();
  const setOverride = useSetCertificateOverride();
  const [scope, setScope] = useState<'group' | 'host'>('group');
  const [groupId, setGroupId] = useState<number | null>(null);
  const [hostId, setHostId] = useState<number | null>(null);
  const [enabled, setEnabled] = useState<'inherit' | 'off' | 'on'>('off');
  const [ports, setPorts] = useState('');
  const [error, setError] = useState('');

  function handleAdd(e: FormEvent) {
    e.preventDefault();
    setError('');
    const refId = scope === 'group' ? groupId : hostId;
    if (refId == null) {
      setError(scope === 'group' ? 'Choose a group' : 'Choose a device');
      return;
    }
    const parsed = parsePorts(ports);
    if (parsed.error) {
      setError(parsed.error);
      return;
    }
    const value = enabled === 'inherit' ? null : enabled === 'on';
    setOverride.mutate(
      { scope, refId, input: { enabled: value, ports: parsed.ports } },
      { onSuccess: () => setPorts(''), onError: (err) => setError((err as Error).message) },
    );
  }

  function handleRemove(o: CertificateOverride) {
    const refId = o.scope === 'group' ? o.group_id : o.host_id;
    if (refId == null) return;
    setOverride.mutate({ scope: o.scope, refId, input: { enabled: null, ports: [] } });
  }

  const rows = query.data?.overrides ?? [];
  return (
    <div className="stack stack-sm">
      <h4 style={{ margin: 0 }}>Groups and devices</h4>
      {query.isError && !query.data ? (
        <QueryError what="certificate overrides" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : rows.length > 0 ? (
        <DataTable aria-label="Certificate check overrides">
          <thead>
            <tr><th>Group or device</th><th>Checks</th><th>Extra ports</th><th aria-label="Actions" /></tr>
          </thead>
          <tbody>
            {rows.map((o) => (
              <tr key={`${o.scope}-${o.group_id ?? o.host_id}`}>
                <td>{o.scope === 'group' ? 'Group' : 'Device'} {o.name ?? `#${o.group_id ?? o.host_id}`}</td>
                <td>{ENABLED_LABEL(o.enabled)}</td>
                <td>{o.ports.length ? portsText(o.ports) : '-'}</td>
                <td style={{ textAlign: 'right' }}>
                  <button type="button" className="btn btn-sm btn-secondary" onClick={() => handleRemove(o)}
                    aria-label={`Remove the override of ${o.name ?? 'this entry'}`}>Remove</button>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      ) : (
        <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>Every host is checked on the ports above.</p>
      )}
      <form onSubmit={handleAdd}>
        <FormRow>
          <div className="form-group" style={{ flex: '0 1 140px' }}>
            <label className="form-label" htmlFor={`${fid}-scope`}>For</label>
            <select id={`${fid}-scope`} className="form-select" value={scope} onChange={(e) => setScope(e.target.value === 'host' ? 'host' : 'group')}>
              <option value="group">A group</option>
              <option value="host">A device</option>
            </select>
          </div>
          <div className="form-group" style={{ flex: '1 1 220px' }}>
            <label className="form-label" htmlFor={`${fid}-ref`}>{scope === 'group' ? 'Group' : 'Device'}</label>
            {scope === 'group' ? (
              <select id={`${fid}-ref`} className="form-select" value={groupId ?? ''}
                onChange={(e) => setGroupId(e.target.value ? Number(e.target.value) : null)}>
                <option value="">Choose a group</option>
                {(groups.data ?? []).map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
              </select>
            ) : (
              <HostSelect id={`${fid}-ref`} value={hostId} onChange={setHostId} />
            )}
          </div>
          <div className="form-group" style={{ flex: '0 1 180px' }}>
            <label className="form-label" htmlFor={`${fid}-enabled`}>Checks</label>
            <select id={`${fid}-enabled`} className="form-select" value={enabled}
              onChange={(e) => setEnabled(e.target.value as 'inherit' | 'off' | 'on')}>
              <option value="off">Opted out</option>
              <option value="inherit">As set above</option>
              <option value="on">Checked (over its group)</option>
            </select>
          </div>
          <div className="form-group" style={{ flex: '0 1 180px' }}>
            <label className="form-label" htmlFor={`${fid}-extra`}>Extra ports</label>
            <input id={`${fid}-extra`} className="form-input" value={ports} placeholder="8443"
              onChange={(e) => { setPorts(e.target.value); setError(''); }} />
          </div>
        </FormRow>
        <FieldError id={`${fid}-error`}>{error}</FieldError>
        <BusyButton type="submit" className="btn btn-secondary" busy={setOverride.isPending} busyLabel="Saving…">
          Save override
        </BusyButton>
      </form>
    </div>
  );
}
