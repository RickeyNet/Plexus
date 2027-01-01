import { CLOUD_ACCOUNT_PROVIDERS, ORG_PROVIDERS } from '@/api/meraki';
import type { TopologyData, TopologyEdge, TopologyNode, TopologyPositions } from '@/api/topology';
import { LIGHT_THEMES } from '@/lib/appearance';
import { cloudProviderTerms } from '@/lib/cloudProviderTerms';
import { mixColors, themeColorReader, withAlpha } from '@/lib/themeColors';

// ── Theme Colors ──────────────────────────────────────────────────────────

export interface TopoThemeColors {
  nodeFont: string;
  nodeFontStroke: string;
  edgeFont: string;
  edgeFontStroke: string;
  externalBg: string;
  externalBorder: string;
  externalHighlightBg: string;
  externalHighlightBorder: string;
  cisco: VendorColor;
  juniper: VendorColor;
  arista: VendorColor;
  fortinet: VendorColor;
  unknown: VendorColor;
  edgeCdp: EdgeColor;
  edgeLldp: EdgeColor;
  edgeOspf: EdgeColor;
  edgeBgp: EdgeColor;
  edgeInferred: EdgeColor;
  meraki: VendorColor;
  edgeVpn: EdgeColor;
  edgeWan: EdgeColor;
  edgeCloud: EdgeColor;
  pathGlow: string;
  dimColor: { background: string; border: string };
  dimEdge: EdgeColor;
  status: TopoStatusColors;
}

/** The theme's status colors, concrete for the canvas: each reads on the map background. */
export interface TopoStatusColors {
  success: string;
  warning: string;
  danger: string;
  info: string;
  violet: string;
  muted: string;
}

export interface VendorColor {
  background: string;
  border: string;
  highlight: { background: string; border: string };
  hover: { background: string; border: string };
}

export interface EdgeColor {
  color: string;
  highlight: string;
  hover: string;
  opacity: number;
}

export function getTopoThemeColors(): TopoThemeColors {
  const theme = document.documentElement.getAttribute('data-theme') || 'forest';
  const isDark = !(LIGHT_THEMES as readonly string[]).includes(theme);
  const v = themeColorReader();
  // The vis canvas cannot read var(); every color here is concrete. The
  // fallbacks only apply while a token is missing.
  const status: TopoStatusColors = {
    success: v('--success', '#4caf50'),
    warning: v('--warning', '#ff9800'),
    danger: v('--danger', '#f44336'),
    info: v('--info', '#29b6f6'),
    violet: v('--violet', '#ba68c8'),
    muted: v('--text-muted', '#9e9e9e'),
  };
  return {
    // Labels sit on the map background, which is roughly --bg in every theme.
    nodeFont: v('--text', '#c8d4c8'),
    nodeFontStroke: isDark ? 'rgba(0,0,0,0.6)' : 'rgba(255,255,255,0.7)',
    edgeFont: v('--text-light', '#9fb09f'),
    edgeFontStroke: isDark ? 'rgba(0,0,0,0.5)' : 'rgba(255,255,255,0.6)',
    externalBg: isDark ? '#263238' : v('--bg-secondary', '#edf2ea'),
    externalBorder: isDark ? '#546e7a' : v('--border', '#d1d9d1'),
    externalHighlightBg: isDark ? '#37474f' : v('--card-bg-hover', '#f2f5ef'),
    externalHighlightBorder: isDark ? '#90a4ae' : v('--border-light', '#c1c9c1'),
    cisco: vendor(v, 'cisco', '#0d47a1', '#42a5f5', '#1565c0', '#90caf9'),
    juniper: vendor(v, 'juniper', '#1b5e20', '#66bb6a', '#2e7d32', '#a5d6a7'),
    arista: vendor(v, 'arista', '#e65100', '#ffa726', '#f57c00', '#ffcc80'),
    fortinet: vendor(v, 'fortinet', '#b71c1c', '#ef5350', '#c62828', '#ef9a9a'),
    unknown: vendor(v, 'unknown', '#37474f', '#78909c', '#455a64', '#b0bec5'),
    edgeCdp: edge(v, 'cdp', '#00b0ff', '#40c4ff', 0.8),
    edgeLldp: edge(v, 'lldp', '#00e676', '#69f0ae', 0.8),
    edgeOspf: edge(v, 'ospf', '#ffab40', '#ffd180', 0.8),
    edgeBgp: edge(v, 'bgp', '#e040fb', '#ea80fc', 0.8),
    // No per-theme --topo-* tokens for these: derive them from the status
    // tokens, which every theme tunes to read on its background.
    edgeInferred: edge(v, 'inferred', status.muted, status.muted, 0.65),
    meraki: vendor(
      v,
      'meraki',
      isDark ? '#33691e' : '#c8e0b8',
      status.success,
      isDark ? '#558b2f' : '#b8d4a6',
      status.success,
    ),
    edgeVpn: edge(v, 'vpn', status.violet, status.violet, 0.6),
    edgeWan: edge(v, 'wan', status.info, status.info, 0.8),
    edgeCloud: edge(v, 'cloud', status.warning, status.warning, 0.8),
    pathGlow: v('--topo-path-glow', 'rgba(255,255,255,0.6)'),
    dimColor: {
      background: v('--topo-dim-bg', 'rgba(40,50,60,0.4)'),
      border: v('--topo-dim-border', 'rgba(60,70,80,0.4)'),
    },
    dimEdge: {
      color: v('--topo-dim-edge', 'rgba(80,90,100,0.2)'),
      highlight: v('--topo-dim-edge-hi', 'rgba(80,90,100,0.3)'),
      hover: v('--topo-dim-edge-hi', 'rgba(80,90,100,0.3)'),
      opacity: 0.2,
    },
    status,
  };
}

