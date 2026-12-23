/**
 * IPAM API - overview, subnet drilldown, the next free subnet, external
 * sources, reconciliation, DHCP server integration. Mirrors the legacy
 * api.js IPAM/DHCP functions.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest, queryString } from './client';
import type { CustomValue, TagRef } from './customData';
import { dcimKindKey } from './dcim';
import type { InterfaceAddress } from './networkObjects';

// ── Types ──────────────────────────────────────────────────────────────────

export interface IpamSummary {
  inventory_host_count?: number;
  total_subnets?: number;
  cloud_subnets?: number;
  /** Distinct subnets of the latest Topology collections (Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate SDP, OPNsense...). */
  topology_subnets?: number;
  external_subnets?: number;
  duplicate_ip_count?: number;
  inventory_subnets?: number;
  /** Inventory hosts whose address no subnet of any source holds. */
  unplaced_host_count?: number;
  local_subnets?: number;
  external_allocation_count?: number;
  exact_source_overlap_count?: number;
  /** Overlap findings: ranges several sites or VPCs hold (one per range) that are not shared local, and ranges inside another owner's range. */
  overlap_count?: number;
  /** Of those, the VPN conflicts: both sides advertised into the VPN. */
  vpn_overlap_count?: number;
  /** Of those, the shadowed ones: advertised at one site, kept local at another. */
  shadowed_overlap_count?: number;
  /** Ranges several sites hold, each keeping it local (template reuse, not findings). */
  shared_local_count?: number;
  /** Site ranges inside a VPC or VNet that are not findings (`cloud_ranges`). */
  cloud_range_count?: number;
  /** The days an address counts as seen after an ARP, NDP, DHCP lease or Meraki client sighting, or a cloud discovery that found it held. */
  seen_window_days?: number;
  /** Addresses seen live in the subnets listed. */
  seen_address_count?: number;
  /** Of those, the addresses no host, device interface or allocation records. */
  unrecorded_address_count?: number;
}

export interface IpamSubnet {
  subnet: string;
  version?: number;
  prefix_length?: number;
  total_addresses?: number;
  available_address_count?: number;
  /** Distinct inventory host addresses in the subnet. */
  allocated_address_count?: number;
  /** Addresses seen live (ARP, NDP, a DHCP lease, a Meraki client, a cloud resource that holds it) in the last seen_window_days days. */
  seen_address_count?: number;
  /** Seen, but no host, device interface or allocation has them and no reserved range holds them. */
  unrecorded_address_count?: number;
  /** Host, allocation, device interface and seen addresses together, each once. */
  in_use_address_count?: number;
  reserved_address_count?: number;
  /** The in-use addresses' share of the usable ones. */
  utilization_pct?: number;
  group_names?: string[];
  /** "inventory", "cloud", "topology", "local", "external". */
  source_types?: string[];
  /** Inventory hosts whose address is in the subnet. */
  inventory_host_count?: number;
  /** Addresses an external IPAM source allocates in the subnet. */
  external_allocation_count?: number;
  /** Who holds the subnet, by name: "On-prem", "AWS", "Meraki", "Plexus", "NetBox"... */
  used_by?: string[];
  /** Only guessed (/24, /64) from the addresses of inventory hosts that no subnet holds. */
  inferred?: boolean;
  /** Inventory devices with an interface in the subnet: "core-sw-01 (Vlan10)". */
  gateway_count?: number;
  gateways_preview?: string[];
  gateway_preview_truncated?: number;
  external_source_names_preview?: string[];
  hostnames_preview?: string[];
  cloud_resource_names_preview?: string[];
  available_preview?: string[];
  host_preview_truncated?: number;
  cloud_preview_truncated?: number;
  external_source_preview_truncated?: number;
  /** Topology entries for the subnet: "Site (VLAN 10 Data)". */
  topology_count?: number;
  topology_sites_preview?: string[];
  topology_preview_truncated?: number;
  topology_providers?: string[];
  /** Overlap findings this subnet takes part in (a range group once, each nested pair). */
  overlap_count?: number;
  /** The sites and VPCs that hold exactly this range, by reach (no VRF only). */
  reach_counts?: IpamReachCounts;
  vrf_name?: string | null;
  vlan_ids?: Array<string | number>;
  /** The prefix's tags (inline from the overview). */
  tags?: TagRef[];
  /** The prefix's custom field values by field key (stored values only). */
  custom_fields?: Record<string, CustomValue>;
}

/**
 * How a site or VPC reaches a range it holds: advertised into the VPN
 * (routed), kept at the site (local), kept local and advertised translated
 * (nat: Meraki VPN NAT), or not known.
 */
export type IpamReach = 'routed' | 'local' | 'nat' | 'unknown';

export type IpamReachCounts = Record<IpamReach, number>;

/** What overlapping ranges amount to, the most serious first; shared_local is template reuse, not a finding. */
export type IpamOverlapKind = 'vpn_conflict' | 'shadowed' | 'overlap' | 'shared_local';

/** One side of an overlap: the range, who holds it and its reach. */
export interface IpamOverlapSide {
  subnet: string;
  owner: string;
  source: 'topology' | 'cloud' | string;
  provider?: string;
  name?: string;
  in_vpn?: boolean | null;
  /** Who holds the range: "topology:<org>:<site>" or "cloud:<provider>:<resource>". */
  owner_key?: string;
  reach?: IpamReach;
  /** "discovered" (the platform), "rule" (a reach rule), "" (unknown). */
  reach_source?: 'discovered' | 'rule' | '';
  /** The range a VPN NAT range is advertised into the VPN as. */
  nat_subnet?: string;
  /** A reach rule matched but the platform reports another reach. */
  rule_disagrees?: boolean;
}

/** A subnet of a VPC or VNet whose addresses a range uses: the one that holds the range, else the first inside it. */
export interface IpamCloudSubnet {
  subnet: string;
  name: string;
}

