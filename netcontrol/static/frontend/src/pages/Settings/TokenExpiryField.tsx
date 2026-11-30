import { FieldError } from '@/components/FieldError';

import { utcDateAfter } from './aiAccess';

interface TokenExpiryFieldProps {
  /** The input's id; the help and error take it with `-help` and `-error`. */
  id: string;
  value: string;
  expiryMaxDays: number;
  error?: string;
  autoFocus?: boolean;
  onChange: (value: string) => void;
  onBlur: () => void;
}

/** The expiry date of an MCP token: today up to `expiryMaxDays` ahead (UTC). */
export function TokenExpiryField({ id, value, expiryMaxDays, error, autoFocus, onChange, onBlur }: TokenExpiryFieldProps) {
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Expiry date</label>
      <input
        id={id}
        type="date"
        className="form-input"
        style={{ maxWidth: '14rem' }}
        value={value}
        min={utcDateAfter(0)}
        max={utcDateAfter(expiryMaxDays)}
        required
        autoFocus={autoFocus}
        aria-invalid={!!error}
        aria-describedby={`${id}-help ${id}-error`}
        onChange={(e) => onChange(e.target.value)}
        onBlur={onBlur}
      />
      <div className="form-help" id={`${id}-help`}>
        The token works through the end of this day (UTC), at most {expiryMaxDays} days from today.
        Change the expiry or create a new token before it ends.
      </div>
      <FieldError id={`${id}-error`}>{error}</FieldError>
    </div>
  );
}