function vendor(
  v: (k: string, f: string) => string,
  name: string,
  bg: string,
  border: string,
  hiBg: string,
  hiBorder: string,
): VendorColor {
  const colors = {
    background: v(`--topo-${name}-bg`, bg),
    border: v(`--topo-${name}-border`, border),
    highlight: {
      background: v(`--topo-${name}-hi-bg`, hiBg),
      border: v(`--topo-${name}-hi-border`, hiBorder),
    },
    hover: {
      background: v(`--topo-${name}-hi-bg`, hiBg),
      border: v(`--topo-${name}-hi-border`, hiBorder),
    },
  };
  return colors;
}

function edge(
  v: (k: string, f: string) => string,
  name: string,
  color: string,
  highlight: string,
  opacity: number,
): EdgeColor {
  return {
    color: v(`--topo-edge-${name}`, color),
    highlight: v(`--topo-edge-${name}-hi`, highlight),
    hover: v(`--topo-edge-${name}-hi`, highlight),
    opacity,
  };
}

// ── Icons & shapes ────────────────────────────────────────────────────────

const ICON_MAP: Record<string, string> = {
  router: '/static/img/topo/router.svg',
  switch: '/static/img/topo/switch.svg',
  firewall: '/static/img/topo/firewall.svg',
  wireless: '/static/img/topo/wireless.svg',
  wlc: '/static/img/topo/wlc.svg',
  phone: '/static/img/topo/phone.svg',
  // A remote user of a SASE cloud (a Cato Client).
  user: '/static/img/topo/user.svg',
  server: '/static/img/topo/server.svg',
  ups: '/static/img/topo/ups.svg',
  unknown: '/static/img/topo/unknown.svg',
};

/**
 * The roles an inventory host can be given (the backend's
 * `netcontrol.device_categories.DEVICE_CATEGORIES`); '' lets the map pick
 * the icon from the device type.
 */
export const DEVICE_ROLES = ['', 'router', 'switch', 'firewall', 'wireless', 'wlc', 'phone', 'server', 'ups'] as const;

// Device types whose role is known from the type alone (the backend's
// DEVICE_TYPE_CATEGORIES): drawn with that role's icon until one is set.
const DEVICE_TYPE_ROLES: Record<string, string> = {
  apc_ups: 'ups',
  synology_dsm: 'server',
  qnap_nas: 'server',
  netapp_ontap: 'server',
  truenas: 'server',
  cato_socket: 'firewall',
};

const FIREWALL_DEVICE_TYPES = new Set([
  'fortinet',
  'paloalto_panos',
  'cisco_asa',
  'cisco_ftd',
]);

/** Devices Plexus has first-hand data for: inventory hosts and Meraki-managed devices. */
export function isManagedNode(node: TopologyNode): boolean {
  return node.in_inventory || node.source === 'meraki';
}

/**
 * An inventory host that is also a device of an integration (a Meraki switch
 * added to the inventory): the backend names the role the integration gives it.
 */
export function isIntegrationHost(node: TopologyNode): boolean {
  return node.in_inventory && !!node.source_category;
}

/**
 * Nodes drawn as their integration draws them: its own nodes, and the
 * inventory hosts that are its devices, which keep the look they had before
 * they were hosts.
 */
export function isIntegrationNode(node: TopologyNode): boolean {
  return node.source === 'meraki' || isIntegrationHost(node);
}

/** The problem an integration reports for its device, '' for none. */
export function integrationProblem(node: TopologyNode): 'offline' | 'alerting' | '' {
  const status = isIntegrationNode(node) ? node.meraki?.status : '';
  return status === 'offline' || status === 'alerting' ? status : '';
}

/**
 * The subnet index (`/api/sources/subnets`), reachability rows and deep search
 * hits name an inventory host's networks with this org_ref, the provider
 * below and `node_id` = the host id (its map node id, as text).
 */
export const INVENTORY_ORG_REF = -4;
export const PROVIDER_INVENTORY = 'inventory';