/** A range inside another owner's range (`a` holds `b`). */
export interface IpamOverlap {
  relation: 'same' | 'contains';
  /** Absent on a server from before range groups. */
  kind?: Exclude<IpamOverlapKind, 'shared_local'>;
  vpn_conflict: boolean;
  a: IpamOverlapSide;
  b: IpamOverlapSide;
  /** A site's range inside a VPC or VNet (`a`): the subnet of it whose addresses the range uses. */
  cloud_subnet?: IpamCloudSubnet | null;
}

/** One exact range several sites or VPCs hold. */
export interface IpamRangeGroup {
  subnet: string;
  kind: IpamOverlapKind;
  owner_count: number;
  reach_counts: IpamReachCounts;
  /** The first 200 owners, routed first. */
  owners: IpamOverlapSide[];
  /** Owners not listed. */
  owners_truncated: number;
  /** A VPC or VNet among the owners: the subnet of it whose addresses the range uses. */
  cloud_subnet?: IpamCloudSubnet | null;
}

/**
 * Why a site's range inside a VPC or VNet is not a finding: the site sits in
 * the network (every LAN range it holds lies inside it), or no subnet of the
 * network uses the range.
 */
export type IpamCloudRangeKind = 'cloud_network' | 'cloud_space';

/** A site's range inside a cloud network (VPC, VNet) that is not a finding. */
export interface IpamCloudRange {
  kind: IpamCloudRangeKind;
  /** The site's range. */
  site: IpamOverlapSide;
  /** The network's range it lies in. */
  network: IpamOverlapSide;
  /** The network's subnet that holds the range (else the first inside it); null when none uses it. */
  cloud_subnet: IpamCloudSubnet | null;
}

export interface IpamDuplicateHost {
  hostname?: string;
  group_name?: string;
  status?: string;
}

export interface IpamDuplicate {
  ip_address: string;
  host_count?: number;
  vrf_name?: string | null;
  hosts?: IpamDuplicateHost[];
}

export interface IpamOverview {
  summary?: IpamSummary;
  subnets?: IpamSubnet[];
  duplicate_ips?: IpamDuplicate[];
  /** Each range several sites or VPCs hold, once: VPN conflicts, shadowed, overlaps, then shared local ranges. */
  range_groups?: IpamRangeGroup[];
  /** The first 500 ranges inside another owner's range that are findings, VPN conflicts first; summary.overlap_count counts them with the range groups. */
  overlaps?: IpamOverlap[];
  /** Site ranges inside a VPC or VNet that are not findings, by address. */
  cloud_ranges?: IpamCloudRange[];
}

export interface IpamReservation {
  id: number;
  start_ip?: string;
  end_ip?: string;
  kind?: string;
  reason?: string;
  address_count?: number;
}

export interface IpamAllocation {
  allocation_id?: number;
  ip_address?: string;
  hostname?: string;
  dns_name?: string;
  description?: string;
  group_name?: string;
  source_type?: string;
  source_name?: string;
  status?: string;
  is_duplicate?: boolean;
  is_reserved?: boolean;
  /** The tenant that owns the allocation (IPAM source allocations only). */
  tenant_id?: number | null;
  tenant_name?: string | null;
  /** When the address was last seen live (null: not in the seen window). */
  last_seen?: string | null;
  /** How it was seen: "arp" (ARP or NDP table), "dhcp" (a lease), "meraki" (a Meraki client), "cloud" (a cloud resource holds it). */
  seen_via?: string[];
  /** The MAC address it was seen with, else its cloud interface's (empty without MAC Tracking access). */
  mac_address?: string;
  /** The switch and access port the MAC was last learned on, else the Meraki device a Meraki client was seen on. */
  location?: IpamAddressLocation | null;
  /** Who the newest lease of the address names as its holder (null: no lease saw it). */
  lease?: IpamLeaseHolder | null;
  /** The newest cloud resource that holds the address: an instance, a VM, a network interface... (null: none). */
  cloud?: IpamCloudResource | null;
  /** The VRF of a host or allocation row ('' none): the key of its address history. Absent on seen rows. */
  vrf_name?: string;
}

/** The holder a DHCP lease names for a seen address. */
export interface IpamLeaseHolder {
  /** The DHCP server's provider: "kea", "opnsense", or a topology vendor ("cato"...). */
  provider: string;
  server_name: string;
  /**
   * The kind of holder a topology collection reported: "remote_user",
   * "static_ip_allocation", "known_host", "static_host"; '' for a lease a
   * DHCP server handed out.
   */
  source: string;
  /** The user of a remote access lease ('' none). */
  client_id: string;
}

/** Where a seen address's MAC was last learned (MAC Tracking), or where Meraki saw its client. */
export interface IpamAddressLocation {
  /** The inventory switch; null for a Meraki device. */
  host_id: number | null;
  /** The switch, or the Meraki device (its name, else its serial). */
  hostname: string;
  /** The access port, a Meraki switchport, or "SSID <name>" for a wireless Meraki client. */
  port_name: string;
  vlan: number;
  last_seen: string | null;
}

/** A prefix record of exactly the drilled-down subnet, from any IPAM source. */
export interface IpamPrefixRecord {
  id: number;
  vrf: string;
  description: string;
  site: string;
  vlan: string;
  source_name: string;
  provider: string;
  tenant_id: number | null;
  tenant_name: string | null;
}

export interface IpamSubnetDetailSummary {
  total_addresses?: number;
  usable_address_count?: number;
  available_address_count?: number;
  allocated_address_count?: number;
  seen_address_count?: number;
  unrecorded_address_count?: number;
  in_use_address_count?: number;
  reserved_address_count?: number;
  utilization_pct?: number;
  seen_window_days?: number;
}

/** A cloud resource: a network or subnet that holds a range, or what holds a seen address. */
export interface IpamCloudResource {
  /** "aws", "azure", "gcp". */
  provider?: string;
  name?: string;
  /** "vpc", "vnet", "subnet"; for an address "instance", "vm", "network_interface", "load_balancer"... */
  resource_type?: string;
  account_name?: string;
}

