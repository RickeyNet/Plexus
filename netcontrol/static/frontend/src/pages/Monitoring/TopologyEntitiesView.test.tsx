// Tests of the integrations Entities sub-tab: the checkbox column, the
// selection bar, the bulk unmute and who is shown them, rendered without a
// DOM. The selection hook is fed the keys ticked; the BusyButton mock
// records its props (a recorded onClick stands in for a click).
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { topologyEntityKey } from './topologyEntities';
import { MUTE_FIELDS, tunnelEntity } from './topologyEntitiesTesting';
import { TopologyEntitiesView } from './TopologyEntitiesView';

const state = vi.hoisted(() => ({
  picked: new Set<string>(),
  toggle: vi.fn(),
  toggleAll: vi.fn(),
  clear: vi.fn(),
  deselect: vi.fn(),
  buttons: [] as { children?: unknown; onClick?: () => void; disabled?: boolean }[],
  confirm: vi.fn(),
  alert: vi.fn(),
  bulkUnmute: vi.fn(),
  auth: { role: 'admin' } as {
    role: string;
    feature_access?: string[];
    object_scope?: { restricted: boolean; write_group_ids: number[]; read_only?: boolean };
  },
}));

// Group 4 (host 40) is read only for a scoped account, group 5 (host 50) writable.
const GROUPS = [
  { id: 4, name: 'site-a', hosts: [{ id: 40 }] },
  { id: 5, name: 'site-b', hosts: [{ id: 50 }] },
];

vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: state.auth }),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: (_hosts?: boolean, enabled = true) => ({ data: enabled ? GROUPS : undefined }),
}));

vi.mock('@/lib/rowSelection', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/lib/rowSelection')>();
  return {
    ...real,
    useRowSelection: (listed: readonly string[]) => {
      const selected = real.listedSelection(state.picked, listed);
      return {
        selected,
        header: real.headerCheck(selected.size, listed.length),
        toggle: state.toggle,
        toggleAll: state.toggleAll,
        clear: state.clear,
        deselect: state.deselect,
      };
    },
  };
});
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: { children?: ReactNode; onClick?: () => void; disabled?: boolean }) => {
    state.buttons.push(props);
    return (
      <button type="button" disabled={props.disabled}>
        {props.children}
      </button>
    );
  },
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: state.alert, confirm: state.confirm }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
  return {
    ...real,
    useUnmuteTopologyEntity: () => idle,
    useBulkUnmuteTopologyEntities: () => ({ ...idle, mutateAsync: state.bulkUnmute }),
  };
});

const SITE_MUTE = { ...MUTE_FIELDS, id: 40, scope: 'site' as const, site: 'Branch-2' };
const ROWS = [
  tunnelEntity(1),
  tunnelEntity(2, { muted: true, mute: SITE_MUTE }),
  tunnelEntity(3),
];

function render(rows = ROWS): string {
  state.buttons = [];
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/monitoring/availability/integrations?provider=meraki']}>
      <TopologyEntitiesView entities={rows} />
    </MemoryRouter>,
  );
}

function pick(...rows: { provider: string; org_ref: number; entity_type: string; entity_id: string }[]) {
  state.picked = new Set(rows.map(topologyEntityKey));
}

function buttonText(children: unknown): string {
  return Array.isArray(children) ? children.join('') : String(children ?? '');
}

function busyButton(label: string) {
  return state.buttons.find((b) => buttonText(b.children).startsWith(label));
}

/** The `<button>` whose text starts with `label`, as rendered; throws when there is none. */
function buttonHtml(html: string, label: string): string {
  const found = [...html.matchAll(/<button[^>]*>(?:(?!<\/button>).)*<\/button>/gs)]
    .map((m) => m[0])
    .find((b) => b.replace(/<[^>]+>/g, '').startsWith(label));
  if (!found) throw new Error(`no button "${label}"`);
  return found;
}

/** The checkbox input labelled `label`; throws when there is none. */
function checkbox(html: string, label: string): string {
  const found = [...html.matchAll(/<input[^>]*type="checkbox"[^>]*>/g)]
    .map((m) => m[0])
    .find((i) => i.includes(`aria-label="${label}"`));
  if (!found) throw new Error(`no checkbox "${label}"`);
  return found;
}

beforeEach(() => {
  state.auth = { role: 'admin' };
  state.picked = new Set();
  state.toggle.mockReset();
  state.toggleAll.mockReset();
  state.clear.mockReset();
  state.deselect.mockReset();
  state.confirm.mockReset();
  state.alert.mockReset();
  state.bulkUnmute.mockReset();
});

