import type { ButtonHTMLAttributes, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ApPlacement } from '@/api/apPlanner';

import { ApEditor } from './ApEditor';

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { busy: boolean; busyLabel?: string };

const state = vi.hoisted(() => ({
  submit: null as null | (() => void),
  update: vi.fn(async (_vars: unknown): Promise<unknown> => ({})),
  buttons: [] as ButtonProps[],
  floorSelect: null as null | { value: number; onChange: (floorId: number) => void },
}));

// Rendered without a DOM: the mocks keep each button's and the floor select's
// props so a test can press them.
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: ButtonProps) => {
    state.buttons.push(props);
    const { busy: _busy, busyLabel: _busyLabel, children, ...rest } = props;
    return <button {...rest}>{children}</button>;
  },
}));
vi.mock('./ApFloorSelect', () => ({
  ApFloorSelect: (props: { value: number; floors: { id: number; name: string }[]; onChange: (floorId: number) => void }) => {
    state.floorSelect = props;
    return <div data-floor-select={props.value}>{props.floors.map((f) => f.name).join(', ')}</div>;
  },
}));

function press(label: string) {
  const button = state.buttons.find((b) => b.children === label);
  if (!button) throw new Error(`No button ${label}`);
  (button.onClick as () => void)();
}

// Keeps the form's submit handler so a test can press Save.
vi.mock('@/components/ModalForm', () => ({
  ModalForm: ({ onSubmit, children }: { onSubmit: () => void; children: ReactNode }) => {
    state.submit = onSubmit;
    return <form>{children}</form>;
  },
}));
vi.mock('@/api/apPlanner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/apPlanner')>()),
  useUpdateAp: () => ({ mutateAsync: state.update, isPending: false }),
  useResetApPosition: () => ({ mutateAsync: async () => ({}), isPending: false }),
}));

const AP: ApPlacement = {
  id: 7,
  floor_id: 3,
  org_ref: 1,
  serial: 'Q2XX-AAAA-0001',
  name: 'AP-Lobby-01',
  vendor_name: 'AP-Lobby-01',
  name_state: 'same',
  model: 'MR46',
  mac: '00:00:5e:00:53:01',
  x_pct: 0.25,
  y_pct: 0.5,
  position_source: 'manual',
  locked: true,
  needs_review: false,
  lat: 10,
  lng: 20,
  radios: [
    { band: '2.4', enabled: true, channel: 6, width_mhz: 20, power_dbm: 11 },
    { band: '5', enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 },
  ],
  observed: [
    { band: '2.4', enabled: true, channel: 1, width_mhz: 20, power_dbm: 11 },
    { band: '5', enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 },
  ],
  observed_at: '2026-12-01T10:00:00',
  rf_profile: 'Basic Indoor',
  notes: 'Above the door',
  status: 'alerting',
  clients: 12,
  utilization: [],
  created_at: '2026-12-01T10:00:00',
  updated_at: '2026-12-01T10:00:00',
};

const FLOORS = [
  { id: 3, name: 'Level 1' },
  { id: 5, name: 'Level 2' },
];

function render(ap: ApPlacement, canWrite = true, extra: Partial<Parameters<typeof ApEditor>[0]> = {}) {
  return renderToStaticMarkup(
    <ApEditor
      floorId={3}
      ap={ap}
      canWrite={canWrite}
      canPlace
      onClose={() => {}}
      onPlace={() => {}}
      onDelete={() => {}}
      {...extra}
    />,
  );
}

beforeEach(() => {
  state.submit = null;
  state.update.mockReset();
  state.update.mockImplementation(async () => ({}));
  state.buttons = [];
  state.floorSelect = null;
});

