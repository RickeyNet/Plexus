import { type ReactNode, useId } from 'react';

import { FieldError } from '@/components/FieldError';

import { parseGroupLines } from './oidcSettings';

/**
 * A wrapping row of fields. Children are `.form-group`s (TextField,
 * NumberField, a hand-written select) and `CheckboxField`s with `inRow`.
 */
export function FormRow({ children }: { children: ReactNode }) {
  return <div className="form-row">{children}</div>;
}

/**
 * A list of single settings: each child's label and help sit on the left and
 * its control on the right, with a hairline between rows. Children are
 * NumberField, TextField, CheckboxField (not `inRow`) or a hand-written
 * `.form-group` holding one select. Use it for numbers, selects and
 * checkboxes with a sentence of help; text the user types at length stays in
 * a <FormRow>, or takes `wide` here.
 */
export function SettingList({ children }: { children: ReactNode }) {
  return <div className="setting-list">{children}</div>;
}

/** A wrapping row made only of checkboxes; spaced clear of the fields below. */
export function CheckboxRow({ children }: { children: ReactNode }) {
  return <div className="form-check-row">{children}</div>;
}

export function CheckboxField({
  label,
  checked,
  onChange,
  disabled,
  help,
  inRow = false,
}: {
  label: ReactNode;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  help?: ReactNode;
  /**
   * Set when the checkbox sits in a <FormRow> beside labelled inputs: it
   * reserves the label line so the box lines up with the inputs, not their
   * labels.
   */
  inRow?: boolean;
}) {
  const check = (
    <label className="form-check">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>{label}</span>
    </label>
  );
  if (!inRow && !help) return check;
  return (
    <div className={`form-group${inRow ? ' form-check-field' : ''}`}>
      {inRow && (
        <span className="form-label" aria-hidden="true">
          &nbsp;
        </span>
      )}
      {check}
      {help && <div className="form-help">{help}</div>}
    </div>
  );
}

export function TextField({
  label,
  value,
  onChange,
  type = 'text',
  flex,
  placeholder,
  help,
  autoComplete,
  wide = false,
  error,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  flex?: string;
  placeholder?: string;
  help?: ReactNode;
  autoComplete?: string;
  /** Take the whole row of a <FormRow> or <SettingList>. */
  wide?: boolean;
  /** A message about this value (a server's refusal), shown under the field. */
  error?: string | null;
}) {
  const id = useId();
  const describedBy = [help ? `${id}-help` : '', error ? `${id}-error` : ''].filter(Boolean).join(' ');
  return (
    <div className={`form-group${wide ? ' form-wide' : ''}`} style={flex ? { flex } : undefined}>
      <label className="form-label" htmlFor={id}>{label}</label>
      <input
        id={id}
        className="form-input"
        type={type}
        value={value}
        placeholder={placeholder}
        autoComplete={autoComplete}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy || undefined}
        onChange={(e) => onChange(e.target.value)}
      />
      {help && <div className="form-help" id={`${id}-help`}>{help}</div>}
      <FieldError id={`${id}-error`}>{error}</FieldError>
    </div>
  );
}

/** A PEM textarea: monospace, no spellcheck. */
export function PemField({
  label,
  value,
  onChange,
  placeholder,
  help,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  help?: ReactNode;
}) {
  const id = useId();
  return (
    <div className="form-group form-wide" style={{ flex: '1 1 320px' }}>
      <label className="form-label" htmlFor={id}>{label}</label>
      <textarea
        id={id}
        className="form-textarea"
        rows={6}
        spellCheck={false}
        autoComplete="off"
        value={value}
        aria-describedby={help ? `${id}-help` : undefined}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
      />
      {help && <div className="form-help" id={`${id}-help`}>{help}</div>}
    </div>
  );
}

/**
 * A list edited one entry per line in a textarea. `lines` keeps blank lines
 * while typing (`parseGroupLines`); trim and drop them before saving.
 * Takes the whole row of a <SettingList> or <FormRow>.
 */
export function LinesField({
  label,
  lines,
  onChange,
  rows = 6,
  placeholder,
  help,
  error,
}: {
  label: string;
  lines: string[];
  onChange: (lines: string[]) => void;
  rows?: number;
  placeholder?: string;
  help?: ReactNode;
  error?: string;
}) {
  const id = useId();
  const describedBy = [help ? `${id}-help` : '', error ? `${id}-error` : ''].filter(Boolean).join(' ');
  return (
    <div className="form-group form-wide">
      <label className="form-label" htmlFor={id}>{label}</label>
      <textarea
        id={id}
        className="form-textarea"
        rows={rows}
        spellCheck={false}
        autoComplete="off"
        value={lines.join('\n')}
        placeholder={placeholder}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy || undefined}
        onChange={(e) => onChange(parseGroupLines(e.target.value))}
      />
      <FieldError id={`${id}-error`}>{error}</FieldError>
      {help && <div className="form-help" id={`${id}-help`}>{help}</div>}
    </div>
  );
}

export function NumberField({
  label,
  value,
  onChange,
  min,
  max,
  step,
  flex = '0 1 140px',
  disabled,
  help,
}: {
  label: string;
  value: number;
  onChange: (v: number) => void;
  min?: number;
  max?: number;
  step?: number | string;
  flex?: string;
  disabled?: boolean;
  help?: ReactNode;
}) {
  const id = useId();
  return (
    <div className="form-group" style={{ flex }}>
      <label className="form-label" htmlFor={id}>{label}</label>
      <input
        id={id}
        type="number"
        className="form-input"
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        value={value}
        aria-describedby={help ? `${id}-help` : undefined}
        onChange={(e) => onChange(Number(e.target.value))}
      />
      {help && <div className="form-help" id={`${id}-help`}>{help}</div>}
    </div>
  );
}
