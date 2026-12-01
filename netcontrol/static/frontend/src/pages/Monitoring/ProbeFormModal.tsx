import { useId, useState, type FormEvent, type ReactNode } from 'react';

import {
  useCreateProbe,
  useTestProbe,
  useUpdateProbe,
  type DnsRecordType,
  type Probe,
  type ProbeSeverity,
  type ProbeType,
} from '@/api/serviceMonitoring';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { formatBackendDateTime } from '@/lib/datetime';
import { Field, HostSelect } from '@/pages/Routing/RoutingParts';

import {
  DNS_RECORD_TYPES,
  emptyProbeForm,
  PROBE_TARGET_MAX,
  PROBE_TYPES,
  PROBE_URL_MAX,
  probeFormBody,
  probeFormFrom,
  validateProbeForm,
  visibleOptionFields,
  type ProbeForm,
  type ProbeFormErrors,
  type ProbeOptionField,
} from './probes';
import { formatLossPct, formatMs } from './serviceMonitoring';

const TARGET_HELP: Record<ProbeType, { label: string; help: string; placeholder: string }> = {
  http: {
    label: 'URL',
    help: 'An http:// or https:// URL. Redirects are not followed: a redirect answer is the status that is checked.',
    placeholder: 'https://portal.example.com/health',
  },
  tcp: { label: 'Host', help: 'A host name or IP address.', placeholder: 'app.example.com' },
  dns: { label: 'Name to look up', help: 'The DNS name the probe resolves.', placeholder: 'www.example.com' },
  icmp: { label: 'Host', help: 'A host name or IP address to ping.', placeholder: '192.0.2.10' },
};

const Row = ({ children }: { children: ReactNode }) => (
  <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>{children}</div>
);
const Cell = ({ children, basis = '10rem' }: { children: ReactNode; basis?: string }) => (
  <div style={{ flex: `1 1 ${basis}` }}>{children}</div>
);

