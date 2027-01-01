import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { PathPick, TrafficFilter } from "@/pages/Topology/paths";

import { apiRequest } from "./client";
import type { PathLogEvidence } from "./opnsenseRules";

export interface MerakiBuildOptions {
  network_tags: string[];
  network_name_contains: string;
  include_lldp_cdp: boolean;
  include_switch_ports: boolean;
  include_port_statuses: boolean;
  include_switch_routing: boolean;
  include_firewall: boolean;
  include_wireless: boolean;
  include_clients: boolean;
  include_uplink_metrics: boolean;
  include_vpn_stats: boolean;
  include_dhcp_subnets: boolean;
  inventory_enrich: boolean;
  ssh_enrich: boolean;
  max_concurrency: number;
  requests_per_second: number;
}

/** Integrations that feed the map through the same organization pipeline. */
export type CloudProvider =
  | "meraki"
  | "cato"
  | "fmc"
  | "panorama"
  | "appgate"
  | "opnsense"
  | "vsphere"
  | "bigip"
  | "cisco_sdwan"
  | "cisco_aci";

export function isFabricProvider(provider: string): boolean {
  return provider === "cisco_sdwan" || provider === "cisco_aci";
}

/** Clouds whose accounts are Cloud Visibility accounts that also feed the map. */
export type CloudAccountProvider = "aws" | "azure" | "gcp";

/** Every organization-pipeline integration, in display order. */
export const ORG_PROVIDERS: readonly CloudProvider[] = [
  "meraki",
  "cato",
  "fmc",
  "panorama",
  "appgate",
  "opnsense",
  "vsphere",
  "bigip",
  "cisco_sdwan",
  "cisco_aci",
];

/** Every Cloud Visibility cloud, in display order. */
export const CLOUD_ACCOUNT_PROVIDERS: readonly CloudAccountProvider[] = [
  "aws",
  "azure",
  "gcp",
];

export function isCloudAccountProvider(
  type: string | null | undefined,
): type is CloudAccountProvider {
  return type === "aws" || type === "azure" || type === "gcp";
}

export interface CatoBuildOptions {
  site_name_contains: string;
  include_users: boolean;
  include_ranges: boolean;
  include_firewall: boolean;
  include_policies: boolean;
  include_site_config: boolean;
  include_client_reports: boolean;
  include_link_metrics: boolean;
  inventory_enrich: boolean;
  /**
   * The account's Default IP Range for remote users (Access > IP Allocation
   * Policy): IPv4 networks separated by commas, as the server stored them.
   * Empty: Cato's default, 10.41.0.0/16, is assumed.
   */
  default_user_range: string;
}

/**
 * A Cisco FMC (Secure Firewall Management Center) and the FTDs it manages.
 * Every boolean is one kind of data the collector reads; see the toggles in
 * `FMC_OPTION_TOGGLES`.
 */
export interface FmcBuildOptions {
  /** The FMC API user; the password is the entry's write-only secret. */
  username: string;
  device_name_contains: string;
  /** Every managed device; off draws only the remote access VPN headends. */
  include_all_devices: boolean;
  include_interfaces: boolean;
  /** Virtual routers, static routes, BGP, OSPF, EIGRP, policy-based routes, ECMP zones. */
  include_routing: boolean;
  include_s2s_vpn: boolean;
  include_nat: boolean;
  /** Access control policies, their rules (capped) and prefilter policies. */
  include_access_policies: boolean;
  /** Health alerts and devices with a pending deployment. */
  include_health: boolean;
  include_sessions: boolean;
  verify_tls: boolean;
  inventory_enrich: boolean;
}

/**
 * A Palo Alto Networks Panorama and the firewalls it manages. Every boolean
 * is one kind of data the collector reads; see the toggles in
 * `PANORAMA_OPTION_TOGGLES`.
 */
export interface PanoramaBuildOptions {
  /**
   * Optional Panorama user. When set, the entry's write-only secret is that
   * user's password; when blank, the secret is a PAN-OS API key.
   */
  username: string;
  verify_tls: boolean;
  device_name_contains: string;
  /** Template and template stack interfaces, zones and virtual routers. */
  include_interfaces: boolean;
  /** Static routes, BGP and OSPF of each virtual router. */
  include_routing: boolean;
  /** Pre and post security rulebases of the shared and device group hierarchy. */
  include_security_policies: boolean;
  include_nat: boolean;
  /** IKE gateways and IPsec tunnels. */
  include_vpn: boolean;
  /** GlobalProtect gateways, address pools and connected users. */
  include_global_protect: boolean;
  /** Live state read through Panorama from each connected firewall. */
  include_device_state: boolean;
  inventory_enrich: boolean;
}

/**
 * An Appgate SDP collective, read through the admin API of one of its
 * Controllers. Every boolean but `verify_tls` is one kind of data the
 * collector reads; see the toggles in `APPGATE_OPTION_TOGGLES`.
 */
export interface AppgateBuildOptions {
  /** The admin user; the password is the entry's write-only secret. */
  username: string;
  verify_tls: boolean;
  site_name_contains: string;
  /** Appliance health, sessions and role status. */
  include_appliance_state: boolean;
  /** Policies, entitlements, conditions and ringfence rules. */
  include_entitlements: boolean;
  /** Users connected with the Appgate Client when the collection runs. */
  include_users: boolean;
  /** One access-details query per connected user (tunnel IP, entitlements granted). */
  include_session_details: boolean;
  inventory_enrich: boolean;
}

/**
 * An OPNsense firewall, read over its API with a key and secret (the entry's
 * write-only secret is `<key>:<secret>`). Every boolean but `verify_tls` and
 * `config_backup` is one kind of data the collector reads; see the toggles in
 * `OPNSENSE_OPTION_TOGGLES`.
 */
