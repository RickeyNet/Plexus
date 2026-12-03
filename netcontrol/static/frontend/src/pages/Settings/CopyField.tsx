import { type ReactNode, useId } from 'react';

import { CopyButton } from '@/components/CopyButton';

/** A read-only value to hand to another system (a URL, an entity ID) with a copy button beside it. */
export function CopyField({ label, value, help }: { label: string; value: string; help?: ReactNode }) {
  const id = useId();
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>{label}</label>
      <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
        <input
          id={id}
          className="form-input"
          readOnly
          value={value}
          aria-describedby={help ? `${id}-help` : undefined}
        />
        <CopyButton className="btn btn-secondary" text={value} title={`Copy ${label}`} />
      </div>
      {help && <div className="form-help" id={`${id}-help`}>{help}</div>}
    </div>
  );
}
