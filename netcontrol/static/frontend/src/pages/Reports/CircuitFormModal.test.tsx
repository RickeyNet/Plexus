import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { BillingCircuit } from '@/api/reports';

import { CircuitFormModal } from './CircuitFormModal';

const CIRCUIT: BillingCircuit = {
  id: 7,
  name: 'transit-a',
  customer: 'Example Corp',
  host_id: 3,
  hostname: 'edge-rtr-1',
  if_index: 12,
  if_name: 'Gi0/0/1',
  commit_rate_bps: 50_000_000,
  burst_limit_bps: 100_000_000,
  cost_per_mbps: 1.5,
  currency: 'EUR',
  billing_day: 5,
  billing_cycle: 'monthly',
  enabled: 1,
  description: '',
};

const mutation = { isPending: false, mutate: () => {} };

// The real Modal portals into document.body, which the node test environment
// has none of; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children }: { children: ReactNode }) => <div role="dialog">{children}</div>,
}));
vi.mock('@/api/inventory', () => ({ useInventoryGroupsFull: () => ({ data: [] }) }));
vi.mock('@/api/reports', () => ({
  // The circuit is already in the query cache: the first render has its data.
  useBillingCircuit: () => ({ data: CIRCUIT, isPending: false, isError: false }),
  useCreateBillingCircuit: () => mutation,
  useUpdateBillingCircuit: () => mutation,
}));

describe('CircuitFormModal edit', () => {
  it('fills the form from a circuit that is cached when the dialog opens', () => {
    const html = renderToStaticMarkup(<CircuitFormModal mode="edit" circuitId={7} onClose={() => {}} />);
    expect(html).toContain('value="transit-a"');
    expect(html).toContain('value="Example Corp"');
    expect(html).toContain('value="50000000"');
    expect(html).toContain('value="EUR"');
  });
});
