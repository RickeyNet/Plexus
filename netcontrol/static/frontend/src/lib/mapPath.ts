/**
 * The Topology map zoomed in on one device (`?host=<id>`, with `&neighbors=1` the devices linked to it lit and the rest dimmed, read by
 * pages/Topology/Topology.tsx). Show the link through `TracePathLink`, which
 * is hidden from a user who may not open the map.
 */
export function deviceMapPath(hostId: number | string, withNeighbors = false): string {
  return `/topology?host=${encodeURIComponent(String(hostId))}${withNeighbors ? '&neighbors=1' : ''}`;
}