/** Display name of the integration a snapshot node came from. */
export function providerLabel(provider?: string | null): string {
  if (provider === PROVIDER_INVENTORY) return 'Inventory';
  if (provider === 'aws') return 'AWS';
  if (provider === 'azure') return 'Azure';
  if (provider === 'gcp') return 'GCP';
  if (provider === 'fmc') return 'Cisco FMC';
  if (provider === 'panorama') return 'Palo Alto Panorama';
  if (provider === 'appgate') return 'Appgate SDP';
  if (provider === 'opnsense') return 'OPNsense';
  if (provider === 'vsphere') return 'VMware vSphere';
  if (provider === 'bigip') return 'F5 BIG-IP';
  if (provider === 'cisco_sdwan') return 'Cisco Catalyst SD-WAN';
  if (provider === 'cisco_aci') return 'Cisco ACI';
  return provider === 'cato' ? 'Cato' : 'Meraki';
}

/**
 * Cell padding for the tables in the device details panel. The shared
 * `.data-table` class sets no padding, so without this the columns run
 * together. Right padding only, so the first column stays flush left.
 */
export const DETAIL_CELL_STYLE = {
  padding: '0.3rem 1rem 0.3rem 0',
  verticalAlign: 'top',
} as const;

/** A labelled form field: its label above its input. */
export const FIELD_STYLE = { display: 'flex', flexDirection: 'column', gap: '0.2rem', minWidth: 160 } as const;
/** A small note under or beside a field. */
export const NOTE_STYLE = { fontSize: '0.8rem' } as const;

/** A table header cell: left-aligned, on one line. */
export const HEAD_STYLE = { ...DETAIL_CELL_STYLE, textAlign: 'left', whiteSpace: 'nowrap' } as const;
/** Long names and sentences wrap anywhere, so the table never widens the page. */
export const TEXT_CELL_STYLE = { ...DETAIL_CELL_STYLE, overflowWrap: 'anywhere' } as const;

/** A table wider than the panel scrolls sideways; the scrollbar stays visible so the cut-off is obviously scrollable (overlay scrollbars hide it). */
export const SCROLL_X_STYLE = {
  overflowX: 'auto',
  scrollbarWidth: 'thin',
  scrollbarColor: 'var(--text-muted) transparent',
} as const;

export const DETAILS_PANEL_MIN_WIDTH = 380;

/** Width of the details panel while its left edge is dragged from startX to clientX; never narrower than the minimum nor wider than the map minus its margins. */
export function draggedPanelWidth(startWidth: number, startX: number, clientX: number, mapWidth: number): number {
  // The panel is pinned on the right, so dragging its left edge left widens it.
  const wanted = startWidth + (startX - clientX);
  // 0.75rem margin on each side of the panel inside the map.
  const max = Math.max(DETAILS_PANEL_MIN_WIDTH, mapWidth - 24);
  return Math.round(Math.min(max, Math.max(DETAILS_PANEL_MIN_WIDTH, wanted)));
}

/**
 * Widest a panel floating over the map gets at its default width: the map
 * minus its margins, and on a narrow map about three fifths of it, so part of
 * the map stays in view. A width the operator dragged is not capped this way.
 */
export const MAP_PANEL_MAX_WIDTH = 'min(calc(100% - 1.5rem), max(320px, 62%))';

const SEARCH_PANEL_WIDTH = 380;
const DETAILS_PANEL_MAX_DEFAULT_WIDTH = 480;

/**
 * True when the map is too narrow for the search panel (left) and a details
 * panel (right) side by side with a strip of map between them. The search
 * panel then steps aside while a details panel is open.
 */
export function mapPanelsCollide(mapWidth: number): boolean {
  return mapWidth > 0 && mapWidth < SEARCH_PANEL_WIDTH + DETAILS_PANEL_MAX_DEFAULT_WIDTH + 160;
}

export const MAP_MIN_HEIGHT = 320;

/**
 * Height of the map so it ends at the bottom of the window: the window minus
 * what is above the map (its top edge in the page) and what must stay in view
 * below it (the legend and the page padding), never under the minimum.
 */
export function mapFillHeight(viewportHeight: number, mapTop: number, below: number): number {
  return Math.max(MAP_MIN_HEIGHT, Math.floor(viewportHeight - mapTop - below));
}

/** Where the integration's data is read from. */
export function providerSourceName(provider?: string | null): string {
  if (provider === PROVIDER_INVENTORY) return 'Inventory';
  if (provider === 'aws') return 'AWS API';
  if (provider === 'azure') return 'Azure API';
  if (provider === 'gcp') return 'GCP API';
  if (provider === 'fmc') return 'FMC API';
  if (provider === 'panorama') return 'Panorama API';
  if (provider === 'appgate') return 'Appgate SDP API';
  if (provider === 'opnsense') return 'OPNsense API';
  if (provider === 'vsphere') return 'VMware vSphere API';
  if (provider === 'bigip') return 'F5 BIG-IP API';
  if (provider === 'cisco_sdwan') return 'Cisco Catalyst SD-WAN API';
  if (provider === 'cisco_aci') return 'Cisco ACI API';
  return provider === 'cato' ? 'Cato API' : 'Meraki Dashboard';
}

