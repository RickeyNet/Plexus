import { formatBackendDateTime } from '@/lib/datetime';
import type {
  IpamAllocation,
  IpamCloudRange,
  IpamCloudResource,
  IpamCloudSubnet,
  IpamLeaseHolder,
  IpamOverlap,
  IpamOverlapKind,
  IpamOverlapSide,
  IpamRangeGroup,
  IpamReach,
  IpamReachCounts,
  IpamSubnet,
} from '@/api/ipam';
import { cloudProviderTerms, cloudResourceWords } from '@/lib/cloudProviderTerms';
import { type CustomDataFilterValue, isEmptyFilter, matchesCustomData } from '@/lib/customData';
import { formatRelativeTime } from '@/lib/datetime';
import { formatCount, joinNames } from '@/lib/formatCount';
import { networkRange, parseIpNetwork, parseIpSearch, rangesOverlap } from '@/lib/ipNetwork';

/** The holders a topology collection reports for an address, by the lease's source. */
const LEASE_HOLDER_WORDS: Record<string, string> = {
  remote_user: 'remote user',
  static_ip_allocation: 'static IP allocation',
  known_host: 'known host',
  static_host: 'static host',
};

/** Who a lease names as the holder of an address: "Cato remote user
 * alex@example.com", "Cato known host"; null for a lease a DHCP server
 * handed out (it names no kind of holder) and without a lease. */
export function leaseHolderLabel(lease: IpamLeaseHolder | null | undefined): string | null {
  const words = lease ? LEASE_HOLDER_WORDS[lease.source] : undefined;
  if (!lease || !words) return null;
  return [providerLabel(lease.provider), words, lease.client_id].filter(Boolean).join(' ');
}

/** What alone saw an address (its one `seen_via`): "DHCP lease", "Meraki client"; '' otherwise. */
function onlySeenBy(via: string[]): string {
  if (via.length !== 1) return '';
  if (via[0] === 'dhcp') return 'DHCP lease';
  if (via[0] === 'meraki') return `${providerLabel('meraki')} client`;
  return '';
}

/** An address row's sighting: "Seen 2h ago · MAC 00:00:5e:00:53:01 · On
 * access-sw-01 Gi1/0/5 (VLAN 10)"; null when it was not seen live. The MAC
 * and port (an inventory switch's, else the Meraki device a Meraki client
 * was seen on: "On branch-ms-01 port 5", "On office-ap SSID Example-Guest")
 * are only there for a caller with MAC Tracking. A lease of a
 * topology collection names its holder ("Seen 2h ago (Cato remote user
 * alex@example.com)"), else the cloud resource that holds the address
 * does ("Seen 2h ago (AWS instance web-01)", "(Azure VM app-01)");
 * otherwise "(DHCP lease)" or "(Meraki client)" says what saw the address
 * when nothing else did. */
export function addressSighting(item: IpamAllocation, now: number = Date.now()): string | null {
  if (!item.last_seen) return null;
  const cloud = item.cloud ? cloudResourceWords(item.cloud.provider, item.cloud.resource_type, item.cloud.name) : null;
  const holder = leaseHolderLabel(item.lease) ?? cloud ?? onlySeenBy(item.seen_via ?? []);
  const how = holder ? ` (${holder})` : '';
  const parts = [`Seen ${formatRelativeTime(item.last_seen, now)}${how}`];
  if (item.mac_address) parts.push(`MAC ${item.mac_address}`);
  const where = item.location;
  if (where) {
    // A port named by its number alone (a Meraki switchport) reads "port 5".
    const port = /^\d+$/.test(where.port_name) ? `port ${where.port_name}` : where.port_name;
    parts.push(`On ${where.hostname} ${port}`.trim() + (where.vlan ? ` (VLAN ${where.vlan})` : ''));
  }
  return parts.join(' · ');
}

/** A subnet's Capacity cell: what is in use (hosts, allocations, device
 * interfaces and seen addresses, each once; the allocated count on a server without seen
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

/** The range group of ``subnet`` (none or one); every group when ``subnet``
 * is null. With ``overlapsOfSubnet`` it lists what a subnet's overlap
 * count and reach badge count. */
export function rangeGroupsOfSubnet(groups: IpamRangeGroup[], subnet: string | null): IpamRangeGroup[] {
  if (!subnet) return groups;
  return groups.filter((group) => group.subnet === subnet);
}

/** The site ranges inside a cloud network that are not findings, of
 * ``subnet`` (the site's range or the network's); every one when
 * ``subnet`` is null. */
