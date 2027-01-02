import type { TopologyProblem } from '@/api/dashboard';
import type { TopologySource } from '@/api/meraki';
import type { TopologyMute, TopologyMuteBulkCreate, TopologyMuteCreate, TopologyMuteTarget } from '@/api/monitoring';
import { formatBackendDateTime, parseBackendDate } from '@/lib/datetime';
import { countLabel, joinNames } from '@/lib/formatCount';
import { AVAILABILITY_BASE } from '@/pages/Monitoring/monitoringTabs';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

// Health of the topology sources (GET /api/topology/sources) and wording of
// the down / degraded sites, uplinks, tunnels... they report (the `topology`
// section of /api/dashboard), shared by the CriticalIssuesBanner and the
// StatRings, and the links to Monitoring -> Availability & SLA -> Integrations.

/** Topology page with its Sources dialog open (Topology reads `?sources`). */
export const SOURCES_LINK = '/topology?sources=1';
/**
 * Id the integrations panel had when it sat below the devices on Monitoring
 * -> Availability. Old links still carry it (`#topology-availability`);
 * legacyIntegrationsLink sends them to the Integrations sub-tab.
 */
export const TOPOLOGY_AVAILABILITY_ANCHOR = 'topology-availability';
/** Monitoring -> Availability & SLA -> Devices: the uptime and outages of the inventory devices. */
export const AVAILABILITY_LINK = AVAILABILITY_BASE;
/** Monitoring -> Availability & SLA -> Integrations: what the integrations report, up or down. */
export const TOPOLOGY_AVAILABILITY_LINK = `${AVAILABILITY_BASE}/integrations`;
/** Query parameter of the Integrations sub-tab naming the source it opens filtered to. */
export const AVAILABILITY_SOURCE_PARAM = 'source';
/** Query parameter of the Integrations sub-tab naming the type (site, tunnel...) it opens filtered to. */
export const AVAILABILITY_TYPE_PARAM = 'type';
/** Query parameter of the Integrations sub-tab naming the current state its rows are filtered to. */
export const AVAILABILITY_STATE_PARAM = 'state';

/** The query parameters only the Integrations sub-tab reads; the Devices one reads none. */
const INTEGRATIONS_PARAMS = [AVAILABILITY_SOURCE_PARAM, AVAILABILITY_TYPE_PARAM, AVAILABILITY_STATE_PARAM];

/**
 * Where an old link to the integrations panel of Monitoring -> Availability
 * goes now. `/monitoring/availability` with `?source=`, `?type=` or
 * `?state=` (what topologyAvailabilityLink wrote before: bookmarks, links in
 * notifications sent then) or with `#topology-availability` lands on the
 * Integrations sub-tab with its query string; the anchor is dropped, the
 * sub-tab being the panel. null for any other location, a link to the
 * Devices sub-tab included.
 */
export function legacyIntegrationsLink(location: { pathname: string; search: string; hash: string }): string | null {
  if (location.pathname.replace(/\/+$/, '') !== AVAILABILITY_LINK) return null;
  const params = new URLSearchParams(location.search);
  const linked = INTEGRATIONS_PARAMS.some((p) => params.has(p));
  if (!linked && location.hash !== `#${TOPOLOGY_AVAILABILITY_ANCHOR}`) return null;
  return `${TOPOLOGY_AVAILABILITY_LINK}${location.search}`;
}

/**
 * A current state the Integrations sub-tab's rows can be filtered to;
 * `problem` is down or degraded, `muted` is everything muted whatever its state.
 */
export type AvailabilityStateFilter = 'problem' | 'down' | 'degraded' | 'up' | 'unknown' | 'muted' | 'not_monitored';

/** The state filters, in the panel's order, with their labels. */
export const AVAILABILITY_STATE_FILTERS: readonly { key: AvailabilityStateFilter; label: string }[] = [
  { key: 'problem', label: 'Down or degraded' },
  { key: 'down', label: 'Down' },
  { key: 'degraded', label: 'Degraded' },
  { key: 'up', label: 'Up' },
  { key: 'unknown', label: 'Unknown' },
  { key: 'muted', label: 'Muted' },
  { key: 'not_monitored', label: 'Not monitored' },
];