/**
 * The link kind shown in the link and node panels. A `stack` link from a
 * Cisco FMC (or a Palo Alto Panorama) joins the members of a firewall HA
 * pair or cluster, not a switch
 * stack; the box its ends sit in (`ha:...` or `cluster:...`) tells which.
 */
export function edgeProtocolLabel(edge: TopologyEdge, a?: TopologyNode, b?: TopologyNode): string {
  if (edge.protocol === 'aci-attachment') return 'ACI attachment';
  if (edge.protocol === 'fabric') return 'Fabric link';
  if (edge.protocol === 'stack' && (edge.provider === 'fmc' || edge.provider === 'panorama')) {
    const sites = [a, b].map((n) => n?.meraki?.site_id ?? '');
    if (sites.some((s) => s.startsWith('cluster:'))) return 'CLUSTER';
    if (sites.some((s) => s.startsWith('ha:'))) return 'HA';
    return 'HA / CLUSTER';
  }
  // The CARP link between the two firewalls of an OPNsense pair.
  if (edge.protocol === 'stack' && edge.provider === 'opnsense') return 'HA';
  return (edge.protocol ?? 'L2').toUpperCase();
}

/** What one entry of the integration is called. */
export function providerScopeName(provider?: string | null): string {
  if (provider === PROVIDER_INVENTORY) return 'Inventory group';
  if (provider === 'aws' || provider === 'azure' || provider === 'gcp') return cloudProviderTerms(provider).scopeTitle;
  if (provider === 'fmc') return 'Cisco FMC';
  if (provider === 'panorama') return 'Panorama';
  if (provider === 'appgate') return 'Appgate collective';
  if (provider === 'opnsense') return 'OPNsense firewall';
  if (provider === 'vsphere') return 'vCenter or ESXi host';
  if (provider === 'bigip') return 'F5 BIG-IP appliance';
  if (provider === 'cisco_sdwan') return 'Cisco Catalyst SD-WAN Manager';
  if (provider === 'cisco_aci') return 'Cisco APIC';
  return provider === 'cato' ? 'Cato account' : 'Meraki organization';
}

/** WAN uplink stubs and non-Meraki VPN peers: endpoints, not devices. */
export function isMerakiEndpointNode(node: TopologyNode): boolean {
  return node.source === 'meraki' && ['wan', 'vpn_peer'].includes(node.meraki?.kind ?? '');
}

/** One remote user of a SASE cloud (a Cato Client): drawn small, hundreds at a time. */
export function isRemoteUserNode(node: TopologyNode): boolean {
  return node.source === 'meraki' && node.meraki?.kind === 'user';
}

/** The node's drawn size (vis `size`, about its radius on the canvas). */
export function nodeSize(node: TopologyNode): number {
  return isMerakiEndpointNode(node) ? 11 : isRemoteUserNode(node) ? 14 : isManagedNode(node) ? 25 : 18;
}

/**
 * Integration node kinds whose snapshot key does not read as words. Any other
 * kind (`appliance`, `wan`, `cloud`...) is shown as it is.
 */
const NODE_KIND_LABELS: Record<string, string> = {
  epg: 'endpoint group',
  aci_out: 'external connection',
  vpn_peer: 'VPN peer',
  vpn_server: 'VPN server',
};

/** Display name of an integration node kind (or a node's role), for tooltips, the details panel and search. */
export function nodeKindLabel(kind?: string | null): string {
  const key = String(kind ?? '');
  return NODE_KIND_LABELS[key] ?? key;
}

// Integration node kinds drawn with a device icon, not a bare shape: a VPN
// server (an OpenVPN instance on an OPNsense firewall) is a service, drawn
// as a server.
const KIND_ICON: Record<string, string> = {
  vpn_server: ICON_MAP.server,
};

/** The icon an integration node kind is drawn with, if it has one (the legend shows the same icon). */
export function nodeKindIconUrl(kind?: string | null): string | undefined {
  return KIND_ICON[String(kind ?? '')];
}

export function nodeIconUrl(node: TopologyNode): string | undefined {
  if (node.source === 'meraki') {
    const kindIcon = nodeKindIconUrl(node.meraki?.kind);
    if (kindIcon) return kindIcon;
  }
  const cat = (node.device_category || '').toLowerCase();
  if (cat && ICON_MAP[cat]) return ICON_MAP[cat];
  const typeRole = DEVICE_TYPE_ROLES[node.device_type ?? ''];
  if (typeRole) return ICON_MAP[typeRole];
  if (node.device_type && FIREWALL_DEVICE_TYPES.has(node.device_type)) return ICON_MAP.firewall;
  // An inventory host that is a device of an integration, with no role of
  // its own (added as ICMP-only): the role the integration gives it, so it
  // keeps the icon it had before it was a host.
  const sourceRole = (node.source_category || '').toLowerCase();
  if (sourceRole && ICON_MAP[sourceRole]) return ICON_MAP[sourceRole];
  if (node.source === 'meraki') return undefined;
  if (!node.in_inventory) return ICON_MAP.unknown;
  return undefined;
}

