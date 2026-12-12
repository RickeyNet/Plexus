import type { ReactNode } from 'react';

import { StatusBadge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { Modal } from '@/components/Modal';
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

/** A detail URL (`?probe=<id>`) whose thing the list does not hold: gone, or not visible. */
export function DetailNotFound({ what, onClose }: { what: string; onClose: () => void }) {
  return (
    <Modal isOpen onClose={onClose} title={`${what[0].toUpperCase()}${what.slice(1)} not found`} size="small">
      <EmptyState compact message={`This ${what} does not exist, or you cannot see it.`} />
    </Modal>
  );
}

/**
 * The "why" of a row: the one reason line in a muted small line under the
 * status; nothing when the line is empty.
 */
export function ReasonLine({ text }: { text: string }) {
  if (!text) return null;
  return <div className="text-muted" style={{ fontSize: '0.8em' }}>{text}</div>;
}
