import {
  isCloudAccountProvider,
  isFabricProvider,
  type AppgateBuildOptions,
  type CatoBuildOptions,
  type DetailSection,
  type FmcBuildOptions,
  type InventoryCollectionResult,
  type MerakiBuildJob,
  type MerakiBuildOptions,
  type MerakiNodeDetails,
  type OpnsenseBuildOptions,
  type PanoramaBuildOptions,
  type TopologySource,
  type VsphereBuildOptions,
} from "@/api/meraki";
import { formatBackendDateTime, parseBackendDate } from "@/lib/datetime";

export const DEFAULT_BASE_URL = "https://api.meraki.com/api/v1";

export const FALLBACK_OPTIONS: MerakiBuildOptions = {
  network_tags: [],
  network_name_contains: "",
  include_lldp_cdp: true,
  include_switch_ports: true,
  include_port_statuses: false,
  include_switch_routing: true,
  include_firewall: true,
  include_wireless: true,
  include_clients: true,
  include_uplink_metrics: true,
  include_vpn_stats: true,
  include_dhcp_subnets: true,
  inventory_enrich: true,
  ssh_enrich: false,
  max_concurrency: 5,
  requests_per_second: 8,
};

export const CATO_BASE_URL = "https://api.catonetworks.com/api/v1/graphql2";

export const FALLBACK_CATO_OPTIONS: CatoBuildOptions = {
  site_name_contains: "",
  include_users: true,
  include_ranges: true,
  include_firewall: true,
  include_policies: true,
  include_site_config: true,
  include_client_reports: true,
  include_link_metrics: true,
  inventory_enrich: true,
  default_user_range: "",
};

type CatoToggleKey = {
  [K in keyof CatoBuildOptions]: CatoBuildOptions[K] extends boolean
    ? K
    : never;
}[keyof CatoBuildOptions];

export const CATO_OPTION_TOGGLES: {
  key: CatoToggleKey;
  label: string;
  hint: string;
}[] = [
  {
    key: "include_users",
    label: "Remote users",
    hint: "Users connected with the Cato Client when the collection runs, one node each next to their PoP: name, email, device, VPN IP, public IP, ISP, location and recent connections.",
  },
  {
    key: "include_ranges",
    label: "Network ranges (subnets)",
    hint: "The ranges behind every site, for search and for picking path endpoints by subnet, and the BGP peers of each site, so path tracing knows where routes may be learned.",
  },
  {
    key: "include_firewall",
    label: "Firewall rules",
    hint: "The WAN and Internet firewall rules, which path tracing applies at the Cato Cloud.",
  },
  {
    key: "include_policies",
    label: "All other policies",
    hint: "Every other Cato policy (WAN network, Socket LAN and bypass, TLS inspection, application control, client connectivity, IP allocation, private access, always-on and the rest), listed in the details of the Cato Cloud, the sites and the users they name, but not applied in path tracing; with the groups, users groups, containers and custom applications rules name, so group members can be resolved.",
  },
  {
    key: "include_site_config",
    label: "Site and network configuration",
    hint: "Per-site settings (network ranges with DHCP, static and known hosts, Socket configuration, location, backhauling, Wi-Fi SSIDs, DNS override) and the account's DHCP and DNS configuration. Eight queries per site at about one a second; only the first 250 sites are read.",
  },
  {
    key: "include_client_reports",
    label: "Client connection reports",
    hint: "The latest Client Connectivity Policy event of each remote user's device in the last 7 days, from Cato's events: the Split Tunnel configuration (Disabled, Admin Defined, User Defined), Office Mode and Managed Networks the Cato Client reported applying. Settles a Split Tunnel rule whose source network (any managed or unmanaged network) the configuration cannot decide. Read with the remote users; the API key needs the View permission for events.",
  },
  {
    key: "include_link_metrics",
    label: "Link RTT, jitter, loss and traffic",
    hint: "Each Socket WAN link's round trip time to the Cato Cloud, jitter, packet loss and traffic, and each IPsec site tunnel's traffic, in five-minute buckets since the last collection (up to 6 hours), from Cato's accountMetrics: one query per 50 sites. Stored for the link or tunnel in Monitoring > Availability & SLA > Integrations, where SLA targets evaluate them.",
  },
  {
    key: "inventory_enrich",
    label: "Correlate with Plexus inventory",
    hint: "Attach SNMP/SSH data Plexus already holds for a Socket that is also an inventory host.",
  },
];

export const FMC_URL_PLACEHOLDER = "https://fmc.example.com";