export function merakiNodeShape(node: TopologyNode): string {
  const kind = node.meraki?.kind;
  if (kind === 'wan') return 'triangleDown';
  if (kind === 'vpn_peer') return 'hexagon';
  // A SASE cloud: its PoPs and backbone, and the remote-user group.
  if (kind === 'cloud' || kind === 'aci_out') return 'hexagon';
  if (kind === 'epg') return 'dot';
  if (kind === 'users') return 'star';
  // A VPC's own router.
  if (kind === 'vpc') return 'diamond';
  return 'square';
}

export function nodeShape(deviceType?: string | null): string {
  if (deviceType && FIREWALL_DEVICE_TYPES.has(deviceType)) return 'triangle';
  if (deviceType && ['cisco_ios', 'juniper_junos', 'arista_eos'].includes(deviceType)) {
    return 'diamond';
  }
  return 'dot';
}

/** The shape of a node drawn without an icon. */
export function nodeShapeOf(node: TopologyNode): string {
  if (node.source === 'meraki') return merakiNodeShape(node);
  const own = nodeShape(node.device_type);
  // A host with no shape of its own (added as ICMP-only) keeps its integration's.
  return own === 'dot' && isIntegrationHost(node) ? merakiNodeShape(node) : own;
}

/** `color` with another border, when highlighted and hovered too. */
export function withBorder(color: VendorColor, border: string): VendorColor {
  return {
    ...color,
    border,
    highlight: { ...color.highlight, border },
    hover: { ...color.hover, border },
  };
}

/** The colour of the vendor a device type belongs to, for the vendors that have one. */
function vendorColor(deviceType: string | null | undefined, tc: TopoThemeColors): VendorColor | undefined {
  const map: Record<string, VendorColor> = {
    cisco_ios: tc.cisco,
    cisco_asa: tc.cisco,
    cisco_ftd: tc.cisco,
    juniper_junos: tc.juniper,
    arista_eos: tc.arista,
    fortinet: tc.fortinet,
  };
  return deviceType ? map[deviceType] : undefined;
}

export function nodeColor(node: TopologyNode, tc: TopoThemeColors): VendorColor {
  if (isIntegrationNode(node)) {
    // A host of a vendor with a colour keeps it; any other (one added as
    // ICMP-only) keeps its integration's.
    const base = vendorColor(node.device_type, tc) ?? tc.meraki;
    // The integration reports device health; surface a problem as the node border.
    const problem = integrationProblem(node);
    const border = problem === 'offline' ? tc.status.danger : problem === 'alerting' ? tc.status.warning : '';
    return border ? withBorder(base, border) : base;
  }
  if (!node.in_inventory) {
    return {
      background: tc.externalBg,
      border: tc.externalBorder,
      highlight: { background: tc.externalHighlightBg, border: tc.externalHighlightBorder },
      hover: { background: tc.externalHighlightBg, border: tc.externalHighlightBorder },
    };
  }
  return vendorColor(node.device_type, tc) ?? tc.unknown;
}

export function edgeProtocolColor(protocol: string | null | undefined, tc: TopoThemeColors): EdgeColor {
  if (protocol === 'lldp' || protocol === 'fabric') return tc.edgeLldp;
  if (protocol === 'aci-attachment') return tc.edgeCloud;
  if (protocol === 'ospf') return tc.edgeOspf;
  if (protocol === 'bgp') return tc.edgeBgp;
  if (protocol === 'inferred-fdb') return tc.edgeInferred;
  // A management relationship (FMC to FTD, Panorama to firewall): no traffic, drawn faintly.
  if (protocol === 'management') return tc.edgeInferred;
  if (protocol === 'vpn' || protocol === 'vpn-ipsec') return tc.edgeVpn;
  if (protocol === 'wan') return tc.edgeWan;
  if (protocol === 'cloud') return tc.edgeCloud;
  return tc.edgeCdp;
}

const PROTOCOL_DASHES: Record<string, number[]> = {
  lldp: [8, 5],
  ospf: [12, 4, 4, 4],
  bgp: [4, 4],
  'inferred-fdb': [2, 4],
  vpn: [10, 6],
  'vpn-ipsec': [3, 5],
  wan: [4, 4],
  management: [2, 4],
};

/** The dash pattern a link of this protocol is drawn with; false for a solid line. */
export function edgeProtocolDashes(protocol: string | null | undefined): number[] | false {
  return PROTOCOL_DASHES[protocol ?? ''] ?? false;
}

/**
 * The status tone of an integration link (a VPN tunnel, WAN uplink or cloud
 * attachment): `danger` when its integration reports it down, `warning`
 * when degraded (an OPNsense gateway with loss or delay, a stale WireGuard
 * peer, a tunnel of a degraded Cato site). Null for a link that is up or has
 * no status (`active`, `ready`, `reachable`, `connecting`, `unknown`...),
 * which draws in its protocol's colour.
 */
export type EdgeStatusTone = 'danger' | 'warning';

const EDGE_STATUS_TONES: Record<string, EdgeStatusTone> = {
  unreachable: 'danger',
  failed: 'danger',
  degraded: 'warning',
};

