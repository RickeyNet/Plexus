import { ORG_PROVIDERS, type MerakiSubnet, type PathAppSuggestion, type PathUserSuggestion, type TopologySource } from '@/api/meraki';
import type { TopologyEdge, TopologyNode } from '@/api/topology';

import { isEdgeDown, isRemoteUserNode, providerLabel, PROVIDER_INVENTORY } from './helpers';
import { layoutGroupKey, siteBoxName } from './layout';
import { searchHost } from './merakiHelpers';

// Path mode: how a set of picked devices / sites reach one another over the
// links on the map. The path drawn follows topology (cables, uplinks, VPN
// tunnels that are up), not route tables. A leg between two subnets or
// addresses is also traced by the server hop by hop through each device's
// routes, policies and NAT (pathTrace.ts).

export type NodeId = number | string;

/** Most endpoints a path can connect (every pair is traced). */
export const MAX_PATH_ENDPOINTS = 6;

// A non-Meraki IPsec tunnel is only taken when no AutoVPN/cabled way exists
// that is about as short.
const THIRD_PARTY_VPN_COST = 2;

export interface PathSite {
  key: string;
  name: string;
  /** The device that stands for the site: its appliance, else a switch. */
  gateway: NodeId;
}

export interface PathLeg {
  from: NodeId;
  to: NodeId;
  /** Devices from `from` to `to`, both included; null when unreachable. */
  path: NodeId[] | null;
  /** Protocol of the link taken into each device after the first. */
  via: string[];
  /** Every live link between consecutive devices of `path`. */
  edgeIds: NodeId[];
}

/**
 * Something picked for the path: a device, a site's gateway, a subnet's owner,
 * or an internet application or domain (`app`), which is not on the map.
 */
export interface PathPick {
  key: string;
  /** The map device that stands for the pick; absent for an internet application. */
  node?: NodeId;
  label: string;
  subnet?: MerakiSubnet;
  /** The address typed to pick `subnet`, when it is narrower than the subnet; with no `subnet`, an address in none that is collected (`addressPick`). */
  address?: string;
  /**
   * An internet application or domain (`YouTube`, `youtube.com`), traced as
   * the destination of its legs whichever order it was picked in.
   */
  app?: string;
}

/** The address of a host entry of the index (`192.0.2.10/32` -> `192.0.2.10`); a wider network as it is. */
export function hostAddress(subnet: Pick<MerakiSubnet, 'cidr'>): string {
  return subnet.cidr.replace(/\/32$/, '');
}

/** Who a remote user's row is; a row from older data has only its own name. */
function userFields(subnet: MerakiSubnet): { name: string; email: string; device: string } {
  return { name: subnet.user?.name || subnet.name, email: subnet.user?.email ?? '', device: subnet.user?.device ?? '' };
}

/** The pick of a remote user's own address, under the user's `name`. */
function userAddressPick(subnet: MerakiSubnet, node: NodeId, name: string): PathPick {
  const address = hostAddress(subnet);
  return {
    key: `s:${subnet.org_ref}:${address}:${subnet.node_id}`,
    node,
    label: `${name} (${address})${subnet.site_name ? ` · ${subnet.site_name}` : ''}`,
    subnet,
    address,
  };
}

/**
 * The pick a click on a remote user (a Cato or Appgate client) makes: the
 * user's own address, so the leg is traced hop by hop like a typed address,
 * since a user has exactly one. The same pick as typing the address or the
 * user's name (`subnetPick`), so the ways meet in one entry. Null for any other node, and for a user whose
 * address is not in `subnets` (a snapshot collected before the index had it).
 */
export function userPick(node: TopologyNode, subnets: MerakiSubnet[]): PathPick | null {
  const ref = node.meraki;
  if (!ref || !isRemoteUserNode(node)) return null;
  const subnet = subnets.find((s) => s.kind === 'user' && s.org_ref === ref.org_ref && s.node_id === ref.node_id);
  if (!subnet) return null;
  return userAddressPick(subnet, node.id, subnet.user?.name || node.label || hostAddress(subnet));
}

/**
 * The pick of `subnet` at its owner `node` for the text typed to find it: the
 * typed address is kept when it is narrower than the subnet, so the trace
 * matches rules against that address rather than the whole subnet. A remote
 * user's row is the user, whatever was typed to find it.
 */
export function subnetPick(subnet: MerakiSubnet, node: NodeId, typed: string): PathPick {
  if (subnet.kind === 'user') return userAddressPick(subnet, node, userFields(subnet).name);
  const text = typed.trim();
  const address = isAddressText(text) && text !== subnet.cidr ? text : undefined;
  return {
    key: `s:${subnet.org_ref}:${address ?? subnet.cidr}:${subnet.node_id}`,
    node,
    label: `${address ?? subnet.cidr} · ${subnet.site_name || subnet.name}`,
    subnet,
    address,
  };
}