// Used until the server reports its own defaults (`fmc_default_options`).
export const FALLBACK_FMC_OPTIONS: FmcBuildOptions = {
  username: "",
  device_name_contains: "",
  include_all_devices: true,
  include_interfaces: true,
  include_routing: true,
  include_s2s_vpn: true,
  include_nat: true,
  include_access_policies: true,
  include_health: true,
  include_sessions: true,
  verify_tls: true,
  inventory_enrich: true,
};

// verify_tls is a checkbox of its own next to the login, not a kind of data.
type FmcToggleKey = Exclude<
  {
    [K in keyof FmcBuildOptions]: FmcBuildOptions[K] extends boolean ? K : never;
  }[keyof FmcBuildOptions],
  "verify_tls"
>;

export const FMC_OPTION_TOGGLES: {
  key: FmcToggleKey;
  label: string;
  hint: string;
}[] = [
  {
    key: "include_all_devices",
    label: "Every managed device",
    hint: "Draw every FTD the FMC manages. Off draws only the FTDs with a remote access VPN policy.",
  },
  {
    key: "include_interfaces",
    label: "Device interfaces",
    hint: "Every interface of each FTD (physical, sub-interfaces, EtherChannels, VLANs, VTIs, loopbacks...) and its connected subnets. A few API calls per device.",
  },
  {
    key: "include_routing",
    label: "Routing",
    hint: "Virtual routers, static routes, BGP, OSPF, EIGRP, policy-based routes and ECMP zones of each FTD.",
  },
  {
    key: "include_s2s_vpn",
    label: "Site-to-site VPN",
    hint: "Site-to-site VPN topologies with their endpoints, IKE and IPsec settings and tunnel status. Pre-shared keys are never read.",
  },
  {
    key: "include_nat",
    label: "NAT",
    hint: "The NAT policy of each FTD and its rules.",
  },
  {
    key: "include_access_policies",
    label: "Access control policies",
    hint: "Access control policies with their rules (the first 1000 per policy) and prefilter policies.",
  },
  {
    key: "include_health",
    label: "Health",
    hint: "Health alerts and the devices with changes waiting to be deployed.",
  },
  {
    key: "include_sessions",
    label: "Connected users",
    hint: "Users connected to the remote access VPN (AnyConnect / Secure Client) when the collection runs (FMC 7.3 or later): user, assigned IP, public IP, profile, client. One node per headend.",
  },
  {
    key: "inventory_enrich",
    label: "Correlate with Plexus inventory",
    hint: "Attach SNMP/SSH data Plexus already holds for an FTD that is also an inventory host.",
  },
];

export const PANORAMA_URL_PLACEHOLDER = "https://panorama.example.com";

// Used until the server reports its own defaults (`panorama_default_options`).
export const FALLBACK_PANORAMA_OPTIONS: PanoramaBuildOptions = {
  username: "",
  verify_tls: true,
  device_name_contains: "",
  include_interfaces: true,
  include_routing: true,
  include_security_policies: true,
  include_nat: true,
  include_vpn: true,
  include_global_protect: true,
  include_device_state: true,
  inventory_enrich: true,
};

// verify_tls is a checkbox of its own next to the login, not a kind of data.
type PanoramaToggleKey = Exclude<
  {
    [K in keyof PanoramaBuildOptions]: PanoramaBuildOptions[K] extends boolean
      ? K
      : never;
  }[keyof PanoramaBuildOptions],
  "verify_tls"
>;

export const PANORAMA_OPTION_TOGGLES: {
  key: PanoramaToggleKey;
  label: string;
  hint: string;
}[] = [
  {
    key: "include_interfaces",
    label: "Interfaces",
    hint: "Template and template stack network interfaces, zones and virtual routers",
  },
  {
    key: "include_routing",
    label: "Routing",
    hint: "Static routes, BGP and OSPF of each virtual router",
  },
  {
    key: "include_security_policies",
    label: "Security policies",
    hint: "Pre and post rulebases of the shared and device group hierarchy, with the default rules",
  },
  { key: "include_nat", label: "NAT", hint: "Pre and post NAT rulebases" },
  {
    key: "include_vpn",
    label: "Site-to-site VPN",
    hint: "IKE gateways and IPsec tunnels",
  },
  {
    key: "include_global_protect",
    label: "GlobalProtect",
    hint: "Gateways, address pools and the users connected right now",
  },
  {
    key: "include_device_state",
    label: "Device state",
    hint: "Read through Panorama from each connected firewall: interface addresses, routing table, BGP peers, tunnel state and HA state",
  },
  {
    key: "inventory_enrich",
    label: "Correlate with Plexus inventory",
    hint: "Attach SNMP/SSH data Plexus already holds for a firewall that is also an inventory host.",
  },
];

