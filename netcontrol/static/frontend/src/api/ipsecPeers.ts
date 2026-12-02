/**
 * The IPsec peers the Cisco tunnel read tracks on a host, and stopping the
 * tracking of one removed on purpose
 * (docs/monitoring.md#cisco-ipsec-tunnels).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

/** A peer's state at the last read: up, down, pending (down at one poll, not two yet) or idle. */
export type IpsecPeerStatus = 'up' | 'down' | 'pending' | 'idle';

export interface IpsecPeer {
  peer: string;
  /** Seconds since the peer was last seen up; null when never seen up. */
  seen_up_seconds_ago: number | null;
  /** Where the newest backup configures it ("interface Tunnel10", "crypto map WAN 10"); "" when not. */
  configured: string;
  /** A tunnel interface (VTI) peer, expected up at all times. */
  always_on: boolean;
  /** False once an operator stopped tracking it (until it is seen up again). */
  tracked: boolean;
  /** Null before the first read since the server started, and for a peer not tracked. */
  status: IpsecPeerStatus | null;
  /** The read's wording: "gone from the tunnel table", "idle (on demand, not seen up)". */
  detail: string | null;
  /** Phase-2 tunnels to the peer (up peers only). */
  tunnels: number | null;
  in_bps: number | null;
  out_bps: number | null;
}

/** GET /api/monitoring/hosts/{host_id}/ipsec-peers. */
export interface IpsecPeers {
  host_id: number;
  /** Whether the host's device type is read (Cisco IOS, IOS XE, ASA, FTD). */
  applies: boolean;
  peers: IpsecPeer[];
}

export interface IpsecPeerForgotten {
  host_id: number;
  peer: string;
  alerts_resolved: number;
}

export const ipsecPeersKey = (hostId: number | null) => ['ipsec-peers', hostId] as const;

export function useIpsecPeers(hostId: number | null) {
  return useQuery<IpsecPeers>({
    queryKey: ipsecPeersKey(hostId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/ipsec-peers`, { signal }),
    enabled: hostId != null,
  });
}

/** Stops tracking a peer; the host's list is fetched again afterwards. */
export function useForgetIpsecPeer() {
  const qc = useQueryClient();
  return useMutation<IpsecPeerForgotten, Error, { hostId: number; peer: string }>({
    mutationFn: ({ hostId, peer }) =>
      apiRequest(`/monitoring/hosts/${hostId}/ipsec-peers/${encodeURIComponent(peer)}`, { method: 'DELETE' }),
    onSuccess: (_data, { hostId }) => {
      void qc.invalidateQueries({ queryKey: ipsecPeersKey(hostId) });
      void qc.invalidateQueries({ queryKey: ['monitoring-alerts'] });
    },
  });
}
