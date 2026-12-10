// Helpers of Monitoring > Availability & SLA > Integrations: the row key,
// the search, what a selection of rows can mute or unmute, and the Outages
// table's empty text.

import type { TopologyAvailabilityEntity } from '@/api/monitoring';
import { formatCount } from '@/lib/formatCount';
import { BULK_MUTE_MAX } from '@/pages/Dashboard/sourceHealth';

type EntityRef = Pick<TopologyAvailabilityEntity, 'provider' | 'org_ref' | 'entity_type' | 'entity_id'>;

/** `provider:org_ref:entity_type:entity_id`: the key of an entity row and of its selection. */
export function topologyEntityKey(e: EntityRef): string {
  return `${e.provider}:${e.org_ref}:${e.entity_type}:${e.entity_id}`;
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
