import type { ButtonHTMLAttributes } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { IpsecPeer, IpsecPeers } from '@/api/ipsecPeers';

import { canStopTracking, peerBadge, peerDetail, peerRates, peerSource, stopTracking, visiblePeers } from './ipsecPeers';
import { IpsecPeersSection } from './IpsecPeersSection';

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { busy: boolean; busyLabel?: string };

// Rendered without a DOM: the BusyButton mock records each button's props
// so a test can click it, and pending keys run the task at once.
const state = vi.hoisted(() => ({
  data: undefined as unknown,
  error: null as unknown,
  role: 'admin',
  hostWritable: true,
  buttons: [] as ButtonProps[],
  mutateAsync: vi.fn(),
  confirm: vi.fn(),
  alert: vi.fn(),
}));

vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: ButtonProps) => {
    state.buttons.push(props);
    const { busy, busyLabel, children, ...rest } = props;
    return <button {...rest}>{busy && busyLabel ? busyLabel : children}</button>;
  },
}));
vi.mock('@/lib/usePendingKeys', () => ({
  usePendingKeys: () => ({
    isPending: () => false,
    anyPending: false,
    run: async (_k: string, task: () => Promise<unknown>) => {
      await task();
    },
  }),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: state.alert, confirm: state.confirm }),
}));
vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { role: state.role, feature_access: [] } }),
}));
vi.mock('@/pages/Configuration/scopeGating', () => ({ useCanWriteHost: () => () => state.hostWritable }));
vi.mock('@/api/ipsecPeers', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/ipsecPeers')>()),
  useIpsecPeers: () => ({
    data: state.data,
    isError: state.error != null,
    error: state.error,
    isFetching: false,
    refetch: () => {},
  }),
  useForgetIpsecPeer: () => ({ isPending: false, mutateAsync: state.mutateAsync }),
}));

// Invented peers in the shape GET /api/monitoring/hosts/{id}/ipsec-peers returns.
function peer(over: Partial<IpsecPeer>): IpsecPeer {
  return {
    peer: '198.51.100.1',
    seen_up_seconds_ago: 30,
    configured: '',
    always_on: false,
    tracked: true,
    status: 'up',
    detail: 'up',
    tunnels: 2,
    in_bps: 1_500,
    out_bps: 800,
    ...over,
  };
}

const VTI_DOWN = peer({
  peer: '203.0.113.9',
  configured: 'interface Tunnel10',
  always_on: true,
  status: 'down',
  detail: 'gone from the tunnel table',
  tunnels: null,
  in_bps: null,
  out_bps: null,
});
const IDLE = peer({
  peer: '198.51.100.11',
  seen_up_seconds_ago: null,
  configured: 'crypto map WAN 10',
  status: 'idle',
  detail: 'idle (on demand, not seen up)',
  tunnels: null,
  in_bps: null,
  out_bps: null,
});
const IGNORED = peer({ peer: '198.51.100.40', tracked: false, status: null, detail: null, tunnels: null, in_bps: null, out_bps: null });

function payload(peers: IpsecPeer[], applies = true): IpsecPeers {
  return { host_id: 7, applies, peers };
}

beforeEach(() => {
  state.data = undefined;
  state.error = null;
  state.role = 'admin';
  state.hostWritable = true;
  state.buttons = [];
  state.mutateAsync.mockReset();
  state.confirm.mockReset();
  state.alert.mockReset();
});

describe('ipsec peer display rules', () => {
  it('lists nothing where the read does not apply', () => {
    expect(visiblePeers(undefined)).toEqual([]);
    expect(visiblePeers(payload([peer({})], false))).toEqual([]);
    expect(visiblePeers(payload([VTI_DOWN]))).toEqual([VTI_DOWN]);
  });

  it('maps each state to a badge and detail', () => {
    expect(peerBadge(peer({}))).toEqual({ label: 'Up', tone: 'badge-success' });
    expect(peerBadge(VTI_DOWN)).toEqual({ label: 'Down', tone: 'badge-danger' });
    expect(peerBadge(peer({ status: 'pending' }))).toEqual({ label: 'Checking', tone: 'badge-warning' });
    expect(peerBadge(IDLE)).toEqual({ label: 'Idle', tone: 'badge-info' });
    expect(peerBadge(peer({ status: null }))).toEqual({ label: 'Not read yet', tone: '' });
    expect(peerBadge(IGNORED)).toEqual({ label: 'Not tracked', tone: '' });
    expect(peerDetail(peer({}))).toBe('');
    expect(peerDetail(VTI_DOWN)).toBe('gone from the tunnel table');
    expect(peerDetail(IGNORED)).toBe('Ignored until it is seen up again');
  });

  it('says where the peer comes from and its rates', () => {
    expect(peerSource(VTI_DOWN)).toBe('interface Tunnel10 (always on)');
    expect(peerSource(IDLE)).toBe('crypto map WAN 10');
    expect(peerSource(peer({}))).toBe('Seen up (not in the last backup)');
    expect(peerRates(peer({}))).toBe('1.5 kbps in / 800 bps out');
    expect(peerRates(peer({ out_bps: null }))).toBe('1.5 kbps in / - out');
    expect(peerRates(VTI_DOWN)).toBe('-');
    expect(canStopTracking(VTI_DOWN, true)).toBe(true);
    expect(canStopTracking(VTI_DOWN, false)).toBe(false);
    expect(canStopTracking(IGNORED, true)).toBe(false);
  });
});

