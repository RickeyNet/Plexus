import { FieldError } from '@/components/FieldError';
import { HARD_MIN_POLL_INTERVAL, MAX_POLL_INTERVAL } from '@/lib/pollInterval';

interface Props {
  id: string;
  /** The typed text ('' inherits). */
  value: string;
  onChange: (text: string) => void;
  /** Checks the text when the field loses focus (blur-first validation). */
  onBlur?: () => void;
  error?: string | null;
  /** What an empty field uses: "the group's interval" or "the global interval". */
  inherits: string;
}

/**
 * The monitoring poll interval override of an inventory group or host
 * (`lib/pollInterval`). Empty inherits; the server refuses a value under
 * the minimum interval set in Settings > Monitoring.
 */
export function PollIntervalField({ id, value, onChange, onBlur, error, inherits }: Props) {
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Poll interval (s)</label>
      <input
        id={id}
        className="form-input"
        type="number"
        inputMode="numeric"
        min={HARD_MIN_POLL_INTERVAL}
        max={MAX_POLL_INTERVAL}
        step={1}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onBlur={onBlur}
        aria-describedby={`${id}-help`}
        aria-invalid={!!error}
      />
      <div className="form-help" id={`${id}-help`}>
        Optional. Empty uses {inherits}. Set a longer interval for fragile devices (medical equipment can fail
        under frequent polling) or a shorter one for core devices; never below the minimum in Settings &gt;
        Monitoring.
      </div>
      <FieldError>{error}</FieldError>
    </div>
  );
}
