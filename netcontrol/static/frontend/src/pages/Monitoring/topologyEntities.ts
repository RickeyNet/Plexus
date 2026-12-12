// Helpers of Monitoring > Availability & SLA > Integrations: the row key,
// the entity detail's URL, why an entity is listed, the search, what a
// selection of rows can mute or unmute, and the Outages table's empty text.

import type { TopologyAvailabilityEntity, TopologyEntityRef } from '@/api/monitoring';
import { formatBackendDateTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { BULK_MUTE_MAX, entityTypeLabel } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import { AVAILABILITY_DAYS_PARAM } from './helpers';

type EntityRef = TopologyEntityRef;

/** `provider:org_ref:entity_type:entity_id`: the key of an entity row, its selection and its detail URL. */
export function topologyEntityKey(e: EntityRef): string {
  return `${e.provider}:${e.org_ref}:${e.entity_type}:${e.entity_id}`;
}

/** The entity detail's parameter on Availability & SLA > Integrations: `?entity=<topologyEntityKey>`. */
export const ENTITY_PARAM = 'entity';

/**
 * The entity a `?entity=` value names, or null when it is not a key. The
 * provider, org ref and type hold no colon; the id is the rest (a cloud
 * resource id may hold colons).
 */
export function parseTopologyEntityKey(value: string | null): EntityRef | null {
  const m = /^([a-z]+):(-?\d{1,10}):([a-z_]+):(.+)$/.exec(value ?? '');
  if (!m || m[4].length > 500) return null;
  return { provider: m[1], org_ref: parseInt(m[2], 10), entity_type: m[3], entity_id: m[4] };
}

/** The entity's detail view: Availability & SLA > Integrations with `?entity=` (and `?days=` when given). */
export function topologyEntityPath(e: EntityRef, days?: number): string {
  const params = new URLSearchParams({ [ENTITY_PARAM]: topologyEntityKey(e) });
  if (days) params.set(AVAILABILITY_DAYS_PARAM, String(days));
  return `/monitoring/availability/integrations?${params.toString()}`;
}

/** The query of the current page (`search`) with the entity's detail open: its filters kept, for Back. */
export function withEntityParam(search: string, e: EntityRef): string {
  const params = new URLSearchParams(search);
  params.set(ENTITY_PARAM, topologyEntityKey(e));
  return `?${params.toString()}`;
}

/**
 * Why an entity is not simply up (monitoring-ux rule 2), one line each:
 * what its vendor reports and since when, what it is down behind (the root
 * cause), that it was not in the last collection, and a missed SLA target.
 * Empty when it is up and nothing else is wrong.
 */
export function topologyEntityReasons(
  e: Pick<
    TopologyAvailabilityEntity,
    'provider' | 'entity_type' | 'current_state' | 'raw_status' | 'missing' | 'last_change' | 'last_seen' | 'sla_status' | 'behind'
  >,
): string[] {
  const reasons: string[] = [];
  const vendor = sourceTypeLabel(e.provider);
  const what = entityTypeLabel(e.entity_type).toLowerCase();
  if (e.missing) {
    const seen = e.last_seen ? `; last seen ${formatBackendDateTime(e.last_seen)}` : '';
    reasons.push(`Not in the last ${vendor} collection, so its state is unknown${seen}`);
  } else if (e.current_state !== 'up') {
    const status = e.raw_status ? `reports the ${what} "${e.raw_status}"` : `reports no status for the ${what}`;
    const since = e.last_change ? ` since ${formatBackendDateTime(e.last_change)}` : '';
    reasons.push(`${vendor} ${status}: ${e.current_state}${since}`);
  }
  const behind = e.behind;
  if (behind && (behind.names.length || behind.hosts.length)) {
    const names = behind.names.length ? behind.names.join(', ') : `${formatCount(behind.hosts.length)} inventory device(s)`;
    reasons.push(`Down behind ${names}, which is down: the alert is raised there`);
  }
  if (e.sla_status === 'breach' || e.sla_status === 'warn') {
    reasons.push(`An SLA target is ${e.sla_status === 'breach' ? 'breached' : 'at warning level'}`);
  }
  return reasons;
}

/** Whether the entity's name, site or organization contains `query`, in any case; a blank query matches all. */
export function matchesEntitySearch(
  e: Pick<TopologyAvailabilityEntity, 'name' | 'site' | 'org_name'>,
  query: string,
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [e.name, e.site, e.org_name].some((v) => (v ?? '').toLowerCase().includes(q));
}

/** What decides whether the signed-in account may mute or unmute a row. */
export interface MuteAccess {
  /** It holds the monitoring write permission (`canWriteFeature`). */
  canWrite: boolean;
  /** It is limited to selected inventory groups (object scope). */
  restricted: boolean;
  /** Whether it may change an inventory host (`useCanWriteHost`). */
  canWriteHost: (hostId: number | null) => boolean;
}

/**
 * Whether the account may mute or unmute `e`, as the server decides: it
 * needs the monitoring write permission, and an account limited to
 * inventory groups also an entity matched to a host it may change that no
 * site mute covers (a site mute reaches beyond any inventory group).
 */
export function canChangeMute(e: Pick<TopologyAvailabilityEntity, 'host_id' | 'mute'>, access: MuteAccess): boolean {
  if (!access.canWrite) return false;
  if (!access.restricted) return true;
  return e.mute?.scope !== 'site' && access.canWriteHost(e.host_id);
}

/** A muted row that carries its mute. */
export type MutedEntity = TopologyAvailabilityEntity & { mute: NonNullable<TopologyAvailabilityEntity['mute']> };

export interface SelectionActions {
  /** The selected rows not muted yet: what Mute selected mutes. */
  toMute: TopologyAvailabilityEntity[];
  /** The selected muted rows that carry their mute: what Unmute selected unmutes. */
  toUnmute: MutedEntity[];
  /** The distinct mute ids of `toUnmute` (rows at one muted site share one), for the bulk delete. */
  muteIds: number[];
}

/** What Mute selected and Unmute selected act on, from the selected rows. */
export function selectionActions(rows: readonly TopologyAvailabilityEntity[]): SelectionActions {
  const toMute = rows.filter((e) => !e.muted);
  const toUnmute = rows.filter((e): e is MutedEntity => e.muted && e.mute != null);
  return { toMute, toUnmute, muteIds: [...new Set(toUnmute.map((e) => e.mute.id))] };
}

/** Why Mute selected or Unmute selected cannot run with this many, or null when both can. */
export function bulkLimitNote(actions: Pick<SelectionActions, 'toMute' | 'muteIds'>): string | null {
  const notes: string[] = [];
  if (actions.toMute.length > BULK_MUTE_MAX) {
    notes.push(
      `Only ${BULK_MUTE_MAX} can be muted at once; ${formatCount(actions.toMute.length)} selected are not muted.`,
    );
  }
  if (actions.muteIds.length > BULK_MUTE_MAX) {
    notes.push(
      `Only ${BULK_MUTE_MAX} mutes can be removed at once; the selection is covered by ${formatCount(actions.muteIds.length)}.`,
    );
  }
  return notes.length ? `${notes.join(' ')} Narrow the list with the filters or the search.` : null;
}

/**
 * The Outages table's text when it lists nothing. While the outages of what
 * is muted are hidden, it says so unless nothing is muted (`mutedCount` 0);
 * an unknown count (the summary not loaded) says so too.
 */
export function outagesEmptyMessage(days: number, showMuted: boolean, mutedCount: number | undefined): string {
  const none = `No outages recorded in the last ${days} days.`;
  if (showMuted || mutedCount === 0) return none;
  const left = mutedCount == null ? 'what is muted' : `the ${formatCount(mutedCount)} muted`;
  return `No outages in the last ${days} days, leaving out ${left}: tick Show muted to list theirs.`;
}