describe('TopologyEntitiesView', () => {
  it('badges a dormant Meraki device Dormant and an offline one Down', () => {
    const device = (n: number, raw_status: string) => tunnelEntity(n, { entity_type: 'device', raw_status });
    const badges = (raw: string) => />(dormant|down)</.exec(render([device(1, raw)]))?.[1];
    expect(badges('dormant')).toBe('dormant');
    expect(badges('offline')).toBe('down');
  });

  it('gives each row a labelled checkbox and the header one over the rows listed', () => {
    const html = render();
    expect(checkbox(html, 'Select every row listed')).not.toContain('checked');
    expect(checkbox(html, 'Select Branch-1 - Partner VPN')).not.toContain('checked');
    expect(checkbox(html, 'Select Branch-3 - Partner VPN')).not.toContain('checked');
    // Nothing selected: the bar keeps its place with a hint.
    expect(html).toContain('Tick rows to mute or unmute many at once.');
    expect(html).not.toContain('Mute selected');
    // The row buttons stay.
    expect(html).toContain('aria-label="Mute Branch-1 - Partner VPN"');
    expect(busyButton('Unmute')).toBeTruthy();
  });

  it('counts only the selected rows still listed, and says what each button acts on', () => {
    // Branch-9 was ticked, then filtered out: it is not selected any more.
    pick(ROWS[0], ROWS[1], tunnelEntity(9));
    const html = render();
    expect(html).toContain('<strong>2 selected</strong>');
    expect(checkbox(html, 'Select Branch-1 - Partner VPN')).toContain('checked');
    expect(checkbox(html, 'Select Branch-3 - Partner VPN')).not.toContain('checked');
    expect(checkbox(html, 'Select every row listed')).not.toContain('checked=""');
    expect(buttonHtml(html, 'Mute selected (1)')).not.toContain('disabled');
    expect(busyButton('Unmute selected (1)')?.disabled).toBe(false);
    expect(buttonHtml(html, 'Clear selection')).toContain('type="button"');
  });

  it('ticks the header checkbox when every row listed is selected', () => {
    pick(...ROWS);
    expect(checkbox(render(), 'Select every row listed')).toContain('checked');
  });

  it('disables Mute selected when every selected row is already muted, and says why', () => {
    pick(ROWS[1]);
    const mute = buttonHtml(render(), 'Mute selected (0)');
    expect(mute).toContain('disabled');
    expect(mute).toContain('title="Every selected row is already muted"');
  });

  it('disables Unmute selected when no selected row is muted', () => {
    pick(ROWS[0]);
    render();
    expect(busyButton('Unmute selected (0)')?.disabled).toBe(true);
  });

  it('keeps Mute selected enabled past 500: it sends batches', () => {
    const many = Array.from({ length: 501 }, (_, i) => tunnelEntity(i + 1));
    pick(...many);
    const html = render(many);
    expect(buttonHtml(html, 'Mute selected (501)')).not.toContain('disabled');
    expect(html).not.toContain('can be muted at once');
  });

  it('confirms with the site a site mute covers, deletes each mute once, then clears the selection', async () => {
    const site3 = tunnelEntity(3, { muted: true, mute: SITE_MUTE });
    const rows = [ROWS[0], ROWS[1], site3];
    pick(...rows);
    state.confirm.mockResolvedValue(true);
    state.bulkUnmute.mockResolvedValue({ ok: true, deleted: 1 });
    render(rows);
    busyButton('Unmute selected (2)')?.onClick?.();
    await vi.waitFor(() => expect(state.clear).toHaveBeenCalledTimes(1));
    expect(state.confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        title: 'Unmute alerts',
        message: 'Unmute 2 tunnels?\nThis unmutes everything at site Branch-2, not only what is selected.',
        confirmLabel: 'Unmute',
      }),
    );
    expect(state.bulkUnmute).toHaveBeenCalledWith([40]);
  });

  it('sends nothing when the confirm is declined', async () => {
    pick(ROWS[1]);
    state.confirm.mockResolvedValue(false);
    render();
    busyButton('Unmute selected (1)')?.onClick?.();
    await vi.waitFor(() => expect(state.confirm).toHaveBeenCalled());
    await Promise.resolve();
    expect(state.bulkUnmute).not.toHaveBeenCalled();
    expect(state.clear).not.toHaveBeenCalled();
  });

  it('names the device whose mute covers a row, for one row and for several', async () => {
    const through = { ...MUTE_FIELDS, id: 60, scope: 'entity' as const, through_device: true, device_name: 'Branch-2 MX' };
    const rows = [tunnelEntity(1), tunnelEntity(2, { muted: true, mute: through }), tunnelEntity(3, { muted: true, mute: through })];
    state.confirm.mockResolvedValue(false);
    pick(...rows);
    render(rows);
    busyButton('Unmute selected (2)')?.onClick?.();
    await vi.waitFor(() => expect(state.confirm).toHaveBeenCalledTimes(1));
    expect(state.confirm.mock.calls[0][0].message).toBe(
      'Unmute 2 tunnels?\nThis unmutes device Branch-2 MX and everything its mute covers, not only what is selected.',
    );
    // The row's own Unmute says the same of that row.
    state.buttons.find((b) => buttonText(b.children) === 'Unmute')?.onClick?.();
    await vi.waitFor(() => expect(state.confirm).toHaveBeenCalledTimes(2));
    expect(state.confirm.mock.calls[1][0].message).toBe(
      'Unmute Branch-2 - Partner VPN?\nIt is muted by the mute of device Branch-2 MX. ' +
        'This unmutes that device and everything else its mute covers.',
    );
  });

  it('shows the server error and keeps the selection when the unmute fails', async () => {
    pick(ROWS[1]);
    state.confirm.mockResolvedValue(true);
    state.bulkUnmute.mockRejectedValue(new Error('You may not change the mute of Branch-2'));
    render();
    busyButton('Unmute selected (1)')?.onClick?.();
    await vi.waitFor(() => expect(state.alert).toHaveBeenCalled());
    expect(state.alert).toHaveBeenCalledWith({ message: 'You may not change the mute of Branch-2', variant: 'error' });
    expect(state.clear).not.toHaveBeenCalled();
  });
});

