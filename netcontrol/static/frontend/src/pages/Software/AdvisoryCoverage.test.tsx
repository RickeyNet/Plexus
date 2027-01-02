// @vitest-environment jsdom
// The overview's advisory coverage on the Versions tab: the line under a
// device's header in its advisories dialog and the notice above the Devices
// table, for a checked platform, each reason code and an older server that
// sends no coverage.
import type { ReactNode } from 'react';
import { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { SoftwareAdvisoryCoverage, SoftwareDevice } from '@/api/software';
import { formatBackendDateTime } from '@/lib/datetime';

import { DeviceAdvisoriesModal } from './DeviceAdvisoriesModal';
import { DevicesCard } from './DevicesCard';
import { coverageFor, coverageReason, coverageSummary, uncheckedPlatforms } from './coverage';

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

const SYNCED = '2026-02-03T04:05:06+00:00';

function deviceRow(overrides: Partial<SoftwareDevice>): SoftwareDevice {
  return {
    id: 1,
    device_key: 'meraki:7:Q2XX-AAAA-0001',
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
    alert_count: 0,
    unacknowledged_alerts: 0,
    worst_severity: '',
    ...overrides,
  };
}

const MX = deviceRow({});
const MX_2 = deviceRow({ id: 2, device_key: 'meraki:7:Q2XX-AAAA-0002', name: 'branch-mx-02', serial: 'Q2XX-AAAA-0002' });
const SWITCH = deviceRow({
  id: 3,
  device_key: 'host:3',
  source: 'inventory',
  host_id: 3,
  name: 'core-sw-01',
  platform: 'iosxe',
  platform_label: 'IOS-XE',
  version: '17.9.4',
});

function entry(overrides: Partial<SoftwareAdvisoryCoverage>): SoftwareAdvisoryCoverage {
  return {
    platform: 'meraki-mx',
    label: 'Meraki MX',
    devices: 2,
    advisories: 0,
    unconfirmed: 0,
    sources: [{ source: 'cisco-psirt-meraki', advisories: 0, status: 'meraki_advisories_off', last_sync_at: '' }],
    reason: 'meraki_advisories_off',
    ...overrides,
  };
}

const CHECKED_MX = entry({
  advisories: 4,
  unconfirmed: 2,
  reason: '',
  sources: [
    { source: 'manual', advisories: 1, status: 'ok', last_sync_at: '' },
    { source: 'cisco-psirt-meraki', advisories: 3, status: 'ok', last_sync_at: SYNCED },
  ],
});
const CHECKED_IOSXE = entry({
  platform: 'iosxe',
  label: 'IOS-XE',
  devices: 1,
  advisories: 1,
  reason: '',
  sources: [{ source: 'cisco-psirt', advisories: 1, status: 'ok', last_sync_at: SYNCED }],
});

/** Each reason code the server sends, with the words its notice must hold. */
const REASONS: { reason: string; sources?: SoftwareAdvisoryCoverage['sources']; says: string[]; settings: boolean }[] = [
  {
    reason: 'meraki_advisories_off',
    says: ['“Check Meraki devices against Cisco advisories” is off', 'Settings → Meraki advisories'],
    settings: true,
  },
  {
    reason: 'psirt_credentials_missing',
    says: ['Client ID and Client secret are not set', 'Settings → Cisco PSIRT openVuln'],
    settings: true,
  },
  {
    reason: 'no_sync_yet',
    sources: [{ source: 'cisco-psirt-meraki', advisories: 0, status: 'no_sync_yet', last_sync_at: '' }],
    says: ['Cisco PSIRT (Meraki family search) sync is on', 'Settings → Meraki advisories', 'has not checked anything yet'],
    settings: true,
  },
  {
    reason: 'psirt_sync_off',
    says: ['“Sync Cisco PSIRT on a schedule” is off', 'Settings → Cisco PSIRT openVuln'],
    settings: true,
  },
  {
    reason: 'github_sync_off',
    says: ['“Sync the GitHub advisories on a schedule” is off', 'Settings → GitHub security advisories'],
    settings: true,
  },
  {
    reason: 'no_advisory_source',
    sources: [],
    says: ['No advisory sync covers this platform', 'Add or import advisories'],
    settings: false,
  },
];

let root: Root;
let host: HTMLElement;
let settingsOpened: number;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  settingsOpened = 0;
  state.apiRequest.mockReset();
  state.apiRequest.mockResolvedValue({ alerts: [] });
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const settingsButtons = () =>
  [...host.querySelectorAll<HTMLButtonElement>('button')].filter((b) => b.textContent?.trim() === 'Open settings');

async function openModal(coverage: SoftwareAdvisoryCoverage[] | undefined, isAdmin: boolean, device = MX) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <DeviceAdvisoriesModal
          device={device}
          canWrite
          onAcknowledge={() => {}}
          isAcknowledging={() => false}
          onClose={() => {}}
          coverage={coverage}
          isAdmin={isAdmin}
          onOpenSettings={() => (settingsOpened += 1)}
        />
      </QueryClientProvider>,
    ),
  );
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function showCard(coverage: SoftwareAdvisoryCoverage[] | undefined, isAdmin: boolean, devices = [MX, MX_2, SWITCH]) {
  await act(async () =>
    root.render(
      <DevicesCard
        devices={devices}
        loading={false}
        filtered={false}
        onHistory={() => {}}
        onAdvisories={() => {}}
        coverage={coverage}
        isAdmin={isAdmin}
        onOpenSettings={() => (settingsOpened += 1)}
      />,
    ),
  );
}