export interface OpnsenseBuildOptions {
  verify_tls: boolean;
  /** Gateways with their status, loss and latency. */
  include_gateways: boolean;
  /** IPsec, WireGuard and OpenVPN tunnels. */
  include_vpn: boolean;
  /** CARP virtual IPs and their state. */
  include_ha: boolean;
  include_routes: boolean;
  /** The firmware security audit of the installed packages. */
  include_firmware_audit: boolean;
  /** ARP / NDP tables (into MAC tracking) and DHCP leases (into IPAM). */
  include_clients: boolean;
  /** The filter rule counters (unused rules in the rule views). */
  include_rule_stats: boolean;
  /** CPU, memory, disks, temperature, state table and the services with whether each runs. */
  include_health: boolean;
  /** The pf tables of the aliases config.xml cannot resolve (URL tables, GeoIP, host names), for path tracing. */
  include_alias_tables: boolean;
  /** Certificates and CAs with their expiry (never the keys), for expiry alerts. */
  include_certificates: boolean;
  /** The intrusion detection (Suricata) alerts, kept as security events with their alerts. */
  include_ids_alerts: boolean;
  /** Store config.xml as a config backup of the matching inventory host. */
  config_backup: boolean;
  inventory_enrich: boolean;
}

/**
 * A VMware vCenter, ESXi host or SD-WAN Manager, read with a read-only account (the
 * entry's write-only secret is its password). The certificate is always
 * checked; there is no option that turns the check off.
 */
export interface CertificateLoginOptions {
  /** The account Plexus signs in with. */
  username: string;
  /** PEM certificates to trust instead of the system store (a private CA); '' for the system store. */
  ca_pem: string;
}

export type VsphereBuildOptions = CertificateLoginOptions;

export interface BigIpBuildOptions extends CertificateLoginOptions {
  login_provider: string;
}

export type OrgBuildOptions =
  | MerakiBuildOptions
  | CatoBuildOptions
  | FmcBuildOptions
  | PanoramaBuildOptions
  | AppgateBuildOptions
  | OpnsenseBuildOptions
  | VsphereBuildOptions
  | BigIpBuildOptions;

/**
 * A Meraki organization, a Cato account (`provider` 'cato'), a Cisco FMC
 * (`provider` 'fmc'), a Palo Alto Panorama (`provider` 'panorama') or an
 * Appgate SDP collective (`provider` 'appgate'), an OPNsense firewall
 * (`provider` 'opnsense') or a VMware vCenter or ESXi host (`provider`
 * 'vsphere'), an F5 BIG-IP appliance ('bigip'), Cisco Catalyst SD-WAN Manager ('cisco_sdwan') or APIC ('cisco_aci').
 */
export interface MerakiOrg {
  id: number;
  name: string;
  provider: CloudProvider;
  /**
   * Meraki organization ID, Cato account ID, FMC domain, Panorama device group or Appgate identity provider ('local' for OPNsense).
   * vSphere: the instance ID of the vCenter the entry is pinned to ('' until it first answers, and for an ESXi host).
   */
  org_id: string;
  base_url: string;
  /** The API key / password is write-only: the API only reports whether one is stored. */
  has_api_key: boolean;
  options: OrgBuildOptions;
  building: boolean;
  snapshot_count?: number;
  last_build_at?: string | null;
  last_build_status?: "never" | "success" | "partial" | "failed" | string;
  last_build_message?: string | null;
  /** Collected by the scheduler (on by default). */
  auto_collect: boolean;
  /** The entry's own collection interval; 0 uses the global one. */
  collect_interval_seconds: number;
  /** When the scheduler collects it next; null when it never will. */
  next_collection_at: string | null;
  /**
   * Seconds between its status-only reads (Meraki and Cato); null uses the
   * global source status interval of Settings > Monitoring, 0 turns them off.
   */
  status_interval_seconds?: number | null;
}

export interface MerakiOrgInput {
  name: string;
  /** Set on create only; an entry never changes provider. */
  provider?: CloudProvider;
  org_id: string;
  base_url: string;
  api_key?: string;
  options: OrgBuildOptions;
  auto_collect?: boolean;
  /** 0 uses the global interval; otherwise clamped to the schedule's bounds. */
  collect_interval_seconds?: number;
  /** null uses the global source status interval; 0 turns status reads off. */
  status_interval_seconds?: number | null;
}

/** The schedule that collects the organization sources (Meraki, Cato, FMC, Panorama, Appgate, OPNsense). */
export interface SourceScheduleConfig {
  enabled: boolean;
  /** The default interval; an entry can set its own. */
  interval_seconds: number;
}

export interface SourceSchedule {
  config: SourceScheduleConfig;
  min_interval_seconds: number;
  max_interval_seconds: number;
}

export interface MerakiSnapshotSummary {
  sites?: number;
  devices?: number;
  devices_by_kind?: Record<string, number>;
  devices_by_status?: Record<string, number>;
  external_neighbors?: number;
  inventory_matches?: number;
  lan_links?: number;
  vpn_tunnels?: number;
  wan_uplinks?: number;
  vlans?: number;
  /** Cato and Appgate only: remote users connected when the collection ran. */
  remote_users?: number;
  /** vSphere only: the hosts and virtual machines (templates left out) the collection read. */
  hosts?: number;
  virtual_machines?: number;
}

export interface MerakiSnapshot {
  id: number;
  org_ref: number;
  org_name?: string;
  summary: MerakiSnapshotSummary;
  warning_count: number;
  duration_seconds: number;
  built_by?: string;
  created_at: string;
}

export interface MerakiBuildResult {
  snapshot_id: number;
  summary: MerakiSnapshotSummary;
  warning_count: number;
  duration_seconds: number;
}

/** An inventory host an inventory collection could not read. */
export interface InventoryCollectionError {
  host_id: number;
  hostname: string;
  ip_address: string;
  message: string;
}

/** What an inventory collection (route tables, configurations, VLANs, ports, neighbors and MAC tables over SSH) read. */
export interface InventoryCollectionResult {
  /** Hosts the collection tried. */
  hosts: number;
  /** Hosts it read something from. */
  collected: number;
  /** Route tables stored. */
  routes: number;
  /** Running configurations stored. */
  configs: number;
  /** Hosts whose VLAN table was read (absent from a run before these were collected). */
  vlans?: number;
  /** Hosts whose port table (status, access and trunk VLANs) was read. */
  interfaces?: number;
  /** Hosts whose CDP / LLDP neighbors were read. */
  neighbors?: number;
  /** Hosts whose MAC address table was read. */
  macs?: number;
  /** Hosts left out (no driver for the platform, no address...). */
  skipped: number;
  errors: InventoryCollectionError[];
  warning_count: number;
  duration_seconds: number;
}

/** True for the result of an inventory collection rather than an organization build. */
export function isInventoryCollectionResult(
  result: MerakiBuildResult | InventoryCollectionResult | null | undefined,
): result is InventoryCollectionResult {
  return result != null && "routes" in result && "configs" in result;
}

