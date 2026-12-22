import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import { DefineSubnetModal } from './DefineSubnetModal';

const mutation = { isPending: false, mutateAsync: async () => ({}) };

vi.mock('@/api/ipam', () => ({
  useCreateIpamPrefix: () => mutation,
  useDefineNextPrefix: () => mutation,
  useNextPrefix: () => ({ isError: false, isPending: true, data: undefined }),
}));
vi.mock('@/api/auth', () => ({ useIsAdmin: () => true }));
vi.mock('@/components/TenantSelect', () => ({ TenantSelect: () => <div>Tenant</div> }));
vi.mock('@/components/RecordKindSelect', () => ({ RecordKindSelect: () => <div>Namespace</div> }));
// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

describe('DefineSubnetModal', () => {
  it('defines a typed CIDR through a form so Enter saves', () => {
    const html = renderToStaticMarkup(<DefineSubnetModal onClose={() => {}} />);
    expectFormWiring(html, 'Add Subnet');
    expect(html).toContain('CIDR');
  });

  it('offers the next free block of a range as the other way', () => {
    const html = renderToStaticMarkup(<DefineSubnetModal onClose={() => {}} />);
    expect(html).toContain('role="radiogroup" aria-label="Subnet to define"');
    expect(html).toContain('Next free block in a range');
    expect(html).toMatch(/aria-checked="true"[^>]*>A CIDR I choose/);
  });
});