const line = () => host.querySelector('[data-testid="advisory-coverage"]');
const notices = () => [...host.querySelectorAll('.callout')];

describe('the coverage line of a device’s advisories dialog', () => {
  it('says what a checked platform is checked against, how many advisories concern it and when it synced', async () => {
    await openModal([CHECKED_IOSXE, CHECKED_MX], true);
    expect(line()?.textContent).toBe(
      `Meraki MX is checked against entered advisories, Cisco PSIRT (Meraki family search) (last synced ${formatBackendDateTime(SYNCED)}). 4 advisories concern this platform (2 unconfirmed).`,
    );
    expect(notices()).toHaveLength(0);
    expect(settingsButtons()).toHaveLength(0);
    // The empty list keeps its wording: the platform is checked.
    expect(host.textContent).toContain('No enabled advisory or field notice names version 18.107.2');
  });

  it.each(REASONS)('says why nothing checks the platform: $reason', async ({ reason, sources, says, settings }) => {
    await openModal([entry({ reason, ...(sources ? { sources } : {}) })], true);
    const text = line()?.textContent ?? '';
    expect(text).toContain('Meraki MX is not checked for advisories');
    for (const words of says) expect(text).toContain(words);
    expect(settingsButtons()).toHaveLength(settings ? 1 : 0);
    // No open alert is not read as a clean result.
    expect(host.textContent).toContain('this does not mean version 18.107.2 has no vulnerabilities');
    expect(host.textContent).not.toContain('No enabled advisory or field notice names');
  });

  it('opens the settings from the button, for an admin only', async () => {
    await openModal([entry({})], true);
    await act(async () => settingsButtons()[0].click());
    expect(settingsOpened).toBe(1);

    await openModal([entry({})], false);
    expect(line()?.textContent).toContain('“Check Meraki devices against Cisco advisories” is off');
    expect(settingsButtons()).toHaveLength(0);
  });

  it('shows nothing extra when the overview has no coverage (an older server) or none for the platform', async () => {
    await openModal(undefined, true);
    expect(line()).toBeNull();
    expect(notices()).toHaveLength(0);
    expect(host.textContent).toContain('No enabled advisory or field notice names version 18.107.2');

    await openModal([CHECKED_IOSXE], true);
    expect(line()).toBeNull();
    expect(settingsButtons()).toHaveLength(0);
  });
});