export interface IpamSubnetDetail {
  subnet?: string;
  /** The VRF the drill-down lists ('' the global table; absent on older servers). */
  vrf_name?: string;
  summary?: IpamSubnetDetailSummary;
  /** Reserved ranges have no VRF: they hold the range in every VRF. */
  reservations?: IpamReservation[];
  /** Prefix records of the subnet in its VRF with their tenant (absent on older servers). */
  prefixes?: IpamPrefixRecord[];
  allocations?: IpamAllocation[];
  /**
   * The cloud networks and subnets (`resource_type` vpc, vnet or subnet)
   * that hold exactly this range; none in a named VRF or for a scoped
   * caller (absent on older servers).
   */
  cloud_resources?: IpamCloudResource[];
  available_preview?: string[];
  /** Whether the caller sees MAC addresses and switch ports (the MAC Tracking feature). */
  mac_visible?: boolean;
  /** Addresses device interfaces carry inside the subnet (at most 1024; absent on older servers). */
  interfaces?: InterfaceAddress[];
  /** The aggregate that holds the subnet, with its usage (null: none; absent on older servers). */
  aggregate?: {
    id: number;
    prefix: string;
    rir_name: string;
    utilization_pct: number;
    used_addresses: number;
    total_addresses: number;
  } | null;
}

export interface IpamProvider {
  id: string;
  name: string;
  /** The Sync Scope keys the provider accepts ("site", "within"...). */
  sync_scope_keys?: string[];
  /** One line of the accepted Sync Scope syntax, for the source dialog. */
  sync_scope_hint?: string;
}

export interface IpamSource {
  id: number;
  name: string;
  provider: string;
  base_url: string;
  auth_type?: string;
  sync_scope?: string;
  notes?: string;
  enabled: boolean;
  push_enabled?: boolean;
  verify_tls?: boolean;
  auto_reconcile?: boolean;
  last_sync_status?: string;
  last_sync_at?: string;
  last_sync_message?: string;
  prefix_count?: number;
  allocation_count?: number;
}

export interface IpamSyncConfig {
  enabled: boolean;
  interval_seconds: number;
}

/** The schedule of the DHCP server sync (`dhcp_sync`). */
export type DhcpSyncConfig = IpamSyncConfig;

/** The utilization snapshot schedule and the subnet fill alert thresholds (`ipam_snapshot`). */
export interface IpamSnapshotConfig {
  enabled: boolean;
  /** Hours between snapshots of every subnet, 1 to 168. */
  interval_hours: number;
  alerts_enabled: boolean;
  /** In-use percent of a subnet's usable addresses that raises a warning, below `critical_pct`. */
  warning_pct: number;
  critical_pct: number;
  /** Warn when the forecast reaches `critical_pct` within this many days (0: off). */
  forecast_days: number;
}

export interface ReconcileRun {
  id: number;
  source_id: number;
  status: string;
  /** "schedule" for a run after a scheduled sync, else the user who started it. */
  triggered_by?: string;
  started_at?: string;
  diff_count?: number;
  resolved_count?: number;
}

export interface ReconcileDiff {
  id: number;
  source_id: number;
  address: string;
  drift_type: string;
  plexus_state?: { hostname?: string };
  ipam_state?: { dns_name?: string; status?: string };
}

export interface DhcpProvider {
  id: string;
  name: string;
}

export interface DhcpServer {
  id: number;
  name: string;
  provider: string;
  base_url?: string;
  auth_type?: string;
  notes?: string;
  enabled: boolean;
  verify_tls?: boolean;
  last_sync_status?: string;
  last_sync_at?: string;
  last_sync_message?: string;
  scope_count?: number;
  lease_count?: number;
}

export interface DhcpScope {
  id: number;
  server_id: number;
  subnet: string;
  name: string;
  range_start: string;
  range_end: string;
  total_addresses: number;
  used_addresses: number;
  free_addresses: number;
  utilization_pct: number;
  exhausted: boolean;
}

export interface DhcpLease {
  id: number;
  server_id: number;
  address: string;
  mac_address: string;
  hostname: string;
  state: string;
  /** As the server reported it: a timestamp, epoch seconds, or ''. */
  ends_at: string | null;
}

export interface DhcpLeasePage {
  leases: DhcpLease[];
  /** How many leases match, over all pages. */
  total: number;
}

export const DHCP_LEASE_PAGE_SIZE = 50;

export interface DhcpScopeAlert {
  subnet: string;
  name?: string;
  used_addresses: number;
  total_addresses: number;
  utilization_pct: number;
  exhausted?: boolean;
}

export interface DhcpExhaustion {
  exhausted: DhcpScopeAlert[];
  near_exhaustion: DhcpScopeAlert[];
  threshold_pct: number;
}

/** A fixed address inside the dynamic range of a DHCP scope. */
export interface DhcpRangeConflict {
  address: string;
  record: {
    kind: 'inventory' | 'interface' | 'ipam';
    /** The device's host name, or the allocation's DNS name; '' when it has none. */
    hostname: string;
    host_id?: number;
    interface?: string;
    allocation_id?: number;
    description?: string;
    /** The external IPAM source of a synced allocation; '' for a local one. */
    source_name?: string;
  };
  scope: DhcpScope;
  server: { id: number; name: string; provider: string };
}

export interface DhcpRangeConflicts {
  conflicts: DhcpRangeConflict[];
  total: number;
}

/** An address that devices hold with different MAC addresses in their ARP tables. */
export interface IpamLiveConflict {
  address: string;
  /** '' is the global table. */
  vrf_name: string;
  subnet: string;
  holders: Array<{
    /** '' for a caller without MAC Tracking. */
    mac_address: string;
    seen_by: Array<{ host_id: number; hostname: string; interface: string; last_seen: string }>;
  }>;
}

export interface IpamLiveConflicts {
  conflicts: IpamLiveConflict[];
  total: number;
  mac_visible: boolean;
  window_minutes: number;
}

