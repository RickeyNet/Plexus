import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { FormEvent, ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { FederationPeer } from '@/api/federation';

import { PeerFormModal } from './PeerFormModal';

const state = vi.hoisted(() => ({
  apiRequest: vi.fn(),
  // What the last Modal was given as its body.
  modalChildren: null as unknown,
}));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiRequest: state.apiRequest };
});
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

const PEER: FederationPeer = {
  id: 7,
  name: 'branch-east',
  url: 'https://plexus-east.example.com',
  enabled: true,
  tls_verify: true,
  has_token: true,
};

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

/** Submits the form the way Enter in one of its fields does. */
async function submitForm(): Promise<void> {
  const form = state.modalChildren as ReactElement<{ onSubmit: (e: FormEvent) => Promise<void> }>;
  await form.props.onSubmit({ preventDefault: () => {} } as FormEvent);
}

beforeEach(() => {
  state.apiRequest.mockReset();
  state.apiRequest.mockResolvedValue(PEER);
  state.modalChildren = null;
});

describe('PeerFormModal', () => {
  it('ties the footer save button to the form', () => {
    const html = render(<PeerFormModal existing={PEER} onClose={() => {}} />);
    const formId = /<form id="([^"]+)"/.exec(html)?.[1];
    expect(formId).toBeTruthy();
    expect(html).toContain(`<button type="submit" form="${formId}" class="btn btn-primary">Save</button>`);
    expect(html).toContain('<button type="button" class="btn btn-secondary">Cancel</button>');
  });

  it('saves the peer when the form is submitted', async () => {
    const onSaved = vi.fn();
    const onClose = vi.fn();
    render(<PeerFormModal existing={PEER} onClose={onClose} onSaved={onSaved} />);
    await submitForm();
    expect(state.apiRequest).toHaveBeenCalledWith('/federation/peers/7', {
      method: 'PUT',
      body: {
        name: 'branch-east',
        url: 'https://plexus-east.example.com',
        description: '',
        enabled: true,
        tls_verify: true,
      },
    });
    expect(onSaved).toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it('does not submit while the required fields are empty', async () => {
    const onClose = vi.fn();
    const html = render(<PeerFormModal existing={null} onClose={onClose} />);
    expect(html).toMatch(/<button type="submit"[^>]*disabled=""[^>]*>Add Peer<\/button>/);
    await submitForm();
    expect(state.apiRequest).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
