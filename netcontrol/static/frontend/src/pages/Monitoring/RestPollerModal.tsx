import { useId, useState, type FormEvent } from 'react';

import { groupLabel, useHostOptions, useInventoryGroupsFull } from '@/api/inventory';
import { useCreateRestPoller, useUpdateRestPoller, type RestPoller, type RestPollerPayload } from '@/api/restPollers';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';

import { DEFAULT_REST_ENTRIES, restEntriesError } from './restPollers';

interface Props {
  /** The poller to edit; null for a new one. Open while `isOpen`. */
  poller: RestPoller | null;
  isOpen: boolean;
  onClose: () => void;
}

const HINT_STYLE = { fontSize: '0.85em', marginTop: '0.25rem' } as const;

export function RestPollerModal({ poller, isOpen, onClose }: Props) {
  const createMut = useCreateRestPoller();
  const updateMut = useUpdateRestPoller();
  const groups = useInventoryGroupsFull(true, isOpen);
  const hosts = useHostOptions(isOpen);
  const formId = useId();

  const [name, setName] = useState(poller?.name ?? '');
  const [description, setDescription] = useState(poller?.description ?? '');
  const [enabled, setEnabled] = useState(poller?.enabled ?? true);
  const [url, setUrl] = useState(poller?.url ?? 'https://{address}/api/status');
  const [authHeader, setAuthHeader] = useState(poller?.auth_header ?? 'Authorization');
  const [secret, setSecret] = useState(poller?.secret ?? '');
  const [verifyTls, setVerifyTls] = useState(poller?.verify_tls ?? true);
  const [timeout, setTimeoutSeconds] = useState(String(poller?.timeout_seconds ?? 10));
  const [entriesJson, setEntriesJson] = useState(poller?.entries_json ?? DEFAULT_REST_ENTRIES);
  const [hostIds, setHostIds] = useState<number[]>(poller?.host_ids ?? []);
  const [groupIds, setGroupIds] = useState<number[]>(poller?.group_ids ?? []);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState('');

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const seconds = Number(timeout);
    const found: Record<string, string> = {};
    if (!name.trim()) found.name = 'Name is required';
    if (!/^https?:\/\//i.test(url.trim())) found.url = 'Enter an http:// or https:// address';
    if (!Number.isInteger(seconds) || seconds < 1 || seconds > 30) found.timeout = 'Enter a whole number from 1 to 30';
    const entriesErr = restEntriesError(entriesJson);
    if (entriesErr) found.entries = entriesErr;
    if (hostIds.length + groupIds.length === 0) found.assign = 'Pick at least one device or group';
    setErrors(found);
    if (Object.keys(found).length) return;
    const data: RestPollerPayload = {
      name: name.trim(),
      description: description.trim(),
      enabled,
      url: url.trim(),
      auth_header: authHeader.trim(),
      secret,
      verify_tls: verifyTls,
      timeout_seconds: seconds,
      entries_json: entriesJson.trim(),
      host_ids: hostIds,
      group_ids: groupIds,
    };
    const onError = (err: unknown) => setSaveError((err as Error).message);
    if (poller) updateMut.mutate({ id: poller.id, data }, { onSuccess: onClose, onError });
    else createMut.mutate(data, { onSuccess: onClose, onError });
  }

  const pending = createMut.isPending || updateMut.isPending;
  const clearError = (key: string) => setErrors((prev) => (prev[key] ? { ...prev, [key]: '' } : prev));

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={poller ? 'Edit REST poller' : 'New REST poller'}
      size="large"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={pending}>
            {pending ? 'Saving…' : poller ? 'Save poller' : 'Create poller'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: '0.75rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
            <input
              id={`${formId}-name`}
              className="form-input"
              value={name}
              onChange={(e) => { setName(e.target.value); clearError('name'); }}
              aria-invalid={!!errors.name}
            />
            <FieldError>{errors.name}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-enabled`}>
              <input id={`${formId}-enabled`} type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />{' '}
              Enabled
            </label>
          </div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
          <input id={`${formId}-description`} className="form-input" value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-url`}>URL</label>
          <input
            id={`${formId}-url`}
            className="form-input"
            value={url}
            onChange={(e) => { setUrl(e.target.value); clearError('url'); }}
            aria-invalid={!!errors.url}
            style={{ fontFamily: 'monospace' }}
          />
          <FieldError>{errors.url}</FieldError>
          <p className="text-muted" style={HINT_STYLE}>
            Fetched with GET at each poll of an assigned device. {'{address}'} and {'{hostname}'} are replaced by the
            device&apos;s, so one poller reads the same API on many devices; a URL without them is fetched once and
            shared. The outbound address check applies to every request, and redirects are not followed.
          </p>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr', gap: '0.75rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-header`}>Secret header</label>
            <input id={`${formId}-header`} className="form-input" value={authHeader} onChange={(e) => setAuthHeader(e.target.value)} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-secret`}>Secret</label>
            <input
              id={`${formId}-secret`}
              className="form-input"
              type="password"
              autoComplete="new-password"
              value={secret}
              onChange={(e) => setSecret(e.target.value)}
              placeholder="Bearer <token>"
            />
          </div>
        </div>
        <p className="text-muted" style={{ ...HINT_STYLE, marginTop: 0 }}>
          The secret is sent in the header exactly as typed and stored encrypted; it is never shown again. Leave the
          dots to keep it, clear the field to remove it. Changing the URL&apos;s address, the header, the TLS check or
          (for a URL with placeholders) the devices needs the secret typed again.
        </p>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-timeout`}>Timeout (seconds)</label>
            <input
              id={`${formId}-timeout`}
              className="form-input"
              inputMode="numeric"
              value={timeout}
              onChange={(e) => { setTimeoutSeconds(e.target.value); clearError('timeout'); }}
              aria-invalid={!!errors.timeout}
            />
            <FieldError>{errors.timeout}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-tls`}>
              <input id={`${formId}-tls`} type="checkbox" checked={verifyTls} onChange={(e) => setVerifyTls(e.target.checked)} />{' '}
              Verify the TLS certificate
            </label>
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-groups`}>Assigned groups</label>
            <select
              id={`${formId}-groups`}
              className="form-select"
              multiple
              size={4}
              value={groupIds.map(String)}
              onChange={(e) => { setGroupIds([...e.target.selectedOptions].map((o) => Number(o.value))); clearError('assign'); }}
            >
              {(groups.data ?? []).map((g) => <option key={g.id} value={g.id}>{groupLabel(g)}</option>)}
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-hosts`}>Assigned devices</label>
            <select
              id={`${formId}-hosts`}
              className="form-select"
              multiple
              size={4}
              value={hostIds.map(String)}
              onChange={(e) => { setHostIds([...e.target.selectedOptions].map((o) => Number(o.value))); clearError('assign'); }}
            >
              {(hosts.data ?? []).map((h) => <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>)}
            </select>
          </div>
        </div>
        <FieldError>{errors.assign}</FieldError>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-entries`}>Value mappings (JSON)</label>
          <textarea
            id={`${formId}-entries`}
            className="form-textarea"
            rows={8}
            value={entriesJson}
            onChange={(e) => { setEntriesJson(e.target.value); clearError('entries'); }}
            aria-invalid={!!errors.entries}
            style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}
          />
          <FieldError>{errors.entries}</FieldError>
          <p className="text-muted" style={HINT_STYLE}>
            A list of at most 50 entries, each{' '}
            <code>{'{"path": "$.system.cpu", "metric_name": "api_cpu", "label": "CPU", "type": "gauge"}'}</code>. path:{' '}
            <code>$</code>, then <code>.name</code> or <code>{'["any name"]'}</code> for a member, <code>[0]</code> for a list
            item (<code>[-1]</code> the last). One <code>[*]</code> reads every item as a row (at most 200), named by{' '}
            <code>label_path</code> inside the item (<code>name</code>) or its index; an alert rule compares the{' '}
            <code>aggregate</code> of the rows (max, min, sum or avg). type: gauge stores the number (true / false is
            1 / 0), counter its change per second between two polls, text the text, shown on the device page. transform:
            arithmetic on x (<code>x / 1024</code>). Each value is the metric custom_&lt;metric_name&gt; for alert rules,
            baselines and charts; a name a custom OID of the device already reads is skipped.
          </p>
        </div>
      </form>
    </Modal>
  );
}
