// The URLs of Network Tools > MAC Tracking: `?mac=<address>` searches for an
// address, `?view=<tab>` opens one of its tabs.

export const MAC_TRACKING_PATH = '/network-tools/mac';
export const MAC_PARAM = 'mac';
export const MAC_VIEW_PARAM = 'view';

const MAC = /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/i;

/** Where an alert about an address opens: its search, or the new-address rules when the ref names a rule. */
export function endpointPath(ref: string | null | undefined): string {
  if (ref && MAC.test(ref)) return `${MAC_TRACKING_PATH}?${new URLSearchParams({ [MAC_PARAM]: ref }).toString()}`;
  return `${MAC_TRACKING_PATH}?${MAC_VIEW_PARAM}=new`;
}
