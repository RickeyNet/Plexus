import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { expectFormWiring } from '@/components/modalFormTesting';

import { DefineSubnetModal } from './DefineSubnetModal';

const mutation = { isPending: false, mutateAsync: async () => ({}) };
const auth = vi.hoisted(() => ({ admin: true }));

vi.mock('@/api/ipam', () => ({
  useCreateIpamPrefix: () => mutation,
  useDefineNextPrefix: () => mutation,
  useNextPrefix: () => ({ isError: false, isPending: true, data: undefined }),
}));
vi.mock('@/api/auth', () => ({ useIsAdmin: () => auth.admin }));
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
  beforeEach(() => {
    auth.admin = true;
  });

  it('shows a user who is not an admin the free blocks of a range and nothing to define with', () => {
    auth.admin = false;
    const html = renderToStaticMarkup(<DefineSubnetModal onClose={() => {}} />);
    expect(html).toContain('Parent range');
    expect(html).toContain('Prefix length');
    expect(html).toContain('An admin can define it as a subnet.');
    expect(html).toContain('>Close<');
    expect(html).not.toContain('Add Subnet');
    expect(html).not.toContain('Add Next Free Subnet');
    expect(html).not.toContain('A CIDR I choose');
    expect(html).not.toContain('type="submit"');
    expect(html).not.toContain('Description');
    expect(html).not.toContain('Tenant');
  });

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