/** Reads the `?state=` value; null when absent or not one of AVAILABILITY_STATE_FILTERS. */
export function parseAvailabilityState(value: string | null | undefined): AvailabilityStateFilter | null {
  return AVAILABILITY_STATE_FILTERS.find((f) => f.key === value)?.key ?? null;
}

/**
 * Whether an entity is in the set `filter` names. A muted entity is never a
 * problem (as on the server, which leaves it out of the down and degraded
 * counts); up and unknown match by state alone. What a rule marks as not
 * monitored is treated the same way.
 */
export function matchesAvailabilityState(
  entity: { current_state: string; muted?: boolean; not_monitored?: object | null },
  filter: AvailabilityStateFilter,
): boolean {
  const state = entity.current_state;
  const muted = entity.muted === true;
  const counted = !muted && !entity.not_monitored;
  switch (filter) {
    case 'not_monitored':
      return Boolean(entity.not_monitored);
    case 'muted':
      return muted;
    case 'problem':
      return counted && (state === 'down' || state === 'degraded');
    case 'down':
    case 'degraded':
      return counted && state === filter;
    default:
      return state === filter;
  }
}

/** Longest mute reason the server accepts. */
export const MUTE_REASON_MAX = 500;

/** A reason the server accepts: 1 to MUTE_REASON_MAX characters once trimmed. */
export function isMuteReasonValid(reason: string): boolean {
  const n = reason.trim().length;
  return n > 0 && n <= MUTE_REASON_MAX;
}

/** Most entities one bulk mute, or mutes one bulk unmute, may carry. */
export const BULK_MUTE_MAX = 500;

/**
 * Sends a bulk mute of any size in requests of at most BULK_MUTE_MAX entities,
 * one after the other, with the same reason. Each request is all or nothing; a
 * request that fails stops the rest. The server skips an entity already muted,
 * so sending the whole list again finishes what was left. Resolves to null once
 * everything is stored (`onDone` runs), else to the error message, which says
 * how many were muted before it stopped.
 */
export async function submitBulkMute(
  post: (body: TopologyMuteBulkCreate) => Promise<unknown>,
  body: TopologyMuteBulkCreate,
  onDone: () => void,
  progress?: {
    /** Before each request: how many are already muted, of how many in this send. */
    onProgress?: (muted: number, total: number) => void;
    /** After each request is stored: the entities it muted. */
    onBatchMuted?: (batch: TopologyMuteBulkCreate['entities']) => void;
  },
): Promise<string | null> {
  const total = body.entities.length;
  let sent = 0;
  for (let i = 0; i < total; i += BULK_MUTE_MAX) {
    const batch = body.entities.slice(i, i + BULK_MUTE_MAX);
    progress?.onProgress?.(sent, total);
    try {
      await post({ reason: body.reason, entities: batch });
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      return sent === 0
        ? message
        : `${message} ${sent} of ${total} were muted before it stopped. ${
            total - sent === 1
              ? 'The other 1 is not muted; Mute again sends only that one.'
              : `The other ${total - sent} are not muted; Mute again sends only those.`
          }`;
    }
    sent += batch.length;
    progress?.onBatchMuted?.(batch);
  }
  onDone();
  return null;
}

/** An entity type label inside a sentence: a plain word lower-cased ("tunnel"), an acronym kept ("VPN connection"). */
function typeWord(label: string): string {
  return /^[A-Z][a-z]/.test(label) ? label[0].toLowerCase() + label.slice(1) : label;
}

/** "This device only", "This VPN connection only". */
export function muteEntityChoiceLabel(entityType: string): string {
  return `This ${typeWord(entityTypeLabel(entityType))} only`;
}

