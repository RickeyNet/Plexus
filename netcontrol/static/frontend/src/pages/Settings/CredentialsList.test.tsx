import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { Credential } from '@/api/jobs';

import { CredentialsList } from './CredentialsList';

const mutation = { isPending: false, mutate: () => {}, mutateAsync: async () => ({}) };

const CRED = { id: 7, name: 'lab-admin', username: 'netops' } as Credential;

vi.mock('@/api/jobs', () => ({
  useJobCredentials: () => ({ data: [CRED], isPending: false, isError: false, error: null, refetch: () => {} }),
  useCreateCredential: () => mutation,
  useUpdateCredential: () => mutation,
  useDeleteCredential: () => mutation,
}));
vi.mock('@/api/secretsProviders', () => ({ useReferenceProviders: () => ({ data: [] }) }));
// The delete flow (usage, consequences, block, fetch error) is the shared
// dialog's; its own tests cover each state.
vi.mock('@/components/CredentialDeleteDialog', () => ({
  CredentialDeleteDialog: () => <div data-testid="credential-delete-dialog" />,
}));

describe('CredentialsList', () => {
  it('offers Delete per credential and opens no dialog until one is chosen', () => {
    const html = renderToStaticMarkup(<CredentialsList />);
    expect(html).toContain('lab-admin');
    expect(html).toContain('Delete credential lab-admin');
    expect(html).not.toContain('credential-delete-dialog');
  });
});