/** How far a collection is: an organization build, an inventory collection or a cloud discovery. */
export interface CollectionProgress {
  phase?: string;
  calls_done?: number;
  calls_total?: number;
  networks?: number;
  devices?: number;
  hosts_done?: number;
  hosts_total?: number;
  /** Inventory collection: the hostname just finished. */
  host?: string;
  /** AWS discovery: the region being read. */
  region?: string;
  /** AWS / Azure / GCP discovery: the section being read, a human label. */
  section?: string;
  regions_done?: number;
  regions_total?: number;
  /** AWS / Azure / GCP discovery: sections read, over every section (of every region, for AWS). */
  steps_done?: number;
  steps_total?: number;
}

export interface MerakiBuildJob {
  job_id: string;
  status: "running" | "completed" | "partial" | "failed";
  progress: CollectionProgress;
  result: MerakiBuildResult | InventoryCollectionResult | null;
  error: string | null;
}

export interface MerakiValidateResult {
  ok: boolean;
  message: string;
  organizations: { id: string; name: string }[];
  /**
   * vSphere, BIG-IP or SD-WAN, on a failed test: 'password' (the user name or password was
   * refused), 'certificate' (the server certificate is not trusted),
   * 'permission' (the account lacks a right or sees nothing), or another failure code.
   */
  reason?: string;
}

export interface DetailSection {
  title: string;
  kind: "kv" | "table" | "text";
  columns?: string[];
  rows?: string[][];
  text?: string;
}

export interface MerakiNodeDetails {
  /** Integration the node's snapshot came from ('aws' / 'azure' / 'gcp' for Cloud Visibility's discovery). */
  provider?: CloudProvider | CloudAccountProvider;
  node_id: string;
  label: string;
  kind: string;
  model: string;
  status: string;
  generated_at: string;
  site_name: string;
  sections: DetailSection[];
  /** Site-wide configuration, present when the node is the site's appliance. */
  site_sections: DetailSection[];
  /** The site's VLAN / LAN addressing, for every managed device of the site. */
  site_addressing: DetailSection[];
}

/** A subnet and the device that owns it, for picking path endpoints. */
export interface MerakiSubnet {
  org_ref: number;
  /** Integration whose snapshot holds the subnet; 'inventory' for an inventory host's networks (org_ref INVENTORY_ORG_REF). */
  provider?: CloudProvider | CloudAccountProvider | "inventory";
  cidr: string;
  name: string;
  /** vlan / lan / static / vpn (behind the appliance), svi (L3 switch), peer (non-Meraki VPN peer), range (Cato site), user (a remote user's own address), host (a cloud virtual machine's private address). */
  kind: string;
  site_id: string;
  site_name: string;
  /** Account of a cloud subnet or host's network (VPC or VNet); '' when the snapshot does not say, absent for any other kind. */
  account?: string;
  node_id: string;
  /** Whether the site advertises the subnet into the VPN; null when unknown. */
  in_vpn: boolean | null;
  /** A VLAN's VPN NAT subnet: the range the VPN carries for it under VPN subnet translation; '' when none. */
  vpn_nat_subnet?: string;
  /** DNS names a host answers to (an FSx or service endpoint), lower case. */
  dns_names?: string[];
  /** Who a connected remote user's address is (kind "user" only); each field "" when the source does not say. */
  user?: { name: string; email: string; device: string };
}

export interface TopologyDeepSearchHit {
  org_ref: number;
  node_id: string;
  label: string;
  snippet: string;
}

/** The Path Mode path an HTML export carries, with the traffic its traces ask about. */
export interface TopologyExportPath {
  picks: PathPick[];
  traffic: TrafficFilter;
  /** The user the flow is from, for the trace from each pick to a later one; empty or absent for none. */
  sourceUser?: string;
}

/**
 * URL of the self-contained HTML map. With a `path` of at least one pick on
 * the map (an internet application is left out) the file also carries that
 * path and the hop-by-hop traces Plexus runs for it.
 * `engine` false leaves out the path tracer (the file is then much smaller
 * and shows only those traces).
 */
export function topologyExportUrl(
  groupId: number | null,
  download = false,
  path?: TopologyExportPath | null,
  engine = true,
): string {
  const params = new URLSearchParams();
  if (groupId != null) params.set("group_id", String(groupId));
  if (download) params.set("download", "1");
  if (!engine) params.set("engine", "0");
  // A typed IP can be traced to a fabric boundary without a map owner.
  const picks = (path?.picks ?? []).flatMap(({ key, node, label, subnet, address, app }) =>
    app || (node === undefined && !address) ? [] : [{ key, node, label, subnet, address }],
  );
  if (path && picks.length) {
    const sourceUser = path.sourceUser?.trim();
    params.set("path", JSON.stringify({ traffic: path.traffic, ...(sourceUser ? { source_user: sourceUser } : {}), picks }));
  }
  const query = params.toString();
  return `/api/topology/export.html${query ? `?${query}` : ""}`;
}

export function useMerakiNodeDetails(
  orgRef: number | null,
  nodeId: string | null,
) {
  return useQuery({
    queryKey: ["meraki", "node", orgRef, nodeId],
    queryFn: ({ signal }) =>
      apiRequest<MerakiNodeDetails>(
        `/sources/nodes?org_ref=${orgRef}&node_id=${encodeURIComponent(nodeId ?? "")}`,
        { signal },
      ),
    enabled: orgRef != null && nodeId != null,
  });
}

export function useMerakiSubnets(enabled: boolean) {
  return useQuery({
    queryKey: ["meraki", "subnets"],
    queryFn: ({ signal }) => apiRequest<{ subnets: MerakiSubnet[] }>("/sources/subnets", { signal }),
    enabled,
  });
}

export type ReachabilityStatus =
  "ok" | "blocked" | "partial" | "unknown" | "info";

/**
 * What Path Mode traces: two subnets or addresses, or a subnet or address and
 * an internet application or domain, and the traffic between them.
 */
export interface PathTraceQuery {
  source: string;
  /** Absent when `destination_app` is set. */
  destination?: string;
  /** An internet application name or a domain (1-128 characters) in place of `destination` and `destination_node`. */
  destination_app?: string;
  /** Graph node ids of the devices that own the ends, when the page knows them. */
  source_node?: number | string;
  destination_node?: number | string;
  /** tcp / udp / icmp; empty asks about any traffic. */
  protocol: string;
  port?: number;
  /** The user the flow is from (a name or an email, up to 128 characters): rules that name users or user groups are decided for that user. */
  source_user?: string;
  /** Trace with the route tables, backups and collections kept from this past time (ISO 8601). */
  as_of?: string;
}