/** "37 tunnels", "1 VPN connection"; "40 integration items" when the types differ or one is unknown. */
export function muteTargetsLabel(targets: readonly { entity_type: string }[]): string {
  const types = new Set(targets.map((t) => t.entity_type));
  const known = types.size === 1 ? TOPOLOGY_ENTITY_TYPES.find((t) => types.has(t.key)) : undefined;
  return known
    ? countLabel(targets.length, typeWord(known.label), typeWord(known.plural))
    : countLabel(targets.length, 'integration item', 'integration items');
}

/** The POST /availability/topology/mutes body for muting `target` (or its site). */
export function muteRequestBody(
  target: TopologyMuteTarget,
  scope: TopologyMute['scope'],
  reason: string,
): TopologyMuteCreate {
  const base = { provider: target.provider, org_ref: target.org_ref, reason: reason.trim() };
  return scope === 'site'
    ? { ...base, scope, site: target.site }
    : { ...base, scope, entity_type: target.entity_type, entity_id: target.entity_id };
}

/** The POST /availability/topology/mutes/bulk body: each target muted on its own (entity scope), one reason. */
export function bulkMuteRequestBody(targets: readonly TopologyMuteTarget[], reason: string): TopologyMuteBulkCreate {
  return {
    reason: reason.trim(),
    entities: targets.map((t) => ({
      provider: t.provider,
      org_ref: t.org_ref,
      entity_type: t.entity_type,
      entity_id: t.entity_id,
    })),
  };
}

/**
 * Sends a mute (one, or a bulk one) and calls `onDone` once it is stored.
 * Resolves to null on success, else to the error message, for the dialog to
 * show while it stays open.
 */
