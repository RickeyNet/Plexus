// @vitest-environment jsdom
// The hardware status badge (end of sale, end of support, near end of
// support) on a device row and in the device's advisories dialog; a device
// without the field (an older server or snapshot) shows none. Invented data.
import type { ReactNode } from 'react';
import { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { SoftwareDevice } from '@/api/software';

import { DeviceAdvisoriesModal } from './DeviceAdvisoriesModal';
import { DevicesCard } from './DevicesCard';

const state = vi.hoisted(() => ({ apiRequest: vi.fn() }));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiRequest: state.apiRequest };
});
// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title?: string; children: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
    </div>
  ),
}));

function deviceRow(n: number, overrides: Partial<SoftwareDevice>): SoftwareDevice {
  return {
    id: n,
    device_key: `meraki:7:Q2XX-AAAA-000${n}`,
    source: 'meraki',
    org_ref: 7,
    host_id: null,
    name: `branch-ap-0${n}`,
    model: 'MR34',
    serial: `Q2XX-AAAA-000${n}`,
    site: 'Branch 1',
    org_name: 'Example Org',
    platform: 'meraki-mr',
    platform_label: 'Meraki MR',
    version: '30.7',
    raw_version: 'wireless-30-7',
    previous_version: '',
    changed_at: '',
    first_seen: '2026-01-01 00:00:00',
    last_seen: '2026-01-02 00:00:00',
    alert_count: 0,
    unacknowledged_alerts: 0,
    worst_severity: '',
    ...overrides,
  };
}

const END_OF_SALE = deviceRow(1, {
  eox_status: 'end_of_sale',
  eox_end_of_sale: '2026-03-31',
  eox_end_of_support: '2031-03-31',
});
const NEAR = deviceRow(2, { eox_status: 'near_end_of_support', eox_end_of_sale: '', eox_end_of_support: '2027-06-30' });
const END_OF_SUPPORT = deviceRow(3, { eox_status: 'end_of_support', eox_end_of_sale: '', eox_end_of_support: '' });
// As an older server answers: no eox fields at all.
const OLD = deviceRow(4, {});
// As the server answers for a device the vendor reports nothing for.
const NONE = deviceRow(5, { eox_status: '', eox_end_of_sale: '', eox_end_of_support: '' });
const UNKNOWN_WORD = deviceRow(6, { eox_status: 'retired' });

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  state.apiRequest.mockReset();
  state.apiRequest.mockResolvedValue({ alerts: [] });
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const row = (name: string) =>
  [...host.querySelectorAll('tbody tr')].find((tr) => tr.textContent?.includes(name)) as HTMLElement;

describe('hardware end-of-life badge', () => {
  it('marks each status on its device row and nothing on a row without one', async () => {
    await act(async () =>
      root.render(
        <DevicesCard
          devices={[END_OF_SALE, NEAR, END_OF_SUPPORT, OLD, NONE, UNKNOWN_WORD]}
          loading={false}
          filtered={false}
          onHistory={() => {}}
          onAdvisories={() => {}}
        />,
      ),
    );
    const sale = row('branch-ap-01').querySelector('.badge-info');
    expect(sale?.textContent).toBe('Hardware: end of sale');
    expect(sale?.getAttribute('title')).toBe(
      'Hardware status reported by the vendor: End of sale 2026-03-31 · End of support 2031-03-31',
    );
    expect(row('branch-ap-02').querySelector('.badge-warning')?.textContent).toBe('Hardware: near end of support');
    const support = row('branch-ap-03').querySelector('.badge-danger');
    expect(support?.textContent).toBe('Hardware: end of support');
    expect(support?.getAttribute('title')).toBe('Hardware status reported by the vendor');
    for (const name of ['branch-ap-04', 'branch-ap-05', 'branch-ap-06']) {
      expect(row(name).textContent).not.toContain('Hardware:');
      expect(row(name).querySelector('.badge')).toBeNull();
    }
  });

  async function openDialog(device: SoftwareDevice) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () =>
      root.render(
        <QueryClientProvider client={client}>
          <DeviceAdvisoriesModal
            device={device}
            canWrite={false}
            onAcknowledge={() => {}}
            isAcknowledging={() => false}
            onClose={() => {}}
          />
        </QueryClientProvider>,
      ),
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }

  it('shows the status and its dates in the device’s advisories dialog', async () => {
    await openDialog(END_OF_SALE);
    expect(host.querySelector('.badge-info')?.textContent).toBe('Hardware: end of sale');
    expect(host.textContent).toContain('End of sale 2026-03-31 · End of support 2031-03-31');
  });

  it('shows nothing in the dialog for a device without the field', async () => {
    await openDialog(OLD);
    expect(host.textContent).toContain('Running 30.7');
    expect(host.textContent).not.toContain('Hardware:');
  });
});