export const APPGATE_URL_PLACEHOLDER = "https://appgate.example.com:8443";

// Used until the server reports its own defaults (`appgate_default_options`).
export const FALLBACK_APPGATE_OPTIONS: AppgateBuildOptions = {
  username: "",
  verify_tls: true,
  site_name_contains: "",
  include_appliance_state: true,
  include_entitlements: true,
  include_users: true,
  include_session_details: true,
  inventory_enrich: true,
};

// verify_tls is a checkbox of its own next to the login, not a kind of data.
type AppgateToggleKey = Exclude<
  {
    [K in keyof AppgateBuildOptions]: AppgateBuildOptions[K] extends boolean
      ? K
      : never;
  }[keyof AppgateBuildOptions],
  "verify_tls"
>;

export const APPGATE_OPTION_TOGGLES: {
  key: AppgateToggleKey;
  label: string;
  hint: string;
}[] = [
  {
    key: "include_appliance_state",
    label: "Appliance health and sessions",
    hint: "Status, version, CPU, memory, disk and session counts of every Controller, Gateway, Portal, LogServer and Connector.",
  },
  {
    key: "include_entitlements",
    label: "Policies and entitlements",
    hint: "Policies, entitlements, conditions and ringfence rules, which path tracing applies at each Gateway.",
  },
  {
    key: "include_users",
    label: "Connected users",
    hint: "Users connected with the Appgate Client when the collection runs, one node each next to the Gateways they use.",
  },
  {
    key: "include_session_details",
    label: "Per-user access details",
    hint: "One query per connected user (the first 500): tunnel IP, Gateways, entitlements granted and firewall rules. Needs Connected users.",
  },
  {
    key: "inventory_enrich",
    label: "Correlate with Plexus inventory",
    hint: "Attach SNMP/SSH data Plexus already holds for an appliance that is also an inventory host.",
  },
];

export const OPNSENSE_URL_PLACEHOLDER = "https://fw1.example.com";

export const VSPHERE_URL_PLACEHOLDER = "https://vcenter.example.com";

// Used until the server reports its own defaults (`vsphere_default_options`).
export const FALLBACK_VSPHERE_OPTIONS: VsphereBuildOptions = {
  username: "",
  ca_pem: "",
};

// Used until the server reports its own defaults (`opnsense_default_options`).
export const FALLBACK_OPNSENSE_OPTIONS: OpnsenseBuildOptions = {
  verify_tls: true,
  include_gateways: true,
  include_vpn: true,
  include_ha: true,
  include_routes: true,
  include_firmware_audit: true,
  include_clients: true,
  include_rule_stats: true,
  include_health: true,
  include_alias_tables: true,
  include_certificates: true,
  include_ids_alerts: true,
  config_backup: true,
  inventory_enrich: true,
};

// verify_tls is a checkbox of its own next to the credentials, not a kind of data.
type OpnsenseToggleKey = Exclude<keyof OpnsenseBuildOptions, "verify_tls">;

export const OPNSENSE_OPTION_TOGGLES: {
  key: OpnsenseToggleKey;
  label: string;
  hint: string;
}[] = [
  {
    key: "include_gateways",
    label: "Gateways (status, loss, latency)",
    hint: "Every gateway with its monitor status, packet loss and round-trip time.",
  },
  {
    key: "include_vpn",
    label: "VPN tunnels (IPsec, WireGuard, OpenVPN)",
    hint: "IPsec phase 1 and phase 2, WireGuard peers and OpenVPN instances with their state. Keys are never read.",
  },
  {
    key: "include_ha",
    label: "High availability (CARP)",
    hint: "CARP virtual IPs with their state (master, backup), maintenance mode and demotion.",
  },
  {
    key: "include_routes",
    label: "Routing table",
    hint: "The firewall's routing table, which path tracing uses.",
  },
  {
    key: "include_firmware_audit",
    label: "Security audit of installed packages",
    hint: "The firmware security audit: installed packages with known vulnerabilities.",
  },
  {
    key: "include_clients",
    label: "ARP, NDP and DHCP leases (MAC tracking and IPAM)",
    hint: "The ARP and NDP tables go into MAC tracking (the firewall must be an inventory host); the DHCP leases (ISC, Kea, Dnsmasq) into IPAM's DHCP servers.",
  },
  {
    key: "include_rule_stats",
    label: "Rule counters (unused firewall rules)",
    hint: "The packet and state counters of each filter rule, so the Rules view can flag rules that matched nothing (OPNsense 24.1+).",
  },
  {
    key: "include_health",
    label: "Health and services",
    hint: "CPU, memory, disks, temperature and the state table, and the services the firewall runs: a stopped service alerts. An inventory host also gets them in its monitoring poll, with no SNMP profile.",
  },
  {
    key: "include_alias_tables",
    label: "Alias tables (URL tables, GeoIP, host names)",
    hint: "The pf tables of the aliases config.xml cannot resolve, so a path trace can decide the rules that name them. Needs config.xml; the bogon tables are never read.",
  },
  {
    key: "include_certificates",
    label: "Certificates (expiry alerts)",
    hint: "The certificates and CAs of System > Trust with their expiry: one in use alerts 30 days before it ends, critically from 7 days and once expired. Private keys are never kept (OPNsense 24.7+; older releases use config.xml).",
  },
  {
    key: "include_ids_alerts",
    label: "IDS alerts (Suricata)",
    hint: "The intrusion detection alerts, when the IDS is enabled, kept as security events (Monitoring > Events > Security (IDS)). One alert per signature for priority 1 and 2 events. An inventory host is also read every monitoring poll. Needs the privilege Services: Intrusion Detection.",
  },
  {
    key: "config_backup",
    label:
      "Store config.xml as a config backup (the firewall must be an inventory host)",
    hint: "Saves the configuration with the config backups of the matching inventory host.",
  },
  {
    key: "inventory_enrich",
    label: "Correlate with Plexus inventory",
    hint: "Attach SNMP/SSH data Plexus already holds for a firewall that is also an inventory host.",
  },
];

