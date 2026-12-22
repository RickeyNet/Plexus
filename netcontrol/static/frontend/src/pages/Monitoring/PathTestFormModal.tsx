import { useId, useState, type FormEvent, type ReactNode } from 'react';

import { useCreatePathTest, useUpdatePathTest, type PathTest, type PathTestProtocol } from '@/api/serviceMonitoring';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { Field, HostSelect } from '@/pages/Routing/RoutingParts';

import { RunFromField } from './RunFromField';

import {
  emptyPathTestForm,
  PATH_TARGET_MAX,
  pathTestFormBody,
  pathTestFormFrom,
  validatePathTestForm,
  type PathTestForm,
  type PathTestFormErrors,
} from './pathTests';

const Cell = ({ children, basis = '8rem' }: { children: ReactNode; basis?: string }) => (
  <div style={{ flex: `1 1 ${basis}` }}>{children}</div>
);

// Add (test == null) or edit a path test (admin only). The parent mounts it
// per open, keyed by test, so the form starts from the test each time.
export function PathTestFormModal({ test, onClose }: { test: PathTest | null; onClose: () => void }) {
  const fid = useId();
  const createMut = useCreatePathTest();
  const updateMut = useUpdatePathTest();
  const [form, setForm] = useState<PathTestForm>(() => (test ? pathTestFormFrom(test) : emptyPathTestForm()));
  const [errors, setErrors] = useState<PathTestFormErrors>({});
  const [saveError, setSaveError] = useState('');

  function set(patch: Partial<PathTestForm>) {
    setForm((f) => ({ ...f, ...patch }));
    setErrors((e) => {
      const next = { ...e };
      for (const k of Object.keys(patch) as (keyof PathTestForm)[]) delete next[k];
      return next;
    });
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const found = validatePathTestForm(form);
    setErrors(found);
    if (Object.keys(found).length) return;
    const data = pathTestFormBody(form);
    const onError = (err: Error) => { setSaveError(err.message); };
    if (test) updateMut.mutate({ id: test.id, data }, { onSuccess: onClose, onError });
    else createMut.mutate(data, { onSuccess: onClose, onError });
  }

  const pending = createMut.isPending || updateMut.isPending;
  const id = (name: string) => `${fid}-${name}`;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={test ? 'Edit path test' : 'Add path test'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <BusyButton type="submit" form={fid} className="btn btn-primary" busy={pending} busyLabel="Saving…">
            {test ? 'Save path test' : 'Add path test'}
          </BusyButton>
        </>
      }
    >
      <form id={fid} onSubmit={handleSubmit} noValidate>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <Field id={id('name')} label="Name" error={errors.name}>
          <input id={id('name')} className="form-input" value={form.name} aria-invalid={!!errors.name} onChange={(e) => set({ name: e.target.value })} />
        </Field>
        <Field id={id('target')} label="Target" error={errors.target} help="A host name or IP address to trace the route to.">
          <input id={id('target')} className="form-input" value={form.target} maxLength={PATH_TARGET_MAX} placeholder="198.51.100.10"
            aria-invalid={!!errors.target} onChange={(e) => set({ target: e.target.value })} />
        </Field>
        <Field id={id('host')} label="Inventory host (optional)"
          help="The destination's inventory host: its alerts are raised on it. Without one they go to the notification channels only.">
          <HostSelect id={id('host')} value={form.host_id} allowNone noneLabel="None" onChange={(v) => set({ host_id: v })} />
        </Field>
        <RunFromField id={id('poller')} what="path test" value={form.poller_id} onChange={(v) => set({ poller_id: v })} />
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <Cell>
            <Field id={id('protocol')} label="Protocol">
              <select id={id('protocol')} className="form-select" value={form.protocol} onChange={(e) => set({ protocol: e.target.value as PathTestProtocol })}>
                <option value="icmp">ICMP</option>
                <option value="udp">UDP</option>
              </select>
            </Field>
          </Cell>
          {form.protocol === 'udp' && (
            <Cell>
              <Field id={id('port')} label="Port" error={errors.port}>
                <input id={id('port')} className="form-input" type="number" min={1} max={65535} value={form.port}
                  aria-invalid={!!errors.port} onChange={(e) => set({ port: e.target.value })} />
              </Field>
            </Cell>
          )}
          <Cell>
            <Field id={id('max_hops')} label="Max hops" error={errors.max_hops}>
              <input id={id('max_hops')} className="form-input" type="number" min={1} max={64} value={form.max_hops}
                aria-invalid={!!errors.max_hops} onChange={(e) => set({ max_hops: e.target.value })} />
            </Field>
          </Cell>
          <Cell>
            <Field id={id('interval')} label="Interval (s)" error={errors.interval_seconds}>
              <input id={id('interval')} className="form-input" type="number" min={300} max={86400} value={form.interval_seconds}
                aria-invalid={!!errors.interval_seconds} onChange={(e) => set({ interval_seconds: e.target.value })} />
            </Field>
          </Cell>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <Cell>
            <Field id={id('failures')} label="Failures to alert" error={errors.failures_to_alert}>
              <input id={id('failures')} className="form-input" type="number" min={1} max={10} value={form.failures_to_alert}
                aria-invalid={!!errors.failures_to_alert} onChange={(e) => set({ failures_to_alert: e.target.value })} />
            </Field>
          </Cell>
          <Cell>
            <Field id={id('latency')} label="Latency warning (ms)" error={errors.latency_warn_ms}>
              <input id={id('latency')} className="form-input" type="number" min={0} step="0.1" value={form.latency_warn_ms}
                placeholder="None" aria-invalid={!!errors.latency_warn_ms} onChange={(e) => set({ latency_warn_ms: e.target.value })} />
            </Field>
          </Cell>
        </div>
        <div className="form-help" style={{ marginTop: '-0.5rem', marginBottom: '0.75rem' }}>
          An alert is raised when the target is not reached this many runs in a row, or when the round trip time to
          the target stays above the latency warning (optional) as many runs in a row.
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.4rem' }}>
          <input type="checkbox" checked={form.alert_on_change} onChange={(e) => set({ alert_on_change: e.target.checked })} />
          Alert when the path changes (confirmed by two runs)
        </label>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}>
          <input type="checkbox" checked={form.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Enabled
        </label>
      </form>
    </Modal>
  );
}