/** What tells one collected subnet from every other: its source, its owner and its range. */
export function subnetKey(subnet: MerakiSubnet): string {
  return `${subnet.org_ref}|${subnet.node_id}|${subnet.cidr}`;
}

/**
 * The pick of `subnet` at its own map node in `owners` (by `subnetKey`, as
 * two subnets may read alike in the picker), or null when its owner is not on
 * the map. `typed` as in `subnetPick`.
 */
export function ownedSubnetPick(subnet: MerakiSubnet, owners: ReadonlyMap<string, NodeId>, typed: string): PathPick | null {
  const owner = owners.get(subnetKey(subnet));
  return owner === undefined ? null : subnetPick(subnet, owner, typed);
}

/**
 * The picks of a recorded trace with each remote user's made again: an older
 * trace holds a user under the subnet typed (`10.88.0.14/32 · PoP New York`),
 * which a click or a name would not recognise as the same user. The row as
 * collected now is used when it still has the recorded address. A trace that
 * holds one user both ways keeps the first.
 */
export function currentPicks(picks: PathPick[], subnets: MerakiSubnet[]): PathPick[] {
  const current = picks.map((pick) => {
    const { subnet: kept, node } = pick;
    if (kept?.kind !== 'user' || node === undefined) return pick;
    const now = subnets.find(
      (s) => s.kind === 'user' && s.org_ref === kept.org_ref && s.node_id === kept.node_id && s.cidr === kept.cidr,
    );
    return subnetPick(now ?? kept, node, '');
  });
  const keys = current.map(({ key }) => key);
  return current.filter((_pick, index) => keys.indexOf(keys[index]) === index);
}

/**
 * The pick of an address no collected subnet holds, at the map device that
 * has it as its own when there is one: the server traces it by the address.
 */
export function addressPick(address: string, device?: TopologyNode): PathPick {
  return { key: `i:${address}`, node: device?.id, label: device ? `${address} · ${device.label}` : address, address };
}

export interface PickLeg {
  from: PathPick;
  to: PathPick;
  path: NodeId[] | null;
  /** Both picks live on the same device (two VLANs of one appliance). */
  sameDevice: boolean;
  /** Reasons the drawn path may not carry the picked subnets. */
  notes: string[];
  /** Links the drawn path runs over. */
  edgeIds: NodeId[];
  /** One end is not on the map (an internet application, an address in no collected subnet): no path is drawn for the leg. */
  internet: boolean;
}

export interface PickResult {
  legs: PickLeg[];
  nodeIds: Set<NodeId>;
  edgeIds: Set<NodeId>;
}

export interface PathResult {
  legs: PathLeg[];
  nodeIds: Set<NodeId>;
  edgeIds: Set<NodeId>;
}

// A VPC's own router stands for the VPC even when it holds an appliance.
const GATEWAY_ORDER = ['vpc', 'appliance', 'switch', 'wireless'];
// Stubs, neighbors, VPN peers and servers, and the nodes of a SASE cloud stand for no site.
const NOT_A_SITE_DEVICE = new Set(['wan', 'external', 'vpn_peer', 'vpn_server', 'cloud', 'users', 'user', 'epg', 'aci_out']);

/** Meraki sites that can be picked as a path endpoint, by name. */
export function pathSites(nodes: TopologyNode[]): PathSite[] {
  const best = new Map<string, { site: PathSite; rank: number }>();
  for (const node of nodes) {
    const ref = node.meraki;
    if (!ref?.site_id || NOT_A_SITE_DEVICE.has(ref.kind)) continue;
    const order = GATEWAY_ORDER.indexOf(ref.kind);
    const rank = order === -1 ? GATEWAY_ORDER.length : order;
    const key = layoutGroupKey(node);
    const seen = best.get(key);
    if (!seen || rank < seen.rank) {
      best.set(key, { site: { key, name: siteBoxName(ref) || ref.site_id, gateway: node.id }, rank });
    }
  }
  return [...best.values()]
    .map((entry) => entry.site)
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }));
}

function edgeCost(edge: TopologyEdge): number {
  return edge.protocol === 'vpn-ipsec' ? THIRD_PARTY_VPN_COST : 1;
}

// A management relationship (an FMC and the FTDs it manages, a Panorama and
// its firewalls) carries no traffic: two headends are not joined through
// their manager.
const NO_TRAFFIC_PROTOCOLS = new Set(['management']);

