import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { buttonAttrs, expectFormWiring } from '@/components/modalFormTesting';

import type { AdminUser } from '@/api/settings';

import { CreateUserModal, EditUserModal, ResetPasswordModal } from './UserModals';

const state = vi.hoisted(() => ({
  // What the last Modal was given as its body.
  modalChildren: null as unknown,
}));

// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => {
    state.modalChildren = children;
    return (
      <div role="dialog">
        {children}
        <div className="modal-footer">{footer}</div>
      </div>
    );
  },
}));

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

function formDisabled(): boolean | undefined {
  return (state.modalChildren as ReactElement<{ disabled?: boolean }>).props.disabled;
}

const USER: AdminUser = {
  id: 4,
  username: 'jdoe',
  display_name: 'Jane Doe',
  role: 'user',
  group_ids: [],
  feature_access: [],
};

describe('user dialogs submit on Enter', () => {
  it('create: the form is off until the fields are valid, like the button', () => {
    const html = render(<CreateUserModal groups={[]} onClose={() => {}} />);
    expectFormWiring(html, 'Create');
    expect(buttonAttrs(html, 'Create')).toContain('disabled=""');
    expect(formDisabled()).toBe(true);
  });

  it('edit: a valid account can be saved with Enter', () => {
    const html = render(<EditUserModal user={USER} groups={[]} onClose={() => {}} />);
    expectFormWiring(html, 'Save');
    expect(formDisabled()).toBe(false);
  });

  it('reset password: the form is off until the password is long enough', () => {
    const html = render(<ResetPasswordModal user={USER} onClose={() => {}} />);
    expectFormWiring(html, 'Reset Password');
    expect(formDisabled()).toBe(true);
  });
});