describe('the notice above the Devices table', () => {
  it('shows nothing for checked platforms', async () => {
    await showCard([CHECKED_IOSXE, CHECKED_MX], true);
    expect(notices()).toHaveLength(0);
    expect(host.querySelectorAll('tbody tr')).toHaveLength(3);
  });

  it.each(REASONS)('names an unchecked platform once, with its reason: $reason', async ({ reason, sources, says, settings }) => {
    await showCard([CHECKED_IOSXE, entry({ reason, ...(sources ? { sources } : {}) })], true);
    expect(notices()).toHaveLength(1);
    const text = notices()[0].textContent ?? '';
    expect(text).toContain('Meraki MX: not checked for advisories (2 devices)');
    expect(text).toContain('No alert on these devices does not mean no vulnerabilities.');
    for (const words of says) expect(text).toContain(words);
    expect(settingsButtons()).toHaveLength(settings ? 1 : 0);
  });

  it('gives Open settings to an admin only', async () => {
    await showCard([entry({})], true);
    await act(async () => settingsButtons()[0].click());
    expect(settingsOpened).toBe(1);

    await showCard([entry({})], false);
    expect(notices()).toHaveLength(1);
    expect(settingsButtons()).toHaveLength(0);
  });

  it('leaves out an unchecked platform with no listed device, and shows nothing without coverage', async () => {
    await showCard([entry({})], true, [SWITCH]);
    expect(notices()).toHaveLength(0);

    await showCard(undefined, true);
    expect(notices()).toHaveLength(0);
    expect(host.querySelectorAll('tbody tr')).toHaveLength(3);
  });
});

describe('coverage helpers', () => {
  it('finds a platform’s entry and tolerates a missing or malformed list', () => {
    expect(coverageFor([CHECKED_IOSXE, CHECKED_MX], 'meraki-mx')).toBe(CHECKED_MX);
    expect(coverageFor([CHECKED_IOSXE], 'meraki-mx')).toBeUndefined();
    expect(coverageFor(undefined, 'meraki-mx')).toBeUndefined();
    expect(coverageFor(null, 'meraki-mx')).toBeUndefined();
    expect(uncheckedPlatforms(undefined, [MX])).toEqual([]);
    expect(uncheckedPlatforms({} as unknown as SoftwareAdvisoryCoverage[], [MX])).toEqual([]);
  });

  it('counts the listed devices of each unchecked platform', () => {
    const unchecked = entry({});
    expect(uncheckedPlatforms([CHECKED_IOSXE, unchecked], [MX, MX_2, SWITCH])).toEqual([{ entry: unchecked, devices: 2 }]);
  });

  it('shows only the unlisted ACI release as unchecked, including in a filtered device list', () => {
    const platform = 'aci-switch';
    const spine = entry({ platform, version: '16.1(2a)', reason: '' });
    const leaf = entry({ platform, version: '16.1(2b)', reason: 'aci_unlisted' });
    const rows = [spine, leaf];
    expect(coverageFor(rows, platform, leaf.version)).toBe(leaf);
    expect(coverageFor(rows, platform, spine.version)).toBe(spine);
    expect(coverageFor(rows, platform, '16.1(2c)')).toBeUndefined();
    expect(uncheckedPlatforms(rows, [spine, leaf])).toEqual([{ entry: leaf, devices: 1 }]);
    expect(uncheckedPlatforms(rows, [spine])).toEqual([]);
    expect(coverageReason(leaf).text).toContain('exact ACI switch release');
  });

  it('summarises one advisory, a source that stopped syncing and a sync with no stored time', () => {
    expect(
      coverageSummary(
        entry({
          advisories: 1,
          reason: '',
          sources: [
            { source: 'cisco-psirt-meraki', advisories: 1, status: 'meraki_advisories_off', last_sync_at: '' },
            { source: 'import', advisories: 0, status: 'ok', last_sync_at: '' },
          ],
        }),
      ),
    ).toBe(
      'Meraki MX is checked against Cisco PSIRT (Meraki family search) (not syncing now), imported advisories. 1 advisory concerns this platform.',
    );
    expect(
      coverageSummary(
        entry({ reason: '', sources: [{ source: 'cisco-psirt-meraki', advisories: 0, status: 'ok', last_sync_at: '' }] }),
      ),
    ).toBe(
      'Meraki MX is checked against Cisco PSIRT (Meraki family search) (last sync time not recorded). 0 advisories concern this platform.',
    );
  });

  it('gives a code it does not know as it is, with the settings button', () => {
    expect(coverageReason(entry({ reason: 'some_new_code' }))).toEqual({
      text: 'No advisory source is checking it (some_new_code).',
      hasSetting: true,
    });
  });
});