describe('ApEditor', () => {
  it('shows the Meraki facts, each band beside its Meraki reading, and the difference', () => {
    const html = render(AP);
    for (const text of ['Q2XX-AAAA-0001', 'MR46', '00:00:5e:00:53:01', 'Alerting', 'Basic Indoor', 'Placed by hand']) {
      expect(html).toContain(text);
    }
    expect(html).toContain('style="background:var(--warning)"');
    expect(html).toContain('Meraki: ch 1 · 20 MHz · 11 dBm');
    expect(html).toContain('Meraki: ch 36 · 40 MHz · 14 dBm');
    expect(html).toContain('Meraki: not read');
    // 2.4 GHz is planned on channel 6, Meraki reports 1; 5 GHz matches.
    expect(html.match(/Differs from Meraki/g)).toHaveLength(1);
    expect(html.match(/>Use Meraki values</g)).toHaveLength(2);
    expect(html).toContain('>Reset to Meraki location</button>');
  });

  it('saves the notes and the full radios array, and no name the user did not change', async () => {
    render(AP);
    expect(state.submit).toBeTypeOf('function');
    state.submit?.();
    await Promise.resolve();
    expect(state.update).toHaveBeenCalledWith({
      floorId: 3,
      apId: 7,
      body: {
        name: undefined,
        notes: 'Above the door',
        radios: [
          { band: '2.4', enabled: true, channel: 6, width_mhz: 20, power_dbm: 11 },
          { band: '5', enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 },
          { band: '6', enabled: false, channel: null, width_mhz: null, power_dbm: null },
        ],
      },
    });
  });

  it('does not save an invalid stored channel', async () => {
    render({ ...AP, radios: [{ band: '5', enabled: true, channel: 37, width_mhz: 40, power_dbm: 14 }] });
    state.submit?.();
    await Promise.resolve();
    expect(state.update).not.toHaveBeenCalled();
  });

  it('is read only without write access', () => {
    const html = render(AP, false);
    expect(html).toMatch(/<fieldset class="fieldset-plain stack-sm" disabled="">/);
    for (const label of ['Save', 'Delete', 'Use Meraki values', 'Reset to Meraki location', 'Place on plan']) {
      expect(html).not.toContain(`>${label}</button>`);
    }
  });

  it('offers Reset only for a locked AP with a Meraki location, and Place for one not placed', () => {
    expect(render({ ...AP, locked: false })).not.toContain('Reset to Meraki location');
    expect(render({ ...AP, lat: null, lng: null })).not.toContain('Reset to Meraki location');
    const tray = render({ ...AP, x_pct: null, y_pct: null, locked: false, position_source: null });
    expect(tray).toContain('Not placed');
    expect(tray).toContain('>Place on plan</button>');
  });

  it('asks to check a new AP and confirms its location', async () => {
    const html = render({ ...AP, needs_review: true });
    expect(html).toContain('New from Meraki');
    expect(html).toContain('Check where it is');
    press('Confirm location');
    await Promise.resolve();
    expect(state.update).toHaveBeenCalledWith({ floorId: 3, apId: 7, body: { needs_review: false } });
    expect(render(AP)).not.toContain('New from Meraki');
  });

  it('asks which name to use when it differs from Meraki, and saves the choice', async () => {
    const differs: ApPlacement = { ...AP, vendor_name: 'HQ-AP7', name_state: 'differs' };
    const html = render(differs);
    expect(html).toContain('Name differs from Meraki');
    expect(html).toContain('<strong>AP-Lobby-01</strong> in Plexus and <strong>HQ-AP7</strong> in Meraki');
    press('Use Meraki name');
    await Promise.resolve();
    expect(state.update).toHaveBeenLastCalledWith({ floorId: 3, apId: 7, body: { name_choice: 'meraki' } });
    press('Keep Plexus name');
    await Promise.resolve();
    expect(state.update).toHaveBeenLastCalledWith({ floorId: 3, apId: 7, body: { name_choice: 'plexus' } });
    expect(render(AP)).not.toContain('Name differs from Meraki');
  });

  it('keeps the Meraki name in reach after the Plexus one was kept', async () => {
    const html = render({ ...AP, vendor_name: 'HQ-AP7', name_state: 'kept' });
    expect(html).not.toContain('Name differs from Meraki');
    expect(html).not.toContain('>Keep Plexus name<');
    expect(html).toContain('Meraki: HQ-AP7');
    press('Use Meraki name');
    await Promise.resolve();
    expect(state.update).toHaveBeenCalledWith({ floorId: 3, apId: 7, body: { name_choice: 'meraki' } });
  });

  it('shows the Meraki name but no choice without write access', () => {
    for (const name_state of ['differs', 'kept'] as const) {
      const html = render({ ...AP, vendor_name: 'HQ-AP7', name_state }, false);
      expect(html).toContain('HQ-AP7');
      expect(html).not.toContain('>Use Meraki name<');
      expect(html).not.toContain('>Keep Plexus name<');
    }
  });

  it('moves the AP to another floor of the site and follows it there', async () => {
    const moved = { ...AP, floor_id: 5, x_pct: null, y_pct: null };
    state.update.mockImplementation(async () => moved);
    const onMoved = vi.fn();
    const html = render(AP, true, { floors: FLOORS, onMoved });
    expect(html).toContain('data-floor-select="3"');
    state.floorSelect?.onChange(5);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(state.update).toHaveBeenCalledWith({ floorId: 3, apId: 7, body: { floor_id: 5 } });
    expect(onMoved).toHaveBeenCalledWith(moved);
  });

  it('does not move on a refused floor, and keeps the AP where it is', async () => {
    state.update.mockImplementation(async () => {
      throw new Error('conflict');
    });
    const onMoved = vi.fn();
    render(AP, true, { floors: FLOORS, onMoved });
    state.floorSelect?.onChange(5);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(onMoved).not.toHaveBeenCalled();
  });

  it('offers no confirm or floor move without write access, or with one floor', () => {
    const html = render({ ...AP, needs_review: true }, false, { floors: FLOORS });
    expect(html).toContain('New from Meraki');
    expect(html).not.toContain('Confirm location');
    expect(state.floorSelect).toBeNull();
    render(AP, true, { floors: [FLOORS[0]] });
    expect(state.floorSelect).toBeNull();
  });
});