describe('stopTracking', () => {
  it('confirms naming the peer, then removes it', async () => {
    const confirm = vi.fn().mockResolvedValue(true);
    const remove = vi.fn().mockResolvedValue({});
    expect(await stopTracking('203.0.113.9', { confirm, alert: vi.fn(), remove })).toBe(true);
    expect(confirm.mock.calls[0][0]).toMatchObject({ title: 'Stop tracking IPsec peer', confirmLabel: 'Stop tracking' });
    expect(confirm.mock.calls[0][0].message).toContain('203.0.113.9');
    expect(remove).toHaveBeenCalledOnce();
  });

  it('does nothing when cancelled', async () => {
    const remove = vi.fn();
    expect(await stopTracking('203.0.113.9', { confirm: vi.fn().mockResolvedValue(false), alert: vi.fn(), remove })).toBe(false);
    expect(remove).not.toHaveBeenCalled();
  });

  it('shows a failure', async () => {
    const alert = vi.fn().mockResolvedValue(undefined);
    const remove = vi.fn().mockRejectedValue(new Error('Host not found.'));
    expect(await stopTracking('203.0.113.9', { confirm: vi.fn().mockResolvedValue(true), alert, remove })).toBe(false);
    expect(alert.mock.calls[0][0]).toMatchObject({ title: 'IPsec peer still tracked', variant: 'error' });
    expect(alert.mock.calls[0][0].message).toContain('Host not found.');
  });
});

describe('IpsecPeersSection', () => {
  it('renders nothing without peers or where the read does not apply', () => {
    expect(renderToStaticMarkup(<IpsecPeersSection hostId={7} />)).toBe('');
    state.data = payload([]);
    expect(renderToStaticMarkup(<IpsecPeersSection hostId={7} />)).toBe('');
    state.data = payload([peer({})], false);
    expect(renderToStaticMarkup(<IpsecPeersSection hostId={7} />)).toBe('');
  });

  it('lists the peers with their state and a stop action per tracked peer', () => {
    state.data = payload([peer({}), VTI_DOWN, IDLE, IGNORED]);
    const html = renderToStaticMarkup(<IpsecPeersSection hostId={7} />);
    expect(html).toContain('IPsec peers');
    expect(html).toContain('203.0.113.9');
    expect(html).toContain('interface Tunnel10 (always on)');
    expect(html).toContain('badge-danger');
    expect(html).toContain('gone from the tunnel table');
    expect(html).toContain('idle (on demand, not seen up)');
    expect(html).toContain('1.5 kbps in / 800 bps out');
    expect(html).toContain('Not tracked');
    expect(state.buttons.map((b) => b['aria-label'])).toEqual([
      'Stop tracking IPsec peer 198.51.100.1',
      'Stop tracking IPsec peer 203.0.113.9',
      'Stop tracking IPsec peer 198.51.100.11',
    ]);
  });

  it('offers no action without write access', () => {
    state.data = payload([VTI_DOWN]);
    state.hostWritable = false;
    const html = renderToStaticMarkup(<IpsecPeersSection hostId={7} />);
    expect(html).toContain('203.0.113.9');
    expect(state.buttons).toEqual([]);
  });

  it('stops tracking after the confirmation', async () => {
    state.data = payload([VTI_DOWN]);
    state.confirm.mockResolvedValue(true);
    state.mutateAsync.mockResolvedValue({ host_id: 7, peer: '203.0.113.9', alerts_resolved: 1 });
    renderToStaticMarkup(<IpsecPeersSection hostId={7} />);
    state.buttons[0].onClick?.({} as never);
    await vi.waitFor(() => expect(state.mutateAsync).toHaveBeenCalledWith({ hostId: 7, peer: '203.0.113.9' }));
    expect(state.confirm).toHaveBeenCalledOnce();
  });

  it('shows an error when the list cannot be read', () => {
    state.error = new Error('Server error');
    expect(renderToStaticMarkup(<IpsecPeersSection hostId={7} />)).toContain('IPsec peers');
  });
});