export function cloudRangesOfSubnet(entries: IpamCloudRange[], subnet: string | null): IpamCloudRange[] {
  if (!subnet) return entries;
  return entries.filter((entry) => entry.site.subnet === subnet || entry.network.subnet === subnet);
}

/** The words a reach split names each reach by, in its order (as the export's Reach column). */
const REACH_SPLIT_WORDS: Array<[keyof IpamReachCounts, string]> = [
  ['local', 'local'],
  ['nat', 'VPN NAT'],
  ['routed', 'routed'],
  ['unknown', 'unknown'],
];

/** How the sites and VPCs that hold a range reach it: "local at 38 · routed at 2"; '' when none holds it. */
export function reachSplit(counts: Partial<IpamReachCounts> | undefined): string {
  return REACH_SPLIT_WORDS.filter(([reach]) => (counts?.[reach] ?? 0) > 0)
    .map(([reach, word]) => `${word} at ${formatCount(counts?.[reach])}`)
    .join(' · ');
}

/** How many sites and VPCs hold a range (the sum of its reach counts). */
export function reachHolderCount(counts: Partial<IpamReachCounts> | undefined): number {
  return Object.values(counts ?? {}).reduce((sum, n) => sum + (n ?? 0), 0);
}

/** The name of each reach, as the Reach filter, the row badge and the Reach rules tab show it. */
export const REACH_LABELS: Record<IpamReach, string> = {
  routed: 'Routed',
  local: 'Local',
  nat: 'VPN NAT',
  unknown: 'Unknown',
};

/** What each reach means, as a tooltip. */
export const REACH_TITLES: Record<IpamReach, string> = {
  routed: 'Advertised into the site-to-site VPN: other sites route to it',
  local: 'Stays at the site: no other site reaches it',
  nat: 'Stays at the site: the VPN carries it under a translated range',
  unknown: 'Nothing says whether other sites reach it; a reach rule can set it',
};

/** The reaches in the order the Reach filter offers them. */
export const REACH_FILTER_ORDER: readonly IpamReach[] = ['routed', 'local', 'nat', 'unknown'];

/** The reach of a range exactly one site or VPC holds; null when none or several hold it. */
export function soleReach(counts: Partial<IpamReachCounts> | undefined): IpamReach | null {
  if (reachHolderCount(counts) !== 1) return null;
  return REACH_FILTER_ORDER.find((reach) => (counts?.[reach] ?? 0) > 0) ?? null;
}

/**
 * The subnets a site or VPC holds with `reach`. A range local at some sites
 * and routed at another is in both lists. An empty reach returns `subnets`
 * unchanged.
 */
export function filterSubnetsByReach(subnets: IpamSubnet[], reach: IpamReach | ''): IpamSubnet[] {
  if (!reach) return subnets;
  return subnets.filter((item) => (item.reach_counts?.[reach] ?? 0) > 0);
}

/** How many of `subnets` each choice of the Reach filter keeps. */
export function reachSubnetCounts(subnets: IpamSubnet[]): IpamReachCounts {
  const counts: IpamReachCounts = { routed: 0, local: 0, nat: 0, unknown: 0 };
  for (const item of subnets) {
    for (const reach of REACH_FILTER_ORDER) {
      if ((item.reach_counts?.[reach] ?? 0) > 0) counts[reach] += 1;
    }
  }
  return counts;
}

export const OVERLAP_KIND_LABELS: Record<IpamOverlapKind, string> = {
  vpn_conflict: 'VPN conflict',
  shadowed: 'Shadowed',
  overlap: 'Overlap',
  shared_local: 'Shared local',
};

/** The badge class of an overlap kind: a VPN conflict red, a shadowed range or an overlap yellow, a shared local range neutral. */
export function overlapKindBadge(kind: IpamOverlapKind): string {
  if (kind === 'vpn_conflict') return 'badge-danger';
  if (kind === 'shared_local') return 'badge-secondary';
  return 'badge-warning';
}

/** A nested pair's kind; a server from before range groups only says whether it is a VPN conflict. */
export function pairKind(pair: IpamOverlap): Exclude<IpamOverlapKind, 'shared_local'> {
  return pair.kind ?? (pair.vpn_conflict ? 'vpn_conflict' : 'overlap');
}

/** The owners of a group with a reach, by name (only the listed ones). */
function ownersWith(group: IpamRangeGroup, reach: string): string[] {
  return group.owners.filter((side) => side.reach === reach).map((side) => side.owner || 'an unnamed holder');
}