describe('TopologyEntitiesView rows', () => {
  it('links each name to the entity detail, the filters kept, and says why a row is not up', () => {
    const html = render([tunnelEntity(1, { last_change: '2026-12-01 10:00:00' })]);
    expect(html).toContain(
      'href="/monitoring/availability/integrations?provider=meraki&amp;entity=meraki%3A7%3Atunnel%3Avpn%3Apeer%3E1"',
    );
    expect(html).toContain('>Branch-1 - Partner VPN</a>');
    expect(html).toContain('Meraki reports the tunnel &quot;down&quot;: down since');
    expect(html).toMatch(/<tr class="row-clickable" tabindex="0">/);
    // The measurements are in the detail now.
    expect(html).not.toContain('Measurements');
  });
});

describe('TopologyEntitiesView without the right to mute', () => {
  it('shows a read-only account the rows and their Muted badge, with nothing to tick or click', () => {
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    pick(...ROWS);
    const html = render();
    expect(html).toContain('Branch-1 - Partner VPN');
    expect(html).toContain('Muted');
    expect(html).not.toContain('type="checkbox"');
    expect(html).not.toContain('Tick rows');
    expect(html).not.toContain('selected');
    expect(html).not.toContain('aria-label="Mute ');
    expect(state.buttons).toHaveLength(0);
  });

  it('keeps them for an account that holds monitoring.write', () => {
    state.auth = { role: 'user', feature_access: ['monitoring', 'monitoring.write'] };
    const html = render();
    expect(checkbox(html, 'Select Branch-1 - Partner VPN')).toBeTruthy();
    expect(html).toContain('aria-label="Mute Branch-1 - Partner VPN"');
    expect(busyButton('Unmute')).toBeTruthy();
  });

  it('gives a scoped account only the rows of hosts it may change, and no site mute', () => {
    state.auth = {
      role: 'user',
      feature_access: ['monitoring', 'monitoring.write'],
      object_scope: { restricted: true, write_group_ids: [5] },
    };
    const rows = [
      tunnelEntity(1, { host_id: 50 }),
      tunnelEntity(2, { host_id: 40 }),
      tunnelEntity(3, { host_id: 50, muted: true, mute: SITE_MUTE }),
    ];
    // All three ticked: only the row it may change counts.
    pick(...rows);
    const html = render(rows);
    expect(html.match(/type="checkbox"/g)).toHaveLength(2);
    expect(checkbox(html, 'Select Branch-1 - Partner VPN')).toContain('checked');
    expect(checkbox(html, 'Select every row listed')).toContain('checked');
    expect(html).toContain('<strong>1 selected</strong>');
    expect(html).toContain('aria-label="Mute Branch-1 - Partner VPN"');
    expect(html).not.toContain('aria-label="Mute Branch-2 - Partner VPN"');
    // The site mute of Branch-3 reaches beyond its groups: no Unmute there.
    expect(state.buttons.map((b) => buttonText(b.children))).toEqual(['Unmute selected (0)']);
  });
});