export function edgeStatusTone(edge: TopologyEdge): EdgeStatusTone | null {
  return EDGE_STATUS_TONES[String(edge.status ?? '').toLowerCase()] ?? null;
}

/** A Meraki VPN tunnel or WAN uplink that the Dashboard reports as down. */
export function isEdgeDown(edge: TopologyEdge): boolean {
  return edgeStatusTone(edge) === 'danger';
}

/** The colour a down or degraded integration link is drawn in, from the theme's status colours; null for a healthy one. */
export function edgeStatusLinkColor(edge: TopologyEdge, status: TopoStatusColors): EdgeColor | null {
  const tone = edgeStatusTone(edge);
  return tone ? solidEdge(status[tone], 0.9) : null;
}

// ── Utilization color ramp ────────────────────────────────────────────────

/** Utilization ramp: the theme's success color at 0%, warning at 50%, danger at 100%. */
export function utilColor(pct: number, status: TopoStatusColors): EdgeColor {
  const hex = pct <= 50
    ? mixColors(status.success, status.warning, pct / 50)
    : mixColors(status.warning, status.danger, (pct - 50) / 50);
  return { color: hex, highlight: hex, hover: hex, opacity: 0.9 };
}

export function utilShadow(pct: number, status: TopoStatusColors): string {
  if (pct > 75) return withAlpha(status.danger, 0.4);
  if (pct > 50) return withAlpha(status.warning, 0.3);
  return withAlpha(status.success, 0.3);
}

export function formatBps(bps?: number | null): string {
  if (!bps || bps < 0) return '0 bps';
  if (bps >= 1e9) return (bps / 1e9).toFixed(1) + ' Gbps';
  if (bps >= 1e6) return (bps / 1e6).toFixed(1) + ' Mbps';
  if (bps >= 1e3) return (bps / 1e3).toFixed(1) + ' Kbps';
  return bps + ' bps';
}

// ── Interface name normalization & abbreviation ──────────────────────────

export function normalizeIfaceName(name?: string | null): string {
  let n = String(name || '').trim().toLowerCase();
  if (!n) return '';
  n = n.replace(/\s+/g, '');
  return n
    .replace(/twentyfivegig(?:abit)?e(?:thernet)?/g, 'twe')
    .replace(/hundredgig(?:abit)?e(?:thernet)?/g, 'hu')
    .replace(/fortygig(?:abit)?e(?:thernet)?/g, 'fo')
    .replace(/tengigabitethernet/g, 'te')
    .replace(/gigabitethernet/g, 'gi')
    .replace(/fastethernet/g, 'fa')
    .replace(/port-channel/g, 'po')
    .replace(/ethernet/g, 'eth');
}

export function abbreviateInterface(name?: string | null): string {
  if (!name) return '';
  return name
    .replace(/TwentyFiveGigE(?:thernet)?/gi, '25G')
    .replace(/HundredGigE(?:thernet)?/gi, '100G')
    .replace(/FortyGigabitEthernet/gi, '40G')
    .replace(/TenGigabitEthernet/gi, 'Te')
    .replace(/TwoGigabitEthernet/gi, '2G')
    .replace(/FiveGigabitEthernet/gi, '5G')
    .replace(/GigabitEthernet/gi, 'Gi')
    .replace(/FastEthernet/gi, 'Fa')
    .replace(/Port-channel/gi, 'Po')
    .replace(/Loopback/gi, 'Lo')
    .replace(/Vlan/gi, 'Vl')
    .replace(/Ethernet/gi, 'Eth');
}

export function stpPortKey(hostId: number | string, iface?: string | null): string {
  return `${String(hostId)}|${normalizeIfaceName(iface)}`;
}

export interface StpStyle {
  color: EdgeColor;
  width: number;
  dashes: false | number[];
  shadow: string;
}

function solidEdge(color: string, opacity: number): EdgeColor {
  return { color, highlight: color, hover: color, opacity };
}

export type StpTone = 'success' | 'warning' | 'danger';

/** The status tone of an STP port state: forwarding is fine, learning is in transition, blocking is not passing traffic. Null for a state that is not known. */
export function stpTone(state: string | null | undefined): StpTone | null {
  const s = String(state || '').toLowerCase();
  if (s === 'forwarding') return 'success';
  if (s === 'learning' || s === 'listening') return 'warning';
  if (s === 'blocking' || s === 'discarding' || s === 'disabled' || s === 'broken') return 'danger';
  return null;
}

export function stpStyle(state: string | null | undefined, status: TopoStatusColors): StpStyle | null {
  const tone = stpTone(state);
  if (tone === 'success') {
    return {
      color: solidEdge(status.success, 0.9),
      width: 4,
      dashes: false,
      shadow: withAlpha(status.success, 0.35),
    };
  }
  if (tone === 'warning') {
    return {
      color: solidEdge(status.warning, 0.95),
      width: 4,
      dashes: [6, 4],
      shadow: withAlpha(status.warning, 0.35),
    };
  }
  if (tone === 'danger') {
    return {
      color: solidEdge(status.danger, 0.95),
      width: 6,
      dashes: [4, 3],
      shadow: withAlpha(status.danger, 0.45),
    };
  }
  return null;
}

