import type { ReactNode } from 'react';

import { formatBackendDateTime } from '@/lib/datetime';

import { Item } from './DeviceInfoBar';

/**
 * The card a device's vendor state is shown in (an APC UPS, a Synology NAS):
 * a grid of labelled readings ending with when the poll read them.
 */
export function VendorStatusGrid({
  label,
  polledAt,
  children,
}: {
  label: string;
  polledAt: string;
  children: ReactNode;
}) {
  return (
    <div className="card card-sm" aria-label={label}>
      <div
        className="card-body"
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))',
          gap: 'var(--space-2)',
        }}
      >
        {children}
        <Item label="Read" value={formatBackendDateTime(polledAt, 'N/A')} />
      </div>
    </div>
  );
}
