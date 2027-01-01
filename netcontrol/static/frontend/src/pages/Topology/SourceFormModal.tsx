import { useId, useState } from 'react';

import {
  type CloudProvider,
  type MerakiOrg,
  type OrgBuildOptions,
  isFabricProvider,
  useCreateMerakiOrg,
  useUpdateMerakiOrg,
} from '@/api/meraki';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';

import { SourceSetupModal } from './SourceSetupModal';
import { fillEmptyNumbers, isSourceFormReady, numberFieldValue, sourceUpdatePayload, type SourceFormValues } from './sourceForm';
import { SOURCE_FORM_CONFIGS, sourceFormFields, type SourceField } from './sourceFormConfigs';

export interface SourceFormModalProps {
  provider: CloudProvider;
  existing: MerakiOrg | null;
  defaultOptions: OrgBuildOptions;
  onClose: () => void;
}

const HELP_STYLE = { fontSize: '0.85em', marginTop: '0.25rem' } as const;

/**
 * Add or edit a topology source (Meraki, Cato, FMC, Panorama, Appgate, OPNsense), laid
 * out from its provider config. Adding goes on to the setup steps (check the
 * credentials, first collection, import devices); a failed check comes back
 * here to edit the source just added. Editing an existing source just saves.
 */
export function SourceFormModal({ provider, existing, defaultOptions, onClose }: SourceFormModalProps) {
  const config = SOURCE_FORM_CONFIGS[provider];
  // The source this dialog added; from then on the form edits it.
  const [created, setCreated] = useState<MerakiOrg | null>(null);
  const [setupRun, setSetupRun] = useState(0);
  const [inSetup, setInSetup] = useState(false);
  const saved = existing ?? created;
  const isEdit = saved !== null;
  const [values, setValues] = useState<SourceFormValues>(() => config.fromRecord(existing, defaultOptions));
  const [errMsg, setErrMsg] = useState<string | null>(null);
  // Secret fields whose typed value is shown, so a pasted key can be checked.
  const [revealed, setRevealed] = useState<ReadonlySet<string>>(() => new Set());
  const toggleReveal = (name: string) =>
    setRevealed((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });

  const create = useCreateMerakiOrg();
  const update = useUpdateMerakiOrg();
  const pending = create.isPending || update.isPending;
  const invalid = config.validate?.(values, isEdit) ?? null;
  const ready = isSourceFormReady(sourceFormFields(config), values, isEdit) && !invalid;

  const formId = useId();
  const setValue = (name: string, value: string | number | boolean) => setValues((prev) => ({ ...prev, [name]: value }));

  const submit = async () => {
    setErrMsg(null);
    const body = config.toPayload(fillEmptyNumbers(sourceFormFields(config), values));
    try {
      const result = saved
        ? await update.mutateAsync({ id: saved.id, body: sourceUpdatePayload(saved, body) })
        : await create.mutateAsync(body);
      if (existing) {
        onClose();
        return;
      }
      setCreated(result.org);
      if (provider === 'bigip' || isFabricProvider(provider)) {
        setValues(config.fromRecord(result.org, defaultOptions));
        setRevealed(new Set());
      }
      setSetupRun((run) => run + 1);
      setInSetup(true);
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : String(err));
    }
  };

  // Enter in a field submits too, so hold it to what the button allows.
  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready || pending) return;
    void submit();
  };

  const renderField = (field: SourceField) => {
    const id = `${config.idPrefix}-${field.name.replace(/_/g, '-')}`;
    const value = values[field.name];

    if (field.type === 'checkbox') {
      return (
        <div className="form-group" key={field.name} style={{ marginBottom: '0.4rem' }}>
          <label style={{ display: 'flex', alignItems: 'flex-start', gap: '0.5rem' }}>
            <input
              type="checkbox"
              checked={Boolean(value)}
              onChange={(e) => setValue(field.name, e.target.checked)}
              style={{ marginTop: '0.2rem' }}
            />
            <span>
              {field.label}
              {field.help && (
                <span className="text-muted" style={{ display: 'block', fontSize: '0.85em' }}>
                  {field.help}
                </span>
              )}
            </span>
          </label>
        </div>
      );
    }

    if (field.type === 'textarea') {
      return (
        <div className="form-group" key={field.name}>
          <label className="form-label" htmlFor={id}>
            {field.label}
          </label>
          <textarea
            id={id}
            className="form-input"
            rows={4}
            value={typeof value === 'string' ? value : ''}
            onChange={(e) => setValue(field.name, e.target.value)}
            placeholder={field.placeholder}
            spellCheck={false}
            autoComplete="off"
            style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '0.85em', resize: 'vertical' }}
          />
          {field.help && (
            <div className="text-muted" style={HELP_STYLE}>
              {field.help}
            </div>
          )}
        </div>
      );
    }

    const isRequired = field.required === true || (field.required === 'create' && !isEdit);
    const isSecret = field.type === 'password';
    const placeholder = isSecret
      ? isEdit && saved?.has_api_key
        ? '(unchanged if empty)'
        : ''
      : field.placeholder;

    return (
      <div className="form-group" key={field.name}>
        <label className="form-label" htmlFor={id}>
          {field.label} {isRequired && <span style={{ color: 'var(--danger)' }}>*</span>}
        </label>
        <div style={isSecret ? { display: 'flex', gap: '0.5rem', alignItems: 'center' } : undefined}>
          <input
            id={id}
            className="form-input"
            type={
              isSecret && revealed.has(field.name)
                ? 'text'
                : field.type === 'url'
                  ? 'text'
                  : (field.type ?? 'text')
            }
            value={typeof value === 'boolean' ? '' : (value ?? '')}
            min={field.min}
            max={field.max}
            onChange={(e) =>
              setValue(
                field.name,
                field.type === 'number' ? numberFieldValue(e.target.value) : e.target.value,
              )
            }
            placeholder={placeholder}
            autoComplete={isSecret ? 'new-password' : field.autoComplete}
            spellCheck={isSecret ? false : undefined}
            style={isSecret ? { flex: 1, minWidth: 0 } : undefined}
          />
          {isSecret && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => toggleReveal(field.name)}
              aria-controls={id}
              aria-pressed={revealed.has(field.name)}
              aria-label={`${revealed.has(field.name) ? 'Hide' : 'Show'} ${field.label}`}
            >
              {revealed.has(field.name) ? 'Hide' : 'Show'}
            </button>
          )}
        </div>
        {field.help && (
          <div className="text-muted" style={HELP_STYLE}>
            {field.help}
          </div>
        )}
      </div>
    );
  };

  if (inSetup && created) {
    return <SourceSetupModal key={setupRun} org={created} onEdit={() => setInSetup(false)} onClose={onClose} />;
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`${isEdit ? 'Edit' : 'Add'} ${config.noun}`}
      size="medium"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={!ready || pending}>
            {existing ? 'Save' : created ? 'Save and check again' : config.addLabel}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {config.blocks.map((block, i) => {
          switch (block.kind) {
            case 'heading':
              return (
                <h4 key={i} style={{ margin: '0.75rem 0 0.5rem' }}>
                  {block.text}
                </h4>
              );
            case 'note':
              return (
                <div key={i} className="text-muted" style={{ fontSize: '0.85em', marginBottom: '0.75rem' }}>
                  {block.content}
                </div>
              );
            case 'node':
              return <div key={i}>{block.content}</div>;
            case 'fields':
              if (block.columns === 2) {
                return (
                  <div key={i} style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem' }}>
                    {block.fields.map(renderField)}
                  </div>
                );
              }
              return (
                <div key={i} style={block.maxWidth ? { maxWidth: block.maxWidth } : undefined}>
                  {block.fields.map(renderField)}
                </div>
              );
          }
        })}

        {invalid && (
          <div role="alert" style={{ color: 'var(--danger)', fontSize: '0.85em', marginBottom: '0.75rem' }}>
            {invalid}
          </div>
        )}

        {errMsg && (
          <Callout tone="danger">
            <strong>{isEdit ? 'Update failed' : 'Create failed'}:</strong> {errMsg}
          </Callout>
        )}
      </form>
    </Modal>
  );
}
