// What Sync imports again. Every import links the site to its Meraki network
// on the server (`ap_sources` of the site); Sync runs the link of the open
// floor. A site whose network was unlinked has none: the import dialog then
// opens with the floor's own network selected, else the one named like the
// site.
import type { MerakiFloorSource } from '@/api/apPlanner';
import type { GeoApSource, GeoFloor } from '@/api/floorPlan';

/**
 * The link Sync runs for the open floor: the one of the network the floor
 * came from (`vendor_source`), else the site's only link; null when the site
 * has several and none matches (the user picks one) or none.
 */
export function linkForFloor(
  links: readonly GeoApSource[],
  vendorSource: GeoFloor['vendor_source'],
): GeoApSource | null {
  if (vendorSource) {
    const match = links.find((l) => l.org_ref === vendorSource.org_ref && l.network_id === vendorSource.network_id);
    if (match) return match;
  }
  return links.length === 1 ? links[0] : null;
}

/** The one network named `siteName` (case and spacing ignored) across the sources; null when none or several. */
export function networkNamed(
  sources: readonly MerakiFloorSource[] | undefined,
  siteName: string | null | undefined,
): { org_ref: number; network_id: string } | null {
  const want = (siteName ?? '').trim().toLowerCase();
  if (!want || !sources) return null;
  const matches = sources.flatMap((s) =>
    s.networks.filter((n) => n.name.trim().toLowerCase() === want).map((n) => ({ org_ref: s.org_ref, network_id: n.id })),
  );
  return matches.length === 1 ? matches[0] : null;
}

/**
 * The network the import dialog starts on: `own` (the network the open floor
 * came from) when a source still lists it, else the one named like the site.
 */
export function preferredNetwork(
  sources: readonly MerakiFloorSource[] | undefined,
  own: GeoFloor['vendor_source'] | undefined,
  siteName: string | null | undefined,
): { org_ref: number; network_id: string } | null {
  const listed = own && sources?.some((s) => s.org_ref === own.org_ref && s.networks.some((n) => n.id === own.network_id));
  return own && listed ? { org_ref: own.org_ref, network_id: own.network_id } : networkNamed(sources, siteName);
}

const STATUS_TEXT: Record<GeoApSource['last_status'], string> = {
  '': 'Not synced yet',
  completed: 'Completed',
  partial: 'Completed with warnings',
  failed: 'Failed',
};

/** "Completed", "Failed", ... for a link's last sync. */
export function linkStatusText(link: Pick<GeoApSource, 'last_status'>): string {
  return STATUS_TEXT[link.last_status] ?? link.last_status;
}
