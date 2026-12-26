import {
  ORG_PROVIDERS,
  type MerakiSubnet,
  type NetworkRow,
  type PathTraceQuery,
  type PathVerdict,
  type ReachabilityQuery,
  type ReachabilityReport,
  type ReachabilityRow,
  type TopologySource,
} from '@/api/meraki';
import { sourceUserError } from '@/lib/sourceUser';

import { INVENTORY_ORG_REF, providerLabel, PROVIDER_INVENTORY, PROVIDER_ORDER } from './helpers';
import { findByName, findNamedHosts, findSubnets, hostAddress, parseTraffic, subnetKey, subnetsLabelled } from './paths';

// Reachability sweep: one destination traced from every source network the
// filters keep, or (matrix mode, no destination) every kept source traced to
// every destination network the `to` filters keep
// (`GET /api/topology/reachability`). A typed source (one address or network)
// replaces the source filters. These helpers turn the form into the
// query and the rows into chips and per-site or per-site-pair rollups;
// Reachability.tsx draws them. The downloads (spreadsheet, CSV) come from
// the server with the same query (`reachabilityFileUrl`).

/** Subnet kinds a sweep can start from, with their names, in display order. */
export const SWEEP_KINDS: { key: string; label: string }[] = [
  { key: 'vlan', label: 'VLANs' },
  { key: 'lan', label: 'Single LANs' },
  { key: 'svi', label: 'Switch SVIs' },
  { key: 'range', label: 'Cato site ranges' },
  { key: 'subnet', label: 'Cloud subnets' },
  { key: 'connected', label: 'Firewall interfaces' },
  { key: 'static', label: 'Static routes' },
  { key: 'vpn', label: 'VPN local networks' },
  { key: 'peer', label: 'Behind VPN peers' },
  { key: 'pool', label: 'RA VPN pools' },
  { key: 'host', label: 'Cloud VM addresses' },
  { key: 'user', label: 'Remote users' },
];

/** The kinds the server sweeps when none are named: the networks endpoints live in. */
export const DEFAULT_SWEEP_KINDS = ['vlan', 'lan', 'svi', 'range', 'subnet', 'connected'];

export const SWEEP_PROVIDERS: string[] = [...PROVIDER_ORDER];

// Snapshot sources are filtered by id (org_ref); the clouds by provider, since
// their accounts are not map sources.
const SNAPSHOT_SOURCE_TYPES: readonly string[] = ORG_PROVIDERS;

function hasInventorySubnets(subnets: MerakiSubnet[]): boolean {
  return subnets.some((s) => s.provider === PROVIDER_INVENTORY);
}

/** The Providers checkboxes: inventory hosts too once the index has their networks. */
export function sweepProviders(subnets: MerakiSubnet[]): string[] {
  return hasInventorySubnets(subnets) ? [...SWEEP_PROVIDERS, PROVIDER_INVENTORY] : SWEEP_PROVIDERS;
}

export interface SweepSourceOption {
  key: string;
  /** The org_ref the `sources` filter names. */
  id: number;
  label: string;
}

/** The Sources options: the snapshot sources, and the inventory once the index has its networks. */
export function sweepSources(sources: TopologySource[], subnets: MerakiSubnet[]): SweepSourceOption[] {
  const options: SweepSourceOption[] = [];
  for (const s of sources) {
    if (s.id !== null && SNAPSHOT_SOURCE_TYPES.includes(s.type)) {
      options.push({ key: s.key, id: s.id, label: `${s.name} (${providerLabel(s.type)})` });
    }
  }
  if (hasInventorySubnets(subnets)) {
    options.push({ key: PROVIDER_INVENTORY, id: INVENTORY_ORG_REF, label: providerLabel(PROVIDER_INVENTORY) });
  }
  return options;
}

/** Verdicts in the order the chips and the rollup show them. */
export const VERDICT_ORDER: PathVerdict[] = ['allowed', 'blocked', 'unreachable', 'partial', 'unknown'];

/** The filters that pick a side's networks: the sources, or (matrix mode) the destinations. */
export interface SweepFilters {
  sources: number[];
  providers: string[];
  kinds: string[];
  vlans: string;
  name: string;
  exclude: string;
  sites: string;
  within: string;
  /** Networks that overlap one of these ranges, wider ones included. */
  overlaps: string;
  /** '' either, '1' advertised into the VPN, '0' not. */
  inVpn: '' | '1' | '0';
}