/** A local allocation that may be free to reclaim (a hint, not proof). */
export interface IpamReclaimableAllocation {
  id: number;
  address: string;
  subnet: string;
  vrf_name: string;
  hostname: string;
  allocated_at: string | null;
  /** The newest older sighting still stored; null: none. */
  last_seen: string | null;
}

export interface IpamReclaimable {
  allocations: IpamReclaimableAllocation[];
  total: number;
  days: number;
  max_days: number;
  /** Subnets left out because nothing at all was seen in them. */
  silent_subnets: number;
}

export interface DhcpUnknownLease {
  address: string;
  mac_address?: string;
  hostname?: string;
  scope_subnet?: string;
}

export interface DhcpCorrelation {
  totals: { known: number; unknown: number };
  known: unknown[];
  unknown: DhcpUnknownLease[];
}

/**
 * Where to look for the next free subnet: a parent CIDR (the subnets of its
 * VRF and namespace take space) or an aggregate (every subnet inside it
 * does), and the block length.
 */
export interface NextPrefixLookup {
  parent?: string;
  aggregate_id?: number;
  length: number;
  vrf?: string;
  /** None: the VRF's namespace, else Global. */
  namespace_id?: number | null;
  /** How many free blocks to list (1 to 32). */
  count?: number;
}

export interface NextPrefixAnswer {
  parent: string;
  aggregate_id: number | null;
  length: number;
  vrf: string;
  namespace_id: number;
  /** The free blocks, lowest first; empty when none is left. */
  prefixes: string[];
}

/** Define the next free block as a Plexus subnet (the fields of + Define Subnet). */
export interface NextPrefixDefine extends Omit<NextPrefixLookup, 'count'> {
  description?: string;
  tenant_id?: number | null;
}

export interface NextPrefixDefined extends Omit<NextPrefixAnswer, 'prefixes'> {
  prefix: { id: number; subnet: string; vrf: string; namespace_id: number; description: string };
}

/** One holder of an address: who, from which record, from when until when. */
export interface IpamIpHistoryEntry {
  id: number;
  address: string;
  vrf_name: string;
  hostname: string;
  /** "host" (an inventory host) or "ipam_allocation" (a local allocation). */
  source_type: string;
  /** The id of the host or allocation. */
  source_ref: string;
  started_at: string | null;
  /** Null while the address is still held. */
  ended_at: string | null;
  recorded_by: string;
  /** "host added", "host removed", "ipam allocation deleted"... */
  note: string;
}

/** The holders of an address in a VRF, newest first. */
export interface IpamIpHistory {
  address: string;
  vrf: string;
  history: IpamIpHistoryEntry[];
  count: number;
}

/** Every address a host name has had, newest first. */
export interface IpamHostHistory {
  hostname: string;
  history: IpamIpHistoryEntry[];
  count: number;
}

/** Who held an address at a time (null: nobody). */
export interface IpamIpOwnerAt {
  address: string;
  vrf: string;
  when: string;
  owner: IpamIpHistoryEntry | null;
}

/** A utilization snapshot of a subnet in a VRF; `used` holds the addresses seen live. */
export interface IpamUtilizationSnapshot {
  id: number;
  subnet: string;
  vrf_name: string;
  total: number;
  used: number;
  reserved: number;
  pending: number;
  free: number;
  /** Used, reserved and pending share of `total`. */
  utilization_pct: number;
  /** Used share of `total`: the percent the subnet list, forecast and fill alerts use. */
  in_use_pct?: number;
  captured_at: string | null;
}

/** When a subnet reaches `target_pct` (the critical fill threshold), from its last 30 days of snapshots. */
export interface IpamSubnetForecast {
  basis: string;
  target_pct: number;
  lookback_days: number;
  points: number;
  current_pct: number;
  /** The rate over the window; it can rise while the subnet is no higher than a week ago. */
  slope_pct_per_day: number;
  /** Days from the newest snapshot; null when not filling or already reached. */
  days_to_target: number | null;
  projected_at: string | null;
  reached: boolean;
}

/** A subnet's open fill alert. */
export interface IpamSubnetFillAlert {
  level: 'warning' | 'critical';
  reason: 'threshold' | 'forecast';
  in_use_pct: number;
  days_to_target: number | null;
  since: string | null;
}

/** `GET /api/ipam/utilization` for one subnet: its snapshots (newest first), forecast and fill alert. */
export interface IpamUtilizationAnswer {
  snapshots: IpamUtilizationSnapshot[];
  count: number;
  forecast?: IpamSubnetForecast | null;
  alert?: IpamSubnetFillAlert | null;
}

/** The most snapshots the utilization trend reads (newest first). */
export const UTILIZATION_TREND_LIMIT = 500;

/**
 * The request path of an address's history in a VRF ('' none), or with
 * `when` (ISO-8601) of who held it then. The VRF is always sent: '' is the
 * history kept without one.
 */
export function ipamHistoryPath(address: string, vrf: string, when?: string): string {
  const base = `/ipam/history/${encodeURIComponent(address)}`;
  if (when) return `${base}/at?${new URLSearchParams({ when, vrf }).toString()}`;
  return `${base}?${new URLSearchParams({ vrf }).toString()}`;
}

/**
 * The request path of a subnet's utilization snapshots in a VRF, or (with
 * `snapshot`) of taking one. The VRF is always sent: '' is the subnet
 * without one, not every VRF.
 */
export function ipamUtilizationPath(subnet: string, vrf: string, snapshot = false): string {
  if (snapshot) return `/ipam/utilization/snapshot?${new URLSearchParams({ subnet, vrf }).toString()}`;
  const params = new URLSearchParams({ subnet, vrf, limit: String(UTILIZATION_TREND_LIMIT) });
  return `/ipam/utilization?${params.toString()}`;
}

/**
 * The request path of a subnet's drill-down in a VRF. The VRF is always
 * sent: '' is the global table, and the drill-down lists the hosts,
 * allocations and seen addresses of that VRF only.
 */