type ToggleKey = {
  [K in keyof MerakiBuildOptions]: MerakiBuildOptions[K] extends boolean
    ? K
    : never;
}[keyof MerakiBuildOptions];

export const OPTION_TOGGLES: { key: ToggleKey; label: string; hint: string }[] =
  [
    {
      key: "include_lldp_cdp",
      label: "LLDP / CDP neighbors",
      hint: "Per-device neighbor tables; finds non-Meraki gear. One API call per device.",
    },
    {
      key: "include_switch_ports",
      label: "Switch port configuration",
      hint: "VLAN, trunk, PoE and STP settings for every switch port.",
    },
    {
      key: "include_port_statuses",
      label: "Live switch port status",
      hint: "Link speed, duplex, clients and errors. One extra API call per switch.",
    },
    {
      key: "include_switch_routing",
      label: "Switch routing (SVIs, static routes, OSPF)",
      hint: "Layer 3 interfaces and routes on switches and stacks.",
    },
    {
      key: "include_firewall",
      label: "Firewall and NAT rules",
      hint: "Layer 3 firewall, port forwarding and 1:1 NAT per appliance network.",
    },
    {
      key: "include_wireless",
      label: "Wireless SSIDs",
      hint: "Enabled SSIDs with auth mode and VLAN. Pre-shared keys are never collected.",
    },
    {
      key: "include_clients",
      label: "Clients (MAC / IP)",
      hint: "Clients seen in the last day with MAC, IP, VLAN and port - the MAC/ARP tab. One paginated API call per network.",
    },
    {
      key: "include_uplink_metrics",
      label: "Uplink loss and latency",
      hint: "Each MX uplink's packet loss and latency in five-minute windows since the last collection (up to 6 hours): one organization API call per window. Stored for the uplink in Monitoring > Availability & SLA > Integrations, where SLA targets evaluate them. Meraki reports no jitter.",
    },
    {
      key: "include_vpn_stats",
      label: "AutoVPN loss, latency, jitter and traffic",
      hint: "Each AutoVPN tunnel's packet loss, latency, jitter and traffic in 20-minute windows (Meraki's usage aggregation) since the last collection, the newest ending 30 minutes ago: one organization API call per window. Stored for the tunnel in Monitoring > Availability & SLA > Integrations, where SLA targets evaluate them. Non-Meraki IPsec peers have no statistics.",
    },
    {
      key: "include_dhcp_subnets",
      label: "DHCP subnets",
      hint: "Each appliance's DHCP subnets with their used and free addresses: one API call per appliance network. Kept as DHCP pools in Monitoring > Capacity, which alert when a pool is close to full.",
    },
    {
      key: "inventory_enrich",
      label: "Correlate with Plexus inventory",
      hint: "Attach SNMP/SSH data Plexus already holds for matching devices and neighbors.",
    },
    {
      key: "ssh_enrich",
      label: "Live SSH show commands",
      hint: "SSH to matched inventory hosts with the Plexus service credential for routes, VLANs and neighbors.",
    },
  ];

/**
 * When the scheduler collects a source next, for its row in the Sources
 * dialog: empty when it never will, "next scheduler pass" once it is due.
 */