/** Trace every pair of `endpoints` over the links that are up. */
export function connectEndpoints(endpoints: NodeId[], edges: TopologyEdge[]): PathResult {
  const result: PathResult = { legs: [], nodeIds: new Set(endpoints), edgeIds: new Set() };
  if (endpoints.length < 2) return result;

  const adjacency = new Map<NodeId, { to: NodeId; cost: number }[]>();
  const attachmentEnds = new Set<NodeId>();
  // Keep the links to highlight in traversal order: opposite BFD sessions
  // can have different states and always have different IDs.
  const between = new Map<string, NodeId[]>();
  const cheapest = new Map<string, { cost: number; protocol: string }>();
  const pairKey = (a: NodeId, b: NodeId) => JSON.stringify([a, b]);
  const link = (a: NodeId, b: NodeId, edge: TopologyEdge) => {
    const cost = edgeCost(edge);
    const list = adjacency.get(a);
    if (list) list.push({ to: b, cost });
    else adjacency.set(a, [{ to: b, cost }]);
    const key = pairKey(a, b);
    const ids = between.get(key);
    if (ids) ids.push(edge.id);
    else between.set(key, [edge.id]);
    if (cost < (cheapest.get(key)?.cost ?? Infinity)) cheapest.set(key, { cost, protocol: edge.protocol ?? '' });
  };
  for (const edge of edges) {
    if (edge.from === edge.to || isEdgeDown(edge) || NO_TRAFFIC_PROTOCOLS.has(edge.protocol ?? '')) continue;
    // The APIC projection draws each attachment from the group or Out to
    // its leaf. That logical end never switches traffic between leaves.
    if (edge.protocol === 'aci-attachment') attachmentEnds.add(edge.from);
    const directed = edge.provider === 'cisco_sdwan' && edge.protocol === 'vpn';
    if (directed && edge.status !== 'reachable') continue;
    link(edge.from, edge.to, edge);
    if (!directed) link(edge.to, edge.from, edge);
  }

  // Costs are 1 or 2, so a bucket per distance is a full priority queue.
  const shortestFrom = (source: NodeId): Map<NodeId, NodeId | null> => {
    const parent = new Map<NodeId, NodeId | null>();
    const dist = new Map<NodeId, number>([[source, 0]]);
    const buckets: [NodeId, NodeId | null][][] = [[[source, null]]];
    for (let d = 0; d < buckets.length; d++) {
      for (const [id, via] of buckets[d] ?? []) {
        if (parent.has(id) || dist.get(id) !== d) continue;
        parent.set(id, via);
        if (id !== source && attachmentEnds.has(id)) continue;
        for (const next of adjacency.get(id) ?? []) {
          const nd = d + next.cost;
          if (parent.has(next.to) || (dist.get(next.to) ?? Infinity) <= nd) continue;
          dist.set(next.to, nd);
          (buckets[nd] ??= []).push([next.to, id]);
        }
      }
    }
    return parent;
  };

  for (let i = 0; i < endpoints.length - 1; i++) {
    const parent = shortestFrom(endpoints[i]);
    for (let j = i + 1; j < endpoints.length; j++) {
      const target = endpoints[j];
      if (!parent.has(target)) {
        result.legs.push({ from: endpoints[i], to: target, path: null, via: [], edgeIds: [] });
        continue;
      }
      const path: NodeId[] = [];
      for (let at: NodeId | null = target; at !== null; at = parent.get(at) ?? null) path.push(at);
      path.reverse();
      const via = path.slice(1).map((id, idx) => cheapest.get(pairKey(path[idx], id))?.protocol ?? '');
      const edgeIds = path.slice(1).flatMap((id, idx) => between.get(pairKey(path[idx], id)) ?? []);
      result.legs.push({ from: endpoints[i], to: target, path, via, edgeIds });
      for (const id of path) result.nodeIds.add(id);
      for (const edgeId of edgeIds) result.edgeIds.add(edgeId);
    }
  }
  return result;
}

const TUNNEL_PROTOCOLS = new Set(['vpn', 'vpn-ipsec']);

function subnetNotes(pick: PathPick, tunnels: number): string[] {
  const subnet = pick.subnet;
  if (!subnet || !tunnels) return [];
  if (subnet.kind === 'peer') {
    return tunnels > 1
      ? [`${subnet.cidr} is behind a non-Meraki VPN peer: only a site with its own tunnel to that peer reaches it, the route is not passed on over AutoVPN.`]
      : [];
  }
  return subnet.in_vpn === false
    ? [`${subnet.cidr} is not advertised into the VPN at ${subnet.site_name || 'its site'}, so a tunnel will not carry it.`]
    : [];
}