export function ipamSubnetDetailPath(
  subnet: string,
  vrf: string,
  groupId: number | null = null,
  includeCloud = true,
): string {
  const params = new URLSearchParams({ vrf });
  if (groupId) params.set('group_id', String(groupId));
  if (!includeCloud) params.set('include_cloud', 'false');
  return `/ipam/subnets/${encodeURIComponent(subnet)}?${params.toString()}`;
}

// ── Query keys ─────────────────────────────────────────────────────────────

const KEYS = {
  overview: (groupId: number | null, includeCloud: boolean, includeTopology: boolean, includeInferred: boolean) =>
    ['ipam-overview', groupId ?? 'all', includeCloud, includeTopology, includeInferred] as const,
  subnetDetail: (subnet: string, vrf: string, groupId: number | null, includeCloud: boolean) =>
    ['ipam-subnet-detail', subnet, vrf, groupId ?? 'all', includeCloud] as const,
  providers: ['ipam-providers'] as const,
  sources: ['ipam-sources'] as const,
  syncConfig: ['ipam-sync-config'] as const,
  snapshotConfig: ['ipam-snapshot-config'] as const,
  reconcileRuns: ['ipam-reconcile-runs'] as const,
  reconcileDiffs: ['ipam-reconcile-diffs'] as const,
  pending: ['ipam-pending-allocations'] as const,
  dhcpProviders: ['dhcp-providers'] as const,
  dhcpServers: ['dhcp-servers'] as const,
  dhcpSyncConfig: ['dhcp-sync-config'] as const,
  dhcpExhaustion: ['dhcp-exhaustion'] as const,
  dhcpCorrelation: ['dhcp-correlation'] as const,
  dhcpScopes: ['dhcp-scopes'] as const,
  dhcpLeases: ['dhcp-leases'] as const,
  dhcpRangeConflicts: ['dhcp-range-conflicts'] as const,
  liveConflicts: ['ipam-live-conflicts'] as const,
  reclaimable: ['ipam-reclaimable'] as const,
  nextPrefix: ['ipam-next-prefix'] as const,
  history: ['ipam-history'] as const,
  ipHistory: (address: string, vrf: string) => ['ipam-history', 'address', address, vrf] as const,
  ownerAt: (address: string, vrf: string, when: string) => ['ipam-history', 'at', address, vrf, when] as const,
  hostHistory: (hostname: string) => ['ipam-history', 'host', hostname] as const,
  utilization: ['ipam-utilization'] as const,
  utilizationOf: (subnet: string, vrf: string) => ['ipam-utilization', subnet, vrf] as const,
};

/** Refetches the IPAM overview, subnet detail, fixed addresses in a DHCP range and possibly unused allocations. */
export function invalidateOverview(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['ipam-overview'] });
  qc.invalidateQueries({ queryKey: ['ipam-subnet-detail'] });
  qc.invalidateQueries({ queryKey: KEYS.dhcpRangeConflicts });
  qc.invalidateQueries({ queryKey: KEYS.reclaimable });
}

/** Refetches what a new subnet changes: the overview, the free blocks and aggregate usage. */
function invalidatePrefixes(qc: ReturnType<typeof useQueryClient>) {
  invalidateOverview(qc);
  qc.invalidateQueries({ queryKey: KEYS.nextPrefix });
  qc.invalidateQueries({ queryKey: dcimKindKey('aggregate') });
}

function invalidateSources(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: KEYS.sources });
}

function invalidateReconcile(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: KEYS.reconcileRuns });
  qc.invalidateQueries({ queryKey: KEYS.reconcileDiffs });
}

function invalidateDhcp(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: KEYS.dhcpServers });
  qc.invalidateQueries({ queryKey: KEYS.dhcpExhaustion });
  qc.invalidateQueries({ queryKey: KEYS.dhcpCorrelation });
  qc.invalidateQueries({ queryKey: KEYS.dhcpScopes });
  qc.invalidateQueries({ queryKey: KEYS.dhcpLeases });
  qc.invalidateQueries({ queryKey: KEYS.dhcpRangeConflicts });
}

// ── Queries ────────────────────────────────────────────────────────────────

/** The query string (with its `?`, or empty) that selects the subnets of the overview and of its export. */
function overviewQuery(
  groupId: number | null,
  includeCloud: boolean,
  includeTopology: boolean,
  includeInferred: boolean,
): string {
  const params: Record<string, string> = {};
  if (groupId) params.group_id = String(groupId);
  if (!includeCloud) params.include_cloud = 'false';
  if (!includeTopology) params.include_topology = 'false';
  if (includeInferred) params.include_inferred = 'true';
  const qs = new URLSearchParams(params).toString();
  return qs ? `?${qs}` : '';
}

export function useIpamOverview(
  groupId: number | null,
  includeCloud: boolean,
  includeTopology = true,
  includeInferred = false,
) {
  return useQuery<IpamOverview>({
    queryKey: KEYS.overview(groupId, includeCloud, includeTopology, includeInferred),
    queryFn: ({ signal }) =>
      apiRequest(`/ipam/overview${overviewQuery(groupId, includeCloud, includeTopology, includeInferred)}`, {
        signal,
      }),
  });
}

/**
 * URL of the subnet export: an Excel workbook of every subnet the overview
 * lists for this inventory group and these sources, one row each; with
 * `usedBy`, only the subnets that holder ("Meraki", "On-prem"...) holds and,
 * with `usedByOnly`, no other holder does.
 */
export function ipamExportUrl(
  groupId: number | null = null,
  includeCloud = true,
  includeTopology = true,
  includeInferred = false,
  usedBy = '',
  usedByOnly = false,
): string {
  const query = overviewQuery(groupId, includeCloud, includeTopology, includeInferred);
  if (!usedBy) return `/api/ipam/export${query}`;
  const holder = new URLSearchParams({ used_by: usedBy, ...(usedByOnly ? { used_by_only: 'true' } : {}) });
  return `/api/ipam/export${query ? `${query}&` : '?'}${holder.toString()}`;
}

