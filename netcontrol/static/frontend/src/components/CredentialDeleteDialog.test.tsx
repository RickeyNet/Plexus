import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CredentialUsage } from '@/api/jobs';

import { CredentialDeleteDialog } from './CredentialDeleteDialog';

const state = vi.hoisted(() => ({
  data: undefined as CredentialUsage[] | undefined,
  isError: false,
  isPending: true,
  error: null as unknown,
  calls: [] as { id: number | null; service: boolean }[],
}));

vi.mock('@/api/jobs', () => ({
  useCredentialUsage: (id: number | null, service = false) => {
    state.calls.push({ id, service });
    return {
      data: state.data,
      isError: state.isError,
      isPending: state.isPending,
      isFetching: false,
      error: state.error,
      refetch: () => {},
    };
  },
}));

// The real Modal portals into document.body, which the node test environment
// has none of; render its title, body and footer in place instead.
vi.mock('./Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

const CRED = { id: 7, name: 'lab-admin' };

function usage(over: Partial<CredentialUsage>): CredentialUsage {
  return { kind: 'backup_policies', label: 'Configuration backup policies', count: 1, effect: 'deleted', items: [], hidden: 0, ...over };
}

function loaded(data: CredentialUsage[]) {
  state.data = data;
  state.isPending = false;
}

function render(service = false): string {
  return renderToStaticMarkup(
    <MemoryRouter>
      <CredentialDeleteDialog credential={CRED} service={service} onDelete={async () => {}} onClose={() => {}} />
    </MemoryRouter>,
  );
}

describe('CredentialDeleteDialog', () => {
  beforeEach(() => {
    state.data = undefined;
    state.isError = false;
    state.isPending = true;
    state.error = null;
    state.calls = [];
  });

  it('shows a loader while the usage is fetched, with no Delete', () => {
    const html = render();
    expect(html).toContain('Checking where this credential is used');
    expect(html).not.toContain('>Delete<');
    expect(state.calls).toEqual([{ id: 7, service: false }]);
  });

  it('shows a failed usage fetch with Retry and no Delete', () => {
    state.isPending = false;
    state.isError = true;
    state.error = new Error('Server unavailable');
    const html = render();
    expect(html).toContain('Failed to load where this credential is used: Server unavailable');
    expect(html).toContain('Retry');
    expect(html).not.toContain('>Delete<');
    expect(html).toContain('>Close<');
  });

  it('asks the plain question when nothing uses the credential', () => {
    loaded([]);
    const html = render();
    expect(html).toContain('Delete credential &quot;lab-admin&quot;? Nothing uses it.');
    expect(html).toContain('>Cancel<');
    expect(html).toContain('>Delete<');
  });

  it('lists the consequences grouped by effect, with links', () => {
    loaded([
      usage({ count: 2, items: [{ id: 1, name: 'nightly' }, { id: 2, name: 'weekly' }] }),
      usage({ kind: 'finished_jobs', label: 'Finished jobs', effect: 'cleared', count: 3 }),
      usage({ kind: 'inventory_groups', label: 'Inventory groups', effect: 'cleared', count: 3, items: [{ id: 4, name: 'site-a' }], hidden: 2 }),
      usage({ kind: 'fdm_hosts', label: 'Hosts read through the FDM API', effect: 'breaks', count: 1, items: [{ id: 9, name: 'fw-1' }] }),
    ]);
    const html = render();
    expect(html).toContain('Deleted with it');
    expect(html).toContain('href="/configuration/backups/policies"');
    expect(html).toContain('nightly, weekly');
    expect(html).toContain('Kept, without this credential');
    expect(html).toContain('3 finished jobs keep their history.');
    expect(html).toContain('site-a and 2 more you cannot see');
    expect(html).toContain('Stops working until you choose another credential');
    expect(html).toContain('href="/inventory"');
    expect(html).toContain('fw-1');
    expect(html).toContain('>Delete<');
  });

  it('explains a block, links to the jobs and offers only Close', () => {
    loaded([
      usage({ kind: 'active_jobs', label: 'Queued or running jobs', effect: 'blocks', count: 2, items: [{ id: 41, name: '#41 backup' }, { id: 42, name: '#42 backup' }] }),
      usage({ count: 1, items: [{ id: 1, name: 'nightly' }] }),
    ]);
    const html = render();
    expect(html).toContain('cannot be deleted yet');
    expect(html).toContain('Cancel them or wait for them to finish');
    expect(html).toContain('href="/jobs"');
    expect(html).toContain('#41 backup, #42 backup');
    expect(html).not.toContain('nightly');
    expect(html).not.toContain('>Delete<');
    expect(html).not.toContain('>Cancel<');
    expect(html).toContain('>Close<');
  });

  it('asks the service endpoints for a service credential', () => {
    loaded([]);
    const html = render(true);
    expect(html).toContain('Delete service credential');
    expect(state.calls).toEqual([{ id: 7, service: true }]);
  });
});