/** The map devices of `picks`, once each; an internet application has none. */
export function pickNodes(picks: PathPick[]): NodeId[] {
  return [...new Set(picks.flatMap((p) => (p.node === undefined ? [] : [p.node])))];
}

/**
 * Trace every pair of picks; two picks on one device need no path, and a leg
 * to an internet application has none on the map (only its trace).
 */
export function connectPicks(picks: PathPick[], edges: TopologyEdge[]): PickResult {
  // A, B, another pick at A needs both A → B and B → A.
  const traced = connectEndpoints(picks.flatMap((p) => (p.node === undefined ? [] : [p.node])), edges);
  const legs: PickLeg[] = [];
  for (let i = 0; i < picks.length - 1; i++) {
    for (let j = i + 1; j < picks.length; j++) {
      const from = picks[i];
      const to = picks[j];
      if (from.node === undefined || to.node === undefined) {
        legs.push({ from, to, path: null, sameDevice: false, notes: [], edgeIds: [], internet: true });
        continue;
      }
      if (from.node === to.node) {
        legs.push({ from, to, path: [from.node], sameDevice: true, notes: [], edgeIds: [], internet: false });
        continue;
      }
      const leg = traced.legs.find((l) => l.from === from.node && l.to === to.node);
      const path = leg?.path ?? null;
      const tunnels = (leg?.via ?? []).filter((p) => TUNNEL_PROTOCOLS.has(p)).length;
      legs.push({
        from,
        to,
        path,
        sameDevice: false,
        notes: [...subnetNotes(from, tunnels), ...subnetNotes(to, tunnels)],
        edgeIds: leg?.edgeIds ?? [],
        internet: false,
      });
    }
  }
  return { legs, nodeIds: traced.nodeIds, edgeIds: traced.edgeIds };
}

export interface TrafficFilter {
  /** tcp / udp / icmp; empty for any traffic. */
  protocol: string;
  port?: number;
}

/**
 * Traffic typed as `tcp/443`, `udp 53`, `443` (TCP), `icmp` or nothing (any
 * traffic). Null when the text is none of these.
 */
export function parseTraffic(text: string): TrafficFilter | null {
  const wanted = text.trim().toLowerCase();
  if (!wanted || wanted === 'any' || wanted === 'all') return { protocol: '' };
  const match = /^(?:(tcp|udp|icmp)(?:\s*[/:\s]\s*(\d{1,5}))?|(\d{1,5}))$/.exec(wanted);
  if (!match) return null;
  const protocol = match[1] ?? 'tcp';
  const digits = match[2] ?? match[3];
  if (digits === undefined) return { protocol };
  const port = Number(digits);
  return protocol === 'icmp' || port > 65535 ? null : { protocol, port };
}

/** Text of a subnet in the picker; unique per (subnet, owner). */
export function subnetOptionLabel(subnet: MerakiSubnet): string {
  // A remote user is looked for by who they are, so the entry leads with that.
  if (subnet.kind === 'user' && subnet.user) {
    const { name, email } = userFields(subnet);
    return [`${name} (${hostAddress(subnet)})`, subnet.site_name, email].filter(Boolean).join(' - ');
  }
  // A subnet with no site is behind a VPN peer, or on an inventory host with no group.
  const site = subnet.site_name || (subnet.provider === PROVIDER_INVENTORY ? 'Inventory' : 'VPN peer');
  return `${subnet.cidr} - ${site} - ${subnet.name}`;
}

/**
 * Where a subnet is, for choosing among several: its site, for a cloud
 * network with its account, as two accounts may name a VPC alike.
 */
export function subnetPlace(subnet: MerakiSubnet): string {
  const { account, site_name: site } = subnet;
  return account && site && !site.startsWith(`${account} / `) ? `${account} / ${site}` : site;
}

/**
 * Name of every snapshot source (a Meraki organization, a Cato account, ...)
 * by the org_ref its subnets carry. A cloud account is left out: its id is
 * not an org_ref, and its subnets name the account themselves.
 */
export function sourceNames(sources: TopologySource[]): Map<number, string> {
  const names = new Map<number, string>();
  for (const s of sources) {
    if (s.id !== null && s.name && (ORG_PROVIDERS as readonly string[]).includes(s.type)) names.set(s.id, s.name);
  }
  return names;
}

/**
 * The source that holds a subnet, for telling apart two that read alike: its
 * name in `names` (`sourceNames`), else its integration: a cloud, the
 * inventory, or a source whose name is not loaded.
 */
