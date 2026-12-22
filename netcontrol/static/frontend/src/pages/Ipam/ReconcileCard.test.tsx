// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ReconcileCard } from './ReconcileCard';

const dialogs = vi.hoisted(() => ({ confirm: vi.fn(), alert: vi.fn() }));
const request = vi.hoisted(() => vi.fn());
const auth = vi.hoisted(() => ({ role: 'admin' }));

vi.mock('@/api/auth', () => ({ useIsAdmin: () => auth.role === 'admin' }));

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => dialogs,
}));
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));

const run = (id: number, triggered_by: string) => ({ id, source_id: 4, status: 'completed', triggered_by });

describe('ReconcileCard', () => {
  it('marks only the runs started by the schedule', () => {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <ReconcileCard
          runs={[run(1, 'schedule'), run(2, 'admin-example'), run(3, '')]}
          diffs={[]}
          sources={[]}
          runsError={null}
          diffsError={null}
        />
      </QueryClientProvider>,
    );
    expect(html.match(/>Scheduled</g)).toHaveLength(1);
    expect(html.indexOf('>Scheduled<')).toBeLessThan(html.indexOf('</tr>', html.indexOf('<tbody>')));
  });
});

const drift = (id: number, drift_type: string) => ({
  id,
  run_id: 1,
  source_id: 4,
  address: `192.0.2.${id}`,
  drift_type,
  plexus_state: {},
  ipam_state: {},
});

const DRIFTS = [
  drift(11, 'hostname_mismatch'),
  drift(12, 'missing_in_plexus'),
  drift(13, 'hostname_mismatch'),
];

describe('ReconcileCard selection', () => {
  let host: HTMLDivElement;
  let root: Root;

  const box = (label: string) =>
    host.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
  const all = () => box('Select all listed drifts');
  const button = (start: string) =>
    [...host.querySelectorAll('button')].find((b) => b.textContent?.startsWith(start))!;
  const click = (el: HTMLElement) => act(async () => el.click());
  const filter = (value: string) =>
    act(async () => {
      const select = host.querySelector('select')!;
      select.value = value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });

  beforeEach(async () => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    dialogs.confirm.mockReset().mockResolvedValue(true);
    dialogs.alert.mockReset();
    request.mockReset().mockResolvedValue({ resolved: 2, failed: 0, results: [] });
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () =>
      root.render(
        <QueryClientProvider client={new QueryClient()}>
          <ReconcileCard runs={[]} diffs={DRIFTS} sources={[]} runsError={null} diffsError={null} />
        </QueryClientProvider>,
      ),
    );
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
    vi.unstubAllGlobals();
    auth.role = 'admin';
  });

  it('lists the drifts for a user who is not an admin, with nothing to close them', async () => {
    auth.role = 'user';
    await act(async () =>
      root.render(
        <QueryClientProvider client={new QueryClient()}>
          <ReconcileCard runs={[]} diffs={DRIFTS} sources={[]} runsError={null} diffsError={null} />
        </QueryClientProvider>,
      ),
    );
    expect(host.textContent).toContain('192.0.2.12');
    expect(host.querySelector('select[aria-label="Filter by drift type"]')).not.toBeNull();
    expect(host.querySelectorAll('input[type="checkbox"]')).toHaveLength(0);
    expect(host.querySelectorAll('button')).toHaveLength(0);
    expect(host.querySelectorAll('thead th')).toHaveLength(host.querySelectorAll('tbody tr:first-child td').length);
  });

  it('selects only the drifts the filter lists and sends what the confirmation counts', async () => {
    expect(button('Ignore selected').disabled).toBe(true);
    await click(box('Select Missing in Plexus for 192.0.2.12'));
    expect(all().indeterminate).toBe(true);

    // The filtered-out drift is no longer selected.
    await filter('hostname_mismatch');
    expect(button('Ignore selected').textContent).toBe('Ignore selected (0)');
    await click(all());
    expect(button('Ignore selected').textContent).toBe('Ignore selected (2)');

    await click(button('Ignore selected'));
    expect(dialogs.confirm.mock.calls[0][0].message).toContain('Ignore 2 drifts?');
    expect(request).toHaveBeenCalledWith('/ipam/reconciliation/diffs/resolve', {
      method: 'POST',
      body: { diff_ids: [11, 13], resolution: 'ignored' },
    });
  });

  it('sends nothing when the confirmation is cancelled', async () => {
    dialogs.confirm.mockResolvedValue(false);
    await click(all());
    await click(button('Accept IPAM for selected'));
    expect(dialogs.confirm.mock.calls[0][0].message).toContain('3 drifts');
    expect(request).not.toHaveBeenCalled();
    expect(button('Accept IPAM for selected').textContent).toContain('(3)');
  });

  it('keeps the drifts that failed selected and names them', async () => {
    request.mockResolvedValue({
      resolved: 2,
      failed: 1,
      results: [
        { diff_id: 11, ok: true },
        { diff_id: 12, ok: false, error: 'Diff is already resolved' },
        { diff_id: 13, ok: true },
      ],
    });
    await click(all());
    await click(button('Accept IPAM for selected'));
    expect(dialogs.alert.mock.calls[0][0].message).toBe(
      'Resolved 2 of 3 drifts. Not resolved: 192.0.2.12: Diff is already resolved',
    );
    expect(box('Select Missing in Plexus for 192.0.2.12').checked).toBe(true);
    expect(box('Select Hostname mismatch for 192.0.2.11').checked).toBe(false);
  });

  it('says so when a push went out although the drift was closed meanwhile', async () => {
    const source = { id: 4, name: 'Example IPAM', push_enabled: 1 } as never;
    await act(async () =>
      root.render(
        <QueryClientProvider client={new QueryClient()}>
          <ReconcileCard runs={[]} diffs={DRIFTS} sources={[source]} runsError={null} diffsError={null} />
        </QueryClientProvider>,
      ),
    );
    request.mockResolvedValue({ ok: true, notice: 'Pushed. The drift was closed by someone else.' });
    await click(button('Push to IPAM'));
    expect(request).toHaveBeenCalledWith('/ipam/reconciliation/diffs/11/resolve', {
      method: 'POST',
      body: { resolution: 'accept_plexus', note: '' },
    });
    expect(dialogs.alert.mock.calls[0][0]).toEqual({
      message: 'Pushed. The drift was closed by someone else.',
    });
  });
});
