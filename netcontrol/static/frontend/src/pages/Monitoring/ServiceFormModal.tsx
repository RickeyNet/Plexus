import { useId, useState, type FormEvent } from 'react';

import { useCreateService, useUpdateService, type Service } from '@/api/serviceMonitoring';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { Field } from '@/pages/Routing/RoutingParts';

import { ServiceMembersEditor } from './ServiceMembersEditor';
import {
  emptyServiceForm,
  isServiceFormValid,
  SERVICE_DESCRIPTION_MAX,
  SERVICE_NAME_MAX,
  serviceFormBody,
  serviceFormFrom,
  validateServiceForm,
  type ServiceForm,
  type ServiceFormErrors,
} from './services';

const NO_ERRORS: ServiceFormErrors = { rows: {} };

// Add (service == null) or edit a service. The parent mounts it per open,
// keyed by service, so the form starts from the service each time.
export function ServiceFormModal({ service, onClose }: { service: Service | null; onClose: () => void }) {
  const formId = useId();
  const createMut = useCreateService();
  const updateMut = useUpdateService();
  const [form, setForm] = useState<ServiceForm>(() => (service ? serviceFormFrom(service) : emptyServiceForm()));
  const [errors, setErrors] = useState<ServiceFormErrors>(NO_ERRORS);
  const [saveError, setSaveError] = useState('');

  function set(patch: Partial<ServiceForm>) {
    setForm((f) => ({ ...f, ...patch }));
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const found = validateServiceForm(form);
    setErrors(found);
    if (!isServiceFormValid(found)) return;
    const data = serviceFormBody(form);
    const onError = (err: Error) => { setSaveError(err.message); };
    if (service) updateMut.mutate({ id: service.id, data }, { onSuccess: onClose, onError });
    else createMut.mutate(data, { onSuccess: onClose, onError });
  }

  const pending = createMut.isPending || updateMut.isPending;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={service ? 'Edit service' : 'Add service'}
      size="medium"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <BusyButton type="submit" form={formId} className="btn btn-primary" busy={pending} busyLabel="Saving…">
            {service ? 'Save service' : 'Add service'}
          </BusyButton>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit} noValidate>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <Field id={`${formId}-name`} label="Name" error={errors.name}>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={form.name}
            maxLength={SERVICE_NAME_MAX}
            aria-invalid={!!errors.name}
            onChange={(e) => { set({ name: e.target.value }); setErrors((x) => ({ ...x, name: undefined })); }}
          />
        </Field>
        <Field id={`${formId}-description`} label="Description" error={errors.description}>
          <textarea
            id={`${formId}-description`}
            className="form-textarea"
            rows={2}
            value={form.description}
            maxLength={SERVICE_DESCRIPTION_MAX}
            onChange={(e) => set({ description: e.target.value })}
          />
        </Field>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.75rem' }}>
          <input type="checkbox" checked={form.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Enabled
        </label>

        <ServiceMembersEditor
          formId={formId}
          rows={form.members}
          rowErrors={errors.rows}
          error={errors.members}
          onChange={(members) => { set({ members }); setErrors((x) => ({ ...x, rows: {}, members: undefined })); }}
        />

        <div className="form-label" style={{ marginTop: '0.75rem' }}>SLA</div>
        <div className="form-help" style={{ marginBottom: '0.5rem' }}>
          Leave a target and its warning empty for no target. Uptime: met at or above the target, warning at or
          above the warning, breach below it. Latency (the mean of the probe members): met at or below the target,
          warning at or below the warning, breach above it.
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <div style={{ flex: '1 1 8rem' }}>
            <Field id={`${formId}-ut`} label="Uptime target (%)">
              <input id={`${formId}-ut`} className="form-input" type="number" min={0} max={100} step="0.01" value={form.uptimeTarget}
                aria-invalid={!!errors.uptime} onChange={(e) => set({ uptimeTarget: e.target.value })} />
            </Field>
          </div>
          <div style={{ flex: '1 1 8rem' }}>
            <Field id={`${formId}-uw`} label="Uptime warning (%)">
              <input id={`${formId}-uw`} className="form-input" type="number" min={0} max={100} step="0.01" value={form.uptimeWarning}
                aria-invalid={!!errors.uptime} onChange={(e) => set({ uptimeWarning: e.target.value })} />
            </Field>
          </div>
          <div style={{ flex: '1 1 8rem' }}>
            <Field id={`${formId}-lt`} label="Latency target (ms)">
              <input id={`${formId}-lt`} className="form-input" type="number" min={0} step="0.1" value={form.latencyTarget}
                aria-invalid={!!errors.latency} onChange={(e) => set({ latencyTarget: e.target.value })} />
            </Field>
          </div>
          <div style={{ flex: '1 1 8rem' }}>
            <Field id={`${formId}-lw`} label="Latency warning (ms)">
              <input id={`${formId}-lw`} className="form-input" type="number" min={0} step="0.1" value={form.latencyWarning}
                aria-invalid={!!errors.latency} onChange={(e) => set({ latencyWarning: e.target.value })} />
            </Field>
          </div>
          <div style={{ flex: '1 1 7rem' }}>
            <Field id={`${formId}-window`} label="Window (days)" error={errors.windowDays}>
              <input id={`${formId}-window`} className="form-input" type="number" min={1} max={365} step={1} value={form.windowDays}
                aria-invalid={!!errors.windowDays} onChange={(e) => set({ windowDays: e.target.value })} />
            </Field>
          </div>
        </div>
        <FieldError>{errors.uptime}</FieldError>
        <FieldError>{errors.latency}</FieldError>
      </form>
    </Modal>
  );
}
