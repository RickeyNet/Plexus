// Incidents (GET /api/monitoring/incidents): the alerts of one event grouped
// by root cause, site and time window (netcontrol/incidents.py). Helpers of
// the Incidents panel on Monitoring > Alerts and of the incident page.
import type { MonitoringIncident } from '@/api/monitoring';
import { countLabel } from '@/lib/formatCount';
import type { Tone } from '@/lib/severity';

/** The incident page of one incident. */
export function incidentLink(id: number): string {
  return `/monitoring/incidents/${id}`;
}

/** Open (warning) or Resolved (success). */
export function incidentState(incident: Pick<MonitoringIncident, 'state'>): { label: string; tone: Tone } {
  return incident.state === 'resolved' ? { label: 'Resolved', tone: 'success' } : { label: 'Open', tone: 'warning' };
}

/** "12 alerts on 9 devices, 3 not resolved" (the alerts the caller may read). */
export function incidentCounts(incident: Pick<MonitoringIncident, 'alerts' | 'hosts' | 'unresolved_alerts'>): string {
  const base = `${countLabel(incident.alerts, 'alert', 'alerts')} on ${countLabel(incident.hosts, 'device', 'devices')}`;
  return incident.unresolved_alerts > 0 && incident.unresolved_alerts < incident.alerts
    ? `${base}, ${incident.unresolved_alerts} not resolved`
    : base;
}

/** What grouped the alerts: the down root cause, or the site and time window. */
export function incidentCause(incident: Pick<MonitoringIncident, 'cause' | 'root_hostname' | 'site_name'>): string {
  if (incident.root_hostname) {
    return incident.site_name
      ? `${incident.root_hostname} is down; alerts behind it and at ${incident.site_name}`
      : `${incident.root_hostname} is down; alerts behind it`;
  }
  return incident.site_name ? `Alerts at ${incident.site_name} raised close together` : 'Related alerts';
}
