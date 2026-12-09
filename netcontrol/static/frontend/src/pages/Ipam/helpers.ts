import type { IpamAllocation, IpamOverlap, IpamSubnet } from '@/api/ipam';
import { type CustomDataFilterValue, isEmptyFilter, matchesCustomData } from '@/lib/customData';
import { formatRelativeTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { networksOverlap, parseIpNetwork } from '@/lib/ipNetwork';

/** An address row's sighting: "Seen 2h ago · MAC 00:00:5e:00:53:01 · On
 * access-sw-01 Gi1/0/5 (VLAN 10)"; null when it was not seen live. The MAC
 * and port are only there for a caller with MAC Tracking. */
export function addressSighting(item: IpamAllocation, now: number = Date.now()): string | null {
  if (!item.last_seen) return null;
  const via = item.seen_via ?? [];
  const how = via.length === 1 && via[0] === 'dhcp' ? ' (DHCP lease)' : '';
  const parts = [`Seen ${formatRelativeTime(item.last_seen, now)}${how}`];
  if (item.mac_address) parts.push(`MAC ${item.mac_address}`);
  const where = item.location;
  if (where) {
    parts.push(`On ${where.hostname} ${where.port_name}`.trim() + (where.vlan ? ` (VLAN ${where.vlan})` : ''));
  }
  return parts.join(' · ');
}

/** A subnet's Capacity cell: what is in use (hosts, allocations and seen
 * addresses, each once; the allocated count on a server without seen
 * addresses), what that is made of, and the share used. */
export function subnetCapacity(item: IpamSubnet): { inUse: string; breakdown: string; pct: number } {
  const inUse = item.in_use_address_count ?? item.allocated_address_count ?? 0;
  return {
    inUse: `${formatCount(inUse)} in use · ${formatCount(item.available_address_count)} available`,
    breakdown: [
      `${formatCount(item.allocated_address_count)} allocated`,
      `${formatCount(item.seen_address_count)} seen`,
      `${formatCount(item.unrecorded_address_count)} unrecorded`,
      `${formatCount(item.reserved_address_count)} reserved`,
    ].join(' · '),
    pct: item.utilization_pct ?? 0,
  };
}

/** The overlapping pairs one side of which is ``subnet``; every pair when
 * ``subnet`` is null. A subnet's overlap count is counted from the same
 * pairs, so the badge and this list agree. */
export function overlapsOfSubnet(overlaps: IpamOverlap[], subnet: string | null): IpamOverlap[] {
  if (!subnet) return overlaps;
  return overlaps.filter((pair) => pair.a.subnet === subnet || pair.b.subnet === subnet);
}

export function formatSubnetPreview(item: IpamSubnet): string {
  const parts: string[] = [];
  const hosts = Array.isArray(item.hostnames_preview) ? item.hostnames_preview : [];
  const cloud = Array.isArray(item.cloud_resource_names_preview)
    ? item.cloud_resource_names_preview
    : [];
  const external = Array.isArray(item.external_source_names_preview)
    ? item.external_source_names_preview
    : [];
  const topology = Array.isArray(item.topology_sites_preview)
    ? item.topology_sites_preview
    : [];
  const available = Array.isArray(item.available_preview) ? item.available_preview : [];
  const gateways = Array.isArray(item.gateways_preview) ? item.gateways_preview : [];
  if (gateways.length) {
    parts.push(
      `Gateways: ${gateways.join(', ')}${item.gateway_preview_truncated ? ` +${item.gateway_preview_truncated}` : ''}`,
    );
  }
  if (hosts.length) {
    parts.push(
      `Hosts: ${hosts.join(', ')}${item.host_preview_truncated ? ` +${item.host_preview_truncated}` : ''}`,
    );
  }
  if (cloud.length) {
    parts.push(
      `Cloud: ${cloud.join(', ')}${item.cloud_preview_truncated ? ` +${item.cloud_preview_truncated}` : ''}`,
    );
  }
  if (topology.length) {
    parts.push(
      `Sites: ${topology.join(', ')}${item.topology_preview_truncated ? ` +${item.topology_preview_truncated}` : ''}`,
    );
  }
  if (external.length) {
    parts.push(
      `External: ${external.join(', ')}${item.external_source_preview_truncated ? ` +${item.external_source_preview_truncated}` : ''}`,
    );
  }
  if (available.length) {
    parts.push(`Available: ${available.join(', ')}`);
  }
  return parts.join(' | ') || 'No preview';
}

/** "Meraki", "Cato", "Cisco FMC", "AWS"... for a topology / cloud provider id. */
export function providerLabel(provider: string | undefined): string {
  switch ((provider ?? '').toLowerCase()) {
    case 'meraki':
      return 'Meraki';
    case 'cato':
      return 'Cato';
    case 'fmc':
      return 'Cisco FMC';
    case 'panorama':
      return 'Palo Alto Panorama';
    case 'appgate':
      return 'Appgate SDP';
    case 'opnsense':
      return 'OPNsense';
    case 'aws':
      return 'AWS';
    case 'azure':
      return 'Azure';
    case 'gcp':
      return 'GCP';
    default:
      return provider ?? '';
  }
}

/**
 * Whether an IPAM source or DHCP server is filled by a topology collection
 * (an OPNsense firewall's Map source) rather than synced: it is never synced,
 * validated, reconciled or pushed to from here (the server refuses it too:
 * ``is_collection_fed`` in ``netcontrol/routes/dhcp_adapters.py``).
 */
export function isCollectionFed(provider: string | undefined): boolean {
  return (provider ?? '').trim().toLowerCase() === 'opnsense';
}

export function driftLabel(driftType: string): string {
  switch (driftType) {
    case 'missing_in_ipam':
      return 'Missing in IPAM';
    case 'missing_in_plexus':
      return 'Missing in Plexus';
    case 'hostname_mismatch':
      return 'Hostname mismatch';
    case 'status_mismatch':
      return 'Status mismatch';
    default:
      return driftType || '';
  }
}

export function driftBadgeClass(driftType: string): string {
  switch (driftType) {
    case 'missing_in_ipam':
      return 'badge-warning';
    case 'missing_in_plexus':
      return 'badge-danger';
    case 'hostname_mismatch':
      return 'badge-warning';
    default:
      return 'badge-secondary';
  }
}

export interface ConnectionFieldErrors {
  provider?: string;
  name?: string;
  baseUrl?: string;
  /** The token / password field. */
  secret?: string;
}

/**
 * Required-field check shared by the IPAM source and DHCP server forms.
 * Returns one message per missing field; an empty object means valid.
 */
export function validateConnectionForm(values: {
  provider: string;
  name: string;
  baseUrl: string;
  authType?: string;
  secret?: string;
  username?: string;
}): ConnectionFieldErrors {
  const errors: ConnectionFieldErrors = {};
  if (!values.provider) errors.provider = 'Select a provider.';
  if (!values.name.trim()) errors.name = 'Name is required.';
  if (!values.baseUrl.trim()) errors.baseUrl = 'Base URL is required.';
  // The user name is saved with the password (connectionAuthConfig): alone it would be lost.
  if (values.authType === 'basic' && values.username?.trim() && !values.secret) {
    errors.secret = 'Enter the password too: the username is saved with it.';
  }
  return errors;
}

/**
 * The credentials a connection form sends (IPAM source and DHCP server
 * forms), or `undefined` to keep the stored ones: a sent `auth_config`
 * replaces them on the server, and an empty one clears them. A blank
 * token / password sends nothing; Basic Auth sends the username with the
 * password.
 */
export function connectionAuthConfig(
  authType: string,
  secret: string,
  username: string,
): Record<string, string> | undefined {
  if (!secret) return undefined;
  return authType === 'basic' ? { username: username.trim(), password: secret } : { token: secret };
}

/** The subnets carrying every tag and field value of the filter; an empty filter returns `subnets` unchanged. */
export function filterSubnetsByCustomData(subnets: IpamSubnet[], filter: CustomDataFilterValue): IpamSubnet[] {
  if (isEmptyFilter(filter)) return subnets;
  return subnets.filter((subnet) => matchesCustomData(subnet, filter));
}

/** Each holder of the subnets (`used_by`) with how many of them it holds, the most first, then by name. */
export function usedByCounts(subnets: IpamSubnet[]): Array<{ name: string; count: number }> {
  const counts = new Map<string, number>();
  for (const item of subnets) {
    for (const name of item.used_by ?? []) counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  return [...counts]
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

/**
 * The subnets `source` holds (a `used_by` name such as "Meraki"); with
 * `only`, those no other source holds. An empty `source` returns `subnets`
 * unchanged.
 */
export function filterSubnetsBySource(subnets: IpamSubnet[], source: string, only = false): IpamSubnet[] {
  if (!source) return subnets;
  return subnets.filter((item) => {
    const holders = item.used_by ?? [];
    return holders.includes(source) && (!only || holders.length === 1);
  });
}

/** The subnet kinds a summary tile on the Subnets tab narrows the list to. */
export type SubnetKind =
  | 'inventory'
  | 'cloud'
  | 'topology'
  | 'local'
  | 'external'
  | 'external-allocations'
  | 'inventory-cloud';

/** What the subnet list says it is narrowed to, per kind. */
export const SUBNET_KIND_LABELS: Record<SubnetKind, string> = {
  inventory: 'On-prem subnets',
  cloud: 'Cloud CIDRs',
  topology: 'Topology subnets',
  local: 'Local subnets',
  external: 'External subnets',
  'external-allocations': 'Subnets with external allocations',
  'inventory-cloud': 'Inventory / cloud overlaps',
};

/**
 * The subnets of one kind, counted the way the overview summary counts them:
 * a source type, subnets with external allocations, or the cloud CIDRs that
 * on-prem hosts or interfaces are in too (no VRF). An empty kind returns
 * `subnets` unchanged.
 */
export function filterSubnetsByKind(subnets: IpamSubnet[], kind: SubnetKind | ''): IpamSubnet[] {
  if (!kind) return subnets;
  return subnets.filter((item) => {
    const types = item.source_types ?? [];
    if (kind === 'external-allocations') return (item.external_allocation_count ?? 0) > 0;
    if (kind === 'inventory-cloud') {
      return (
        types.includes('cloud') &&
        !item.vrf_name &&
        (types.includes('inventory') || (item.inventory_host_count ?? 0) > 0)
      );
    }
    return types.includes(kind);
  });
}

/** The VLANs tab link that opens VLAN `vid`. */
export function vlanLink(vid: string | number): string {
  return `/ipam/vlans?vid=${encodeURIComponent(String(vid))}`;
}

/** The text a subnet search matches against: the range, VRF, VLANs, groups, sources, holders, names in the previews and tags. */
function subnetSearchText(item: IpamSubnet): string {
  const parts: Array<string | number | null | undefined> = [
    item.subnet,
    item.vrf_name,
    ...(item.vlan_ids ?? []).map((v) => `vlan ${v}`),
    ...(item.group_names ?? []),
    ...(item.source_types ?? []),
    ...(item.used_by ?? []),
    ...(item.external_source_names_preview ?? []),
    ...(item.hostnames_preview ?? []),
    ...(item.gateways_preview ?? []),
    ...(item.cloud_resource_names_preview ?? []),
    ...(item.topology_sites_preview ?? []),
    ...(item.topology_providers ?? []).map(providerLabel),
    ...(item.tags ?? []).map((t) => t.name),
  ];
  return parts.filter((p) => p != null && p !== '').join('\n').toLowerCase();
}

/**
 * The subnets a search box query picks out. An address ("192.0.2.10") finds
 * the subnets that contain it; a range ("192.0.2.0/23") the subnets inside
 * or around it; anything else is matched as words, each of which must appear
 * in the subnet, VRF, VLANs, groups, sources, holders ("aws", "on-prem"),
 * previewed names or tags.
 * Hostnames beyond a subnet's preview are not searched.
 */
export function searchSubnets(subnets: IpamSubnet[], query: string): IpamSubnet[] {
  const text = query.trim();
  if (!text) return subnets;
  const wanted = parseIpNetwork(text);
  if (wanted) {
    return subnets.filter((item) => {
      const net = parseIpNetwork(item.subnet);
      return net !== null && networksOverlap(net, wanted);
    });
  }
  const words = text.toLowerCase().split(/\s+/);
  return subnets.filter((item) => {
    const haystack = subnetSearchText(item);
    return words.every((w) => haystack.includes(w));
  });
}