/** What a range several sites or VPCs hold amounts to, in one sentence. */
export function rangeGroupExplanation(group: IpamRangeGroup): string {
  const routed = ownersWith(group, 'routed');
  switch (group.kind) {
    case 'vpn_conflict':
      return `Advertised into the VPN at ${joinNames(routed)}: traffic for it reaches only one of them.`;
    case 'shadowed':
      return `Advertised into the VPN at ${joinNames(routed)}; sites that keep it local can't reach it there.`;
    case 'overlap': {
      const unknown = ownersWith(group, 'unknown');
      if (unknown.length === 0) return 'Whether some of its holders advertise it into the VPN is not known.';
      return `Whether ${joinNames(unknown)} advertise${unknown.length === 1 ? 's' : ''} it into the VPN is not known.`;
    }
    default:
      return 'Kept local at every site that holds it: the expected reuse of a site template.';
  }
}

/** What a nested pair (``a`` holds ``b``) amounts to, in one sentence. */
export function pairExplanation(pair: IpamOverlap): string {
  switch (pairKind(pair)) {
    case 'vpn_conflict':
      return 'Both ranges are advertised into the VPN: traffic for the inner one can reach the wrong site.';
    case 'shadowed':
      return 'One range is advertised into the VPN, the other kept local: the site that keeps it local can\'t reach the other there.';
    default:
      return 'Two owners hold these addresses and the reach of one is not known.';
  }
}

/** "VNet hub (Example Sub)": a VPC or VNet side in its provider's word for it. */
function cloudNetworkName(side: IpamOverlapSide): string {
  return `${cloudProviderTerms(side.provider).network} ${side.owner || 'unnamed'}`;
}

/** "cloud subnet app (198.51.100.0/26)"; its range is left out when it is ``range``. */
function cloudSubnetName(cloudSubnet: IpamCloudSubnet, range = ''): string {
  if (!cloudSubnet.name) return `cloud subnet ${cloudSubnet.subnet}`;
  if (cloudSubnet.subnet === range) return `cloud subnet ${cloudSubnet.name}`;
  return `cloud subnet ${cloudSubnet.name} (${cloudSubnet.subnet})`;
}

/** What a pair or range group says about the subnet of a VPC or VNet
 * (``network``, the cloud side) whose addresses its range uses: "Uses the
 * addresses of cloud subnet app (198.51.100.0/26) of VNet hub."; '' when it
 * names none. */
export function cloudSubnetUse(cloudSubnet: IpamCloudSubnet | null | undefined, network?: IpamOverlapSide): string {
  if (!cloudSubnet) return '';
  return `Uses the addresses of ${cloudSubnetName(cloudSubnet)}${network ? ` of ${cloudNetworkName(network)}` : ''}.`;
}

/** A site's range inside a VPC or VNet that is not a finding, in words
 * after the range: "at Site A sits in VNet hub · cloud subnet app", or "at
 * Branch-01 lies in the address space of VPC core; no subnet of it uses
 * these addresses". */
export function cloudRangeText(entry: IpamCloudRange): string {
  const site = `at ${entry.site.owner || 'an unnamed site'}`;
  const network = cloudNetworkName(entry.network);
  if (entry.kind === 'cloud_space') {
    return `${site} lies in the address space of ${network}; no subnet of it uses these addresses`;
  }
  const used = entry.cloud_subnet ? ` · ${cloudSubnetName(entry.cloud_subnet, entry.site.subnet)}` : '';
  return `${site} sits in ${network}${used}`;
}

/** A side's reach in words: "in VPN", "local", "VPN NAT as 203.0.113.0/26",
 * "reach unknown", with "(reach rule)" when a rule set it and a note when a
 * rule disagrees with what the platform reports. */