/** A subnet's drill-down in one VRF ('' the global table; `subnet` null: none picked). */
export function useIpamSubnetDetail(
  subnet: string | null,
  vrf: string,
  groupId: number | null,
  includeCloud: boolean,
) {
  return useQuery<IpamSubnetDetail>({
    queryKey: KEYS.subnetDetail(subnet ?? '', vrf, groupId, includeCloud),
    queryFn: ({ signal }) => apiRequest(ipamSubnetDetailPath(subnet!, vrf, groupId, includeCloud), { signal }),
    enabled: !!subnet,
  });
}

export function useIpamProviders() {
  return useQuery<{ providers: IpamProvider[] }>({
    queryKey: KEYS.providers,
    queryFn: ({ signal }) => apiRequest('/ipam/providers', { signal }),
  });
}

export function useIpamSources() {
  return useQuery<{ sources: IpamSource[] }>({
    queryKey: KEYS.sources,
    queryFn: ({ signal }) => apiRequest('/ipam/sources', { signal }),
  });
}

export function useIpamSyncConfig() {
  return useQuery<{ config: IpamSyncConfig }>({
    queryKey: KEYS.syncConfig,
    queryFn: ({ signal }) => apiRequest('/ipam/sync-config', { signal }),
  });
}

export function useIpamSnapshotConfig() {
  return useQuery<{ config: IpamSnapshotConfig }>({
    queryKey: KEYS.snapshotConfig,
    queryFn: ({ signal }) => apiRequest('/ipam/snapshot-config', { signal }),
  });
}

export function useReconcileRuns() {
  return useQuery<{ runs: ReconcileRun[] }>({
    queryKey: KEYS.reconcileRuns,
    queryFn: ({ signal }) => apiRequest('/ipam/reconciliation/runs?limit=25', { signal }),
  });
}

export function useReconcileDiffs() {
  return useQuery<{ diffs: ReconcileDiff[] }>({
    queryKey: KEYS.reconcileDiffs,
    queryFn: ({ signal }) =>
      apiRequest('/ipam/reconciliation/diffs?open_only=true&limit=200', { signal }),
  });
}

export function useDhcpProviders() {
  return useQuery<{ providers: DhcpProvider[] }>({
    queryKey: KEYS.dhcpProviders,
    queryFn: ({ signal }) => apiRequest('/dhcp/providers', { signal }),
  });
}

export function useDhcpServers() {
  return useQuery<{ servers: DhcpServer[] }>({
    queryKey: KEYS.dhcpServers,
    queryFn: ({ signal }) => apiRequest('/dhcp/servers', { signal }),
  });
}

export function useDhcpScopes(serverId: number, enabled: boolean) {
  return useQuery<{ scopes: DhcpScope[] }>({
    queryKey: [...KEYS.dhcpScopes, serverId],
    queryFn: ({ signal }) => apiRequest(`/dhcp/scopes?server_id=${serverId}`, { signal }),
    enabled,
  });
}

/** One page of a server's leases, those matching `q` (address, MAC or host name). */
export function useDhcpLeases(serverId: number, q: string, offset: number, enabled: boolean) {
  return useQuery<DhcpLeasePage>({
    queryKey: [...KEYS.dhcpLeases, serverId, q, offset],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({
        server_id: String(serverId),
        limit: String(DHCP_LEASE_PAGE_SIZE),
        offset: String(offset),
      });
      if (q) params.set('q', q);
      return apiRequest(`/dhcp/leases?${params}`, { signal });
    },
    enabled,
    placeholderData: keepPreviousData,
  });
}

export function useDhcpSyncConfig() {
  return useQuery<{ config: DhcpSyncConfig }>({
    queryKey: KEYS.dhcpSyncConfig,
    queryFn: ({ signal }) => apiRequest('/dhcp/sync-config', { signal }),
  });
}

export function useDhcpExhaustion() {
  return useQuery<DhcpExhaustion>({
    queryKey: KEYS.dhcpExhaustion,
    queryFn: ({ signal }) => apiRequest('/dhcp/exhaustion', { signal }),
  });
}

export function useDhcpCorrelation() {
  return useQuery<DhcpCorrelation>({
    queryKey: KEYS.dhcpCorrelation,
    queryFn: ({ signal }) => apiRequest('/dhcp/correlation?limit=1000', { signal }),
  });
}

export function useDhcpRangeConflicts() {
  return useQuery<DhcpRangeConflicts>({
    queryKey: KEYS.dhcpRangeConflicts,
    queryFn: ({ signal }) => apiRequest('/dhcp/range-conflicts', { signal }),
  });
}

/** `days` null: the server's default. */
export function useIpamReclaimable(days: number | null) {
  return useQuery<IpamReclaimable>({
    queryKey: [...KEYS.reclaimable, days],
    queryFn: ({ signal }) => apiRequest(`/ipam/reclaimable${days === null ? '' : `?days=${days}`}`, { signal }),
    placeholderData: keepPreviousData,
  });
}

/** `enabled` false: the caller has no MAC Tracking, so nothing is requested. */
export function useIpamLiveConflicts(enabled: boolean) {
  return useQuery<IpamLiveConflicts>({
    queryKey: KEYS.liveConflicts,
    queryFn: ({ signal }) => apiRequest('/ipam/live-conflicts', { signal }),
    enabled,
  });
}

/** The next free blocks of a parent or an aggregate (`lookup` null: nothing to look up yet). */
export function useNextPrefix(lookup: NextPrefixLookup | null) {
  return useQuery<NextPrefixAnswer>({
    queryKey: [...KEYS.nextPrefix, lookup],
    queryFn: ({ signal }) => apiRequest(`/ipam/next-prefix${queryString(lookup ?? {})}`, { signal }),
    enabled: lookup !== null,
    // A refused lookup (no CIDR, a length that does not fit) fails the same way again.
    retry: false,
  });
}

