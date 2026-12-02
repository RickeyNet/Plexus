/**
 * Form logic of the "Depends on" field (host and group forms): which hosts
 * may be picked, adding and removing a parent, and whether the choice
 * changed from what is saved. The server checks again (itself, unknown
 * hosts, cycles).
 */

/** Parents one host or group may name (the server's limit). */
export const MAX_PARENTS = 20;

export interface ParentOption {
  id: number;
  label: string;
}

/** The hosts that can still be added: not the host itself, not already chosen. */
export function parentChoices<T extends ParentOption>(options: T[], chosen: number[], selfId: number | null): T[] {
  const taken = new Set(chosen);
  return options.filter((o) => o.id !== selfId && !taken.has(o.id));
}

/** ``chosen`` with ``id`` added (once, up to ``MAX_PARENTS``). */
export function addParent(chosen: number[], id: number): number[] {
  if (!Number.isInteger(id) || id <= 0 || chosen.includes(id) || chosen.length >= MAX_PARENTS) return chosen;
  return [...chosen, id];
}

export function removeParent(chosen: number[], id: number): number[] {
  return chosen.filter((p) => p !== id);
}

/** Whether the chosen parents differ from the saved ones (order does not count). */
export function parentsChanged(saved: number[], chosen: number[]): boolean {
  if (saved.length !== chosen.length) return true;
  const set = new Set(saved);
  return chosen.some((id) => !set.has(id));
}

/** The label of a chosen parent: its option's, else `host-<id>` (outside the listing). */
export function parentLabel(options: ParentOption[], id: number): string {
  return options.find((o) => o.id === id)?.label ?? `host-${id}`;
}