// ── BFS shortest path ─────────────────────────────────────────────────────

export function bfsShortestPath(
  startId: number | string,
  endId: number | string,
  edges: TopologyEdge[],
): (number | string)[] | null {
  const adj = new Map<number | string, (number | string)[]>();
  for (const e of edges) {
    if (!adj.has(e.from)) adj.set(e.from, []);
    if (!adj.has(e.to)) adj.set(e.to, []);
    adj.get(e.from)!.push(e.to);
    adj.get(e.to)!.push(e.from);
  }
  const visited = new Set<number | string>([startId]);
  const queue: (number | string)[][] = [[startId]];
  while (queue.length) {
    const path = queue.shift()!;
    const cur = path[path.length - 1];
    if (cur === endId) return path;
    for (const nb of adj.get(cur) || []) {
      if (!visited.has(nb)) {
        visited.add(nb);
        queue.push([...path, nb]);
      }
    }
  }
  return null;
}

export function nodeTitle(node: TopologyNode): string {
  const modelInfo = node.model ? `\nModel: ${node.model}` : '';
  const categoryInfo = node.device_category ? `\nRole: ${node.device_category}` : '';
  const ipamSubnet = node.ipam_subnet || '';
  const hasPct = node.ipam_utilization_pct != null && !Number.isNaN(Number(node.ipam_utilization_pct));
  const ipamPct = hasPct ? `${Math.round(Number(node.ipam_utilization_pct))}%` : 'n/a';
  const ipamInfo = ipamSubnet ? `\nIPAM: ${ipamSubnet} (${ipamPct})` : '';
  const instance = node.instance;
  const instanceInfo = instance ? `\nInstance: ${instance.id}${instance.subnet ? ` · ${instance.subnet}` : ''}` : '';
  if (node.source === 'meraki') {
    const site = node.meraki?.site_name ? `\nSite: ${node.meraki.site_name}` : '';
    // An AWS node's site already is its VPC; another integration's names it here.
    const vpcInfo = instance?.vpc && node.meraki?.provider !== 'aws' ? `\nVPC: ${instance.vpc}` : '';
    return `${node.label}\n${node.ip || ''}\n${providerLabel(node.meraki?.provider)} ${nodeKindLabel(node.meraki?.kind) || 'device'} · ${node.meraki?.status ?? 'unknown'}${modelInfo}${site}${instanceInfo}${vpcInfo}\nDrag to move · Right-click to unpin`;
  }
  const vpcInfo = instance?.vpc ? `\nVPC: ${instance.vpc}` : '';
  // A host that is an integration's device: what the integration says of it too.
  const ref = isIntegrationHost(node) ? node.meraki : null;
  const sourceInfo = ref ? `\n${providerLabel(ref.provider)} ${nodeKindLabel(ref.kind) || 'device'} · ${ref.status}` : '';
  const siteInfo = ref?.site_name ? `\nSite: ${ref.site_name}` : '';
  return `${node.label}\n${node.ip || ''}${sourceInfo}\nType: ${node.device_type ?? ''}${categoryInfo}${modelInfo}${node.group_name ? '\nGroup: ' + node.group_name : ''}${siteInfo}${node.in_inventory ? '' : '\n(External)'}${ipamInfo}${instanceInfo}${vpcInfo}\nDrag to move · Right-click to unpin`;
}

// ── Source filter ────────────────────────────────────────────────────────

/**
 * Which part of the map to show: everything, the inventory, every
 * integration, or one integration (`provider:aws`, `provider:cato`, ...).
 */
export type SourceFilter = 'all' | 'inventory' | 'meraki' | `provider:${string}`;

export const PROVIDER_ORDER: readonly string[] = [...ORG_PROVIDERS, ...CLOUD_ACCOUNT_PROVIDERS];

/** The integration a node belongs to, or '' for an inventory-only node. */
export function nodeProvider(node: TopologyNode): string {
  return node.meraki ? node.meraki.provider || 'meraki' : '';
}

/** The integrations present on the map, in a stable order, for the filter menu. */
export function mapProviders(data: TopologyData | undefined): string[] {
  const found = new Set((data?.nodes ?? []).map(nodeProvider).filter(Boolean));
  const known = PROVIDER_ORDER.filter((p) => found.has(p));
  const others = [...found].filter((p) => !PROVIDER_ORDER.includes(p)).sort();
  return [...known, ...others];
}

const TUNNEL_PROTOCOLS = new Set(['vpn', 'vpn-ipsec']);

