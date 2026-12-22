/**
 * Pin/chip color for a host's or access point's status. Matches the legacy
 * floor-plan module; `alerting` is a Meraki AP status (the AP Planner).
 */
export function statusColor(status: string | null | undefined): string {
  if (status === 'up' || status === 'online') return 'var(--success)';
  if (status === 'down' || status === 'offline') return 'var(--danger)';
  if (status === 'alerting') return 'var(--warning)';
  return 'var(--text-muted)';
}