function subnetSource(subnet: MerakiSubnet, names?: ReadonlyMap<number, string>): string {
  return names?.get(subnet.org_ref) || providerLabel(subnet.provider);
}

/**
 * Text of a subnet in an "is at" picker: the picker entry, with the account
 * of a cloud network and the device of a user, who may be connected from two,
 * then the source that holds it, as two sources may have the same range at a
 * site and subnet named alike.
 */
export function subnetChoiceLabel(subnet: MerakiSubnet, names?: ReadonlyMap<number, string>): string {
  const label = subnetOptionLabel({ ...subnet, site_name: subnetPlace(subnet) });
  const device = subnet.kind === 'user' && subnet.user?.device ? ` - ${subnet.user.device}` : '';
  return `${label}${device} (${subnetSource(subnet, names)})`;
}

/** What Path Mode says when the typed address or network is at several places. */
export function severalPlacesNote(typed: string, found: MerakiSubnet[]): string {
  const places = [...new Set(found.map((s) => subnetPlace(s) || s.name))];
  const listed = `${places.slice(0, 4).join(', ')}${places.length > 4 ? ', ...' : ''}`;
  // Cloud networks may hold it in ranges of different sizes.
  const where = found.every((s) => s.cidr === found[0].cidr) ? `in ${found[0].cidr}, which exists at` : 'at';
  return `${typed.trim()} is ${where} ${found.length} places (${listed}) - pick the one you mean in "is at".`;
}

/** The Path Mode prompt, naming the site and subnet inputs that are shown. */
export function pathModeHint(hasSites: boolean, hasSubnets: boolean): string {
  const extra = hasSites && hasSubnets
    ? 'sites, subnets and internet applications'
    : hasSites
      ? 'sites'
      : hasSubnets
        ? 'subnets, IP addresses or internet applications'
        : '';
  return `Click two or more devices on the map${extra ? `, or add ${extra},` : ''} to see how they reach one another.`;
}

function parseV4(text: string): { addr: number; len: number } | null {
  const match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?:\/(\d{1,2}))?$/.exec(text.trim());
  if (!match) return null;
  const octets = match.slice(1, 5).map(Number);
  const len = match[5] === undefined ? 32 : Number(match[5]);
  if (octets.some((o) => o > 255) || len > 32) return null;
  return { addr: ((octets[0] << 24) | (octets[1] << 16) | (octets[2] << 8) | octets[3]) >>> 0, len };
}

/** Whether `text` is an IPv4 or IPv6 address or network rather than a name. */
export function isAddress(text: string): boolean {
  return isAddressText(text) || /^(?=.*:.*:)[\da-f:.]+(?:\/\d{1,3})?$/i.test(text.trim());
}

/** Whether `text` is an IPv4 address or network rather than a name. */
export function isAddressText(text: string): boolean {
  return parseV4(text) !== null;
}

/** Whether a subnet is a cloud network's: a subnet of a VPC or VNet, or the private address of a machine or service in one. */
function isCloudSubnet(subnet: MerakiSubnet): boolean {
  return subnet.kind === 'subnet' || subnet.kind === 'host';
}

/** The device or cloud network that owns a subnet. */
function networkKey(subnet: MerakiSubnet): string {
  return `${subnet.org_ref}|${subnet.node_id}`;
}

function prefix(addr: number, len: number): number {
  return len === 0 ? 0 : addr >>> (32 - len);
}

/** The subnets whose picker entry `text` spells out: several when two sources name a subnet alike. */
export function subnetsLabelled(text: string, subnets: MerakiSubnet[]): MerakiSubnet[] {
  const wanted = text.trim();
  return wanted ? subnets.filter((s) => subnetOptionLabel(s) === wanted) : [];
}

/**
 * Subnets `text` stands for: those whose picker entry it spells out, else the
 * most specific subnets containing the typed IPv4 address or network (several
 * when sites overlap). Cloud networks (VPCs, VNets) are not ranked against one
 * another: when one of them wins, the best subnet of every other that holds
 * the address comes back too, since a collected host in one says nothing
 * about the same address in another. A cloud host still beats the range a
 * Cato or Meraki site or a static route declares. The server's trace does
 * the same (`Tracer._holders`).
 */
