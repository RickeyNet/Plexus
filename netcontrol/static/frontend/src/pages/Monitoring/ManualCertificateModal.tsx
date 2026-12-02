import { useId, useState, type FormEvent } from 'react';

import { useSaveManualCertificate, type Certificate } from '@/api/certificates';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { Field, HostSelect } from '@/pages/Routing/RoutingParts';

import {
  emptyManualForm,
  manualBody,
  manualFormFrom,
  validateManualForm,
  type ManualForm,
  type ManualFormErrors,
} from './certificates';

// Add (cert == null) or edit a manual certificate entry: a certificate no
// check reaches (a RADIUS server, a VPN CA, an appliance without HTTPS).
// The parent mounts it per open, keyed by entry.
export function ManualCertificateModal({ cert, onClose }: { cert: Certificate | null; onClose: () => void }) {
  const fid = useId();
  const save = useSaveManualCertificate();
  const [form, setForm] = useState<ManualForm>(() => (cert ? manualFormFrom(cert) : emptyManualForm()));
  const [errors, setErrors] = useState<ManualFormErrors>({});
  const [saveError, setSaveError] = useState('');
  const id = (name: string) => `${fid}-${name}`;

  function set(patch: Partial<ManualForm>) {
    setForm((f) => ({ ...f, ...patch }));
    setErrors((e) => {
      const next = { ...e };
      for (const k of Object.keys(patch) as (keyof ManualForm)[]) delete next[k];
      return next;
    });
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const found = validateManualForm(form);
    setErrors(found);
    if (Object.keys(found).length) return;
    save.mutate(
      { id: cert?.id ?? null, input: manualBody(form) },
      { onSuccess: onClose, onError: (err) => setSaveError((err as Error).message) },
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={cert ? 'Edit certificate entry' : 'Add certificate entry'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <BusyButton type="submit" form={fid} className="btn btn-primary" busy={save.isPending} busyLabel="Saving…">
            {cert ? 'Save entry' : 'Add entry'}
          </BusyButton>
        </>
      }
    >
      <form id={fid} onSubmit={handleSubmit} noValidate>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <Field id={id('name')} label="Name" error={errors.name}>
          <input id={id('name')} className="form-input" value={form.name} maxLength={120} aria-invalid={!!errors.name}
            onChange={(e) => set({ name: e.target.value })} />
        </Field>
        <Field id={id('expiry')} label="Expires on" error={errors.not_after} help="Alerts follow the same thresholds as checked certificates.">
          <input id={id('expiry')} className="form-input" type="date" value={form.not_after} aria-invalid={!!errors.not_after}
            onChange={(e) => set({ not_after: e.target.value })} />
        </Field>
        <Field id={id('host')} label="Inventory host (optional)"
          help="The device that holds it: its alerts are raised on it. Without one they go to the notification channels only.">
          <HostSelect id={id('host')} value={form.host_id} allowNone noneLabel="None" onChange={(v) => set({ host_id: v })} />
        </Field>
        <Field id={id('location')} label="Where it lives" error={errors.location} help="For example: the RADIUS server's EAP certificate, or the VPN gateway's CA.">
          <input id={id('location')} className="form-input" value={form.location} maxLength={500}
            onChange={(e) => set({ location: e.target.value })} />
        </Field>
        <div style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
          <div style={{ flex: '1 1 12rem' }}>
            <Field id={id('cn')} label="Common name (optional)">
              <input id={id('cn')} className="form-input" value={form.common_name} maxLength={500}
                onChange={(e) => set({ common_name: e.target.value })} />
            </Field>
          </div>
          <div style={{ flex: '1 1 12rem' }}>
            <Field id={id('issuer')} label="Issuer (optional)">
              <input id={id('issuer')} className="form-input" value={form.issuer} maxLength={500}
                onChange={(e) => set({ issuer: e.target.value })} />
            </Field>
          </div>
        </div>
        <Field id={id('notes')} label="Notes" error={errors.notes}>
          <textarea id={id('notes')} className="form-textarea" rows={3} value={form.notes} maxLength={2000}
            onChange={(e) => set({ notes: e.target.value })} />
        </Field>
      </form>
    </Modal>
  );
}