// Add (probe == null) or edit a probe (admin only). The parent mounts it per
// open, keyed by probe, so the form starts from the probe each time.
export function ProbeFormModal({ probe, onClose }: { probe: Probe | null; onClose: () => void }) {
  const fid = useId();
  const createMut = useCreateProbe();
  const updateMut = useUpdateProbe();
  const testMut = useTestProbe();
  const [form, setForm] = useState<ProbeForm>(() => (probe ? probeFormFrom(probe) : emptyProbeForm()));
  const [errors, setErrors] = useState<ProbeFormErrors>({});
  const [saveError, setSaveError] = useState('');

  function set(patch: Partial<ProbeForm>) {
    setForm((f) => ({ ...f, ...patch }));
    setErrors((e) => {
      const next = { ...e };
      for (const k of Object.keys(patch) as (keyof ProbeForm)[]) delete next[k];
      return next;
    });
    testMut.reset();
  }

  /** The body of the form, or null after showing its errors. */
  function checkedBody() {
    const found = validateProbeForm(form);
    setErrors(found);
    return Object.keys(found).length ? null : probeFormBody(form);
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const data = checkedBody();
    if (!data) return;
    const onError = (err: Error) => { setSaveError(err.message); };
    if (probe) updateMut.mutate({ id: probe.id, data }, { onSuccess: onClose, onError });
    else createMut.mutate(data, { onSuccess: onClose, onError });
  }

  function handleTest() {
    const data = checkedBody();
    if (data) testMut.mutate(data);
  }

  const pending = createMut.isPending || updateMut.isPending;
  const target = TARGET_HELP[form.probe_type];
  const fields = visibleOptionFields(form);
  const id = (name: string) => `${fid}-${name}`;

  const optionField: Record<ProbeOptionField, ReactNode> = {
    method: (
      <Field id={id('method')} label="Method">
        <select id={id('method')} className="form-select" value={form.method} onChange={(e) => set({ method: e.target.value as 'GET' | 'HEAD' })}>
          <option value="GET">GET</option>
          <option value="HEAD">HEAD</option>
        </select>
      </Field>
    ),
    expected_status: (
      <Field id={id('expected_status')} label="Expected status" error={errors.expected_status}
        help="Status codes and ranges that count as up, comma separated, e.g. 200,301-302.">
        <input id={id('expected_status')} className="form-input" value={form.expected_status}
          aria-invalid={!!errors.expected_status} onChange={(e) => set({ expected_status: e.target.value })} />
      </Field>
    ),
    body_contains: (
      <Field id={id('body_contains')} label="Body contains (optional)"
        help="Up only when the response body contains this text. The body is not stored.">
        <input id={id('body_contains')} className="form-input" value={form.body_contains} onChange={(e) => set({ body_contains: e.target.value })} />
      </Field>
    ),
    tls: (
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.75rem' }}>
        <input type="checkbox" checked={form.tls} onChange={(e) => set({ tls: e.target.checked })} />
        TLS: do a TLS handshake after connecting and read the certificate
      </label>
    ),
    verify_tls: (
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.75rem' }}>
        <input type="checkbox" checked={form.verify_tls} onChange={(e) => set({ verify_tls: e.target.checked })} />
        Verify the certificate (chain and name)
      </label>
    ),
    cert_warn_days: (
      <Field id={id('cert_warn_days')} label="Certificate warning (days)" error={errors.cert_warn_days}
        help={`Alert when the certificate expires within this many days; 0 for no certificate alert.${form.probe_type === 'http' ? ' HTTPS only.' : ''}`}>
        <input id={id('cert_warn_days')} className="form-input" type="number" min={0} max={365} value={form.cert_warn_days}
          aria-invalid={!!errors.cert_warn_days} onChange={(e) => set({ cert_warn_days: e.target.value })} />
      </Field>
    ),
    server: (
      <Field id={id('server')} label="DNS server (optional)" error={errors.server}
        help="An IP address to ask. Empty uses the Plexus server's own resolver, which can only look up A and AAAA.">
        <input id={id('server')} className="form-input" value={form.server} placeholder="198.51.100.53"
          aria-invalid={!!errors.server} onChange={(e) => set({ server: e.target.value })} />
      </Field>
    ),
    record_type: (
      <Field id={id('record_type')} label="Record type" error={errors.record_type}>
        <select id={id('record_type')} className="form-select" value={form.record_type}
          aria-invalid={!!errors.record_type} onChange={(e) => set({ record_type: e.target.value as DnsRecordType })}>
          {DNS_RECORD_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
      </Field>
    ),
    expected: (
      <Field id={id('expected')} label="Expected answer (optional)"
        help="Up only when an answer contains this text. Empty: any answer is up.">
        <input id={id('expected')} className="form-input" value={form.expected} onChange={(e) => set({ expected: e.target.value })} />
      </Field>
    ),
    count: (
      <Field id={id('count')} label="Echo requests per check" error={errors.count}>
        <input id={id('count')} className="form-input" type="number" min={1} max={10} value={form.count}
          aria-invalid={!!errors.count} onChange={(e) => set({ count: e.target.value })} />
      </Field>
    ),
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={probe ? 'Edit probe' : 'Add probe'}
      size="medium"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <BusyButton className="btn btn-secondary" busy={testMut.isPending} busyLabel="Testing…" onClick={handleTest}>
            Test
          </BusyButton>
          <BusyButton type="submit" form={fid} className="btn btn-primary" busy={pending} busyLabel="Saving…">
            {probe ? 'Save probe' : 'Add probe'}
          </BusyButton>
        </>
      }
    >
      <form id={fid} onSubmit={handleSubmit} noValidate>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <Row>
          <Cell basis="14rem">
            <Field id={id('name')} label="Name" error={errors.name}>
              <input id={id('name')} className="form-input" value={form.name} aria-invalid={!!errors.name} onChange={(e) => set({ name: e.target.value })} />
            </Field>
          </Cell>
          <Cell>
            <Field id={id('type')} label="Type">
              <select id={id('type')} className="form-select" value={form.probe_type} onChange={(e) => set({ probe_type: e.target.value as ProbeType })}>
                {PROBE_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
              </select>
            </Field>
          </Cell>
        </Row>
        <Row>
          <Cell basis="16rem">
            <Field id={id('target')} label={target.label} error={errors.target} help={target.help}>
              <input id={id('target')} className="form-input" value={form.target} placeholder={target.placeholder}
                maxLength={form.probe_type === 'http' ? PROBE_URL_MAX : PROBE_TARGET_MAX}
                aria-invalid={!!errors.target} onChange={(e) => set({ target: e.target.value })} />
            </Field>
          </Cell>
          {form.probe_type === 'tcp' && (
            <Cell basis="6rem">
              <Field id={id('port')} label="Port" error={errors.port}>
                <input id={id('port')} className="form-input" type="number" min={1} max={65535} value={form.port}
                  aria-invalid={!!errors.port} onChange={(e) => set({ port: e.target.value })} />
              </Field>
            </Cell>
          )}
        </Row>

        {fields.map((f) => <div key={f}>{optionField[f]}</div>)}

        <Field id={id('host')} label="Inventory host (optional)"
          help="The host the probe belongs to: its alerts are raised on it. Without one they go to the notification channels only.">
          <HostSelect id={id('host')} value={form.host_id} allowNone noneLabel="None" onChange={(v) => set({ host_id: v })} />
        </Field>
        <Row>
          <Cell basis="7rem">
            <Field id={id('interval')} label="Interval (s)" error={errors.interval_seconds}>
              <input id={id('interval')} className="form-input" type="number" min={30} max={86400} value={form.interval_seconds}
                aria-invalid={!!errors.interval_seconds} onChange={(e) => set({ interval_seconds: e.target.value })} />
            </Field>
          </Cell>
          <Cell basis="7rem">
            <Field id={id('timeout')} label="Timeout (s)" error={errors.timeout_seconds}>
              <input id={id('timeout')} className="form-input" type="number" min={1} max={30} value={form.timeout_seconds}
                aria-invalid={!!errors.timeout_seconds} onChange={(e) => set({ timeout_seconds: e.target.value })} />
            </Field>
          </Cell>
          <Cell basis="7rem">
            <Field id={id('failures')} label="Failures to alert" error={errors.failures_to_alert}>
              <input id={id('failures')} className="form-input" type="number" min={1} max={10} value={form.failures_to_alert}
                aria-invalid={!!errors.failures_to_alert} onChange={(e) => set({ failures_to_alert: e.target.value })} />
            </Field>
          </Cell>
          <Cell basis="7rem">
            <Field id={id('severity')} label="Severity">
              <select id={id('severity')} className="form-select" value={form.severity} onChange={(e) => set({ severity: e.target.value as ProbeSeverity })}>
                <option value="critical">Critical</option>
                <option value="warning">Warning</option>
              </select>
            </Field>
          </Cell>
          <Cell basis="8rem">
            <Field id={id('latency')} label="Latency warning (ms)" error={errors.latency_warn_ms}>
              <input id={id('latency')} className="form-input" type="number" min={0} step="0.1" value={form.latency_warn_ms}
                placeholder="None" aria-invalid={!!errors.latency_warn_ms} onChange={(e) => set({ latency_warn_ms: e.target.value })} />
            </Field>
          </Cell>
        </Row>
        <div className="form-help" style={{ marginTop: '-0.5rem', marginBottom: '0.75rem' }}>
          An alert is raised after this many failed checks in a row; the latency warning (optional) after as many
          checks in a row above it.
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}>
          <input type="checkbox" checked={form.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Enabled
        </label>

        {testMut.error && <Callout tone="danger" title="Test not run">{testMut.error.message}</Callout>}
        {testMut.data && (
          <Callout tone={testMut.data.status === 'up' ? 'success' : 'danger'} title={`Test result: ${testMut.data.status}`} role="status">
            {testMut.data.detail || '-'}
            {' · Latency '}{formatMs(testMut.data.latency_ms)}
            {testMut.data.packet_loss_pct != null && ` · Loss ${formatLossPct(testMut.data.packet_loss_pct)}`}
            {testMut.data.cert_expires_at && ` · Certificate expires ${formatBackendDateTime(testMut.data.cert_expires_at)}`}
            <div className="text-muted" style={{ fontSize: '0.85em' }}>Nothing was saved.</div>
          </Callout>
        )}
      </form>
    </Modal>
  );
}