export function findSubnets(text: string, subnets: MerakiSubnet[]): MerakiSubnet[] {
  const wanted = text.trim();
  if (!wanted) return [];
  const exact = subnetsLabelled(wanted, subnets);
  if (exact.length) return exact;
  const query = parseV4(wanted);
  if (!query) return [];
  let best = -1;
  let found: MerakiSubnet[] = [];
  const clouds = new Map<string, { len: number; subnet: MerakiSubnet }>();
  for (const subnet of subnets) {
    const net = parseV4(subnet.cidr);
    if (!net || net.len > query.len || prefix(net.addr, net.len) !== prefix(query.addr, net.len)) continue;
    if (isCloudSubnet(subnet) && net.len > (clouds.get(networkKey(subnet))?.len ?? -1)) {
      clouds.set(networkKey(subnet), { len: net.len, subnet });
    }
    if (net.len > best) {
      best = net.len;
      found = [subnet];
    } else if (net.len === best) {
      found.push(subnet);
    }
  }
  if (!found.some(isCloudSubnet)) return found;
  const held = new Set(found.map(networkKey));
  return [...found, ...[...clouds].filter(([key]) => !held.has(key)).map(([, hit]) => hit.subnet)];
}

/** The connected remote users whose name, email or device is `text`, case aside. */
export function findUsers(text: string, subnets: MerakiSubnet[]): MerakiSubnet[] {
  const wanted = text.trim().toLowerCase();
  if (!wanted) return [];
  return subnets.filter((s) => s.kind === 'user' && Object.values(userFields(s)).some((v) => v.toLowerCase() === wanted));
}

/** What a name, rather than an address, stands for: the hosts with that DNS name, else the connected users. */
export function findByName(text: string, subnets: MerakiSubnet[]): MerakiSubnet[] {
  const hosts = findNamedHosts(text, subnets);
  return hosts.length ? hosts : findUsers(text, subnets);
}

/** What Path Mode says when the typed user name, email or device is at several addresses. */
export function severalUsersNote(typed: string, found: MerakiSubnet[]): string {
  const addresses = found.map(hostAddress);
  const listed = `${addresses.slice(0, 4).join(', ')}${addresses.length > 4 ? ', ...' : ''}`;
  return `${typed.trim()} is connected at ${found.length} addresses (${listed}) - pick the one to trace in "is at".`;
}

/**
 * The known users who are not connected, so have no address to pick. One who
 * is also connected (another device, another source) is offered to pick instead.
 */
export function offlineUsers(items: PathUserSuggestion[], subnets: MerakiSubnet[]): PathUserSuggestion[] {
  const who = (name: string, email: string) => `${name}|${email}`.toLowerCase();
  const connected = new Set(
    subnets.filter((s) => s.kind === 'user').map((s) => who(userFields(s).name, userFields(s).email)),
  );
  return items.filter((u) => !u.connected && !connected.has(who(u.name, u.email)));
}

/** The known user `text` names in full (name, email or device), a connected one first. */
export function knownUser(text: string, items: PathUserSuggestion[]): PathUserSuggestion | undefined {
  const wanted = text.trim().toLowerCase();
  const named = items.filter((u) => [u.name, u.email, u.device].some((v) => v.toLowerCase() === wanted));
  return named.find((u) => u.connected) ?? named[0];
}

/**
 * What Path Mode says when a known user is typed who is not on the map: one who
 * is not connected has no address, and a VPN gateway's users (GlobalProtect,
 * a FTD's, OpenVPN) are not drawn, but their address is known.
 */
export function userNotOnMapNote(user: PathUserSuggestion): string {
  const state = !user.connected
    ? 'is not connected now, so there is no address to trace from'
    : user.address
      ? `is connected with the address ${user.address}, but is not a user on the map`
      : 'is connected, but the address is not collected';
  return `${user.name} ${state}. Add ${user.address ? 'that' : 'another'} address as the source and enter the name in "User name" to trace as this user.`;
}

/**
 * What Path Mode says to Enter on text that only users who are not connected
 * have in their name: it is not taken as an application, unless picked as one.
 */
export function offlineUsersNote(text: string, app: boolean): string {
  return `Known users who are not connected have names holding "${text}", and no address to trace from.${
    app ? ` To trace to ${text} as an application or domain, pick it at the end of the list.` : ''}`;
}

/** Users asked of the lookup for a subnet box: enough that one typed in full is among them. */
export const USER_LOOKUP_LIMIT = 20;

/**
 * What a User name box offers: each name, or the email where several listed
 * users share the name, labelled with both so that the name still finds it.
 */
export function userNameOptions(items: PathUserSuggestion[]): { value: string; label?: string }[] {
  const count = new Map<string, number>();
  for (const { name } of items) count.set(name.toLowerCase(), (count.get(name.toLowerCase()) ?? 0) + 1);
  const options = new Map<string, string | undefined>();
  for (const { name, email } of items) {
    if ((count.get(name.toLowerCase()) ?? 0) > 1 && email) options.set(email, `${name} (${email})`);
    else options.set(name, undefined);
  }
  return [...options].map(([value, label]) => (label ? { value, label } : { value }));
}