/** `unreachable`: no route carries the flow or the link it needs is down, rather than a rule denying it. */
export type PathVerdict =
  "allowed" | "blocked" | "unreachable" | "partial" | "unknown";

/** What a step of a hop looked at. */
export type PathItemStage =
  "policy" | "acl" | "security_group" | "nat" | "route" | "link" | "note";

/**
 * Which ports of the traffic asked about a rule set, a direction or the whole
 * trace lets through: per protocol (tcp, udp, icmp; only those asked about),
 * the ports it allows for every address asked about (`allowed`), the ports it
 * allows for only some of them (`partial`) and the ports it cannot decide
 * (`unknown`); ports listed nowhere are denied. Ports are `80, 443, 8000-8080`,
 * `any` for every port; icmp has no ports and is `any` or absent. `text` says
 * the same in one line: `allowed tcp 80, 443 · udp 53 · icmp; in part tcp
 * 8000-8080; not decided udp 1-1023`.
 */
export interface PathPorts {
  allowed: Partial<Record<string, string>>;
  partial: Partial<Record<string, string>>;
  unknown: Partial<Record<string, string>>;
  text: string;
}

/**
 * A cloud filter rule that matches the traced source and destination but is
 * not the one the item's text names. `applies`: how much of the traced
 * protocol and ports it covers; `other_traffic` is none of it.
 */
export interface PathItemRule {
  rule: string;
  action: string;
  applies: "all" | "part" | "other_traffic";
  note?: string;
}

/** One policy, ACL, security group, NAT rule, route lookup or link a flow hits at a hop. */
export interface PathItem {
  stage: PathItemStage;
  status: ReachabilityStatus;
  /** The rule set, table, NAT rule or route source. */
  where: string;
  text: string;
  /** Index of the matching rule, when one did. */
  rule?: number | null;
  /** The ports the rule set lets through, on the item that states its decision. */
  ports?: PathPorts;
  /** The other rules that match both ends (AWS, Azure and GCP filter steps); absent when none. */
  rules?: PathItemRule[];
}

/** One device (or the Internet) the flow passes, with what it applies, in order. */
export interface PathHop {
  /** Graph node id; null for the Internet pseudo hop. */
  node: number | string | null;
  /** Graph edge taken into this hop; null for the first. */
  edge: number | string | null;
  label: string;
  site: string;
  /** meraki | fmc | panorama | cato | appgate | opnsense | aws | azure | gcp | inventory | internet | unknown */
  provider: string;
  /** Ingress interface or subnet, "" when none. */
  in: string;
  /** Egress, "" when delivered here. */
  out: string;
  /** Worst of the items: blocked > unknown > partial > ok; info is ignored. */
  status: ReachabilityStatus;
  items: PathItem[];
  /** Firewall log evidence of an OPNsense firewall with logs in the window; absent otherwise. */
  log_evidence?: PathLogEvidence;
  /** The interfaces the flow crosses on an inventory device, with their latest rates; absent on other hops. */
  interfaces?: PathInterface[];
}

/**
 * The state of one interface of a hop, from its last two counter reads; a
 * value they do not give is null, and `measured` is false when none is given.
 */
export interface PathInterface {
  direction: "in" | "out";
  name: string;
  measured: boolean;
  /** The busier direction, in percent of the interface's bandwidth. */
  utilization_pct: number | null;
  in_bps: number | null;
  out_bps: number | null;
  speed_mbps: number | null;
  in_errors_per_sec: number | null;
  out_errors_per_sec: number | null;
  in_drops_per_sec: number | null;
  out_drops_per_sec: number | null;
  polled_at: string | null;
}

/** An equal-cost path other than the one a direction shows. */
export interface PathAlternative {
  /** The route it takes where the paths part: `core-sw1 via 10.0.2.2`. */
  label: string;
  verdict: PathVerdict;
  summary: string;
  hops: PathHop[];
}

/** The request or the replies of a traced flow. */
export interface PathDirection {
  verdict: PathVerdict;
  summary: string;
  hops: PathHop[];
  /** The ports every item of the direction lets through; null when it was not traced. */
  ports?: PathPorts | null;
  /** The other equal-cost paths; absent when there is one path. */
  paths?: PathAlternative[];
}

export interface PathAsymmetry {
  status: "no" | "yes" | "unknown";
  text: string;
}

export interface PathEnd {
  address: string;
  node: number | string | null;
  label: string;
  site: string;
  /** Where it is plugged in; absent for a network, an internet address, or without the MAC tracking feature. */
  access?: PathAccess;
  /** The virtual machine the end is and the host it runs on; absent for any other end. */
  virtual_machine?: PathVirtualMachine;
  /**
   * The ports the collected service at the destination takes ("tcp/5439"), as
   * the Traffic box takes them; only when any traffic was asked about and at
   * least one is known.
   */
  service_ports?: string[];
}

/** A virtual machine at an end of a trace, with its host; `text` says it in a sentence. */
export interface PathVirtualMachine {
  name: string;
  state: string;
  host: string;
  /** The host's map node: an inventory host id, or the host's own node id. */
  host_node: number | string;
  /** 'vsphere' or 'hyperv'. */
  provider: string;
  source: string;
  addresses: string[];
  text: string;
}

/** The switch and port an address was last seen on; `text` says it, or why it is not known. */
export interface PathAccess {
  mac_address: string;
  host_id: number | null;
  hostname: string;
  port_name: string;
  vlan: number;
  last_seen: string | null;
  text: string;
}

/** The internet application or domain a trace ran to, as the server resolved it. */
export interface PathDestinationApp {
  name: string;
  domain: string | null;
  /** The address the trace used; null when none was found (traced to an internet address not known). */
  address: string | null;
  categories: string[];
}