export interface ReachabilityForm extends SweepFilters {
  /** One source (an IP address or network) in place of the source filters; empty: the filters apply. */
  source: string;
  /** Set when the source was picked from the subnet suggestions. */
  sourceOrgRef?: number;
  sourceNodeId?: string;
  /** Empty: matrix mode, every source traced to every network `to` keeps. */
  destination: string;
  /** Set when the destination was picked from the subnet suggestions. */
  destinationOrgRef?: number;
  destinationNodeId?: string;
  /** `tcp/445`, `udp 53`, `icmp`, empty for any traffic (Path Mode's syntax). */
  traffic: string;
  /**
   * The user every request is traced as (a name or an email), as typed;
   * absent for none, so a sweep with no user keeps the history key it had
   * before sweeps had users.
   */
  sourceUser?: string;
  /** The destination networks, used when `destination` is empty. */
  to: SweepFilters;
}

export function emptyFilters(): SweepFilters {
  return {
    sources: [],
    providers: [],
    kinds: [...DEFAULT_SWEEP_KINDS],
    vlans: '',
    name: '',
    exclude: '',
    sites: '',
    within: '',
    overlaps: '',
    inVpn: '',
  };
}

/**
 * How many filters of a block differ from its defaults, for the count on a
 * collapsed block: hidden filters are never applied without a sign of them.
 */
export function activeFilterCount(filters: SweepFilters): number {
  const texts = [filters.vlans, filters.name, filters.exclude, filters.sites, filters.within, filters.overlaps];
  return (
    (filters.sources.length ? 1 : 0) +
    (filters.providers.length ? 1 : 0) +
    (sameSet(filters.kinds, DEFAULT_SWEEP_KINDS) ? 0 : 1) +
    texts.filter((t) => t.trim()).length +
    (filters.inVpn ? 1 : 0)
  );
}

export function emptyForm(): ReachabilityForm {
  return { source: '', destination: '', traffic: 'tcp/445', ...emptyFilters(), to: emptyFilters() };
}

/** The two typed ends of a sweep. */
export type SweepEnd = 'source' | 'destination';

/** The owner of a picked subnet, as the form keeps it. */
type EndOwner = Pick<MerakiSubnet, 'org_ref' | 'node_id'>;

/** The form fields of one typed end: its text and the owner of the subnet it stands for (cleared without one). */
export function endPatch(side: SweepEnd, text: string, owner?: EndOwner): Partial<ReachabilityForm> {
  return { ...(side === 'source' ? { source: text } : { destination: text }), ...endOwnerPatch(side, owner) };
}

/** The form fields of a picked owner only, leaving the end's text as it is. */
export function endOwnerPatch(side: SweepEnd, owner?: EndOwner): Partial<ReachabilityForm> {
  return side === 'source'
    ? { sourceOrgRef: owner?.org_ref, sourceNodeId: owner?.node_id }
    : { destinationOrgRef: owner?.org_ref, destinationNodeId: owner?.node_id };
}

/**
 * The form fields and the picked owner (a subnet key, '' for none) of an end
 * as its box now reads. A list entry stands for its whole subnet, at its
 * owner; one that several subnets spell out alike (two sources may name a
 * subnet the same) has no owner until one is picked in "is at".
 */
export function listedEndPatch(
  side: SweepEnd,
  value: string,
  subnets: MerakiSubnet[],
): { patch: Partial<ReachabilityForm>; picked: string } {
  const listed = subnetsLabelled(value, subnets);
  if (!listed.length) return { patch: endPatch(side, value), picked: '' };
  const owner = listed.length === 1 ? listed[0] : undefined;
  return { patch: endPatch(side, listed[0].cidr, owner), picked: owner ? subnetKey(owner) : '' };
}

/**
 * The subnets a typed end stands for: those that hold its address, else the
 * hosts that answer to its DNS name or URL (one per address), else the
 * connected remote users of that name, email or device.
 */
export function endOwners(text: string, subnets: MerakiSubnet[]): MerakiSubnet[] {
  const held = findSubnets(text, subnets);
  return held.length ? held : findByName(text, subnets);
}

/**
 * The form fields of the owner picked for a typed end. An end typed as a DNS
 * name or a user's name gets the owner's address in its place: the server
 * traces addresses.
 */
