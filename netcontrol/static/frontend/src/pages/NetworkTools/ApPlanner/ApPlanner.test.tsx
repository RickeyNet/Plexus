import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ButtonHTMLAttributes } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ApPlacement, PendingAps } from '@/api/apPlanner';
import type { GeoApSource, GeoFloor } from '@/api/floorPlan';

import { ApPlanner } from './ApPlanner';

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { busy: boolean; busyLabel?: string };

const state = vi.hoisted(() => ({
  auth: {} as Record<string, unknown>,
  sites: [] as { id: number; name: string }[],
  floors: [] as unknown[],
  floor: null as unknown,
  aps: [] as unknown[],
  links: [] as unknown[],
  pending: undefined as unknown,
  sync: vi.fn(async (_id: unknown) => ({ job_id: 'job-5' })),
  buttons: [] as ButtonProps[],
}));

function query<T>(data: T) {
  return { data, isPending: data === undefined, isError: false, isFetching: false, error: null, refetch: () => {} };
}
const mutation = { mutate: () => {}, mutateAsync: async () => ({}), isPending: false };

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/components/PageHelp', () => ({ PageHelp: () => null }));
// Keeps each button's props so a test can press one without a DOM.
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: ButtonProps) => {
    state.buttons.push(props);
    const { busy: _busy, busyLabel: _busyLabel, children, ...rest } = props;
    return <button {...rest}>{children}</button>;
  },
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/floorPlan', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/floorPlan')>()),
  useGeoSites: () => query(state.sites),
  useGeoSite: (id: number | null) =>
    query(id === null ? undefined : { id, name: 'Example HQ', floors: state.floors, ap_sources: state.links }),
  useGeoFloor: (id: number | null) => query(id === null ? undefined : state.floor),
  useUpdateGeoFloor: () => mutation,
}));
vi.mock('@/api/apPlanner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/apPlanner')>()),
  useFloorAps: () => query(state.aps),
  useCreateAp: () => mutation,
  useUpdateAp: () => mutation,
  useDeleteAp: () => mutation,
  useResetApPosition: () => mutation,
  useAutoPlaceAps: () => mutation,
  useStartMerakiImport: () => mutation,
  usePendingAps: () => query(state.pending),
  useSyncApSource: () => ({ mutateAsync: state.sync, isPending: false }),
}));

function link(id: number, network_id: string, network_name: string): GeoApSource {
  return {
    id,
    org_ref: 1,
    org_name: 'Example Org',
    network_id,
    network_name,
    fallback_floor_id: null,
    read_radios: true,
    auto_sync: true,
    last_synced_at: null,
    last_status: '',
    last_message: '',
  };
}

const FLOOR: GeoFloor = {
  id: 3,
  site_id: 1,
  name: 'Level 1',
  image_filename: 'floor_3.png',
  image_width: 1200,
  image_height: 800,
  width_m: 40,
  height_m: 20,
  georeferenced: true,
  vendor: 'meraki',
  vendor_source: { org_ref: 1, network_id: 'L_101' },
  ap_count: 3,
};

function ap(id: number, name: string, x: number | null, extra: Partial<ApPlacement> = {}): ApPlacement {
  return {
    id,
    floor_id: 3,
    org_ref: 1,
    serial: `Q2XX-AAAA-000${id}`,
    name,
    vendor_name: name,
    name_state: 'same',
    model: 'MR46',
    mac: '',
    x_pct: x,
    y_pct: x === null ? null : 0.5,
    position_source: x === null ? null : 'vendor',
    locked: false,
    needs_review: false,
    lat: null,
    lng: null,
    radios: [{ band: '5', enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 }],
    observed: [{ band: '5', enabled: true, channel: 40, width_mhz: 40, power_dbm: 14 }],
    observed_at: '2026-12-01T10:00:00',
    rf_profile: 'Basic Indoor',
    notes: '',
    status: 'online',
    clients: 3,
    utilization: [],
    created_at: '2026-12-01T10:00:00',
    updated_at: '2026-12-01T10:00:00',
    ...extra,
  };
}