export function describeNextCollection(
  iso: string | null | undefined,
  now: number = Date.now(),
): string {
  if (!iso) return "";
  const time = parseBackendDate(iso)?.getTime();
  return time != null && time <= now
    ? "next scheduler pass"
    : formatBackendDateTime(iso);
}

/**
 * What the Sources dialog asks before it deletes a source. A vSphere source
 * has nothing on the map, and deleting it changes nothing on the server.
 */
export function deleteSourceMessage(source: { name: string; type: string }): string {
  if (source.type === "bigip" || isFabricProvider(source.type))
    return `Delete "${source.name}"?\n\nIts stored password and collection history are deleted. Devices already imported into inventory stay there.`;
  if (source.type === "vsphere")
    return `Delete "${source.name}"?\n\nIts stored password and collection history are deleted. Nothing changes on the vCenter or ESXi host.`;
  return `Delete "${source.name}"?\n\nIts devices leave the topology map, and its stored API key and collection history are deleted.`;
}

/** What kind of map source a row of the Sources dialog is. */
export function sourceTypeLabel(type: string): string {
  if (type === "neighbors") return "Neighbor discovery";
  if (type === "inventory") return "Inventory";
  if (type === "aws") return "AWS";
  if (type === "azure") return "Azure";
  if (type === "gcp") return "GCP";
  if (type === "fmc") return "Cisco FMC";
  if (type === "panorama") return "Palo Alto Panorama";
  if (type === "appgate") return "Appgate";
  if (type === "opnsense") return "OPNsense";
  if (type === "vsphere") return "VMware vSphere";
  if (type === "bigip") return "F5 BIG-IP";
  if (type === "cisco_sdwan") return "Cisco Catalyst SD-WAN";
  if (type === "cisco_aci") return "Cisco ACI";
  return type === "cato" ? "Cato" : "Meraki";
}

const PHASE_LABELS: Record<string, string> = {
  starting: "Starting",
  inventory: "Reading organization inventory",
  organization: "Collecting organization-wide status",
  "uplink metrics": "Reading uplink loss and latency",
  "vpn stats": "Reading AutoVPN loss, latency and traffic",
  networks: "Collecting network configuration",
  devices: "Collecting device details",
  stacks: "Collecting switch stack routing",
  collected: "Collection finished",
  "cato sites": "Reading Cato sites and Sockets",
  "cato users": "Reading connected remote users",
  "cato ranges": "Reading site network ranges",
  "cato routing": "Reading BGP peers",
  "cato site config": "Reading site configuration and account DHCP / DNS",
  "cato client reports": "Reading Client connectivity reports",
  "cato link metrics": "Reading link RTT, jitter, loss and traffic",
  "cato firewall": "Reading the WAN and internet firewall rules",
  "cato split tunnel": "Reading the Split Tunnel policy",
  "cato policies": "Reading the other policies",
  "cato objects": "Reading groups and other policy objects",
  "fmc login": "Signing in to the FMC",
  "fmc devices": "Reading managed devices",
  "fmc ha": "Reading HA pairs and clusters",
  "fmc objects": "Reading network objects and zones",
  "fmc vpn policies": "Reading remote access VPN policies",
  "fmc pools": "Reading VPN address pools",
  "fmc interfaces": "Reading device interfaces",
  "fmc routing": "Reading routing",
  "fmc nat": "Reading NAT policies",
  "fmc access policies": "Reading access control policies",
  "fmc s2s vpn": "Reading site-to-site VPN",
  "fmc health": "Reading health and deployment status",
  "fmc sessions": "Reading connected users",
  "panorama login": "Signing in to Panorama",
  "panorama devices": "Reading managed firewalls",
  "panorama device groups": "Reading device groups",
  "panorama templates": "Reading templates and template stacks",
  "panorama objects": "Reading address and service objects",
  "panorama policies": "Reading security rules",
  "panorama nat": "Reading NAT rules",
  "panorama network": "Reading interfaces and routing",
  "panorama vpn": "Reading IKE gateways and IPsec tunnels",
  "panorama global protect": "Reading GlobalProtect gateways and users",
  "panorama device state": "Reading firewall state",
  "appgate version": "Checking the Appgate API version",
  "appgate appliances": "Reading appliances",
  "appgate sites": "Reading sites",
  "appgate policy": "Reading policies and entitlements",
  "appgate pools": "Reading IP pools and identity providers",
  "appgate users": "Reading connected users",
  "appgate sessions": "Reading per-user access",
  "opnsense system": "Reading the firewall's system information",
  "opnsense interfaces": "Reading interfaces",
  "opnsense gateways": "Reading gateways",
  "opnsense vpn": "Reading VPN tunnels",
  "opnsense ha": "Reading high availability (CARP) status",
  "opnsense routes": "Reading the routing table",
  "opnsense clients": "Reading ARP, NDP and DHCP leases",
  "opnsense firmware": "Reading the firmware version and security audit",
  "opnsense config": "Reading config.xml",
  "signing in": "Signing in",
  "reading the inventory": "Reading the inventory",
  "building map": "Building the map",
  saving: "Saving snapshot",
  "aws login": "Signing in to AWS",
  "aws regions": "Listing the enabled AWS regions",
  "azure login": "Signing in to Azure",
  "gcp login": "Signing in to GCP",
  "hybrid links": "Linking cloud gateways to inventory devices",
};