/** A host offered for the name being typed, with the DNS name of its that matched (empty: its own name did). */
export interface HostSuggestion {
  host: MerakiSubnet;
  dnsName: string;
}

/** What is offered under a subnet box, and how many more match than are listed. */
export interface HostSuggestions {
  rows: HostSuggestion[];
  more: number;
}

/** Most hosts and users, and then most subnets, offered under a subnet box. */
export const MAX_HOST_SUGGESTIONS = 12;
export const MAX_SUBNET_SUGGESTIONS = 50;

/**
 * The part of a user's name, email or device that typed text is looked for in.
 * The domain of an email is everyone's, and often the name of a site too, so
 * it counts only once an `@` is typed.
 */
function searchedPart(known: string, wanted: string): string {
  return (wanted.includes('@') ? known : known.split('@')[0]).toLowerCase();
}

/**
 * The hosts and connected remote users to offer while a name is typed in a
 * subnet box: hosts with a DNS name or a resource name that holds the text
 * (the host of a pasted URL, UNC path, NFS mount or `host:port`), one per
 * address, and users whose name, email or device holds it. A name, or a word
 * of one, that starts with the text comes before one that only holds it. The
 * list takes the place of the subnet box's own, so when it has something (or
 * the caller lists other rows: `listing`) the subnets that box would have
 * offered follow. None for fewer than two characters, for an address being
 * typed, or for a picker entry spelled out.
 */
export function suggestHosts(text: string, subnets: MerakiSubnet[], listing = false): HostSuggestions {
  const none = { rows: [], more: 0 };
  const typed = text.trim();
  const wanted = searchHost(typed.toLowerCase()).replace(/\.$/, '');
  if (wanted.length < 2 || /^[\d./]+$/.test(wanted)) return none;
  const first: HostSuggestion[] = [];
  const rest: HostSuggestion[] = [];
  const others: HostSuggestion[] = [];
  const lower = typed.toLowerCase();
  for (const host of subnets) {
    if (host.kind !== 'host' && host.kind !== 'user') {
      if (subnetOptionLabel(host).toLowerCase().includes(lower)) others.push({ host, dnsName: '' });
      continue;
    }
    if (subnetOptionLabel(host) === typed) return none;
    if (host.kind === 'user') {
      const known = Object.values(userFields(host)).map((v) => searchedPart(v, wanted));
      if (!known.some((v) => v.includes(wanted))) continue;
      const starts = known.some((v) => v.startsWith(wanted) || v.split(/\s+/).some((word) => word.startsWith(wanted)));
      (starts ? first : rest).push({ host, dnsName: '' });
      continue;
    }
    const names = host.dns_names ?? [];
    const dnsName = names.find((n) => n.startsWith(wanted)) ?? names.find((n) => n.includes(wanted));
    const own = host.name.toLowerCase();
    if (dnsName === undefined && !own.includes(wanted)) continue;
    const starts = dnsName?.startsWith(wanted) || own.startsWith(wanted);
    (starts ? first : rest).push({ host, dnsName: dnsName ?? names[0] ?? '' });
  }
  const named = [...first, ...rest];
  if (!named.length && !listing) return none;
  // Each has room of its own: many users never push the subnets out.
  const rows = [...named.slice(0, MAX_HOST_SUGGESTIONS), ...others.slice(0, MAX_SUBNET_SUGGESTIONS)];
  return { rows, more: named.length + others.length - rows.length };
}

/**
 * The two lines of each offered row: a user by name, a subnet by its range, a
 * host by its resource, and where each is. Rows that read the same end with
 * the source that holds them, as the entries of "is at" do: a row is picked
 * as it is, with no question asked.
 */
export function suggestionTexts(
  rows: HostSuggestion[],
  names?: ReadonlyMap<number, string>,
): { title: string; detail: string }[] {
  const texts = rows.map(({ host, dnsName }) => {
    const text = (title: string, detail: string[]) => ({ title, detail: detail.filter(Boolean).join(' · ') });
    if (host.kind === 'user') {
      const { name, email, device } = userFields(host);
      return text(`${name} · ${hostAddress(host)}`, [email, device, host.site_name]);
    }
    if (host.kind === 'host') return text(`${host.name} · ${hostAddress(host)}`, [dnsName, subnetPlace(host)]);
    return text(`${host.cidr} · ${host.name}`, [subnetPlace(host)]);
  });
  const read = texts.map(({ title, detail }) => `${title}\n${detail}`);
  return texts.map((text, index) => {
    if (read.indexOf(read[index]) === read.lastIndexOf(read[index])) return text;
    return { ...text, detail: `${text.detail} (${subnetSource(rows[index].host, names)})`.trim() };
  });
}