export function pickedOwnerPatch(side: SweepEnd, text: string, owner?: MerakiSubnet): Partial<ReachabilityForm> {
  return owner && findByName(text, [owner]).length
    ? endPatch(side, hostAddress(owner), owner)
    : endOwnerPatch(side, owner);
}

/** Why a form cannot be run as typed: an end is a DNS name or a user's name with several addresses and none picked. Null otherwise. */
export function namedEndError(form: ReachabilityForm, subnets: MerakiSubnet[]): string | null {
  for (const side of ['source', 'destination'] as const) {
    const found = findByName(form[side], subnets);
    if (found.length > 1) {
      const label = side === 'source' ? 'Source' : 'Destination';
      // A host is named as collected; a user as typed, which may be an email or a device.
      const name = findNamedHosts(form[side], subnets).length ? found[0].name : form[side].trim();
      return `${label}: ${name} has ${found.length} addresses - pick the one to trace in "${label} is at".`;
    }
  }
  return null;
}

/**
 * The form with each typed end that exactly one subnet holds (or, for a name,
 * exactly one host or connected user answers to) placed at that subnet's owner, as in
 * Path Mode; an end with an owner already, or with none or several subnets,
 * is left as it is.
 */
export function withSingleOwners(form: ReachabilityForm, subnets: MerakiSubnet[]): ReachabilityForm {
  let next = form;
  for (const side of ['source', 'destination'] as const) {
    const ownerRef = side === 'source' ? next.sourceOrgRef : next.destinationOrgRef;
    if (ownerRef !== undefined) continue;
    const owners = endOwners(next[side], subnets);
    if (owners.length === 1) next = { ...next, ...pickedOwnerPatch(side, next[side], owners[0]) };
  }
  return next;
}

/**
 * Every cloud subnet and Cato site range traced to every Meraki network with
 * any traffic, so each row lists the ports allowed end to end.
 */
export function cloudsToMerakiForm(): ReachabilityForm {
  return {
    ...emptyForm(),
    traffic: '',
    providers: ['aws', 'azure', 'gcp', 'cato'],
    to: { ...emptyFilters(), providers: ['meraki'] },
  };
}

/** Why the VLAN text (`100, 110-120`) is not valid, null when it is (or empty). */
export function vlanTextError(text: string): string | null {
  for (const raw of text.split(',')) {
    const part = raw.trim();
    if (!part) continue;
    const match = /^(\d{1,4})(?:\s*-\s*(\d{1,4}))?$/.exec(part);
    if (!match) return `"${part}" is not a VLAN id or range (such as 100 or 110-120).`;
    const low = Number(match[1]);
    const high = Number(match[2] ?? match[1]);
    if (low > high || high > 4095) return `"${part}" is not a VLAN range from 0 to 4095.`;
  }
  return null;
}

const FILTER_KEYS = [
  'sources',
  'providers',
  'kinds',
  'vlans',
  'name',
  'exclude',
  'sites',
  'within',
  'overlaps',
  'in_vpn',
] as const;
type FilterKey = (typeof FILTER_KEYS)[number];

/** Why a filter block cannot be sent, null when it can. */
export function filtersError(filters: SweepFilters): string | null {
  const vlanError = vlanTextError(filters.vlans);
  if (vlanError) return vlanError;
  if (!filters.kinds.length) return 'Pick at least one kind of network.';
  return null;
}

/** The query params of a filter block; the default kinds are left out. */
export function filterParams(filters: SweepFilters): Record<FilterKey, string | undefined> {
  return {
    sources: filters.sources.length ? filters.sources.join(',') : undefined,
    providers: filters.providers.length ? filters.providers.join(',') : undefined,
    kinds: sameSet(filters.kinds, DEFAULT_SWEEP_KINDS) ? undefined : filters.kinds.join(','),
    vlans: filters.vlans.trim() || undefined,
    name: filters.name.trim() || undefined,
    exclude: filters.exclude.trim() || undefined,
    sites: filters.sites.trim() || undefined,
    within: filters.within.trim() || undefined,
    overlaps: filters.overlaps.trim() || undefined,
    in_vpn: filters.inVpn || undefined,
  };
}