/** Cloud discovery phases that count sections in `steps_done` / `steps_total`, by the cloud they read. */
const CLOUD_SECTION_PHASES: Record<string, string> = {
  "aws region": "AWS",
  "azure section": "Azure",
  "gcp section": "GCP",
};

/** `done` of `total` as a whole percent, at most 100. */
function percentOf(done: number | undefined, total: number): number {
  return Math.min(100, Math.round(((done ?? 0) / total) * 100));
}

/**
 * The progress line and percent (null when unknown) of a collection.
 * `source` 'inventory' names the phases of an inventory collection (route
 * tables and configurations over SSH) rather than an organization build.
 */
export function describeProgress(
  job: Pick<MerakiBuildJob, "progress"> | undefined,
  source?: string,
): { label: string; percent: number | null } {
  const progress = job?.progress ?? {};
  const phase = progress.phase ?? "starting";
  const cloud = CLOUD_SECTION_PHASES[phase];
  if (cloud && progress.steps_total) {
    // AWS names the region (and how many regions); Azure and GCP name only the section.
    const where =
      phase === "aws region"
        ? `${progress.region ?? "AWS"}${
            progress.regions_total
              ? ` (region ${(progress.regions_done ?? 0) + 1} of ${progress.regions_total})`
              : ""
          }`
        : cloud;
    return {
      label: `Reading ${progress.section ?? "resources"} in ${where}`,
      percent: percentOf(progress.steps_done, progress.steps_total),
    };
  }
  if (phase === "collecting" && progress.hosts_total) {
    const done = progress.hosts_done ?? 0;
    const host = progress.host ? `: ${progress.host}` : "";
    return {
      label: `Reading route tables and configurations (${done} of ${progress.hosts_total} devices${host})`,
      percent: percentOf(done, progress.hosts_total),
    };
  }
  if (source === "inventory" && phase === "collecting") {
    return { label: "Reading route tables and configurations", percent: null };
  }
  if (source === "inventory" && phase === "saving") {
    return { label: "Saving route tables and configurations", percent: null };
  }
  if (phase === "inventory" && progress.hosts_total) {
    return {
      label: `Enriching from Plexus inventory (${progress.hosts_done ?? 0} of ${progress.hosts_total} hosts)`,
      percent: percentOf(progress.hosts_done, progress.hosts_total),
    };
  }
  const label = phase.startsWith("big-ip ") ? `Reading BIG-IP ${phase.slice(7)}` : PHASE_LABELS[phase] ?? phase;
  if (progress.calls_total) {
    const done = progress.calls_done ?? 0;
    return {
      label: `${label} (${done} of ${progress.calls_total} API calls)`,
      percent: percentOf(done, progress.calls_total),
    };
  }
  return { label, percent: null };
}

/**
 * Where the progress card of a running collection reads its progress: the
 * sources list ("source"), the build job this dialog tracks ("job"), or the
 * discovery progress of a cloud account this dialog is discovering ("cloud").
 */
export type ProgressFrom = "source" | "job" | "cloud";

/**
 * One progress card per running collection. The sources list is the record of
 * what is collecting (started here, by Collect All, by the scheduler or in
 * another tab) and its progress wins. The tracked job's source and the cloud
 * accounts being discovered here are added, with their own progress, until the
 * list marks them collecting with progress (first poll not back yet, or an
 * older server). The neighbors source has its own progress dialog.
 */