/**
 * The hosts that answer to the DNS name `text` spells out, one per address
 * (an FSx file system or a service endpoint has several). A pasted URL, UNC
 * path, NFS mount or `host:port` stands for its host, as in the map search.
 */
export function findNamedHosts(text: string, subnets: MerakiSubnet[]): MerakiSubnet[] {
  const wanted = searchHost(text.trim().toLowerCase()).replace(/\.$/, '');
  if (!wanted || isAddressText(wanted)) return [];
  return subnets.filter((s) => s.dns_names?.includes(wanted));
}

/** What a pick stands for at the end of a leg: a remote user and their address, else its address, subnet or internet application, else its name. */
export function pickEnd(pick: PathPick): string {
  if (pick.subnet?.kind === 'user') return `${userFields(pick.subnet).name} (${pick.address ?? hostAddress(pick.subnet)})`;
  return pick.address ?? pick.subnet?.cidr ?? pick.app ?? pick.label;
}

/** Whether `text` is an address or network, or the start of one, rather than a name. */
export function isAddressBeingTyped(text: string): boolean {
  // IPv4 being typed (`192.0`), or IPv6 (`2001:db8::1`, `::1`).
  return /^[\d./]+$/.test(text) || /^[\da-f]*:[\da-f:.]*(?:\/\d{1,3})?$/i.test(text);
}

/** Longest application name or domain the trace takes. */
export const MAX_APP_LENGTH = 128;

/**
 * The internet application or domain `text` can be traced to as a
 * destination, or null when it is something the map knows: an IPv4 or IPv6
 * address or network (or part of one being typed), text the subnet picker
 * has entries for, an address inside a collected subnet, the DNS name of
 * a collected host, or a connected remote user's name, email or device. A
 * pasted URL stands for its host (`https://www.example.com/a` ->
 * `www.example.com`). Hosts whose names only hold the text are offered first
 * by `suggestHosts`, but do not stop the text being taken as an application.
 */
export function appCandidate(text: string, subnets: MerakiSubnet[]): string | null {
  const typed = text.trim();
  const name = searchHost(typed).replace(/\.$/, '');
  if (name.length < 2 || name.length > MAX_APP_LENGTH) return null;
  if (isAddressBeingTyped(name)) return null;
  // A picker entry, or text the subnet list offers entries for (it matches
  // anywhere in an entry, `Branch` finds the subnets of a site). Of a remote
  // user's entry only the site counts: someone called Zoomer does not stop
  // `zoom`, while a name, email or device spelled out is that user.
  const lower = typed.toLowerCase();
  if (subnets.some((s) => (s.kind === 'user' ? s.site_name : subnetOptionLabel(s)).toLowerCase().includes(lower))) return null;
  if (findSubnets(typed, subnets).length || findByName(typed, subnets).length) return null;
  return name;
}

/** The pick of the internet application or domain `name` (from `appCandidate` or the server's list). */
export function appPick(name: string): PathPick {
  const app = name.trim();
  return { key: `a:${app.toLowerCase()}`, label: app, app };
}

/** An internet application or domain offered under the subnet box. */
export interface AppOption {
  /** What is traced to (`destination_app`). */
  name: string;
  title: string;
  detail: string;
}

const APP_KINDS: Record<PathAppSuggestion['kind'], string> = {
  application: 'Internet application',
  category: 'Application category',
  domain: 'Domain',
};

/**
 * The internet destinations offered for the typed `candidate` (see
 * `appCandidate`): the server's applications and domains, then always the typed text itself,
 * so it can be traced even when the server knows no such name. None without
 * a candidate.
 */
export function appOptions(candidate: string | null, suggestions: PathAppSuggestion[]): AppOption[] {
  if (!candidate) return [];
  const seen = new Set<string>();
  const found: AppOption[] = [];
  for (const item of suggestions) {
    const name = item.name.trim();
    // A category is not something a flow goes to: only a rule can name one.
    if (item.kind === 'category' || !name || seen.has(name.toLowerCase())) continue;
    seen.add(name.toLowerCase());
    found.push({ name, title: name, detail: [APP_KINDS[item.kind] ?? item.kind, item.source].filter(Boolean).join(' · ') });
  }
  return [
    ...found,
    {
      name: candidate,
      title: `Application or domain: ${candidate}`,
      detail: 'Not a collected host: looked up in DNS and traced to the address it gives',
    },
  ];
}
