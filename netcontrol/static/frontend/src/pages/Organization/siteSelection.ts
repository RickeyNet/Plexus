/** A row click on the Sites tab, remembered with the ?site= value it was made under. */
export type PickedSite = { linked: number | null; id: number | null };

/** The site id named by ?site= (header search), or null when absent or not a positive whole number. */
export function linkedSiteId(value: string | null): number | null {
  const n = Number(value);
  return value !== null && Number.isInteger(n) && n > 0 ? n : null;
}

/**
 * The selected site: the ?site= value, unless a row was clicked under that same
 * value. A different ?site= (a new header search while the tab is open) wins.
 */
export function selectedSiteId(linked: number | null, picked: PickedSite | null): number | null {
  return picked && picked.linked === linked ? picked.id : linked;
}