/** What a typed name or URL resolved to, and the collected cloud resources that own the traced address. */
export interface PathLookup {
  name: string;
  addresses: string[];
  canonical_name: string | null;
  /** The address traced; null when the name could not be looked up. */
  address: string | null;
  /** Every collected resource holding the address; more than one can. */
  owners: {
    provider: string;
    kind: string;
    name: string;
    network: string;
    /** "subscription", "account" or "project". */
    account_term: string;
    account: string;
    account_id: string;
  }[];
  /** When `owners` is empty: why nothing is named; may be empty. */
  note: string;
  /** The collected Azure DNS records that set the name; null when none were read. */
  dns?: {
    /** In the order followed: a CNAME's target comes after it. */
    records: {
      name: string;
      record: string;
      type: string;
      values: string[];
      /** An alias record: `values` name the Azure resource it points at. */
      alias: boolean;
      zone: string;
      private: boolean;
      subscription: string;
      subscription_id: string;
    }[];
    /** Records that point elsewhere than the lookup did. */
    warnings: string[];
    /** Names no collected zone holds. */
    notes: string[];
  } | null;
}

/** A flow traced hop by hop across every device on the map (`GET /api/topology/path`). */
export interface PathTrace {
  /** False when neither end could be placed; `summary` says why. */
  applies: boolean;
  /** "tcp/443", or "any traffic" when nothing was asked. */
  traffic: string;
  source?: PathEnd;
  destination?: PathEnd;
  verdict: PathVerdict;
  summary: string;
  /** The ports allowed end to end: the request's and the replies' combined; null without a trace. */
  ports?: PathPorts | null;
  asymmetric?: PathAsymmetry;
  request?: PathDirection;
  reply?: PathDirection;
  notes?: string[];
  /** Only when the query asked for `destination_app` and it is not a server's name (a collected service's, or a private address). */
  destination_app?: PathDestinationApp | null;
  /** In place of `destination_app` for a server's name: the address it gave. */
  destination_name?: { name: string; address: string } | null;
  /** Only when a typed name or URL was looked up. */
  lookup?: PathLookup;
  /** The user the request was traced for: the text the query asked about (`source_user`), else the connected user whose address is the source. */
  source_user?: string;
  /** Set when `source_user` was not asked about but taken from the source address: a connected user's own. */
  source_user_from?: "connection";
  /** The past time it was traced as of; only when the query named one. */
  as_of?: string;
}

/** The query string of `GET /api/topology/path`. */
export function pathTraceSearch(query: PathTraceQuery): string {
  const values: Record<string, string | number | undefined> = {
    source: query.source,
    destination: query.destination,
    destination_app: query.destination_app,
    source_node: query.source_node,
    destination_node: query.destination_node,
    protocol: query.protocol,
    port: query.port,
    source_user: query.source_user?.trim(),
    as_of: query.as_of,
  };
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  return params.toString();
}

export function usePathTrace(query: PathTraceQuery | null) {
  const search = query ? pathTraceSearch(query) : "";
  return useQuery({
    queryKey: ["topology", "path", search],
    queryFn: ({ signal }) => apiRequest<PathTrace>(`/topology/path?${search}`, { signal }),
    enabled: query != null,
    staleTime: 60_000,
  });
}

/** An internet application, category or domain offered for a typed Path Mode destination. */
export interface PathAppSuggestion {
  name: string;
  kind: "application" | "category" | "domain";
  /** Where the name comes from (a vendor's application catalogue, a built-in list). */
  source: string;
}

/**
 * Internet applications, categories and domains matching `query`
 * (`GET /api/topology/path/apps`); off for an empty query. A query superseded
 * by the next keystroke is cancelled.
 */
export function usePathAppSuggestions(query: string, limit = 8) {
  const q = query.trim();
  return useQuery({
    queryKey: ["topology", "path", "apps", q, limit],
    queryFn: ({ signal }) =>
      apiRequest<{ items: PathAppSuggestion[] }>(
        `/topology/path/apps?q=${encodeURIComponent(q)}&limit=${limit}`,
        { signal },
      ),
    enabled: q.length > 0,
    staleTime: 300_000,
  });
}

/** A remote access user a trace can be asked about by name, connected now or not. */
export interface PathUserSuggestion {
  name: string;
  email: string;
  device: string;
  /** Only a connected user has an address of its own to trace from. */
  connected: boolean;
  /** The VPN address of a connected user; "" when not connected or not collected. */
  address: string;
  /** ISO time the source last saw the user; "" when it does not say. */
  last_seen: string;
  org_ref: number;
  /** Name of the source that knows the user. */
  org_name: string;
  provider: string;
}

/**
 * The lookup of `GET /api/topology/path/users`: the users whose name, email or
 * device holds `query`; off for fewer than two characters. Exported for a
 * caller that must have the answer for exactly one text before it goes on.
 */
export function pathUserSuggestionsQuery(query: string, limit = 8) {
  const q = query.trim();
  return queryOptions({
    queryKey: ["topology", "path", "users", q, limit],
    queryFn: ({ signal }) =>
      apiRequest<{ items: PathUserSuggestion[] }>(
        `/topology/path/users?q=${encodeURIComponent(q)}&limit=${limit}`,
        { signal },
      ),
    enabled: q.length >= 2,
    // Users connect and disconnect, so an answer is not kept for long.
    staleTime: 30_000,
  });
}

export function usePathUserSuggestions(query: string, limit = 8) {
  return useQuery(pathUserSuggestionsQuery(query, limit));
}

/**
 * A reachability sweep (`GET /api/topology/reachability`): one destination
 * traced from every source network the filters keep ("one" mode), or, with no
 * destination, every kept source traced to every destination network the
 * `to_*` filters keep ("matrix" mode). List filters are comma-separated;
 * empty means no restriction (kinds: the server's default).
 */