/** The holders of an address in a VRF ('' none), newest first (`address` null: none chosen). */
export function useIpamIpHistory(address: string | null, vrf: string) {
  return useQuery<IpamIpHistory>({
    queryKey: KEYS.ipHistory(address ?? '', vrf),
    queryFn: ({ signal }) => apiRequest(ipamHistoryPath(address!, vrf), { signal }),
    enabled: !!address,
  });
}

/** Who held an address at `when` (ISO-8601; null: no time asked yet). */
export function useIpamIpOwnerAt(address: string, vrf: string, when: string | null) {
  return useQuery<IpamIpOwnerAt>({
    queryKey: KEYS.ownerAt(address, vrf, when ?? ''),
    queryFn: ({ signal }) => apiRequest(ipamHistoryPath(address, vrf, when!), { signal }),
    enabled: !!when,
  });
}

/** Every address a host name has had, newest first (`hostname` null: none chosen). */
export function useIpamHostHistory(hostname: string | null) {
  return useQuery<IpamHostHistory>({
    queryKey: KEYS.hostHistory(hostname ?? ''),
    queryFn: ({ signal }) =>
      apiRequest(`/ipam/history/host/${encodeURIComponent(hostname!)}`, { signal }),
    enabled: !!hostname,
  });
}

/** A subnet's utilization snapshots in a VRF ('' none), newest first. */
export function useIpamUtilization(subnet: string | null, vrf: string) {
  return useQuery<IpamUtilizationAnswer>({
    queryKey: KEYS.utilizationOf(subnet ?? '', vrf),
    queryFn: ({ signal }) => apiRequest(ipamUtilizationPath(subnet!, vrf), { signal }),
    enabled: !!subnet,
  });
}

// ── IPAM mutations ─────────────────────────────────────────────────────────

export interface IpamSourcePayload {
  provider: string;
  name: string;
  base_url: string;
  auth_type: string;
  auth_config?: Record<string, string>;
  sync_scope?: string;
  notes?: string;
  enabled: boolean;
  push_enabled: boolean;
  verify_tls: boolean;
  auto_reconcile?: boolean;
}

export function useCreateIpamSource() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: IpamSourcePayload) =>
      apiRequest('/ipam/sources', { method: 'POST', body: payload }),
    onSuccess: () => invalidateSources(qc),
  });
}

export function useUpdateIpamSource() {
  const qc = useQueryClient();
  return useMutation({
    // Partial: a collection-fed source (an OPNsense firewall's) only changes
    // its name, notes and enabled switch.
    mutationFn: ({ id, payload }: { id: number; payload: Partial<IpamSourcePayload> }) =>
      apiRequest(`/ipam/sources/${id}`, { method: 'PUT', body: payload }),
    onSuccess: () => invalidateSources(qc),
  });
}

export function useDeleteIpamSource() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/ipam/sources/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      invalidateSources(qc);
      invalidateOverview(qc);
    },
  });
}