export function filterBySource(data: TopologyData | undefined, filter: SourceFilter): TopologyData | undefined {
  if (!data || filter === 'all') return data;
  const only = filter.startsWith('provider:') ? filter.slice('provider:'.length) : '';
  const keepNode = (n: TopologyNode): boolean => {
    if (only) return nodeProvider(n) === only || !!n.also_providers?.includes(only);
    return filter === 'meraki' ? !!n.meraki : n.source !== 'meraki';
  };
  const kept = new Set(data.nodes.filter(keepNode).map((n) => n.id));
  // A device another integration runs here (a Cato vSocket on an AWS
  // instance) keeps its tunnels into that integration's cloud (its PoP), so
  // one source still shows where its VPN goes.
  const guestEdges = new Set<TopologyEdge['id']>();
  if (only) {
    const byId = new Map(data.nodes.map((n) => [n.id, n]));
    const guest = (id: TopologyNode['id']) => kept.has(id) && nodeProvider(byId.get(id)!) !== only;
    const isCloud = (id: TopologyNode['id']) => byId.get(id)?.meraki?.kind === 'cloud';
    for (const e of data.edges) {
      if (!TUNNEL_PROTOCOLS.has(e.protocol ?? '')) continue;
      for (const [near, far] of [[e.from, e.to], [e.to, e.from]]) {
        if (guest(near) && isCloud(far)) guestEdges.add(e.id);
      }
    }
    for (const e of data.edges) {
      if (guestEdges.has(e.id)) kept.add(e.from).add(e.to);
    }
  }
  const nodes = data.nodes.filter((n) => kept.has(n.id));
  const edges = data.edges.filter((e) => {
    if (guestEdges.has(e.id)) return true;
    if (!kept.has(e.from) || !kept.has(e.to)) return false;
    if (only) return e.source !== 'meraki' || (e.provider || 'meraki') === only;
    return filter === 'meraki' || e.source !== 'meraki';
  });
  return { ...data, nodes, edges };
}

/**
 * The map without the end devices (phones, servers, cameras) CDP / LLDP found
 * on access ports, unless `show`: a large site has hundreds of them, each a
 * leaf that tells nothing about how the network is cabled.
 */
export function withoutEndDevices(data: TopologyData | undefined, show: boolean): TopologyData | undefined {
  if (!data || show || !data.nodes.some((n) => n.end_device)) return data;
  const hidden = new Set(data.nodes.filter((n) => n.end_device).map((n) => n.id));
  return {
    ...data,
    nodes: data.nodes.filter((n) => !hidden.has(n.id)),
    edges: data.edges.filter((e) => !hidden.has(e.from) && !hidden.has(e.to)),
  };
}

/** Text the toolbar search box matches locally, before the server-side deep search. */
export function nodeSearchText(node: TopologyNode): string {
  return [
    node.label,
    node.ip,
    node.model,
    node.group_name,
    node.device_type,
    node.meraki?.serial,
    node.meraki?.site_name,
    node.meraki?.instance_id,
    node.instance?.id,
    // "VPN server" / "VPN peer": the kinds whose names say what they are.
    NODE_KIND_LABELS[node.meraki?.kind ?? ''],
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
}

export function merakiNodeKey(orgRef: number, nodeId: string): string {
  return `${orgRef}|${nodeId}`;
}

/**
 * Map node of every snapshot reference on the map, by `merakiNodeKey`: each
 * integration node under its own reference, each inventory host under
 * (INVENTORY_ORG_REF, host id), and the snapshot nodes collapsed into another
 * node (`also_refs`) under that node; a node's own reference wins.
 */
export function merakiNodeIndex(nodes: TopologyNode[]): Map<string, TopologyNode> {
  const index = new Map<string, TopologyNode>();
  for (const n of nodes) {
    if (n.meraki) index.set(merakiNodeKey(n.meraki.org_ref, n.meraki.node_id), n);
    if (n.in_inventory && typeof n.id === 'number') index.set(merakiNodeKey(INVENTORY_ORG_REF, String(n.id)), n);
  }
  for (const n of nodes) {
    for (const ref of n.also_refs ?? []) {
      const key = merakiNodeKey(ref.org_ref, ref.node_id);
      if (!index.has(key)) index.set(key, n);
    }
  }
  return index;
}

/**
 * The map node ids an inventory host had while it was only an integration's
 * node: the backend's `meraki_graph_id` of each of its snapshot references.
 * A position pinned under one of them is the host's.
 */
export function formerNodeIds(node: TopologyNode): string[] {
  if (!node.in_inventory) return [];
  const refs = [...(node.meraki ? [node.meraki] : []), ...(node.also_refs ?? [])];
  return refs.map((ref) => `meraki:${ref.org_ref}:${ref.node_id}`);
}

/**
 * The positions hosts carry over from the ids they had before they were
 * hosts, by host id: one for each host with none saved under its own id.
 */
export function carriedPositions(nodes: TopologyNode[], saved: TopologyPositions): TopologyPositions {
  const carried: TopologyPositions = {};
  for (const node of nodes) {
    if (saved[String(node.id)]) continue;
    const former = formerNodeIds(node).find((id) => saved[id]);
    if (former) carried[String(node.id)] = saved[former];
  }
  return carried;
}

/** The message of a thrown value: an Error's message, anything else as text. */
export function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
