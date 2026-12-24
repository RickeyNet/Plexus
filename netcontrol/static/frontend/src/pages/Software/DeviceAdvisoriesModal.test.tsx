// @vitest-environment jsdom
// The dialog a device row opens: it reads the device's alerts through the
// real hook (the request is the mock), and Acknowledge is clicked.
import type { ReactNode } from 'react';
import { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { type SoftwareAlert, type SoftwareDevice, useAcknowledgeSoftwareAlert } from '@/api/software';

import { DeviceAdvisoriesModal } from './DeviceAdvisoriesModal';

const state = vi.hoisted(() => ({ apiRequest: vi.fn() }));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiRequest: state.apiRequest };
});
// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

const DEVICE_KEY = 'meraki:7:Q2XX-AAAA-0001';
const ALERTS_URL = `/software/alerts?device_key=${encodeURIComponent(DEVICE_KEY)}`;

const device: SoftwareDevice = {
  id: 1,
  device_key: DEVICE_KEY,
  source: 'meraki',
  org_ref: 7,
  host_id: null,
  name: 'branch-mx-01',
  model: 'MX68',
  serial: 'Q2XX-AAAA-0001',
  site: 'Branch 1',
  org_name: 'Example Org',
  platform: 'meraki-mx',
  platform_label: 'Meraki MX',
  version: '18.107.2',
  raw_version: 'MX 18.107.2',
  previous_version: '',
  changed_at: '',
  first_seen: '2026-01-01 00:00:00',
  last_seen: '2026-01-02 00:00:00',
  alert_count: 3,
  unacknowledged_alerts: 2,
  worst_severity: 'critical',
  lifecycle: {
    series: '18.1',
    status: 'end_of_life',
    date: '2026-01-01',
    release_date: '',
    days: -30,
    source: 'entry',
    estimate: false,
    basis: 'Entered by an administrator',
    successor: '19.1',
    url: '',
  },
};

function alertRow(overrides: Partial<SoftwareAlert>): SoftwareAlert {
  return {
    id: 1,
    device_key: DEVICE_KEY,
    advisory_id: 'cisco-sa-example-one',
    kind: 'advisory',
    severity: 'critical',
    first_seen: '2026-01-01 00:00:00',
    last_seen: '2026-01-02 00:00:00',
    acknowledged_at: '',
    acknowledged_by: '',
    resolved_at: '',
    acknowledged: false,
    resolved: false,
    title: 'Example remote code execution',
    url: 'https://example.com/advisory/one',
    cvss: 9.8,
    advisory_source: 'cisco-psirt',
    match_confidence: 'confirmed',
    fixed_versions: ['18.211'],
    cves: ['CVE-2026-0001'],
    bug_ids: [],
    device_name: 'branch-mx-01',
    model: 'MX68',
    version: '18.107.2',
    platform: 'meraki-mx',
    site: 'Branch 1',
    org_name: 'Example Org',
    device_source: 'meraki',
    host_id: null,
    known_exploited: true,
    kev_date_added: '2026-01-05',
    ...overrides,
  };
}

const ALERTS: SoftwareAlert[] = [
  alertRow({ id: 1 }),
  alertRow({
    id: 2,
    advisory_id: 'FN74035',
    kind: 'field-notice',
    severity: 'medium',
    title: 'Example hardware notice',
    url: '',
    cvss: null,
    advisory_source: 'manual',
    fixed_versions: [],
    cves: [],
    bug_ids: ['CSCwf67316'],
    known_exploited: false,
    acknowledged: true,
    acknowledged_at: '2026-01-03 00:00:00',
    acknowledged_by: 'operator',
  }),
  alertRow({
    id: 3,
    advisory_id: 'firmware:behind-stable',
    severity: 'low',
    title: 'Firmware is behind the stable release',
    url: '',
    cvss: null,
    advisory_source: 'firmware',
    fixed_versions: [],
    cves: [],
    known_exploited: false,
  }),
];

let root: Root;
let host: HTMLElement;
let acknowledged: SoftwareAlert[];

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  acknowledged = [];
  state.apiRequest.mockReset();
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

/** The dialog with the page's wiring: Acknowledge posts through the real mutation hook. */
function Harness({ canWrite }: { canWrite: boolean }) {
  const acknowledge = useAcknowledgeSoftwareAlert();
  return (
    <DeviceAdvisoriesModal
      device={device}
      canWrite={canWrite}
      onAcknowledge={(a) => {
        acknowledged.push(a);
        acknowledge.mutate(a.id);
      }}
      isAcknowledging={() => false}
      onClose={() => {}}
    />
  );
}

async function open(canWrite = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <Harness canWrite={canWrite} />
      </QueryClientProvider>,
    ),
  );
  await settle();
}