const WRITER = { role: 'user', feature_access: ['floor-plan', 'floor-plan.write', 'topology'] };
const READER = { role: 'user', feature_access: ['floor-plan', 'topology'] };

function render(search = '') {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[`/network-tools/ap-planner${search}`]}>
        <ApPlanner />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.auth = WRITER;
  state.sites = [{ id: 1, name: 'Example HQ' }];
  state.floors = [FLOOR];
  state.floor = FLOOR;
  state.aps = [
    ap(1, 'AP-Lobby-01', 0.25),
    ap(2, 'AP-Hall-02', 0.75, { status: 'offline', locked: true, position_source: 'manual' }),
    ap(3, 'AP-Store-03', null),
  ];
  state.links = [];
  state.pending = undefined;
  state.sync.mockClear();
  state.buttons = [];
});

function press(label: string) {
  const button = state.buttons.find((b) => b.children === label);
  if (!button) throw new Error(`No button ${label}`);
  (button.onClick as () => void)();
}

describe('ApPlanner', () => {
  it('draws the placed APs on the plan and lists the others in the tray', () => {
    const html = render();
    expect(html).toContain('src="/api/geo/floors/3/image?t=');
    expect(html).toContain('data-ap-id="1"');
    expect(html).toContain('data-ap-id="2"');
    expect(html).not.toContain('data-ap-id="3"');
    // The band's planned channel and the lock of the AP moved by hand.
    expect(html).toContain('aria-label="AP-Lobby-01, Online, channel 36"');
    expect(html).toContain('aria-label="AP-Hall-02, Offline, channel 36, locked"');
    expect(html).toContain('Not placed: 1 AP');
    expect(html).toMatch(/class="ap-tray-chip"[^>]*draggable="true"[^>]*>.*AP-Store-03/);
    expect(html).toContain('APs on this floor (3)');
    expect(html).toContain('Scale: 40.0 × 20.0 m');
    expect(html).toContain('Level 1 (3 APs)');
  });

  it('tells a radio that is off from one on an automatic channel', () => {
    const radio = { band: '5' as const, enabled: true, channel: null, width_mhz: null, power_dbm: null };
    state.aps = [
      ap(1, 'AP-Auto-01', 0.25, { radios: [radio] }),
      ap(2, 'AP-Off-02', 0.5, { radios: [{ ...radio, enabled: false, channel: 36 }] }),
      ap(3, 'AP-Unset-03', 0.75, { radios: [] }),
    ];
    const html = render();
    expect(html).toContain('aria-label="AP-Auto-01, Online"');
    expect(html).toContain('aria-label="AP-Off-02, Online, 5 GHz off"');
    expect(html).toContain('aria-label="AP-Unset-03, Online"');
    expect(html.match(/ap-icon-channel/g)).toHaveLength(1);
    expect(html).toContain('<span class="ap-icon-channel is-off" aria-hidden="true">off</span>');
  });

  it('opens the editor of the AP named in the URL', () => {
    const html = render('?site=1&floor=3&ap=1');
    expect(html).toContain('aria-label="AP editor"');
    expect(html).toContain('Back to list');
    expect(html).toContain('value="AP-Lobby-01"');
    expect(html).toContain('Meraki: ch 40 · 40 MHz · 14 dBm');
    expect(html).toContain('Differs from Meraki');
    expect(html).toContain('>Save</button>');
    expect(html).not.toContain('APs on this floor');
    expect(html).toMatch(/class="ap-icon is-selected is-draggable"[^>]*aria-pressed="true" data-ap-id="1"/);
    expect(html).toMatch(/class="ap-icon is-draggable"[^>]*aria-pressed="false" data-ap-id="2"/);
  });

  it('gives a writer the edit tools, Import with topology and Sync on a Meraki floor', () => {
    const html = render();
    for (const label of ['Add floor', 'Upload floor image', 'Import from Meraki', 'Sync', 'Add AP', 'Set scale', 'Auto-place', 'Export CSV', 'Export map']) {
      expect(html).toContain(`>${label}</button>`);
    }
    expect(html).toContain('ap-icon is-draggable');

    state.auth = { role: 'user', feature_access: ['floor-plan', 'floor-plan.write'] };
    const noTopology = render();
    expect(noTopology).not.toContain('>Import from Meraki</button>');
    expect(noTopology).not.toContain('>Sync</button>');
    expect(noTopology).toContain('>Add AP</button>');

    state.floor = { ...FLOOR, vendor: null };
    state.auth = WRITER;
    expect(render()).not.toContain('>Sync</button>');
  });

  it('shows a read-only user everything but no way to change it', () => {
    state.auth = READER;
    const html = render('?ap=1');
    for (const label of ['Add floor', 'Upload floor image', 'Import from Meraki', 'Sync', 'Add AP', 'Set scale', 'Auto-place', 'Save', 'Delete', 'Use Meraki values']) {
      expect(html).not.toContain(`>${label}</button>`);
    }
    expect(html).toContain('>Export CSV</button>');
    // Export map only reads: a read-only user has it too.
    expect(html).toMatch(/<button type="button" class="btn btn-secondary btn-sm" title="Save the map[^"]*">Export map<\/button>/);
    expect(html).not.toContain('is-draggable');
    expect(html).toMatch(/<fieldset class="fieldset-plain stack-sm" disabled="">/);
    expect(html).toMatch(/class="ap-tray-chip"[^>]*draggable="false"/);
  });

  it('asks for an import or a floor when there is nothing to show', () => {
    state.sites = [];
    const noSites = render();
    expect(noSites).toContain('No sites or floors yet');
    expect(noSites).toContain('Import from Meraki or add a floor.');
    expect(noSites).toContain('>Add site</button>');

    state.sites = [{ id: 1, name: 'Example HQ' }];
    state.floors = [];
    const noFloors = render();
    expect(noFloors).toContain('Example HQ has no floors');
    expect(noFloors).toContain('>Add floor</button>');
  });

  it('offers an upload for a floor without an image, and an import or an AP for an empty floor', () => {
    state.floor = { ...FLOOR, image_filename: null };
    state.aps = [];
    const html = render();
    expect(html).toContain('No floor plan image');
    expect(html).toContain('>Upload floor image</button>');
    expect(html).toContain('No APs on this floor');
    expect(html).toContain('Import from Meraki or add an AP.');
    expect(html).not.toContain('>Set scale</button>');
  });

  it('turns Export map off only when no floor can have an image to draw', () => {
    // This floor has none, another floor of the site has one: still on.
    state.floor = { ...FLOOR, image_filename: null };
    state.floors = [state.floor, { ...FLOOR, id: 6, name: 'Level 2' }];
    expect(render()).toMatch(/title="Save the map[^"]*">Export map<\/button>/);

    state.floors = [state.floor];
    expect(render()).toMatch(/disabled="" title="No floor has a floor plan image to draw">Export map<\/button>/);
    // Another site may have images.
    state.sites = [
      { id: 1, name: 'Example HQ' },
      { id: 2, name: 'Example Annex' },
    ];
    expect(render()).not.toMatch(/disabled=""[^>]*>Export map</);
  });

  it('marks a new AP on the plan, in the list and in the tray, and lists the APs that need a location first', () => {
    state.aps = [
      ap(1, 'AP-Lobby-01', 0.25, { needs_review: true }),
      ap(2, 'AP-Hall-02', 0.75, { status: 'offline', locked: true, position_source: 'manual' }),
      ap(3, 'AP-Store-03', null, { needs_review: true }),
      ap(4, 'AP-Yard-04', null, { locked: true }),
    ];
    const html = render();
    expect(html).toContain('aria-label="AP-Lobby-01, Online, channel 36, new from Meraki, check its location"');
    expect(html).toMatch(/data-ap-id="1"><span class="ap-icon-dot"[^>]*><\/span><span class="ap-icon-channel"[^>]*>36<\/span><span class="ap-icon-new" aria-hidden="true">New<\/span>/);
    expect(html).toContain('New from Meraki: check its location');
    expect(html).toMatch(/class="ap-tray-chip"[^>]*>.*AP-Store-03<span class="badge[^"]*"[^>]*>New<\/span>/);
    // New first, then imported and unplaced; the AP put aside by hand is not pending.
    expect(html).toContain('Needs a location (2)');
    expect(html).toContain('Other APs (2)');
    expect(html.indexOf('Needs a location')).toBeLessThan(html.indexOf('Other APs'));
  });

  it('marks an AP whose name differs from Meraki in the list, until one of the two is chosen', () => {
    state.aps = [
      ap(1, 'AP-Lobby-01', 0.25, { vendor_name: 'HQ-AP1', name_state: 'differs' }),
      ap(2, 'AP-Hall-02', 0.75, { vendor_name: 'HQ-AP2', name_state: 'kept' }),
    ];
    const html = render();
    expect(html.match(/>Name differs</g)).toHaveLength(1);
    expect(html).toMatch(/<span class="badge[^"]*" title="Meraki name: HQ-AP1">Name differs<\/span>/);
  });

  it('points to the other floors of the site that hold APs needing a location', () => {
    state.pending = {
      total: 4,
      sites: [
        {
          site_id: 1,
          site_name: 'Example HQ',
          count: 4,
          floor_id: 3,
          aps: [
            { id: 3, floor_id: 3, floor_name: 'Level 1', name: 'AP-Store-03', reason: 'unplaced' },
            { id: 8, floor_id: 6, floor_name: 'Level 2', name: 'AP-Hall-08', reason: 'new' },
            { id: 9, floor_id: 7, floor_name: 'Level 3', name: 'AP-Hall-09', reason: 'unplaced' },
          ],
        },
      ],
    } satisfies PendingAps;
    const html = render();
    expect(html).toContain('3 access points on other floors need a location');
    expect(html).toMatch(/href="\/network-tools\/ap-planner\?site=1&amp;floor=6"[^>]*>Level 2<\/a>/);
    expect(html).toMatch(/href="\/network-tools\/ap-planner\?site=1&amp;floor=7"[^>]*>Level 3<\/a>/);
  });

  it("syncs the link of the open floor's network", async () => {
    state.links = [link(21, 'L_100', 'Branch North'), link(22, 'L_101', 'HQ')];
    const html = render();
    expect(html).toContain('>Sync</button>');
    expect(html).toContain('>Meraki sync</button>');
    press('Sync');
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(state.sync).toHaveBeenCalledWith(22);
  });

  it('does not sync a guess when the floor names none of several links', async () => {
    state.links = [link(21, 'L_100', 'Branch North'), link(22, 'L_102', 'Annex')];
    render();
    press('Sync');
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(state.sync).not.toHaveBeenCalled();
  });

  it('hides Sync, the floor move and confirming from a read-only user, and keeps the sync status to read', () => {
    state.auth = READER;
    state.links = [link(22, 'L_101', 'HQ')];
    state.aps = [ap(1, 'AP-Lobby-01', 0.25, { needs_review: true })];
    state.floors = [FLOOR, { ...FLOOR, id: 6, name: 'Level 2' }];
    const html = render('?ap=1');
    expect(html).not.toContain('>Sync</button>');
    expect(html).not.toContain('Confirm location');
    expect(html).not.toMatch(/<label[^>]*>Floor<\/label>/);
    expect(html).toContain('New from Meraki');
    expect(html).toContain('>Meraki sync</button>');
  });
});
