import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { RestPoller } from '@/api/restPollers';

import { RestPollerModal } from './RestPollerModal';
import { RestPollersPanel } from './RestPollersPanel';

const state = vi.hoisted(() => ({ pollers: [] as unknown[] }));

const query = (data: unknown) => ({ isError: false, isPending: false, isFetching: false, data, error: null, refetch: () => {} });
const mutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false, data: undefined, error: null });

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([{ id: 4, name: 'Branch Alpha' }]),
  useHostOptions: () => query([{ id: 9, hostname: 'edge-a', ip_address: '192.0.2.9' }]),
}));
vi.mock('@/api/restPollers', () => ({
  useRestPollers: () => query({ pollers: state.pollers }),
  useCreateRestPoller: () => mutation(),
  useUpdateRestPoller: () => mutation(),
  useDeleteRestPoller: () => mutation(),
  useTestRestPoller: () => mutation(),
}));

const POLLER: RestPoller = {
  id: 3,
  name: 'Controller API',
  description: '',
  enabled: true,
  url: 'https://{address}/api/status',
  auth_header: 'X-API-Key',
  secret: '••••••••',
  has_secret: true,
  verify_tls: true,
  timeout_seconds: 10,
  entries_json: JSON.stringify([{ path: '$.cpu', metric_name: 'api_cpu', label: 'CPU', type: 'gauge' }]),
  host_ids: [9],
  group_ids: [],
  last_status: { at: 1, ok: false, error: 'the endpoint answered HTTP 503' },
};

describe('RestPollersPanel', () => {
  it('lists pollers with their last fetch, and the admin controls only for an admin', () => {
    state.pollers = [POLLER];
    const admin = renderToStaticMarkup(<RestPollersPanel isAdmin />);
    expect(admin).toContain('Controller API');
    expect(admin).toContain('https://{address}/api/status');
    expect(admin).toContain('1 value · assigned to 1 device · secret in X-API-Key');
    expect(admin).toContain('last fetch failed');
    expect(admin).toContain('the endpoint answered HTTP 503');
    expect(admin).toContain('+ New REST poller');
    expect(admin).toContain('>Test<');
    const reader = renderToStaticMarkup(<RestPollersPanel isAdmin={false} />);
    expect(reader).not.toContain('+ New REST poller');
    expect(reader).not.toContain('>Edit<');
  });

  it('says what to do when there are none', () => {
    state.pollers = [];
    expect(renderToStaticMarkup(<RestPollersPanel isAdmin />)).toContain('No REST pollers. Click');
  });
});

describe('RestPollerModal', () => {
  it('fills the form from a poller and never shows its secret', () => {
    const html = renderToStaticMarkup(<RestPollerModal poller={POLLER} isOpen onClose={() => {}} />);
    expect(html).toContain('Edit REST poller');
    expect(html).toContain('value="X-API-Key"');
    expect(html).toContain('type="password"');
    expect(html).toContain('value="••••••••"');
    expect(html).toContain('<option value="9" selected="">edge-a (192.0.2.9)</option>');
  });
});