/** Lets the pending requests resolve and their results render. */
async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const buttons = (label: string) =>
  [...host.querySelectorAll<HTMLButtonElement>('button')].filter((b) => b.textContent?.trim() === label);

describe('DeviceAdvisoriesModal', () => {
  it('lists a device’s advisories, field notices and firmware findings with its version and lifecycle', async () => {
    state.apiRequest.mockResolvedValue({ alerts: ALERTS });
    await open();

    expect(state.apiRequest.mock.calls[0][0]).toBe(ALERTS_URL);
    const text = host.textContent ?? '';
    expect(text).toContain('branch-mx-01 - advisories');
    expect(text).toContain('Running 18.107.2');
    // The lifecycle chip of the device row.
    expect(host.querySelector('[title="18.1: Entered by an administrator"]')).not.toBeNull();
    expect(text).toContain('3 open alerts, 2 unacknowledged');

    const [advisories, firmware] = [...host.querySelectorAll('section')];
    expect(advisories.getAttribute('aria-label')).toBe('Advisories and field notices');
    expect(advisories.textContent).toContain('Advisories and field notices (2)');
    expect(advisories.textContent).toContain('Critical 9.8');
    expect(advisories.textContent).toContain('Known exploited');
    expect(advisories.textContent).toContain('fixed in 18.211');
    expect(advisories.textContent).toContain('CVE-2026-0001');
    expect(advisories.textContent).toContain('Field notice');
    expect(advisories.textContent).toContain('CSCwf67316');
    expect(advisories.textContent).toContain('Acknowledged by operator');
    expect(advisories.querySelector('a[href="https://example.com/advisory/one"]')?.textContent).toBe('cisco-sa-example-one');
    // The device is named once, in the heading, not on every row.
    expect(advisories.textContent).not.toContain('branch-mx-01');

    expect(firmware.getAttribute('aria-label')).toBe('Firmware status');
    expect(firmware.textContent).toContain('Firmware status (1)');
    expect(firmware.textContent).toContain('Firmware is behind the stable release');
    expect(advisories.textContent).not.toContain('Firmware is behind the stable release');

    // One Acknowledge per alert not yet acknowledged.
    expect(buttons('Acknowledge')).toHaveLength(2);
  });

  it('says no enabled advisory names the version of a device with no alerts', async () => {
    state.apiRequest.mockResolvedValue({ alerts: [] });
    await open();

    const text = host.textContent ?? '';
    expect(text).toContain('No open alerts');
    expect(text).toContain('No enabled advisory or field notice names version 18.107.2 of this device.');
    expect(text).toContain('Running 18.107.2');
    expect(host.querySelector('section')).toBeNull();
    expect(buttons('Acknowledge')).toHaveLength(0);
  });

  it('shows the load error with Retry, not the empty state', async () => {
    state.apiRequest.mockRejectedValue(new Error('Server unavailable'));
    await open();

    const text = host.textContent ?? '';
    expect(text).toContain("Failed to load this device's advisories: Server unavailable");
    expect(text).not.toContain('No open alerts');
    expect(buttons('Retry')).toHaveLength(1);

    state.apiRequest.mockResolvedValue({ alerts: ALERTS });
    await act(async () => buttons('Retry')[0].click());
    await settle();
    expect(host.textContent).toContain('3 open alerts, 2 unacknowledged');
  });

  it('Acknowledge posts the alert and the list is read again', async () => {
    const afterAck = ALERTS.map((a) =>
      a.id === 1 ? { ...a, acknowledged: true, acknowledged_by: 'admin', acknowledged_at: '2026-01-04 00:00:00' } : a,
    );
    let posted = false;
    state.apiRequest.mockImplementation(async (_url: string, options?: { method?: string }) => {
      if (options?.method === 'POST') {
        posted = true;
        return { ok: true };
      }
      return { alerts: posted ? afterAck : ALERTS };
    });
    await open();
    expect(buttons('Acknowledge')).toHaveLength(2);

    await act(async () => buttons('Acknowledge')[0].click());
    await settle();

    expect(acknowledged.map((a) => a.id)).toEqual([1]);
    expect(state.apiRequest).toHaveBeenCalledWith('/software/alerts/1/acknowledge', { method: 'POST' });
    expect(state.apiRequest.mock.calls.filter(([url]) => url === ALERTS_URL)).toHaveLength(2);
    expect(host.textContent).toContain('Acknowledged by admin');
    expect(host.textContent).toContain('3 open alerts, 1 unacknowledged');
    expect(buttons('Acknowledge')).toHaveLength(1);
  });

  it('hides Acknowledge from a user without Modify on Software', async () => {
    state.apiRequest.mockResolvedValue({ alerts: ALERTS });
    await open(false);

    expect(host.textContent).toContain('3 open alerts, 2 unacknowledged');
    expect(buttons('Acknowledge')).toHaveLength(0);
  });
});