export interface ReachabilityQuery {
  /**
   * One typed source (an IP address or network) in place of the source
   * filters, which must then be absent; empty or absent: the filters pick the
   * sources.
   */
  source?: string;
  /** Graph node id of the device that owns the typed source, when known. */
  source_node?: number | string;
  /** The snapshot node of a picked source subnet, resolved by the server. */
  source_org_ref?: number;
  source_node_id?: string;
  /** Empty or absent: matrix mode, the `to_*` filters pick the destinations. */
  destination?: string;
  /** Graph node id of the device that owns the destination, when known (one mode only). */
  destination_node?: number | string;
  /** The snapshot node of a picked destination subnet, resolved by the server. */
  destination_org_ref?: number;
  destination_node_id?: string;
  /** tcp / udp / icmp; empty asks about any traffic. */
  protocol: string;
  port?: number;
  /** Source ids (org_ref), comma-separated. */
  sources?: string;
  providers?: string;
  kinds?: string;
  /** VLAN ids and ranges: `100, 110-120`. */
  vlans?: string;
  /** Terms matched on the network name; `/.../` is a regular expression. */
  name?: string;
  exclude?: string;
  sites?: string;
  /** CIDRs the source network must be inside. */
  within?: string;
  /** CIDRs the source network must overlap (inside, equal or wider). */
  overlaps?: string;
  /** `1` advertised into the VPN, `0` not; empty for either. */
  in_vpn?: string;
  /** Matrix mode: the destination networks, with the same syntax as the source filters. */
  to_sources?: string;
  to_providers?: string;
  to_kinds?: string;
  to_vlans?: string;
  to_name?: string;
  to_exclude?: string;
  to_sites?: string;
  to_within?: string;
  to_overlaps?: string;
  to_in_vpn?: string;
  /** File downloads only: keep the rows of this verdict. */
  verdict?: PathVerdict;
  /**
   * The user every request is traced as (a name or an email, up to 128
   * characters), as for `GET /api/topology/path`; absent or empty for none.
   */
  source_user?: string;
  /**
   * `1`: list the networks the source filters keep without tracing them
   * ("list" mode); only the source filters are read then.
   */
  list?: string;
}

/**
 * One network a sweep starts from: a row of "list" mode, and the network
 * fields of every traced row. A typed source's row has no snapshot network:
 * `org_ref` null, empty names, `cidr` as typed, and `site_name` /
 * `node_label` of the node the trace started at.
 */
export interface NetworkRow {
  org_ref: number | null;
  org_name: string;
  provider: string;
  site_id: string;
  site_name: string;
  node_id: string;
  /** Graph node the trace started at, to trace the row again. */
  source_node: number | string | null;
  node_label: string;
  kind: string;
  vlan: number | null;
  cidr: string;
  name: string;
  in_vpn: boolean | null;
}

/** One source network of a sweep and the verdict of its trace. */
export interface ReachabilityRow extends NetworkRow {
  verdict: PathVerdict;
  summary: string;
  traffic: string;
  /** Label of the hop whose item decided the verdict; empty when allowed. */
  decided_at: string;
  /** `<where>: <text>` of the deciding item. */
  decided_by: string;
  ports?: PathPorts | null;
  /** How the trace placed its ends and next hops when collected data alone did
   *  not: an end placed only because it was picked, a next hop matched by its
   *  address only. Empty when there is nothing to say. */
  notes?: string[];
  /** The destination network (matrix mode); in one mode the destination as typed. */
  dst_cidr: string;
  dst_name: string;
  dst_site_name: string;
  dst_org_ref: number | null;
  dst_org_name: string;
  dst_provider: string;
  dst_node_id: string;
  dst_node_label: string;
  dst_kind: string;
  dst_vlan: number | null;
  dst_in_vpn: boolean | null;
  /** Graph node the trace ended at, to trace the row again. */
  destination_node: number | string | null;
}

interface ReachabilityReportBase {
  /** The typed source, placed on the map; null when the filters picked the sources. */
  source: (Partial<PathEnd> & { address: string }) | null;
  /** The destination of a one-mode sweep; null in matrix mode. */
  destination: (Partial<PathEnd> & { address: string }) | null;
  traffic: string;
  /** The user every request was traced as; only when the query named one (`source_user`). */
  source_user?: string;
  generated_at: string;
  filters: Record<string, unknown>;
  /** The destination filters of a matrix sweep; null in one mode. */
  to_filters: Record<string, unknown> | null;
  source_count: number;
  destination_count: number;
  /** Traces run: source networks in one mode, source→destination pairs in matrix mode; rows in list mode. */
  candidates: number;
  limit: number;
  /** Rows per verdict; all zero in list mode. */
  counts: Record<PathVerdict, number>;
  /** What the traces say of the user: that an account does not have them. */
  notes?: string[];
}

/** A sweep that traced its networks: one destination, or many (matrix). */
export interface ReachabilityTraceReport extends ReachabilityReportBase {
  mode: "one" | "matrix";
  rows: ReachabilityRow[];
}

/** The networks the source filters keep, not traced (`list=1`). */
export interface NetworkListReport extends ReachabilityReportBase {
  mode: "list";
  rows: NetworkRow[];
}

export type ReachabilityReport = ReachabilityTraceReport | NetworkListReport;

/** The query string of `GET /api/topology/reachability`. */
export function reachabilitySearch(query: ReachabilityQuery): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (text !== "") params.set(key, text);
  }
  return params.toString();
}

export type ReachabilityFileFormat = "xlsx" | "csv";

/**
 * URL of the file download of a sweep with the same filters: a spreadsheet
 * whose columns fit their text, or CSV. With `verdict`, only that verdict's
 * rows.
 */
export function reachabilityFileUrl(
  query: ReachabilityQuery,
  format: ReachabilityFileFormat = "xlsx",
  verdict?: PathVerdict | null,
): string {
  const search = reachabilitySearch({
    ...query,
    verdict: verdict ?? undefined,
  });
  return `/api/topology/reachability?${search}${search ? "&" : ""}format=${format}`;
}

export function useReachability(query: ReachabilityQuery | null) {
  const search = query ? reachabilitySearch(query) : "";
  return useQuery({
    queryKey: ["topology", "reachability", search],
    queryFn: ({ signal }) =>
      apiRequest<ReachabilityReport>(`/topology/reachability?${search}`, { signal }),
    enabled: query != null,
    staleTime: 60_000,
    // A refused sweep (too many networks, a bad filter) will not pass on a retry.
    retry: false,
  });
}

/**
 * An address summary (`POST /api/topology/summarize`): the fewest routes that
 * cover `addresses`, each checked against the collected networks the source
 * filters keep (the sweep's filters, same syntax).
 */
export interface SummarizeRequest {
  /** IP addresses and networks, one per line or comma-, semicolon- or space-separated. */
  addresses: string;
  /** Roll every address up to this prefix length first; null: exact. */
  prefix: number | null;
  /** At most this many routes of each IP version; null: no limit. */
  max_routes: number | null;
  sources?: string;
  providers?: string;
  kinds?: string;
  vlans?: string;
  name?: string;
  exclude?: string;
  sites?: string;
  within?: string;
  overlaps?: string;
  in_vpn?: string;
}