export function collectionProgressCards(
  sources: readonly TopologySource[],
  tracked: TopologySource | null,
  cloudBusy: readonly number[],
): { source: TopologySource; from: ProgressFrom }[] {
  const isCloudBusy = (s: TopologySource) =>
    isCloudAccountProvider(s.type) && cloudBusy.includes(s.id as number);
  const cards = sources
    .filter(
      (s) =>
        s.type !== "neighbors" &&
        (s.collecting || s.key === tracked?.key || isCloudBusy(s)),
    )
    .map((source) => ({
      source,
      from: (source.progress
        ? "source"
        : source.key === tracked?.key
          ? "job"
          : isCloudBusy(source)
            ? "cloud"
            : "source") as ProgressFrom,
    }));
  if (tracked && !sources.some((s) => s.key === tracked.key))
    cards.push({ source: tracked, from: "job" });
  return cards;
}

// The credential choice is shared with Inventory discovery; it lives in
// @/lib/credentialChoice and is re-exported here for existing callers.
export {
  defaultCollectCredential,
  SETTINGS_SERVICE_CREDENTIAL,
} from "@/lib/credentialChoice";

/**
 * "Collected from 12 of 14 devices in 40s: 12 route tables, 11 configurations,
 * 12 VLAN tables, 12 port tables, 10 neighbor tables, 12 MAC tables." A part
 * no device gave (or a run from before it was read) is left out.
 */
export function describeInventoryResult(
  result: InventoryCollectionResult,
): string {
  const plural = (count: number, one: string, many: string) =>
    `${count} ${count === 1 ? one : many}`;
  const parts = [
    plural(result.routes, "route table", "route tables"),
    plural(result.configs, "configuration", "configurations"),
  ];
  const extras: Array<[number | undefined, string, string]> = [
    [result.vlans, "VLAN table", "VLAN tables"],
    [result.interfaces, "port table", "port tables"],
    [result.neighbors, "neighbor table", "neighbor tables"],
    [result.macs, "MAC table", "MAC tables"],
  ];
  for (const [count, one, many] of extras) {
    if (count) parts.push(plural(count, one, many));
  }
  return (
    `Collected from ${result.collected} of ${plural(result.hosts, "device", "devices")} in ${result.duration_seconds}s: ` +
    `${parts.join(", ")}.`
  );
}

/** A tab of the node details panel filled from Meraki Dashboard data. */
export type MerakiView =
  | "meraki"
  | "interfaces"
  | "vlans"
  | "mac"
  | "routing"
  | "vpn"
  | "firewall"
  | "switching"
  | "wireless";

// Which collected sections (by title) each tab shows. 'meraki' is the device
// summary and takes every section no other tab claims, so nothing is lost
// when the collector gains a section.
const VIEW_TITLES: Record<Exclude<MerakiView, "meraki">, string[]> = {
  interfaces: [
    "Switch ports",
    "Appliance ports",
    "WAN uplinks",
    "Layer 3 interfaces (SVIs)",
    "Neighbors (LLDP/CDP)",
    "WAN links",
    "Site interfaces",
    "Network interfaces",
    "FTD interfaces",
    "Router interfaces",
    "Firewall interfaces",
    "Zones",
    "Interfaces",
    "Allowed destinations",
  ],
  vlans: [
    "VLANs",
    "Single LAN",
    "VLANs on ports",
    "Layer 3 interfaces (SVIs)",
    "Network ranges",
    "Subnets",
    "VPN address pools",
    "Connected subnets",
    "Protected resources",
    "Name resolution",
  ],
  mac: ["Clients (MAC/ARP)", "Network clients (MAC/ARP)"],
  routing: [
    "Effective routes (derived)",
    "Static routes",
    "BGP",
    "BGP neighbors",
    "OSPF",
    "OSPF areas",
    "Route tables",
    "Transit gateway routes",
    "VPC peerings",
    "Routes to this VPC",
    "VNet peerings",
    "ExpressRoute peerings",
    "Virtual routers",
    "EIGRP",
    "Policy-based routes",
    "ECMP zones",
    "VPC routes",
    "Dynamic routes",
    "BGP sessions",
    "Learned routes",
    "Routing table",
    "BGP peers",
    "Gateways",
  ],
  vpn: [
    "Site-to-site VPN",
    "VPN peers",
    "VPN local subnets",
    "IPsec tunnel",
    "VPN connections",
    "Remote access VPN",
    "Connection profiles",
    "Access interfaces",
    "Connected users",
    "VPN tunnels",
    "IKE gateways",
    "IPsec tunnels",
    "GlobalProtect gateways",
    "WireGuard peers",
    "OpenVPN instances",
  ],
  firewall: [
    "Layer 3 firewall rules",
    "Port forwarding",
    "1:1 NAT",
    "Security group rules",
    "Network ACL rules",
    "Network security group rules",
    "NAT rules",
    "Access control",
    "Access control rules",
    "Access control rules (note)",
    "VPC firewall rules",
    "Security rules",
    "Security policy",
    "Entitlements",
    "Policies",
    "Ringfence rules",
    "Conditions",
    "Entitlement results",
    "Firewall rules",
  ],
  switching: ["Switch stacks", "Spanning tree", "STP bridge priority"],
  wireless: ["Wireless SSIDs"],
};