export function useSyncIpamSource() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/ipam/sources/${id}/sync`, { method: 'POST' }),
    onSuccess: () => {
      invalidateSources(qc);
      invalidateOverview(qc);
    },
  });
}

export function useRunReconcile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ summary?: { diff_count?: number } }>(
        `/ipam/sources/${id}/reconcile`,
        { method: 'POST' },
      ),
    onSuccess: () => invalidateReconcile(qc),
  });
}

export function useResolveDiff() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      diffId,
      resolution,
      note = '',
    }: {
      diffId: number;
      resolution: 'accept_plexus' | 'accept_ipam' | 'ignored';
      note?: string;
    }) =>
      apiRequest<{ notice?: string } | undefined>(`/ipam/reconciliation/diffs/${diffId}/resolve`, {
        method: 'POST',
        body: { resolution, note },
      }),
    onSuccess: () => invalidateReconcile(qc),
  });
}

export interface BulkResolveResult {
  resolved: number;
  failed: number;
  results: { diff_id: number; ok: boolean; error?: string }[];
}

export function useResolveDiffs() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      diffIds,
      resolution,
    }: {
      diffIds: number[];
      resolution: 'accept_ipam' | 'ignored';
    }) =>
      apiRequest<BulkResolveResult>('/ipam/reconciliation/diffs/resolve', {
        method: 'POST',
        body: { diff_ids: diffIds, resolution },
      }),
    // Also after an error: a request cut short may have closed some.
    onSettled: () => invalidateReconcile(qc),
  });
}

export function useUpdateIpamSyncConfig() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { enabled: boolean; interval_seconds: number }) =>
      apiRequest<{ config: IpamSyncConfig }>('/ipam/sync-config', {
        method: 'PUT',
        body: payload,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.syncConfig }),
  });
}

export function useUpdateDhcpSyncConfig() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: DhcpSyncConfig) =>
      apiRequest<{ config: DhcpSyncConfig }>('/dhcp/sync-config', {
        method: 'PUT',
        body: payload,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.dhcpSyncConfig }),
  });
}

/** Saves the snapshot schedule and fill alert thresholds (admins); fields left out keep their value. */
export function useUpdateIpamSnapshotConfig() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: Partial<IpamSnapshotConfig>) =>
      apiRequest<{ ok: boolean; config: IpamSnapshotConfig }>('/ipam/snapshot-config', {
        method: 'PUT',
        body: payload,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.snapshotConfig }),
  });
}

export function useCreateIpamPrefix() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      subnet: string;
      description?: string;
      vrf?: string;
      tenant_id?: number | null;
      /** None: the VRF's namespace, else Global. */
      namespace_id?: number | null;
    }) =>
      apiRequest('/ipam/prefixes', { method: 'POST', body: payload }),
    onSuccess: () => invalidatePrefixes(qc),
  });
}

/** Defines the next free block (admins): the server finds it and stores it in one step. */
export function useDefineNextPrefix() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: NextPrefixDefine) =>
      apiRequest<NextPrefixDefined>('/ipam/next-prefix', { method: 'POST', body: payload }),
    onSuccess: () => invalidatePrefixes(qc),
  });
}

export function useCreateIpamReservation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      subnet,
      payload,
    }: {
      subnet: string;
      payload: { start_ip: string; end_ip?: string | null; reason?: string };
    }) =>
      apiRequest(
        `/ipam/subnets/${encodeURIComponent(subnet)}/reservations`,
        { method: 'POST', body: payload },
      ),
    onSuccess: () => invalidateOverview(qc),
  });
}

export function useDeleteIpamReservation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/ipam/reservations/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateOverview(qc),
  });
}

export function useCreateIpamAllocation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      subnet,
      payload,
    }: {
      subnet: string;
      /** `vrf_name`: the VRF it is allocated in, and its history kept in ('' the global table). */
      payload: {
        address: string;
        hostname?: string;
        description?: string;
        tenant_id?: number | null;
        vrf_name?: string;
      };
    }) =>
      apiRequest(
        `/ipam/subnets/${encodeURIComponent(subnet)}/allocations`,
        { method: 'POST', body: payload },
      ),
    // A local allocation added or removed is a line of the address history.
    onSuccess: () => {
      invalidateOverview(qc);
      qc.invalidateQueries({ queryKey: KEYS.history });
    },
  });
}

export function useDeleteIpamAllocation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/ipam/allocations/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      invalidateOverview(qc);
      qc.invalidateQueries({ queryKey: KEYS.history });
    },
  });
}

/** Changes the host name and description of a local allocation; the address and its history stay. */
export function useUpdateIpamAllocation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      payload,
    }: {
      id: number;
      payload: { hostname: string; description: string };
    }) => apiRequest(`/ipam/allocations/${id}`, { method: 'PATCH', body: payload }),
    // A new host name is a line of the address history.
    onSuccess: () => {
      invalidateOverview(qc);
      qc.invalidateQueries({ queryKey: KEYS.history });
    },
  });
}

/** Changes the description, site and VLAN of a Plexus subnet; a field left out stays as it is. */
export function useUpdateIpamPrefix() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, payload }: { id: number; payload: { description?: string; site?: string; vlan?: string } }) =>
      apiRequest(`/ipam/prefixes/${id}`, { method: 'PATCH', body: payload }),
    // The change is also a new line of the subnet's Changelog panel.
    onSuccess: () => {
      invalidatePrefixes(qc);
      qc.invalidateQueries({ queryKey: ['object-changes'] });
    },
  });
}

/** Deletes a subnet defined in Plexus; its IP allocations and reserved ranges stay. */
export function useDeleteIpamPrefix() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/ipam/prefixes/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidatePrefixes(qc),
  });
}

/** A next-IP hold (`/ipam/allocate`): nobody else is handed the address until `expires_at`. */
export interface IpamPendingAllocation {
  id: number;
  address: string;
  hostname?: string;
  /** The user who took it. */
  created_by?: string;
  /** Naive UTC. */
  expires_at?: string | null;
}

/** The unexpired holds of a subnet in a VRF ('' none), newest first. */
export function usePendingNextIps(subnet: string, vrf: string) {
  return useQuery({
    queryKey: [...KEYS.pending, subnet, vrf],
    queryFn: ({ signal }) =>
      apiRequest<{ allocations: IpamPendingAllocation[] }>(
        `/ipam/allocate/pending?${new URLSearchParams({ state: 'pending', subnet, vrf })}`,
        { signal },
      ),
    // A hold runs out, or another admin takes one, without anything done here.
    refetchInterval: 30_000,
  });
}

/** Holds the next free address of a subnet in a VRF ('' none; admins). A 409 says why there is none. */
export function useTakeNextIp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { subnet: string; vrf_name: string; hostname: string; description: string }) =>
      apiRequest<{ ok: boolean; allocation: IpamPendingAllocation }>('/ipam/allocate', {
        method: 'POST',
        body: payload,
      }),
    // A held address leaves the drill-down's available preview.
    onSuccess: () => {
      invalidateOverview(qc);
      qc.invalidateQueries({ queryKey: KEYS.pending });
    },
  });
}

/** Turns a held address into a local allocation. A 409 says why not. */
export function useCommitNextIp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/ipam/allocate/${id}/commit`, { method: 'POST' }),
    // Refused too: the hold may have run out or been settled elsewhere.
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.pending }),
    onSuccess: () => {
      invalidateOverview(qc);
      qc.invalidateQueries({ queryKey: KEYS.history });
    },
  });
}

/** Gives a held address back. */
export function useReleaseNextIp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/ipam/allocate/${id}/release`, { method: 'POST' }),
    // Refused too: the hold may have run out or been settled elsewhere.
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.pending }),
    onSuccess: () => invalidateOverview(qc),
  });
}

/** Takes a utilization snapshot of a subnet in a VRF ('' none; admins), then refreshes the trend. */
export function useTakeUtilizationSnapshot() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ subnet, vrf }: { subnet: string; vrf: string }) =>
      apiRequest<{ ok: boolean; snapshot: IpamUtilizationSnapshot }>(ipamUtilizationPath(subnet, vrf, true), {
        method: 'POST',
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.utilization }),
  });
}

// ── DHCP mutations ─────────────────────────────────────────────────────────

export interface DhcpServerPayload {
  provider: string;
  name: string;
  base_url: string;
  auth_type: string;
  auth_config?: Record<string, string>;
  notes?: string;
  enabled: boolean;
  verify_tls: boolean;
}

export function useCreateDhcpServer() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: DhcpServerPayload) =>
      apiRequest('/dhcp/servers', { method: 'POST', body: payload }),
    onSuccess: () => invalidateDhcp(qc),
  });
}

export function useUpdateDhcpServer() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, payload }: { id: number; payload: DhcpServerPayload }) =>
      apiRequest(`/dhcp/servers/${id}`, { method: 'PATCH', body: payload }),
    onSuccess: () => invalidateDhcp(qc),
  });
}

export function useDeleteDhcpServer() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/dhcp/servers/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateDhcp(qc),
  });
}

export function useSyncDhcpServer() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/dhcp/servers/${id}/sync`, { method: 'POST' }),
    onSuccess: () => invalidateDhcp(qc),
  });
}