/** How a collected network that overlaps a route lies against it. */
export type SummarizeRelation = "equal" | "inside" | "contains" | "overlaps";

/** A collected network a route overlaps: its network fields and its relation to the route. */
export interface SummarizeOverlap extends NetworkRow {
  relation: SummarizeRelation;
}

export interface SummarizeRoute {
  cidr: string;
  version: 4 | 6;
  prefixlen: number;
  /** The size of the route. */
  addresses: number;
  /** The distinct inputs the route covers, sorted. */
  inputs: string[];
  input_count: number;
  /** The addresses the inputs hold. */
  input_addresses: number;
  overlaps: SummarizeOverlap[];
}

export interface SummarizeReport {
  generated_at: string;
  input_count: number;
  unique_count: number;
  prefix: number | null;
  max_routes: number | null;
  filters: Record<string, unknown>;
  route_count: number;
  routes: SummarizeRoute[];
  /** The routes, one per line, ready to copy. */
  text: string;
  /** Inputs no route covers: always empty, every input is covered. */
  uncovered: string[];
}

export function useSummarize() {
  return useMutation({
    mutationFn: (body: SummarizeRequest) =>
      apiRequest<SummarizeReport>("/topology/summarize", {
        method: "POST",
        body,
      }),
  });
}

export function useTopologyDeepSearch(query: string) {
  const q = query.trim();
  return useQuery({
    queryKey: ["topology", "deep-search", q],
    queryFn: ({ signal }) =>
      apiRequest<{ results: TopologyDeepSearchHit[]; truncated: boolean }>(
        `/topology/search/deep?q=${encodeURIComponent(q)}`,
        { signal },
      ),
    enabled: q.length >= 2,
  });
}

export function useMerakiOrgs() {
  return useQuery({
    queryKey: ["meraki", "orgs"],
    queryFn: ({ signal }) =>
      apiRequest<{
        orgs: MerakiOrg[];
        default_options: MerakiBuildOptions;
        cato_default_options: CatoBuildOptions;
        fmc_default_options: FmcBuildOptions;
        panorama_default_options: PanoramaBuildOptions;
        appgate_default_options: AppgateBuildOptions;
        opnsense_default_options: OpnsenseBuildOptions;
        vsphere_default_options: VsphereBuildOptions;
        bigip_default_options: BigIpBuildOptions;
        cisco_sdwan_default_options: CertificateLoginOptions;
        cisco_aci_default_options: CertificateLoginOptions;
      }>("/sources", { signal }),
    // Keeps the "Building" badge honest for builds this tab isn't tracking
    // (started in another tab, or before a page reload).
    refetchInterval: (query) =>
      query.state.data?.orgs.some((o) => o.building) ? 4000 : false,
  });
}

/**
 * 'neighbors' is CDP / LLDP discovery of the inventory over SNMP; 'inventory'
 * reads inventory devices over SSH (route table, running configuration, VLANs,
 * ports, neighbors, MAC table); the rest are integrations.
 */
export type TopologySourceType =
  "neighbors" | "inventory" | CloudProvider | CloudAccountProvider;

/** One thing that feeds the topology map, with its last collection. */
export interface TopologySource {
  key: string;
  type: TopologySourceType;
  /** Organization id (Meraki, Cato) or Cloud Visibility account id (AWS, Azure, GCP). */
  id: number | null;
  name: string;
  status: "never" | "success" | "partial" | "failed" | string;
  last_collected_at: string | null;
  message: string;
  /** What the last collection found, e.g. "12 sites, 80 devices". */
  detail: string;
  warning_count: number;
  /** The snapshot on the map (Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate SDP, OPNsense), whose warnings can be listed. */
  snapshot_id?: number | null;
  collecting: boolean;
  /**
   * How far the running collection is; null when `collecting` is false (and
   * always for the neighbors source, which has its own progress dialog). An
   * organization source reports its build job's progress, the inventory source
   * its hosts, an AWS / Azure / GCP account its discovery. Older servers omit it.
   */
  progress?: CollectionProgress | null;
  can_collect: boolean;
  /** False for an AWS, Azure or GCP account switched off in Cloud Visibility. */
  enabled: boolean;
  demo: boolean;
  /** Inventory source only: a Plexus service credential is configured. */
  service_credential?: boolean;
  /** Inventory source only: the service credential Settings names, the collection's default. */
  service_credential_id?: number | null;
  /** Organization sources only: collected by the scheduler. */
  auto_collect?: boolean;
  /** Organization sources only: the entry's own interval; 0 uses the global one. */
  collect_interval_seconds?: number;
  /** Organization sources only: when the scheduler collects it next; null when it never will. */
  next_collection_at?: string | null;
}

export function useTopologySources(
  enabled = true,
  /** Refetch this often (ms) when no collection runs; the Dashboard's auto-refresh. */
  refreshMs: number | false = false,
) {
  return useQuery({
    queryKey: ["meraki", "sources"],
    queryFn: ({ signal }) =>
      apiRequest<{ sources: TopologySource[] }>("/topology/sources", { signal }),
    enabled,
    // Collections are background jobs with no push channel; poll at the build
    // job's cadence while one runs so the progress bars move.
    refetchInterval: (query) =>
      query.state.data?.sources.some((s) => s.collecting) ? 1500 : refreshMs,
  });
}

/** The collection schedule of the organization sources (administrators only). */
export function useSourceSchedule(enabled: boolean) {
  return useQuery({
    queryKey: ["meraki", "schedule"],
    queryFn: ({ signal }) => apiRequest<SourceSchedule>("/sources/schedule", { signal }),
    enabled,
  });
}

export function useUpdateSourceSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Partial<SourceScheduleConfig>) =>
      apiRequest<SourceSchedule>("/sources/schedule", { method: "PUT", body }),
    // Every entry's next collection moves with the schedule.
    onSuccess: () => qc.invalidateQueries({ queryKey: ["meraki"] }),
  });
}

export function useMerakiSnapshots() {
  return useQuery({
    queryKey: ["meraki", "snapshots"],
    queryFn: ({ signal }) =>
      apiRequest<{ snapshots: MerakiSnapshot[] }>("/sources/snapshots", { signal }),
  });
}

export interface AciConfigVersion {
  id: number;
  captured_at: string;
  checked_at: string;
  object_count: number;
}

