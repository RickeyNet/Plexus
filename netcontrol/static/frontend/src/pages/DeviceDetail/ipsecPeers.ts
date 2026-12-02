/**
 * Display rules of the IPsec peers section of the device page: which peers
 * show, their badge, their rate text, and the stop-tracking flow.
 */
import type { IpsecPeer, IpsecPeers } from '@/api/ipsecPeers';
import { formatBpsValue } from '@/lib/chartFormat';

export interface PeerBadge {
  label: string;
  tone: 'badge-success' | 'badge-danger' | 'badge-warning' | 'badge-info' | '';
}

/** The peers to list, in the server's order; none when the read does not apply to the host. */
export function visiblePeers(data: IpsecPeers | undefined): IpsecPeer[] {
  if (!data?.applies) return [];
  return data.peers;
}

export function peerBadge(peer: IpsecPeer): PeerBadge {
  if (!peer.tracked) return { label: 'Not tracked', tone: '' };
  switch (peer.status) {
    case 'up':
      return { label: 'Up', tone: 'badge-success' };
    case 'down':
      return { label: 'Down', tone: 'badge-danger' };
    case 'pending':
      return { label: 'Checking', tone: 'badge-warning' };
    case 'idle':
      return { label: 'Idle', tone: 'badge-info' };
    default:
      return { label: 'Not read yet', tone: '' };
  }
}

/** The detail under the badge; "" when it only repeats the badge. */
export function peerDetail(peer: IpsecPeer): string {
  if (!peer.tracked) return 'Ignored until it is seen up again';
  if (!peer.detail || peer.detail === peer.status) return '';
  return peer.detail;
}

/** Where the peer comes from: its configuration line, else how Plexus knows it. */
export function peerSource(peer: IpsecPeer): string {
  if (peer.configured) return peer.always_on ? `${peer.configured} (always on)` : peer.configured;
  return peer.seen_up_seconds_ago != null ? 'Seen up (not in the last backup)' : '-';
}

/** "1.2 Mbps in / 80 bps out"; "-" when no rate is known. */
export function peerRates(peer: IpsecPeer): string {
  if (peer.in_bps == null && peer.out_bps == null) return '-';
  const part = (value: number | null, dir: string) => (value == null ? `- ${dir}` : `${formatBpsValue(value)} ${dir}`);
  return `${part(peer.in_bps, 'in')} / ${part(peer.out_bps, 'out')}`;
}

/** Whether the row offers "Stop tracking": a peer still tracked, to a caller who may write. */
export function canStopTracking(peer: IpsecPeer, canWrite: boolean): boolean {
  return canWrite && peer.tracked;
}

interface StopTrackingDeps {
  confirm: (opts: { title: string; message: string; confirmLabel: string }) => Promise<boolean>;
  alert: (opts: { title: string; message: string; variant: 'error' }) => Promise<void>;
  remove: () => Promise<unknown>;
}

/**
 * Asks to stop tracking the peer (naming it), then does it; a failure is
 * shown in an error dialog. Resolves to whether the peer is no longer tracked.
 */
export async function stopTracking(peer: string, deps: StopTrackingDeps): Promise<boolean> {
  const agreed = await deps.confirm({
    title: 'Stop tracking IPsec peer',
    message:
      `Stop tracking IPsec peer ${peer}? Its open "tunnel down" alert resolves, and it raises no alert ` +
      'until it is seen up again, even while it is still in the configuration. Use this for a peer removed on purpose.',
    confirmLabel: 'Stop tracking',
  });
  if (!agreed) return false;
  try {
    await deps.remove();
    return true;
  } catch (err) {
    await deps.alert({
      title: 'IPsec peer still tracked',
      message: `Could not stop tracking ${peer}: ${(err as Error).message} Try again.`,
      variant: 'error',
    });
    return false;
  }
}
