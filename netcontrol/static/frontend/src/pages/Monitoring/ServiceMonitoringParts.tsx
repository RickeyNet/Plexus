import type { ReactNode } from 'react';

import { StatusBadge } from '@/components/Badge';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';

import { ADMIN_MANAGED_NOTE } from './serviceMonitoring';

// Small pieces the Services, Probes and Path tests sub-tabs share.

/** A status badge and how long it has held ("since 2h ago"). */
export function StatusCell({ status, since }: { status: string; since: string | null | undefined }) {
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', flexWrap: 'wrap' }}>
      <StatusBadge status={status} size="sm" />
      {since && (
        <span className="text-muted" style={{ fontSize: '0.8em' }} title={formatBackendDateTime(since)}>
          since {formatRelativeTime(since)}
        </span>
      )}
    </span>
  );
}

/** The "Period:" select of a list or a history view. */
export function PeriodSelect({
  id,
  value,
  options,
  onChange,
}: {
  id: string;
  value: number;
  options: { value: number; label: string }[];
  onChange: (v: number) => void;
}) {
  return (
    <>
      <label className="text-muted" htmlFor={id}>Period:</label>
      <select id={id} className="form-select" value={value} onChange={(e) => onChange(parseInt(e.target.value, 10))}>
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </>
  );
}

/** The one line non-admins see above the probe and path test lists. */
export function AdminManagedNote() {
  return <p className="text-muted" style={{ margin: 0, fontSize: '0.85em' }}>{ADMIN_MANAGED_NOTE}</p>;
}

/** The cell of a row's buttons: a click on it does not open the row. */
export function RowActions({ children }: { children: ReactNode }) {
  return (
    <td onClick={(e) => e.stopPropagation()} style={{ whiteSpace: 'nowrap' }}>
      <div style={{ display: 'flex', gap: '0.4rem', justifyContent: 'flex-end' }}>{children}</div>
    </td>
  );
}