/** The destination filters as `to_*` params (matrix mode). */
function toFilterParams(filters: SweepFilters): Record<`to_${FilterKey}`, string | undefined> {
  const params = filterParams(filters);
  return Object.fromEntries(FILTER_KEYS.map((key) => [`to_${key}`, params[key]])) as Record<
    `to_${FilterKey}`,
    string | undefined
  >;
}

/** Whether a filter block keeps fewer than every network (an In VPN or Exclude choice alone does not count). */
function filtersNarrow(filters: SweepFilters): boolean {
  return Boolean(
    filters.sources.length ||
      filters.providers.length ||
      filters.name.trim() ||
      filters.sites.trim() ||
      filters.within.trim() ||
      filters.overlaps.trim() ||
      filters.vlans.trim(),
  );
}

export const MATRIX_NARROW_ERROR =
  'Enter a source or a destination, or narrow the destination networks (a provider, source, site, name, VLAN, Within or Overlapping filter) to trace many destinations.';

/** Whether the form names one source, so the source filters are not used. */
export function isTypedSource(form: Pick<ReachabilityForm, 'source'>): boolean {
  return Boolean(form.source.trim());
}

/** The source side of a query: the typed source with its picked owner, or the source filter params. */
function sourceParams(form: ReachabilityForm): Partial<ReachabilityQuery> {
  const source = form.source.trim();
  if (!source) return filterParams(form);
  const params: Partial<ReachabilityQuery> = { source };
  if (form.sourceOrgRef !== undefined && form.sourceNodeId) {
    params.source_org_ref = form.sourceOrgRef;
    params.source_node_id = form.sourceNodeId;
  }
  return params;
}

/** Why the form's User name cannot be sent (as the page shows it under the box), null when it can or is empty. */
export function sweepUserError(form: Pick<ReachabilityForm, 'sourceUser'>): string | null {
  const error = sourceUserError(form.sourceUser ?? '');
  return error ? `User name: ${error}` : null;
}

/** The query of a form, or the reason it cannot be run. */
export function buildReachabilityQuery(form: ReachabilityForm): { query: ReachabilityQuery } | { error: string } {
  const destination = form.destination.trim();
  const typedSource = isTypedSource(form);
  const traffic = parseTraffic(form.traffic);
  if (!traffic) return { error: 'Traffic must be like tcp/445, udp 53, icmp, or empty for any traffic.' };
  const userError = sweepUserError(form);
  if (userError) return { error: userError };
  // A typed source replaces the source filters, so they are neither checked nor sent.
  const sourceError = typedSource ? null : filtersError(form);
  if (sourceError) return { error: sourceError };
  const user = (form.sourceUser ?? '').trim();
  const base = {
    protocol: traffic.protocol,
    port: traffic.port,
    ...sourceParams(form),
    ...(user ? { source_user: user } : {}),
  };
  if (!destination) {
    // Matrix mode: the `to` filters pick the destinations. One typed source
    // times every network stays within the limit, so only many sources need
    // the destinations narrowed.
    if (!typedSource && !filtersNarrow(form.to)) return { error: MATRIX_NARROW_ERROR };
    const toError = filtersError(form.to);
    if (toError) return { error: `Destination networks: ${toError}` };
    return { query: { ...base, ...toFilterParams(form.to) } };
  }
  const query: ReachabilityQuery = { destination, ...base };
  if (form.destinationOrgRef !== undefined && form.destinationNodeId) {
    query.destination_org_ref = form.destinationOrgRef;
    query.destination_node_id = form.destinationNodeId;
  }
  return { query };
}

export const LIST_TYPED_SOURCE_ERROR = 'Clear Source to list the networks the Source networks filters keep.';

/**
 * The "List networks" query of a form: the source filters only, with
 * `list=1`, so the server lists the networks they keep without tracing them.
 * Refused while a source is typed, since the filters are not used then.
 */
export function buildListQuery(form: ReachabilityForm): { query: ReachabilityQuery } | { error: string } {
  if (isTypedSource(form)) return { error: LIST_TYPED_SOURCE_ERROR };
  const error = filtersError(form);
  if (error) return { error };
  // `protocol` is required by the type; empty, it is left out of the request.
  return { query: { list: '1', protocol: '', ...filterParams(form) } };
}

/** Whether a query only lists the networks the source filters keep. */
export function isListQuery(query: ReachabilityQuery): boolean {
  return query.list === '1';
}