export async function submitMute<B extends TopologyMuteCreate | TopologyMuteBulkCreate>(
  post: (body: B) => Promise<unknown>,
  body: B,
  onDone: () => void,
): Promise<string | null> {
  try {
    await post(body);
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
  onDone();
  return null;
}

/** "Not installed yet - alice, Nov 13, 2026, 10:00 AM", the title of a Muted badge. */
export function muteBadgeTitle(mute: Pick<TopologyMute, 'reason' | 'created_by' | 'created_at'>): string {
  return `${mute.reason} - ${mute.created_by}, ${formatBackendDateTime(mute.created_at)}`;
}

/** What an Unmute confirm reads of the mute covering a row. */
export type UnmuteCover = Pick<TopologyMute, 'scope'> & { site?: string; through_device?: boolean; device_name?: string };

/**
 * The message of the Unmute confirm. A site mute says it covers the whole
 * site, and the mute of the entity's device (`through_device`) that it
 * unmutes that device and the rest of what it covers. `site` is the
 * entity's, used when the mute does not name its own.
 */
export function unmuteConfirmMessage(name: string, mute: UnmuteCover, site: string): string {
  const question = `Unmute ${name}?`;
  if (mute.scope === 'site') return `${question}\nThis unmutes everything at site ${mute.site || site}.`;
  if (mute.through_device) {
    const device = mute.device_name ? `device ${mute.device_name}` : 'its device';
    return `${question}\nIt is muted by the mute of ${device}. This unmutes that device and everything else its mute covers.`;
  }
  return question;
}

/** How many site (or device) names the bulk Unmute confirm spells out before "and N more". */
export const UNMUTE_SITES_NAMED = 10;

/**
 * The message of the Unmute confirm for several muted entities: how many,
 * and what else it unmutes (not only the entities selected): everything at
 * the sites whose site mutes it deletes, and the devices whose mutes cover
 * some of the entities, with the rest of what those mutes cover.
 */
export function bulkUnmuteConfirmMessage(
  rows: readonly { name: string; site: string; entity_type: string; mute: UnmuteCover }[],
): string {
  if (rows.length === 1) return unmuteConfirmMessage(rows[0].name, rows[0].mute, rows[0].site);
  const lines = [`Unmute ${muteTargetsLabel(rows)}?`];
  const sites = [
    ...new Set(rows.filter((r) => r.mute.scope === 'site').map((r) => r.mute.site || r.site).filter(Boolean)),
  ];
  if (sites.length) {
    const where = sites.length === 1 ? `site ${sites[0]}` : `sites ${joinNames(sites, UNMUTE_SITES_NAMED)}`;
    lines.push(`This unmutes everything at ${where}, not only what is selected.`);
  }
  const throughDevice = rows.filter((r) => r.mute.scope === 'entity' && r.mute.through_device);
  if (throughDevice.length) {
    const devices = [...new Set(throughDevice.map((r) => r.mute.device_name ?? ''))];
    const which = devices.includes('')
      ? 'the devices whose mutes cover them, and everything else those mutes cover'
      : devices.length === 1
        ? `device ${devices[0]} and everything its mute covers`
        : `devices ${joinNames(devices, UNMUTE_SITES_NAMED)} and everything their mutes cover`;
    lines.push(`This unmutes ${which}, not only what is selected.`);
  }
  return lines.join('\n');
}

/** What else the Integrations sub-tab opens filtered to, besides the source. */
export interface AvailabilityFilter {
  entityType?: string | null;
  state?: AvailabilityStateFilter | null;
}

/**
 * The availability rows of one source: its provider and org_ref, or every
 * org_ref of the provider when `orgRef` is null (the AWS, Azure and GCP
 * accounts of one cloud are recorded together).
 */
export interface AvailabilitySourceRef {
  provider: string;
  orgRef: number | null;
}

/**
 * Monitoring -> Availability & SLA -> Integrations, filtered to `ref`
 * (every source when absent) and to `filter`'s type and state.
 */
export function topologyAvailabilityLink(ref?: AvailabilitySourceRef | null, filter: AvailabilityFilter = {}): string {
  const params = new URLSearchParams();
  if (ref) params.set(AVAILABILITY_SOURCE_PARAM, ref.orgRef == null ? ref.provider : `${ref.provider}:${ref.orgRef}`);
  if (filter.entityType) params.set(AVAILABILITY_TYPE_PARAM, filter.entityType);
  if (filter.state) params.set(AVAILABILITY_STATE_PARAM, filter.state);
  const query = params.toString();
  return query ? `${TOPOLOGY_AVAILABILITY_LINK}?${query}` : TOPOLOGY_AVAILABILITY_LINK;
}

/** Reads the `?source=` value topologyAvailabilityLink writes; null when absent or malformed. */
export function parseAvailabilitySource(value: string | null | undefined): AvailabilitySourceRef | null {
  const m = /^([a-z0-9_-]+)(?::(-?\d+))?$/i.exec((value ?? '').trim());
  if (!m) return null;
  return { provider: m[1].toLowerCase(), orgRef: m[2] != null ? parseInt(m[2], 10) : null };
}

/** Entity types the availability tracking records, in display order. */
export const TOPOLOGY_ENTITY_TYPES: readonly { key: string; label: string; plural: string }[] = [
  { key: 'device', label: 'Device', plural: 'Devices' },
  { key: 'site', label: 'Site', plural: 'Sites' },
  { key: 'uplink', label: 'Uplink', plural: 'Uplinks' },
  { key: 'tunnel', label: 'Tunnel', plural: 'Tunnels' },
  { key: 'vpn_connection', label: 'VPN connection', plural: 'VPN connections' },
  { key: 'circuit', label: 'Circuit', plural: 'Circuits' },
  { key: 'peering', label: 'Peering', plural: 'Peerings' },
  { key: 'link', label: 'Link', plural: 'Links' },
  { key: 'service', label: 'Service', plural: 'Services' },
  { key: 'certificate', label: 'Certificate', plural: 'Certificates' },
  { key: 'health', label: 'Health score', plural: 'Health scores' },
];

/** Reads the `?type=` value; null when absent or not one of TOPOLOGY_ENTITY_TYPES. */
export function parseAvailabilityEntityType(value: string | null | undefined): string | null {
  return TOPOLOGY_ENTITY_TYPES.find((t) => t.key === value)?.key ?? null;
}

/** "VPN connection"; an unknown type as it is. */
export function entityTypeLabel(type: string, plural = false): string {
  const t = TOPOLOGY_ENTITY_TYPES.find((e) => e.key === type);
  if (!t) return type;
  return plural ? t.plural : t.label;
}

/**
 * How old the last collection of a source may get before it counts as stale
 * when its schedule is unknown. The collection schedule
 * (GET /api/sources/schedule) is admin-only, so the Dashboard never reads it:
 * a scheduled source's interval is the gap between its `last_collected_at`
 * and `next_collection_at`, and anything else (cloud accounts, neighbor
 * discovery, inventory collection, scheduling switched off) falls back to
 * this.
 */
export const STALE_FALLBACK_MS = 24 * 60 * 60 * 1000;

export type SourceHealth = 'healthy' | 'failed' | 'partial' | 'stale' | 'warnings' | 'never';

/** A source the Dashboard judges: switched on and not a bundled demo. */
export function isTrackedSource(s: TopologySource): boolean {
  return s.enabled !== false && !s.demo;
}

/**
 * Milliseconds after its last collection that a source turns stale: twice
 * its scheduled interval when it has one, else STALE_FALLBACK_MS. null when
 * it never does: it opted out of scheduled collection, so an old collection
 * is expected.
 */
export function staleAfterMs(s: TopologySource): number | null {
  if (s.auto_collect === false) return null;
  const last = parseBackendDate(s.last_collected_at);
  const next = parseBackendDate(s.next_collection_at);
  if (last && next) {
    const interval = next.getTime() - last.getTime();
    if (interval > 0) return 2 * interval;
  }
  return STALE_FALLBACK_MS;
}

/** Whether a source that has collected before is overdue for a collection. */
export function isSourceStale(s: TopologySource, now: number = Date.now()): boolean {
  const last = parseBackendDate(s.last_collected_at);
  if (!last) return false;
  const after = staleAfterMs(s);
  return after != null && now - last.getTime() > after;
}

/**
 * One verdict per source, the worst that applies: a failed or partial last
 * collection, then stale, then warnings. `never` is a source with nothing
 * collected to judge.
 */
export function classifySourceHealth(s: TopologySource, now: number = Date.now()): SourceHealth {
  if (s.status === 'failed') return 'failed';
  if (s.status === 'partial') return 'partial';
  if (s.status === 'never' || !s.last_collected_at) return 'never';
  if (isSourceStale(s, now)) return 'stale';
  if ((s.warning_count ?? 0) > 0) return 'warnings';
  return 'healthy';
}

export interface SourceHealthSummary {
  /** Tracked sources that have collected (or tried to) at least once. */
  total: number;
  healthy: number;
  failed: TopologySource[];
  partial: TopologySource[];
  stale: TopologySource[];
  warnings: TopologySource[];
}

/** Tracked sources by verdict; disabled, demo and never-collected ones are left out. */
export function summarizeSources(
  sources: readonly TopologySource[],
  now: number = Date.now(),
): SourceHealthSummary {
  const out: SourceHealthSummary = { total: 0, healthy: 0, failed: [], partial: [], stale: [], warnings: [] };
  for (const s of sources) {
    if (!isTrackedSource(s)) continue;
    const health = classifySourceHealth(s, now);
    if (health === 'never') continue;
    out.total += 1;
    if (health === 'healthy') out.healthy += 1;
    else out[health].push(s);
  }
  return out;
}

/** "Cato: Example account", for chip tooltips. */
export function sourceLabel(s: TopologySource): string {
  return s.name ? `${sourceTypeLabel(s.type)}: ${s.name}` : sourceTypeLabel(s.type);
}

/** Where a down / degraded entity is: its site (when not itself) and organization / account. */
export function problemLocation(p: TopologyProblem): string {
  const parts: string[] = [];
  if (p.site && p.site !== p.name) parts.push(`at ${p.site}`);
  if (p.org_name) parts.push(`(${p.org_name})`);
  return parts.join(' ');
}

/** "Cato Tunnel Tunnel C at Branch A (Example account)", for tooltips. */
export function describeProblem(p: TopologyProblem): string {
  const where = problemLocation(p);
  return `${p.provider_label} ${p.type_label} ${p.name}${where ? ` ${where}` : ''}`;
}