export function sideReachText(side: IpamOverlapSide): string {
  if (!side.reach) return side.in_vpn ? 'in VPN' : '';
  const words =
    side.reach === 'routed'
      ? 'in VPN'
      : side.reach === 'local'
        ? 'local'
        : side.reach === 'nat'
          ? `VPN NAT as ${side.nat_subnet || 'another range'}`
          : 'reach unknown';
  const source = side.reach_source === 'rule' ? ' (reach rule)' : '';
  const disagree = side.rule_disagrees ? ' · a reach rule says otherwise' : '';
  return `${words}${source}${disagree}`;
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
 * A cloud network or subnet that holds a range, as the subnet drill-down
 * names it: "AWS VPC prod-core-vpc (Example Account)".
 */
export function cloudResourceLabel(item: IpamCloudResource): string {
  const label = cloudResourceWords(item.provider, item.resource_type, item.name);
  return item.account_name ? `${label} (${item.account_name})` : label;
}

const COLLECTION_FED_PROVIDERS = new Set(['opnsense', 'cato', 'appgate', 'fmc', 'panorama', 'meraki']);

/**
 * Whether an IPAM source or DHCP server is filled by a topology collection
 * (the Map source of an OPNsense firewall, a Cato account, an Appgate
 * collective, a Cisco FMC, a Palo Alto Panorama or a Meraki organization)
 * rather than synced: it is never synced, validated, reconciled or pushed to
 * from here (the server refuses it too: ``is_collection_fed`` in
 * ``netcontrol/routes/dhcp_adapters.py``).
 */
export function isCollectionFed(provider: string | undefined): boolean {
  return COLLECTION_FED_PROVIDERS.has((provider ?? '').trim().toLowerCase());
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
 * the subnets that contain it; a range ("192.0.2.0/23", "192.0.2.10-50", or
 * the leading octets "192.0.2") the subnets inside or around it
 * (`parseIpSearch`). Leading octets also match as text, as anything else
 * does: as words, each of which must appear in the subnet, VRF, VLANs,
 * groups, sources, holders ("aws", "on-prem"), previewed names or tags.
 * Hostnames beyond a subnet's preview are not searched.
 */
export function searchSubnets(subnets: IpamSubnet[], query: string): IpamSubnet[] {
  const text = query.trim();
  if (!text) return subnets;
  const wanted = parseIpSearch(text);
  // A whole address or network is only ever a range; leading octets were
  // matched as text before they named a range, and still are.
  const textToo = !parseIpNetwork(text) && !text.includes('-');
  const words = text.toLowerCase().split(/\s+/);
  return subnets.filter((item) => {
    if (wanted) {
      const net = parseIpNetwork(item.subnet);
      if (net !== null && rangesOverlap(networkRange(net), wanted)) return true;
      if (!textToo) return false;
    }
    const haystack = subnetSearchText(item);
    return words.every((w) => haystack.includes(w));
  });
}

/**
 * The address rows of a subnet drilldown a filter box entry keeps. An
 * address, network, first-last run or leading octets (`parseIpSearch`) keep
 * the rows inside it; other text is split into words, each of which must
 * appear in the row's address, names, group, description, tenant, source,
 * status or its "Seen ..." line (which names a lease's user).
 */
export function filterAllocations<T extends IpamAllocation>(rows: T[], query: string, now: number = Date.now()): T[] {
  const text = query.trim();
  if (!text) return rows;
  const wanted = parseIpSearch(text);
  if (wanted) {
    return rows.filter((item) => {
      const address = parseIpNetwork(item.ip_address);
      return address !== null && rangesOverlap(networkRange(address), wanted);
    });
  }
  const words = text.toLowerCase().split(/\s+/);
  return rows.filter((item) => {
    const haystack = [
      item.ip_address,
      item.hostname,
      item.dns_name,
      item.source_name,
      item.group_name,
      item.description,
      item.tenant_name,
      item.source_type,
      item.status,
      addressSighting(item, now),
    ]
      .filter((p) => p != null && p !== '')
      .join('\n')
      .toLowerCase();
    return words.every((w) => haystack.includes(w));
  });
}

/**
 * The drilldown filter a subnet list search starts with: the search itself
 * when it names addresses that are a part of `subnet` ("192.0.2.64/27" or
 * "192.0.2.70" in 192.0.2.0/24), '' when it names the whole subnet, more
 * than it, or no addresses.
 */
export function drilldownFilterFor(search: string, subnet: string): string {
  const wanted = parseIpSearch(search);
  const net = parseIpNetwork(subnet);
  if (!wanted || !net) return '';
  const whole = networkRange(net);
  if (wanted.version !== whole.version || wanted.first < whole.first || wanted.last > whole.last) return '';
  if (wanted.first === whole.first && wanted.last === whole.last) return '';
  return search.trim();
}

/** A DHCP lease's expiry: some servers send epoch seconds, others a timestamp; '-' when none. */
export function leaseExpiry(endsAt: string | null | undefined): string {
  const text = (endsAt ?? '').trim();
  return formatBackendDateTime(/^\d{9,11}$/.test(text) ? Number(text) * 1000 : text);
}