/** Whether a query traces many destinations (no destination given). */
export function isMatrixQuery(query: ReachabilityQuery): boolean {
  return !isListQuery(query) && !query.destination?.trim();
}

function sameSet(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((value) => b.includes(value));
}

/** The notes of a result row, for its Notes cell: how the trace placed an end
 *  or a next hop when collected data alone did not. A report kept from before
 *  rows carried notes has none. */
export function rowNotes(row: Pick<ReachabilityRow, 'notes'>): string[] {
  return row.notes ?? [];
}

/** The rows of one verdict, or every row for null. */
export function rowsWithVerdict(rows: ReachabilityRow[], verdict: PathVerdict | null): ReachabilityRow[] {
  return verdict ? rows.filter((row) => row.verdict === verdict) : rows;
}

export interface SiteRollup {
  site: string;
  checked: number;
  counts: Record<PathVerdict, number>;
}

function zeroCounts(): Record<PathVerdict, number> {
  return { allowed: 0, blocked: 0, unreachable: 0, partial: 0, unknown: 0 };
}

/**
 * The site a rollup puts a network under: its site, else its source's name,
 * else (a typed end, which has neither) the node its trace starts or ends at.
 */
function siteOf(site: string, orgName: string, nodeLabel: string): string {
  return site || orgName || nodeLabel || 'No site';
}

function sourceSite(row: NetworkRow): string {
  return siteOf(row.site_name, row.org_name, row.node_label);
}

function destinationSite(row: ReachabilityRow): string {
  return siteOf(row.dst_site_name, row.dst_org_name, row.dst_node_label);
}

/** Whether a row was traced (one or matrix mode), not only listed. */
export function isTraceRow(row: NetworkRow): row is ReachabilityRow {
  return 'verdict' in row;
}

/**
 * Counts rows into the entry of their key, created by `make` on first sight,
 * in the rows' order; a listed (untraced) row counts as checked only.
 */
function rollUp<R extends NetworkRow, T extends { checked: number; counts: Record<PathVerdict, number> }>(
  rows: R[],
  keyOf: (row: R) => string,
  make: (row: R) => Omit<T, 'checked' | 'counts'>,
): T[] {
  const entries = new Map<string, T>();
  for (const row of rows) {
    const key = keyOf(row);
    let entry = entries.get(key);
    if (!entry) {
      entry = { ...make(row), checked: 0, counts: zeroCounts() } as T;
      entries.set(key, entry);
    }
    entry.checked += 1;
    if (isTraceRow(row)) entry.counts[row.verdict] = (entry.counts[row.verdict] ?? 0) + 1;
  }
  return [...entries.values()];
}

/** The rows per site (a row with no site is under the source's name), in the rows' order. */
export function siteRollup(rows: NetworkRow[]): SiteRollup[] {
  return rollUp<NetworkRow, SiteRollup>(rows, sourceSite, (row) => ({ site: sourceSite(row) }));
}

export interface PairRollup {
  source: string;
  destination: string;
  checked: number;
  counts: Record<PathVerdict, number>;
}

/** The rows per (source site, destination site) pair of a matrix sweep, in the rows' order. */
export function pairRollup(rows: ReachabilityRow[]): PairRollup[] {
  const pair = (row: ReachabilityRow) => ({
    source: sourceSite(row),
    destination: destinationSite(row),
  });
  return rollUp<ReachabilityRow, PairRollup>(
    rows,
    (row) => {
      const { source, destination } = pair(row);
      return JSON.stringify([source, destination]);
    },
    pair,
  );
}

/** The Path Mode trace of one row: its network to its destination, as the sweep's user when it had one. */
export function rowTraceQuery(row: ReachabilityRow, report: ReachabilityReport, query: ReachabilityQuery): PathTraceQuery {
  const matrix = report.mode === 'matrix' || !report.destination;
  const destinationNode = row.destination_node ?? (matrix ? null : report.destination?.node);
  return {
    source: row.cidr,
    destination: matrix ? row.dst_cidr : report.destination?.address || query.destination || row.dst_cidr,
    source_node: row.source_node ?? undefined,
    destination_node: destinationNode === null || destinationNode === undefined ? undefined : destinationNode,
    protocol: query.protocol,
    port: query.port,
    ...(query.source_user ? { source_user: query.source_user } : {}),
  };
}