export interface AciConfigObject {
  dn: string;
  tenant: string | null;
  class: string;
  change: "added" | "removed" | "modified" | null;
  before: Record<string, string> | null;
  after: Record<string, string> | null;
  audit: { user: string; created: string }[];
}

export function useAciConfigVersions(orgRef: number) {
  return useQuery({
    queryKey: ["meraki", "aci-config", orgRef],
    queryFn: ({ signal }) =>
      apiRequest<{ versions: AciConfigVersion[] }>(`/sources/${orgRef}/config-versions`, { signal }),
    gcTime: 0,
  });
}

export function useAciConfigObjects(
  orgRef: number, version: number, compareTo: number, q: string, offset: number, limit: number,
) {
  const params = new URLSearchParams({ q, offset: String(offset), limit: String(limit) });
  if (compareTo) params.set("compare_to", String(compareTo));
  return useQuery({
    queryKey: ["meraki", "aci-config", orgRef, version, compareTo, q, offset, limit],
    queryFn: ({ signal }) =>
      apiRequest<{ objects: AciConfigObject[]; total: number }>(
        `/sources/${orgRef}/config-versions/${version}?${params}`, { signal },
      ),
    gcTime: 0,
  });
}

/** An API call a collection could not make (refused, not licensed, timed out...). */
export interface CollectionWarning {
  scope: string;
  /** The API path or query that failed. */
  path: string;
  status: number | null;
  message: string;
}

export function useSnapshotWarnings(snapshotId: number | null) {
  return useQuery({
    queryKey: ["meraki", "snapshot-warnings", snapshotId],
    queryFn: ({ signal }) =>
      apiRequest<{ snapshot_id: number; warnings: CollectionWarning[] }>(
        `/sources/snapshots/${snapshotId}/warnings`,
        { signal },
      ),
    enabled: snapshotId != null,
  });
}

export function useMerakiBuildJob(jobId: string | null) {
  return useQuery({
    queryKey: ["meraki", "build", jobId],
    queryFn: ({ signal }) => apiRequest<MerakiBuildJob>(`/sources/builds/${jobId}`, { signal }),
    enabled: jobId != null,
    // A build is a background job with no push channel; poll until it settles
    // (or the job record is gone, which surfaces as an error).
    refetchInterval: (query) => {
      if (query.state.status === "error") return false;
      return !query.state.data || query.state.data.status === "running"
        ? 1500
        : false;
    },
    retry: false,
  });
}

// Meraki data is merged into the topology graph server-side, so anything
// that changes it also invalidates the graph (and its deep-search results).
function invalidateMeraki(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ["meraki"] });
  qc.invalidateQueries({ queryKey: ["topology"] });
  // Meraki clients are part of the MAC tracking search.
  qc.invalidateQueries({ queryKey: ["mac-tracking"] });
}

export function useCreateMerakiOrg() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: MerakiOrgInput) =>
      apiRequest<{ org: MerakiOrg }>("/sources", { method: "POST", body }),
    onSuccess: () => invalidateMeraki(qc),
  });
}

export function useUpdateMerakiOrg() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: Partial<MerakiOrgInput> }) =>
      apiRequest<{ org: MerakiOrg }>(`/sources/${id}`, { method: "PUT", body }),
    onSuccess: ({ org }) => {
      // Never show an inactive picker from the previous fabric account
      // while the new list is loading.
      if (isFabricProvider(org.provider)) {
        qc.removeQueries({ queryKey: ["meraki", "importable-devices", org.id], type: "inactive" });
      }
      if (org.provider === "cisco_aci") {
        void qc.resetQueries({ queryKey: ["meraki", "aci-config", org.id] });
        // Combined summaries can also contain devices from the previous login.
        // Reset rather than showing cached records during the next refetch.
        void qc.resetQueries({
          predicate: ({ queryKey: [key, provider, ref] }) =>
            (key === "topology-availability-summary" || key === "topology-entity-detail" ||
              key === "topology-availability-transitions" || key === "topology-availability-outages") &&
            (provider == null || provider === org.provider) && (ref == null || ref === org.id),
        });
      }
      invalidateMeraki(qc);
    },
  });
}

export function useDeleteMerakiOrg() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<void>(`/sources/${id}`, { method: "DELETE" }),
    onSuccess: () => invalidateMeraki(qc),
  });
}

export function useValidateMerakiOrg() {
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<MerakiValidateResult>(`/sources/${id}/validate`, {
        method: "POST",
      }),
  });
}

// A started collection flips its source to "collecting".
function invalidateCollecting(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ["meraki", "orgs"] });
  qc.invalidateQueries({ queryKey: ["meraki", "sources"] });
}

export function useStartMerakiBuild() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ job_id: string }>(`/sources/${id}/build`, {
        method: "POST",
      }),
    onSuccess: () => invalidateCollecting(qc),
  });
}

/** What `POST /api/topology/inventory/collect` reads; every field is optional. */
export interface InventoryCollectRequest {
  /** One inventory group's direct hosts; null or absent: every host. */
  group_id?: number | null;
  host_ids?: number[];
  /** A saved credential; null or absent: the Plexus service credential. */
  credential_id?: number | null;
}

/** Starts an inventory collection (inventory devices read over SSH), tracked as a build job. */
export function useStartInventoryCollection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: InventoryCollectRequest) =>
      apiRequest<{ job_id: string; status: string }>(
        "/topology/inventory/collect",
        { method: "POST", body },
      ),
    onSuccess: () => invalidateCollecting(qc),
  });
}

export function useBuildMerakiSample() {
  const qc = useQueryClient();
  return useMutation({
    // 'aws' / 'azure' / 'gcp' load a demo account, which lives under Cloud Visibility.
    mutationFn: (provider: CloudProvider | CloudAccountProvider) =>
      apiRequest<MerakiBuildResult & { org_ref: number }>(
        `/sources/sample${provider === "meraki" ? "" : `?provider=${provider}`}`,
        { method: "POST" },
      ),
    onSuccess: () => {
      invalidateMeraki(qc);
      qc.invalidateQueries({ queryKey: ["cloud-accounts"] });
      qc.invalidateQueries({ queryKey: ["cloud-topology"] });
    },
  });
}

export function useDeleteMerakiSnapshot() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<void>(`/sources/snapshots/${id}`, { method: "DELETE" }),
    onSuccess: () => invalidateMeraki(qc),
  });
}