const CLAIMED_TITLES = new Set(Object.values(VIEW_TITLES).flat());

export const MERAKI_VIEW_ORDER: MerakiView[] = [
  "meraki",
  "interfaces",
  "vlans",
  "mac",
  "routing",
  "vpn",
  "firewall",
  "switching",
  "wireless",
];

function pickSections(
  sections: DetailSection[],
  view: MerakiView,
): DetailSection[] {
  if (view === "meraki")
    return sections.filter((s) => !CLAIMED_TITLES.has(s.title));
  const titles = VIEW_TITLES[view];
  return sections.filter((s) => titles.includes(s.title));
}

/** The device's and its site's sections that belong on one tab. */
export function merakiViewSections(
  data: MerakiNodeDetails,
  view: MerakiView,
): { sections: DetailSection[]; siteSections: DetailSection[] } {
  // An appliance carries its whole site's configuration; any other device
  // still shows the site's VLANs on its VLANs tab.
  const site = data.site_sections.length
    ? data.site_sections
    : (data.site_addressing ?? []);
  return {
    sections: pickSections(data.sections, view),
    siteSections: pickSections(site, view),
  };
}

/** Tabs that have something to show for this device, in display order. */
export function merakiViewsWithData(data: MerakiNodeDetails): MerakiView[] {
  return MERAKI_VIEW_ORDER.filter((view) => {
    const { sections, siteSections } = merakiViewSections(data, view);
    return sections.length > 0 || siteSections.length > 0;
  });
}

/**
 * The host of a pasted URL, UNC path or NFS mount, else the term itself:
 * `https://files.example.com:443/share` -> `files.example.com`,
 * `\\files.example.com\share` and `//files.example.com/share` ->
 * `files.example.com`, `files.example.com:/fsx` -> `files.example.com`,
 * `https://[2001:db8::1]/` -> `2001:db8::1`,
 * `jdbc:redshift://dw.example.com:5439/db` -> `dw.example.com`, and a
 * `host:port` endpoint (`db.example.com:5432`, `192.0.2.10:443`) -> its host.
 * An address, a CIDR, a MAC address, an interface or a name is returned as
 * typed.
 */
export function searchHost(term: string): string {
  let rest = term;
  // Any scheme, including a JDBC one with a subprotocol (jdbc:postgresql://).
  const scheme = /^[a-z][a-z0-9+.-]*(?::[a-z][a-z0-9+.-]*)*:\/\/(.*)$/i.exec(rest);
  const unc = /^(?:\\\\|\/\/)([^\\/]+)/.exec(rest);
  if (scheme) rest = scheme[1].split(/[/?#\\]/, 1)[0].replace(/^[^@]*@/, "");
  else if (unc) rest = unc[1];
  else {
    // NFS mount syntax: host:/export (not an IPv6 address, which has more colons).
    const mount = /^([^\s:/\\]+):\//.exec(rest);
    if (mount) return mount[1];
    // host:port, the host a DNS name or an IPv4 address: a MAC address, an
    // IPv6 address or an interface (gi1/0/1) has no dotted part before its colon.
    const endpoint = /^((?:[a-z0-9-]+\.)+[a-z0-9-]+)\.?:\d{1,5}(?:[/?#].*)?$/i.exec(rest);
    if (endpoint) return endpoint[1];
    return rest;
  }
  const bracketed = /^\[([^\]]*)\]/.exec(rest);
  if (bracketed) return bracketed[1];
  // host:port, but not a bare IPv6 address.
  return (rest.split(":").length === 2 ? rest.split(":")[0] : rest).replace(/\.$/, "");
}

/** The terms of a search box, lower case; a pasted URL or UNC path searches for its host. */
export function searchTerms(text: string): string[] {
  return text
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .map(searchHost)
    .filter(Boolean);
}

export function rowMatches(cells: string[], terms: string[]): boolean {
  if (!terms.length) return false;
  const text = cells.join(" ").toLowerCase();
  return terms.every((t) => text.includes(t));
}

/** True when a row (or the text) of any section matches every term. */
export function sectionsMatch(
  sections: DetailSection[],
  terms: string[],
): boolean {
  if (!terms.length) return false;
  return sections.some((s) =>
    s.kind === "text"
      ? rowMatches([s.text ?? ""], terms)
      : (s.rows ?? []).some((r) => rowMatches(r, terms)),
  );
}
