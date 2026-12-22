// Fields the watch and new-address rule forms share.

import type { ReactNode } from 'react';

import type { EndpointSeverity } from '@/api/endpointTracking';
import { FieldError } from '@/components/FieldError';

import { SEVERITIES } from './endpointTracking';

/** A text or number field with its label, error and help. */
export function InputField({
  id,
  label,
  error,
  help,
  onText,
  ...input
}: {
  id: string;
  label: string;
  error?: string;
  help?: ReactNode;
  onText: (value: string) => void;
  value: string | number;
  type?: 'text' | 'number';
  min?: number;
  max?: number;
  maxLength?: number;
  placeholder?: string;
  disabled?: boolean;
}) {
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>{label}</label>
      <input
        {...input}
        id={id}
        className="form-input"
        aria-invalid={Boolean(error)}
        aria-describedby={error ? `${id}-error` : undefined}
        onChange={(e) => onText(e.target.value)}
      />
      <FieldError id={`${id}-error`}>{error || null}</FieldError>
      {help && <p className="form-help">{help}</p>}
    </div>
  );
}

export function CheckRow({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', marginBottom: '0.6rem' }}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

export function SeverityField({
  id,
  value,
  onChange,
}: {
  id: string;
  value: EndpointSeverity;
  onChange: (value: EndpointSeverity) => void;
}) {
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Alert severity</label>
      <select id={id} className="form-select" value={value} onChange={(e) => onChange(e.target.value as EndpointSeverity)}>
        {SEVERITIES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
      </select>
    </div>
  );
}
