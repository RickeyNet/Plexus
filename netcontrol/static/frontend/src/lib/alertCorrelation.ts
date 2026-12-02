import type { AlertCorrelation, CorrelatedAlert } from '@/api/deployments';

/**
 * The alerts tied to the one shown in the correlation dialog through a dead
 * device: for a neighbor's routing / interface alert, the host down alert
 * of the device it names; for a host down alert, its neighbors' alerts
 * about it. Null when there are none.
 */
export function correlatedAlerts(data: AlertCorrelation): { title: string; rows: CorrelatedAlert[] } | null {
  const down = data.down_host_alerts ?? [];
  if (down.length > 0) return { title: 'Root cause: the device it names is down', rows: down };
  const neighbors = data.neighbor_alerts ?? [];
  if (neighbors.length > 0) return { title: "Neighbors' alerts about this device", rows: neighbors };
  return null;
}
