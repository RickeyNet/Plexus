import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { IpamIpHistoryEntry } from '@/api/ipam';

import { AddressHistoryModal } from './AddressHistoryModal';

const state = vi.hoisted(() => ({
  history: {} as Record<string, unknown>,
  calls: [] as Array<[string, string]>,
}));

const query = (over: Record<string, unknown>) => ({
  isError: false,
  isPending: false,
  isFetching: false,
  data: undefined,
  error: null,
  refetch: () => {},
  ...over,
});

vi.mock('@/api/ipam', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/ipam')>()),
  useIpamIpHistory: (address: string, vrf: string) => {
    state.calls.push([address, vrf]);
    return state.history;
  },
  useIpamIpOwnerAt: () => query({}),
  useIpamHostHistory: () => query({ isPending: true }),
}));
// The real Modal portals into document.body, which the node test environment
// has none of; render its title, body and footer in place instead.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

function holder(over: Partial<IpamIpHistoryEntry>): IpamIpHistoryEntry {
  return {
    id: 1,
    address: '192.0.2.20',
    vrf_name: 'blue',
    hostname: 'printer-01',
    source_type: 'host',
    source_ref: '7',
    started_at: '2026-07-05T08:00:00',
    ended_at: null,
    recorded_by: '',
    note: 'host added',
    ...over,
  };
}

function render(): string {
  return renderToStaticMarkup(<AddressHistoryModal address="192.0.2.20" vrf="blue" onClose={() => {}} />);
}

describe('AddressHistoryModal', () => {
  beforeEach(() => {
    state.calls = [];
    state.history = query({ isPending: true });
  });

  it('reads the history of the address in its VRF', () => {
    const html = render();
    expect(state.calls).toEqual([['192.0.2.20', 'blue']]);
    expect(html).toContain('<h3>History of 192.0.2.20</h3>');
    expect(html).toContain('VRF blue');
  });

  it('lists the holders, newest first, each host name opening its addresses', () => {
    state.history = query({
      data: {
        address: '192.0.2.20',
        vrf: 'blue',
        count: 2,
        history: [
          holder({ id: 2 }),
          holder({
            id: 1,
            hostname: 'nas-01',
            source_type: 'ipam_allocation',
            recorded_by: 'admin',
            started_at: '2026-07-01T08:00:00',
            ended_at: '2026-07-05T07:59:00',
            note: 'ipam allocation deleted',
          }),
        ],
      },
    });
    const html = render();
    expect(html.indexOf('printer-01')).toBeLessThan(html.indexOf('nas-01'));
    expect(html).toContain('Inventory host');
    expect(html).toContain('Local allocation');
    expect(html).toContain('by admin');
    expect(html).toContain('Current');
    expect(html).toContain('Ended');
    expect(html).toContain('ipam allocation deleted');
    expect(html).toContain('title="Every address printer-01 has had"');
  });

  it('asks who held it at a time', () => {
    const html = render();
    expect(html).toContain('Who held it at');
    expect(html).toContain('type="datetime-local"');
    // Nothing to look up until a time is entered.
    expect(html).toMatch(/<button type="submit"[^>]*disabled=""[^>]*>Look up<\/button>/);
  });

  it('says when nothing is recorded', () => {
    state.history = query({ data: { address: '192.0.2.20', vrf: 'blue', count: 0, history: [] } });
    expect(render()).toContain('No history recorded for this address.');
  });
});
